from abc import ABC, abstractmethod
import datetime
from zoneinfo import ZoneInfo
import time
import numpy as np
import pandas as pd
import math
from collections import defaultdict
from typing import Any
import config_manager
from mpc_logger import logger
from exceptions import HAAPIError, SigenergyConnectionError, PlantControlError
from ha_api import HomeAssistantAPI
from loads.optional_loads import OptionalLoad
import data_helpers
import const
import entity_history
from plants.load_history import LoadHistory, LoadProfiles, build_load_profiles


class BasePlant(ABC):
    class ControlMode():
        SELF_CONSUMPTION = "Self Consumption"
        EXPORT_EXCESS_SOLAR = "Exporting Excess Solar"
        EXPORT_ALL_SOLAR = "Exporting All Solar"
        DISPATCH = "Dispatching"
        GRID_IMPORT = "Grid Import"
        SOLAR_TO_LOAD = "Solar To Load"
        PARTIAL_GRID_IMPORT = "Partial Grid Import"

    def __init__(self, ha: HomeAssistantAPI, optional_loads: list[OptionalLoad], plant_config: dict = None):
        self.ha: HomeAssistantAPI = ha
        self.optional_loads: list[OptionalLoad] = optional_loads
        self.plant_config = plant_config or {}
        self.local_tz: ZoneInfo = ha.local_tz
        
        self.time_step_minutes = 5
        self.load_avg_days = const.LOAD_FORECAST_HISTORY_DAYS

        self.last_load_data_retrival_timestamp = 0
        self.load_data_backfill_version = 0
        self.avg_load_day = None
        self.load_profiles: LoadProfiles | None = None # Average load by time of day and day of the week, None if using the configured default
        self._load_history: LoadHistory | None = None

        self.history_since_midnight = None
        
        self.working_mode = None
        self.feed_in_price = None # Current feed in price (c/kWh), updated by the controller loop. None until the first price update.

        self.power_unit_scale = self.plant_config.get("power_unit_scale", "kW")
        self.power_scale_factor = 0.001 if self.power_unit_scale == "W" else 1.0
    
    @abstractmethod
    def check_for_enabled_entities(self) -> None:
        """Checks to make sure all the entities needed for control are available and enabled, if not it raises an error."""
        pass

    @abstractmethod
    def update_state(self):
        """Update the plant's current state from Home Assistant. This runs before the plant is first controlled, so it must not load history."""
        pass

    def update_data(self) -> None:
        """Update the plant's state, and everything worked out from its history."""
        self.update_state()
        self.avg_daily_load = sum(bin.avg_state*(self.time_step_minutes/60) for bin in self.get_load_avg(days_ago=self.load_avg_days))
        self.calculate_today_profit_cost()

    def history_entities(self) -> dict[str, int]:
        """Entities whose history is used, and the days of it that are needed. They're kept in MPC Energy's own database."""
        entities = {getattr(self, name, None): 1 for name in (
            "battery_soc_entity_id", "battery_power_entity_id", "inverter_power_entity_id", "solar_power_entity_id", "grid_power_entity_id",
            "plant_daily_import_kwh_entity_id", "plant_daily_export_kwh_entity_id")}
        entities |= {f"sensor.mpc_energy_manager_device_{name}": 1 for name in ("feed_in_price", "general_price", "working_mode")}
        for entity_id in [self.load_power_entity_id] + [load.power_entity_id for load in self.optional_loads if load.debias_load]:
            entities[entity_id] = self.load_avg_days
        for load in self.optional_loads:
            for entity_id, days in load.history_entities().items():
                entities[entity_id] = max(days, entities.get(entity_id, 0))
        return {entity_id: days for entity_id, days in entities.items() if entity_id}

    @abstractmethod
    def historical_data(self):
        """Update all plant-specific data from Home Assistant."""
        pass

    @abstractmethod
    def system_curtailing(self) -> dict:
        """Returns a dict indicating if the system is currently being curtailed and the reason for curtailment if applicable."""
        return {
            "curtailed": False,
            "reason": None
        }
        
    @abstractmethod
    def dispatch(self, grid_export_limit=None):
        """Dispatch the battery with the goal of maximizing self consumption while discharging excess solar to the grid up to the provided export limit."""
        raise NotImplementedError("Dispatch method not implemented for this plant.")

    @abstractmethod
    def export_all_solar(self):
        """Export all solar to the grid while discharging the battery as needed to maximize solar export."""
        raise NotImplementedError("Export all solar method not implemented for this plant.")

    @abstractmethod
    def export_excess_solar(self, battery_charge_limit=None):
        """Export excess solar to the grid while charging the battery with excess solar as needed to maximize self consumption. The battery_charge_limit can be used to limit how much the battery is allowed to charge in order to prioritize exporting excess solar."""
        raise NotImplementedError("Export excess solar method not implemented for this plant.")
    
    @abstractmethod
    def solar_to_load(self):
        """Use solar to directly supply the load as much as possible while discharging the battery as needed to maximize solar to load."""
        raise NotImplementedError("Solar to load method not implemented for this plant.")
    
    @abstractmethod
    def import_power(self, battery_charge_limit = None, pv_limit = None, grid_import_limit = None):
        """Import power from the grid to charge the battery and supply the load as needed. The pv_limit can be used to limit how much solar is used to supply the load in order to prioritize importing from the grid, and the battery_charge_limit can be used to limit how much the battery is allowed to charge from the grid."""
        raise NotImplementedError("Grid import method not implemented for this plant.")

    @abstractmethod
    def partial_grid_import(self):
        """Import power from the grid to charge the battery and supply the load as needed while allowing the inverter to charge the battery with solar if possible to reduce grid import. The pv_limit can be used to limit how much solar is used to supply the load in order to prioritize importing from the grid, and the battery_charge_limit can be used to limit how much the battery is allowed to charge from the grid."""
        raise NotImplementedError("Partial grid import method not implemented for this plant.")
    
    @abstractmethod
    def self_consumption(self, pv_limit = None):
        """Use solar to supply the load as much as possible while charging the battery with excess solar as needed to maximize self consumption. The pv_limit can be used to limit how much solar is used to supply the load in order to prioritize charging the battery with excess solar."""
        raise NotImplementedError("Self consumption method not implemented for this plant.")
    
    @abstractmethod
    def run(self):
        """Run the plant controller to maintain the current control mode."""
        raise NotImplementedError("Run method not implemented for this plant.")
        
    @abstractmethod
    def maintain_control_mode(self):
        """Maintain the current control mode (mainly export all solar)"""
        raise NotImplementedError("Maintain control mode method not implemented for this plant.")
    
    def excess_solar_export_limit(self) -> float:
        """Export limit for modes where the plan doesn't call for export.
        Lets any excess solar (e.g. once the battery is full or at its charge limit) go to the grid instead of being
        curtailed, unless the feed in price is negative (or not yet known), in which case export is blocked."""
        if self.feed_in_price is not None and self.feed_in_price >= 0:
            return self.max_export_power
        return 0

    def get_safe_state(self, entity_id) -> str:
        """Fetches the state of the specified entity from Home Assistant. Raises an error if the entity is unavailable."""
        state_payload = self.ha.get_state(entity_id)
        if isinstance(state_payload, dict) and state_payload.get("state") == "unavailable":
            raise PlantControlError(f"Plant control error (entity: '{entity_id}') unavailable. Either the Plant is offline or there is a misconfiguration with the entity ids.") from None
        return state_payload

    def get_safe_numeric_state(self, entity_id) -> float:
        """Fetches the state of the specified entity from Home Assistant and converts it to a float. Raises an error if the entity is unavailable or the state cannot be converted to a float."""
        state_payload = self.get_safe_state(entity_id)
        state = state_payload.get("state") if isinstance(state_payload, dict) else None
        try:
            return float(state)
        except (TypeError, ValueError):
            raise HAAPIError(f"Unable to convert state '{state}' for entity '{entity_id}' to float.") from None
        
    def get_safe_power_state(self, entity_id) -> float:
        """Fetches a power state and scales it to kW based on configuration."""
        return self.get_safe_numeric_state(entity_id) * self.power_scale_factor

    def get_power_config_entry_value(self, entry_id) -> float:
        """Try to get a power value from a config entry (entity or kW number) and ensure it's in kW."""
        try:
            return float(entry_id) # Numbers provided in UI are assumed to be kW
        except (ValueError, TypeError):
            # If it's an entity, fetch and scale it to kW
            return self.get_safe_power_state(entry_id)

    def is_numeric(self, val):
        """Utility to check if a configuration entry is a fixed number or an entity ID."""
        try:
            float(val)
            return True
        except (ValueError, TypeError):
            return False

    def get_config_entry_value(self, entry_id) -> Any:
        """Try to get the value from a config entry that is either a string float or an entity id."""
        try:
            val = float(entry_id)
            if(val != None and val > 0):
                return val
            else:
                logger.error(f"Value set for {entry_id} : {val} is invailid.")
        except (ValueError, TypeError):
            try:
                # If the config entry id cannot be parsed as a float it should be the entity_id
                val = self.get_safe_numeric_state(entry_id)
                return val  
            except Exception as e:
                logger.error(f"Unable to get entity id or float from config entry '{entry_id}'. Please check the entity id or ensure it is a float. Exception: {e}")

    def get_optional_config_entry_value(self, entry_id, default_value=0.0) -> float:
        """Get an optional config entry value, returning a default if not found or invalid."""
        if(entry_id is None or entry_id == ""):
            return float(default_value)
        try:
            val = self.get_config_entry_value(entry_id)
            if(val is None):
                return float(default_value)
            return float(val)
        except Exception:
            logger.warning(f"Unable to read optional config value '{entry_id}', defaulting to {default_value}.")
            return float(default_value)
        
    def get_profit_history(self) -> list[data_helpers.BinnedStateClass]:
        """Get the history required for the profit calcs and use cached data if its not too old to avoid the expensive historical data retrieval and processing if possible."""
        now = datetime.datetime.now(self.local_tz)
        rounded_now = data_helpers.round_minutes(value=now, nearest_minute=self.time_step_minutes)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        if self.history_since_midnight is not None and self.history_since_midnight.get("time_index"):
            first_cached_timestamp = self.history_since_midnight["time_index"][0]
            first_cached_dt = datetime.datetime.fromisoformat(first_cached_timestamp)
            # Reset the cache at local midnight so "today" calculations do not include yesterday's bins.
            if first_cached_dt.date() != now.date():
                self.history_since_midnight = None

        if self.history_since_midnight == None:
            self.history_since_midnight = self.historical_data(start_datetime=today_start, end_datetime=rounded_now, bin_period=self.time_step_minutes)
            return self.history_since_midnight
        else:
            last_history_timestamp = self.history_since_midnight['time_index'][-1]
            start = datetime.datetime.fromisoformat(last_history_timestamp)
            end = now
            minutes_since_last_history = (end - start).total_seconds() / 60
            if minutes_since_last_history > self.time_step_minutes: # If the history is more than 5 minutes old, get new history
                latest_history = self.historical_data(start_datetime=start, end_datetime=rounded_now, bin_period=self.time_step_minutes)
                logger.debug(f"Updating profit history cache with {len(latest_history['time_index'])} new data points spanning from {latest_history['time_index'][0]} to {latest_history['time_index'][-1]}.")

                last_ts = self.history_since_midnight["time_index"][-1]
                new_times = latest_history["time_index"]

                if new_times and new_times[0] == last_ts:
                    # Override the last cached point with latest recomputed point
                    for k in self.history_since_midnight.keys():
                        self.history_since_midnight[k][-1] = latest_history[k][0]
                    start_idx = 1
                else:
                    # No exact overlap found at first point; append from first strictly newer point
                    start_idx = 0
                    while start_idx < len(new_times) and new_times[start_idx] <= last_ts:
                        start_idx += 1

                # Append remaining new points
                for k in self.history_since_midnight.keys():
                    self.history_since_midnight[k].extend(latest_history[k][start_idx:])

        return self.history_since_midnight

    def calculate_today_profit_cost(self) -> None:
        """Get today's historical data and calculate profit and cost."""
        history = self.get_profit_history()

        now = datetime.datetime.now(self.local_tz)

        # Check to see if the requested amount of data was recieved, use the configured default if not
        if(len(history['prices_sell']) < 2):
            if(now.time() > datetime.time(0,30)): # If its early in the day, its likely there just isn't enough history yet, so don't log a warning and set profit to 0
                logger.error(f"Insufficent data to calulate profit.")
            self.daily_export_profit = 0
            self.daily_import_cost = 0
            self.daily_net_profit = 0
            return

        # Convert lists to numpy arrays
        export_cumsum = np.array(history["grid_export_kwh"])
        import_cumsum = np.array(history["grid_import_kwh"])
        prices_sell = np.array(history["prices_sell"])
        prices_buy = np.array(history["prices_buy"])

        # Compute per-bin kWh by taking the difference between consecutive cumulative readings
        export_kwh_bin = np.diff(export_cumsum, prepend=export_cumsum[0])  # prepend first element so first bin is correct
        import_kwh_bin = np.diff(import_cumsum, prepend=import_cumsum[0])

        export_kwh_bin = np.where(export_kwh_bin < 0, 0, export_kwh_bin) # Remove negative values (import and export should only increment positivley)
        import_kwh_bin = np.where(import_kwh_bin < 0, 0, import_kwh_bin)

        # Element-wise multiply by corresponding prices
        profit_per_bin = export_kwh_bin * prices_sell
        cost_per_bin = import_kwh_bin * prices_buy

        # Sum up total profit, total cost, net profit
        self.daily_export_profit = np.sum(profit_per_bin)
        self.daily_import_cost = np.sum(cost_per_bin)
        self.daily_net_profit = self.daily_export_profit - self.daily_import_cost
    
    def validate_returned_data_timedelta(self, data: list[data_helpers.BinnedStateClass], requested_start: datetime.datetime, requested_end: datetime.datetime, tollerance_minutes: float = 30) -> bool:
        '''
        data -> array containing datetime objs (data[i].time) for each datapoint
        returns True if the requested amount of data was returned.
        '''
        if(not data):
            logger.error(f"No data returned from the api for the requested times: Start: {requested_start}, End: {requested_end}")
            return False
        else:
            first_time = data[0].time
            last_time = data[-1].time

            # Determine if less data time span was returned than requested
            expected_span = requested_end - requested_start
            actual_span = last_time - first_time 

            # If 30 mintues less data than expected was returned, use the estimated load energy configured.
            if actual_span < expected_span - datetime.timedelta(minutes=tollerance_minutes):
                expected_hours = expected_span.total_seconds() / 3600.0
                actual_hours = max(actual_span.total_seconds(), 0.0) / 3600.0
                logger.warning(
                    f"Requested {round(expected_hours, 1)} hours of history but received "
                    f"{round(actual_hours, 1)} hours."
                )
                return False
        return True

    def get_load_history(self) -> LoadHistory:
        """The household load history, by day (kept between updates so only new days are fetched)."""
        if self._load_history is None:
            self._load_history = LoadHistory(
                ha=self.ha,
                load_power_entity_id=self.load_power_entity_id,
                local_tz=self.local_tz,
                optional_loads=self.optional_loads,
                power_scale_factor=self.power_scale_factor,
            )
        return self._load_history

    def update_load_avg(self, days_ago=7) -> list[data_helpers.BinnedStateClass]:
        '''Calculate the average load power profile for a day, and for each day of the week, based on the past load history.'''

        def get_default_avg_day():
            configured_avg_load = float(config_manager.estimated_daily_load_energy_consumption)
            logger.warning(f"Using default constant load power of {round(configured_avg_load/24.0, 2)} kW (based on configured daily energy of {configured_avg_load} kWh).")

            # Create a constant load power based on the daily average energy
            # Power (kW) = Energy (kWh) / 24 hours
            constant_load_kw = round(configured_avg_load / 24.0, 2)
            avg_day = []
            for i in range(int(24 * 60 / self.time_step_minutes)):
                t = (datetime.datetime.min + datetime.timedelta(minutes=i * self.time_step_minutes)).time()
                avg_day.append(data_helpers.BinnedStateClass(avg_state=constant_load_kw, states=[], time=t))
            return avg_day

        days = self.get_load_history().get_days(days_ago)
        profiles = build_load_profiles(days, const.LOAD_FORECAST_WEEKDAY_PRIOR_DAYS)
        if profiles is None:
            logger.warning(f"No full days of load history found in the last {days_ago} days.")
            self.load_profiles = None
            return get_default_avg_day()

        self.load_profiles = profiles
        weekday_totals = ", ".join(f"{name[:3]} {kwh:.1f}" for name, kwh in zip(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], profiles.weekday_energy_kwh()))
        logger.debug(f"Load forecast from {len(days)} days of history: {profiles.daily_energy_kwh():.1f} kWh/day on average. By day of the week (kWh): {weekday_totals}")
        if len(days) < 7:
            logger.info(f"Only {len(days)} full days of load history, so some days of the week use the all-days average.")

        return [
            data_helpers.BinnedStateClass(
                avg_state=round(max(float(kw), 0.0), 2),
                states=[],
                time=(datetime.datetime.min + datetime.timedelta(minutes=i * self.time_step_minutes)).time(),
            )
            for i, kw in enumerate(profiles.all_days)
        ]

    def round_forecast_times(self, forecast_hours_from_now=None, forecast_till_time=None, forecast_start_time=None, forecast_end_time=None):
        if forecast_start_time is not None and forecast_end_time is not None:
            rounded_current_time = data_helpers.round_minutes(forecast_start_time, nearest_minute=self.time_step_minutes)
            rounded_forecast_time = data_helpers.round_minutes(forecast_end_time, nearest_minute=self.time_step_minutes)
            return [rounded_current_time, rounded_forecast_time]
        
        rounded_current_time = data_helpers.round_minutes(datetime.datetime.now(self.local_tz), nearest_minute=self.time_step_minutes)
        if(forecast_hours_from_now):
            rounded_forecast_time = data_helpers.round_minutes(rounded_current_time + datetime.timedelta(hours=forecast_hours_from_now), nearest_minute=self.time_step_minutes)
        elif(forecast_till_time):
            rounded_forecast_time = datetime.datetime.combine(rounded_current_time.date(), forecast_till_time, tzinfo=self.local_tz)
            rounded_forecast_time = data_helpers.round_minutes(rounded_forecast_time, nearest_minute=self.time_step_minutes)
            if(rounded_forecast_time <= rounded_current_time):
                rounded_forecast_time = rounded_forecast_time + datetime.timedelta(days=1)
        else:
            raise Exception("Must provide forecast hours or time to determine forecast!")
        
        return [rounded_current_time, rounded_forecast_time]
    
    def get_load_avg(self, days_ago, hours_update_interval=24) -> list[data_helpers.BinnedStateClass]:
        """Return the average load profile for a day based on the load history. Uses cached value if the last retrieval was within the update interval."""

        if(time.time() - self.last_load_data_retrival_timestamp > hours_update_interval*60*60 or self.avg_load_day == None
           or entity_history.backfill_version(self.ha) != self.load_data_backfill_version): # More history has been read in the background
            self.load_data_backfill_version = entity_history.backfill_version(self.ha)
            self.avg_load_day = self.update_load_avg(days_ago)
            self.last_load_data_retrival_timestamp = time.time()
        return self.avg_load_day
    
    def _profile_load_kw(self, point_time: datetime.datetime, avg_day_kw_lookup: dict) -> float | None:
        """Forecast load (kW) for a time: the day of the week profile when there's load history, else the average day."""
        if self.load_profiles is not None:
            slot = (point_time.hour * 60 + point_time.minute) // self.time_step_minutes
            return float(self.load_profiles.weekday[point_time.weekday(), slot])
        return avg_day_kw_lookup.get(point_time.time())

    def forecast_load_power(self,forecast_hours_from_now=None, forecast_till_time=None, forecast_start_time=None, forecast_end_time=None) -> list[data_helpers.BinnedStateClass]:
        avg_day = self.get_load_avg(days_ago=self.load_avg_days)

        # Determine the current and the end of the forecast datetimes, both rounded to 5 min
        [rounded_current_time, rounded_forecast_time] = self.round_forecast_times(
            forecast_hours_from_now,
            forecast_till_time,
            forecast_start_time=forecast_start_time,
            forecast_end_time=forecast_end_time,
        )

        # Create a lookup dict for each time bin: time-of-day → kWh per bin
        avg_day_kw_lookup = {bin.time: bin.avg_state for bin in avg_day}

        forecast_power = []
        forecast_steps = int((rounded_forecast_time - rounded_current_time).total_seconds() // (self.time_step_minutes * 60))

        avg_kw_per_bin = sum(b.avg_state for b in avg_day) / len(avg_day) # Used below to fallback if no data for specific bin

        for i in range(forecast_steps):
            point_time = rounded_current_time + datetime.timedelta(minutes=self.time_step_minutes * i)

            # Get kW for this day of the week and time of day bin
            power = self._profile_load_kw(point_time, avg_day_kw_lookup)

            # Fallback if missing
            if power is None or math.isnan(power) or power <= 0:
                power = avg_kw_per_bin

            forecast_power.append(
                data_helpers.BinnedStateClass(
                    avg_state=power,
                    states=[],
                    time=point_time
                )
            )

        return forecast_power
            
    def forecast_consumption_amount(self, forecast_hours_from_now=None, forecast_till_time=None, ) -> float:
        avg_day = self.get_load_avg(days_ago=self.load_avg_days)

        [rounded_current_time, rounded_forecast_time] = self.round_forecast_times(forecast_hours_from_now, forecast_till_time)

        # Lookup: time-of-day → kW per bin
        avg_day_kw_lookup = {bin.time: bin.avg_state for bin in avg_day}

        step_minutes = self.time_step_minutes
        forecast_steps = int(
            (rounded_forecast_time - rounded_current_time).total_seconds()
            // (step_minutes * 60)
        )
            
        total_kwh = 0.0

        avg_kw_per_bin = sum(b.avg_state for b in avg_day) / len(avg_day) # Used below to fallback if no data for specific bin

        for i in range(forecast_steps):
            point_time = rounded_current_time + datetime.timedelta(minutes=step_minutes * i)

            kw = self._profile_load_kw(point_time, avg_day_kw_lookup)

            # Fallback if missing
            if kw is None or math.isnan(kw):
                kw = avg_kw_per_bin

            total_kwh += kw * (step_minutes / 60)  # Convert kW to kWh for the time step

        return total_kwh
    
    def kwh_required_remaining(self) -> float:
        """Returns the forecasted kWh required from now until sunrise tomorrow (6am) based on the average load profile."""
        forecast_kwh = self.forecast_consumption_amount(forecast_till_time=datetime.time(6, 0, 0))
        return forecast_kwh
    
    def kwh_required_till_sundown(self) -> float:
        """Returns the forecasted kWh required from now until sundown based on the average load profile."""
        forecast_kwh = self.forecast_consumption_amount(forecast_till_time=datetime.time(18, 0, 0))
        return forecast_kwh
            
    def forecast_solar_power(self, forecast_hours_from_now, forecast_start_time=None, forecast_end_time=None) -> list[float]:
        """Returns the forecast solar power for the requested time period in 5 minute increments. If start and end times are provided, they will be used to determine the forecast horizon, otherwise the forecast_hours_from_now will be used."""
        if forecast_start_time is not None and forecast_end_time is not None:
            rounded_start_time = data_helpers.round_minutes(forecast_start_time, nearest_minute=self.time_step_minutes)
            rounded_end_time = data_helpers.round_minutes(forecast_end_time, nearest_minute=self.time_step_minutes)
            forecast_seconds = max((rounded_end_time - rounded_start_time).total_seconds(), 0)
            forecast_hours = forecast_seconds / 3600
            N_5min = max(0, int(forecast_seconds // (self.time_step_minutes * 60)))
        else:
            forecast_hours = float(forecast_hours_from_now)
            N_5min = max(0, int(np.ceil(forecast_hours * (60 / self.time_step_minutes))))

        N_30min = max(0, int(np.ceil(N_5min / (30 // self.time_step_minutes))))
        interpolation_steps = 30 // self.time_step_minutes

        # Solar Forecast
        # Get the Solcast day entities that cover the horizon (today, tomorrow, day 3 ... day 7)
        if forecast_start_time is not None and forecast_end_time is not None:
            horizon_start_date = forecast_start_time.date()
            horizon_end_date = forecast_end_time.date()
        else:
            horizon_start = datetime.datetime.now(self.ha.local_tz)
            horizon_start_date = horizon_start.date()
            horizon_end_date = (horizon_start + datetime.timedelta(hours=forecast_hours)).date()
        days_needed = (horizon_end_date - horizon_start_date).days + 1
        day_entities = config_manager.solcast_forecast_day_entity_ids()[:max(2, days_needed)]

        forecast = []
        for entity_id in day_entities:
            forecast = forecast + self.ha.get_state(entity_id)["attributes"]["detailedForecast"]

        df = pd.DataFrame(forecast) # Convert to DataFrame for easy time handling
        
        df["period_start"] = pd.to_datetime(df["period_start"]) # Parse timestamps (Solcast provides timezone-aware ISO strings)

        # Current time in same timezone
        if forecast_start_time is not None:
            now = pd.Timestamp(data_helpers.round_minutes(forecast_start_time, nearest_minute=self.time_step_minutes))
            if df["period_start"].dt.tz is not None and now.tzinfo is None:
                now = now.tz_localize(df["period_start"].dt.tz)
            elif df["period_start"].dt.tz is not None and now.tzinfo is not None:
                now = now.tz_convert(df["period_start"].dt.tz)
        else:
            now = pd.Timestamp.now(tz=df["period_start"].dt.tz)
            now = now.ceil(f"{self.time_step_minutes}min") #round to nearest time step

        # Keep only future (or current) periods
        df_future = (
            df[df["period_start"] >= now]
            .sort_values("period_start")
            .iloc[:N_30min]
        )

        # Solar forecast (kW)
        solar_30min = df_future["pv_estimate"].to_numpy()
        solar_30min = solar_30min[:N_30min]

        if len(solar_30min) == 0:
            logger.warning("Solcast returned no future 30 minute forecast intervals. Falling back to zero solar forecast.")
            return np.zeros(N_5min)

        if len(solar_30min) < N_30min:
            # Solcast stops at the end of day 7, so the end of a 7 day horizon is filled by repeating the day before.
            bins_per_day = 24 * 2
            missing = N_30min - len(solar_30min)
            if missing > bins_per_day:
                logger.warning(f"Solcast forecast much shorter than requested horizon. Requested 30 min bins={N_30min}, received={len(solar_30min)}. Repeating the previous day's forecast to fill the gap.")
            solar_30min = list(solar_30min)
            for i in range(len(solar_30min), N_30min):
                solar_30min.append(solar_30min[i - bins_per_day] if i >= bins_per_day else solar_30min[-1])
            solar_30min = np.asarray(solar_30min, dtype=float)

        solar_30min_x = np.arange(0, len(solar_30min) * interpolation_steps, interpolation_steps)
        solar_5min = np.interp(np.arange(N_5min), solar_30min_x, solar_30min)
        
        return solar_5min[:N_5min] # return the solar forecast but limit the list length to the requested length
