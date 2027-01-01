from typing import Any, List, Tuple, Dict
from loads.optional_loads import OptionalLoad
import cvxpy as cp
import numpy as np
from mpc_logger import logger
import datetime
import time
import data_helpers
import config_manager
import entity_history
from loads.on_off_control import on_off_schedule
from loads.sanitisation import INTERVAL_SECONDS, MIN_SANITISE_TEMP, SanitisationTracker, choose_sanitise_slot
from loads.solar_gain import SolarGainModel, fit_solar_gain
from collections import defaultdict

HOT_WATER_TYPES = {
    "electric": "Conventional Electric",
    "heat_pump": "Heat Pump",
    "solar": "Solar with Electric Booster",
}
DEFAULT_HOT_WATER_TYPE = "electric"
DEFAULT_HEAT_PUMP_COP = 3.0
DEFAULT_MAX_POWER_KW = 3.6

# Shortest times to leave the heater on and off when it's controlled by a switch, to limit wear
MIN_RUN_MINUTES = {"electric": 15, "solar": 15, "heat_pump": 30}
MIN_OFF_MINUTES = 10
SANITISE_PLAN_MARGIN = 0.5 # °C to plan above the sanitisation temperature, so small forecast errors don't leave the tank just short
BELOW_MIN_COST = 2.0 # $ per kWh below the min temperature, per hour. Well above usual electricity prices, so a cold tank is heated straight away.
ON_OFF_HOURS = 24 # Plan a controlled heater as only on or off for this long. Later on it's planned as an average power, as it takes much longer to solve.
START_COST = 0.03 # $ per start, to avoid lots of short runs
MAX_PLAN_AGE_SECONDS = 1800 # Don't act on a plan older than this

class HWLoad(OptionalLoad):
    """
    Specialized load for Hot Water systems.
    Converts temperature and volume into energy (kWh) and percentage level.

    The type of system changes the forecast:
    - electric: the tank only cools on its own, and 1 kWh of electricity adds 1 kWh of heat.
    - heat_pump: the tank only cools on its own, and 1 kWh of electricity adds COP kWh of heat.
    - solar: the collectors also heat the tank, by an amount learned from each day's solar production forecast (kWh). The booster
      is the same as electric.
    """
    level_variable = "hw_energy" # Stored energy (kWh), for on/off planning

    def __init__(
        self,
        name: str,
        load_type: str,
        reward_cents_per_kwh: float,
        debias_load: bool,
        volume_l: float,
        temp_min: float,
        temp_max: float,
        power_entity_id: str = "",
        max_charge_power_entity_id: str = "",
        level_entity_id: str = "",
        hw_power_unit_scale: str = "kW",
        max_charge_power_kw: float = 0.0,
        hot_water_type: str = DEFAULT_HOT_WATER_TYPE,
        heat_pump_cop: float = DEFAULT_HEAT_PUMP_COP,
        switch_entity_id: str = "",
        sanitise_temp: float = 0.0,
        auto_control: bool = False,
    ):
        super().__init__(name, load_type, reward_cents_per_kwh, debias_load, power_unit=hw_power_unit_scale)
        self.reward_dollars_per_kwh = self.reward_cents_per_kwh / 100.0
        self.volume_l = float(volume_l)
        self.temp_min = float(temp_min)
        self.temp_max = float(temp_max)
        self.power_entity_id = power_entity_id
        self.max_charge_power_entity_id = max_charge_power_entity_id
        self.level_entity_id = level_entity_id
        self.hw_power_unit_scale = hw_power_unit_scale

        self.max_charge_power_kw = float(max_charge_power_kw)
        if hot_water_type not in HOT_WATER_TYPES:
            logger.warning(f"Unknown hot water type '{hot_water_type}' for '{name}'. Using '{DEFAULT_HOT_WATER_TYPE}'.")
            hot_water_type = DEFAULT_HOT_WATER_TYPE
        self.hot_water_type = hot_water_type
        self.heat_pump_cop = float(heat_pump_cop) if float(heat_pump_cop) > 0 else DEFAULT_HEAT_PUMP_COP
        self.cop = self.heat_pump_cop if hot_water_type == "heat_pump" else 1.0 # Heat into the tank per kWh of electricity
        self.level_delta_keep_gains = hot_water_type == "solar" # Only solar heats the tank without using electricity

        self.solar_gain_model: SolarGainModel | None = None # Solar heating for a day's solar forecast. None uses the average day.

        # On/off control, when it's enabled and there's a switch. Otherwise the heater is only forecast.
        self.switch_entity_id = switch_entity_id.strip()
        self.auto_control = bool(auto_control) and bool(self.switch_entity_id)
        self.min_run_minutes = MIN_RUN_MINUTES[hot_water_type]
        self.plans_on_off = self.auto_control # Plan it as only on or off (see MPC._build_on_off_problem)
        self.schedule_fixed = False # True when the plan has the heater following an on/off schedule
        self.plan_valid = False # False when the tank couldn't be read for the plan
        self.target_on: bool | None = None # What the plan wants now. None leaves the switch alone.
        self.target_time = 0.0
        self.switch_on: bool | None = None # Last known state, and when it last changed
        self.switch_changed_time = 0.0
        self.last_control_error_time = 0.0

        # Weekly sanitisation. 0 is off.
        self.sanitise_temp = max(float(sanitise_temp), MIN_SANITISE_TEMP) if float(sanitise_temp) > 0 else 0.0
        self.sanitise_tracker: SanitisationTracker | None = None
        self.sanitising_since: float | None = None # Set while heating to the sanitisation temperature
        self.sanitise_heating_slots = 0
        self.current_temp = 0.0

        # Internal state
        self.current_power_kw = 0.0
        self.max_charge_power_limit = 0.0
        self.is_plugged_in = False
        self.capacity_kwh = 0.0
        self.current_level_percent = 0.0
        self.current_charge_kwh = 0.0

        # Forecast cache
        self.load_avg_days = 3

        logger.debug(f"Initialized HWLoad '{self.name}' with type={self.hot_water_type}, cop={self.cop}, rated_power={self.max_charge_power_kw}kW, scale={self.hw_power_unit_scale}, volume={self.volume_l}L, temp_min={self.temp_min}°C, temp_max={self.temp_max}°C, power_entity_id='{self.power_entity_id}', max_charge_power_entity_id='{self.max_charge_power_entity_id}', level_entity_id='{self.level_entity_id}'")

    def update_data(self) -> None:
        ha = self.ha
        def get_val(eid, default=0.0):
            if not eid: return float(default)
            try:
                # If the UI entry is a raw number (kW), don't apply scaling
                return float(eid)
            except (ValueError, TypeError):
                # If it's an entity ID, fetch and scale to kW
                return ha.get_numeric_state(eid) * self.power_scale_factor

        # Update basic power and plugged-in status
        self.current_power_kw = get_val(self.power_entity_id, 0.0)
        self.max_charge_power_limit = self.max_charge_power_kw or get_val(self.max_charge_power_entity_id, DEFAULT_MAX_POWER_KW)

        # Thermal to Energy Conversion
        raw_temp = ha.get_numeric_state(self.level_entity_id) if self.level_entity_id else self.temp_min
        if not 0 < raw_temp < 110: # Also catches nan. A faulty sensor would otherwise look like a cold tank and keep the heater on.
            raise ValueError(f"tank temperature of {raw_temp}°C from '{self.level_entity_id}' isn't believable")
        self.current_temp = raw_temp
        
        if self.volume_l > 0 and self.temp_max > self.temp_min:
            # Energy Capacity (kWh) = (Volume * 4.186 * deltaT) / 3600
            self.capacity_kwh = (self.volume_l * 4.186 * (self.temp_max - self.temp_min)) / 3600.0
            # Calculate level based on current temperature: % = (current_T - T_min) / (T_max - T_min). Negative when it's below the min temperature.
            self.current_level_percent = min((raw_temp - self.temp_min) / (self.temp_max - self.temp_min) * 100.0, 100.0)
            self.current_charge_kwh = (self.current_level_percent / 100.0) * self.capacity_kwh
        else:
            self.current_level_percent = 0.0 

        logger.debug(f"Updated HWLoad '{self.name}' data: current_power_kw={self.current_power_kw:.2f}kW, max_charge_power_limit={self.max_charge_power_limit:.2f}kW, is_plugged_in={self.is_plugged_in}, raw_temp={raw_temp:.2f}°C, capacity_kwh={self.capacity_kwh:.2f}kWh, current_level_percent={self.current_level_percent:.2f}%, current_charge_kwh={self.current_charge_kwh:.2f}kWh")

    def prepare_forecast(self) -> None:
        """Build the forecast from history at startup, so the first plan doesn't have to wait for it."""
        started = time.time()
        logger.info(f"Building the forecast for hot water load '{self.name}' from up to {self.level_delta_history_days()} days of history.")
        try:
            profile = self.get_level_delta_avg(days_ago=self.level_delta_history_days())
            self._start_sanitise_tracker()
            if entity_history.backfill_pending(self.ha):
                logger.info(f"The forecast for hot water load '{self.name}' will improve as older history is read in the background.")
            elif profile is None:
                logger.warning(f"No temperature history found for hot water load '{self.name}', so its usage and heat losses can't be forecast yet. Check the Tank Temperature Entity ID.")
            else:
                logger.info(f"Built the forecast for hot water load '{self.name}' ({time.time() - started:.0f} s).")
        except Exception as e:
            logger.warning(f"Couldn't build the forecast for hot water load '{self.name}' at startup, it'll be tried again for the first plan. Error: {e}")

    def level_delta_history_days(self) -> int:
        """Solar needs a mix of sunny and cloudy days to learn from."""
        return 28 if self.hot_water_type == "solar" else super().level_delta_history_days()

    def history_entities(self) -> dict[str, int]:
        entities = super().history_entities()
        if self.hot_water_type == "solar" and entities:
            entities[config_manager.solcast_forecast_day_entity_ids()[0]] = self.level_delta_history_days()
        return entities

    def _learn_from_daily_deltas(self, daily_deltas, start, end) -> None:
        if self.hot_water_type != "solar":
            return
        self.solar_gain_model = None
        try:
            entity_id = config_manager.solcast_forecast_day_entity_ids()[0]
            daily_forecast = {}
            for b in entity_history.get_binned_history(self.ha, entity_id, start, end, string_state=True, gaps_as_none=True).bins:
                if b.time.hour < 18: # The day's latest forecast, well before the sensor moves on to the next day
                    try:
                        daily_forecast[b.time.date()] = float(b.avg_state)
                    except (TypeError, ValueError):
                        pass # Unavailable
            self.solar_gain_model = fit_solar_gain(daily_deltas, daily_forecast)
        except Exception as e:
            logger.warning(f"Failed to learn the solar heating of hot water load '{self.name}' from past solar forecasts. Error: {e}")

        model = self.solar_gain_model
        if model is None:
            logger.info(f"Not enough solar forecast and tank temperature history to scale the solar heating of hot water load '{self.name}' with the solar forecast yet. Using the average day.")
        else:
            logger.debug(f"Solar heating of hot water load '{self.name}' from {model.days} days: {model.daily_gain(model.average_forecast_kwh):.1f}°C on an average day "
                         f"({model.average_forecast_kwh:.1f} kWh solar forecast), changing by {model.slope:.2f}°C per kWh.")

    def solar_forecast_by_date(self) -> dict[datetime.date, float]:
        """Solar production forecast (kWh) for today and the following days. Days without a valid forecast are left out."""
        today = datetime.datetime.now(self.local_tz).date()
        forecast = {}
        for i, entity_id in enumerate(config_manager.solcast_forecast_day_entity_ids()):
            if not entity_id:
                continue
            try:
                forecast[today + datetime.timedelta(days=i)] = self.ha.get_numeric_state(entity_id)
            except Exception as e:
                logger.warning(f"Couldn't get the solar forecast from '{entity_id}' for hot water load '{self.name}'. Using an average day. Error: {e}")
        return forecast

    def forecast_level_delta(self, time_index) -> np.ndarray:
        average = super().forecast_level_delta(time_index) # Also updates the solar model when it's due
        model = self.solar_gain_model
        if model is None:
            return average
        forecast = self.solar_forecast_by_date()
        profiles = {date: model.profile(forecast.get(date, model.average_forecast_kwh)) for date in {t.date() for t in time_index}}
        return np.array([profiles[t.date()][(t.hour * 60 + t.minute) // 5] for t in time_index])

    def _power_looks_valid(self, power_kw: np.ndarray) -> bool:
        """Whether the heater's power history is in a believable range, as the wrong unit puts it out by 1000 times."""
        return len(power_kw) > 0 and 0.1 <= float(np.max(power_kw)) <= 50.0

    def _charging_threshold_kw(self, power_kw: np.ndarray) -> float:
        # Relative to the highest power, so it still works if the wrong unit is selected
        return 0.1 * float(np.max(power_kw)) if len(power_kw) else 0.0

    def _level_gain_per_kwh(self, power_kw: np.ndarray) -> float | None:
        """
        °C gained per kWh of electricity. Heating usually starts straight after hot water is used, so ignoring the heating
        periods would leave gaps in the profile right when usage is highest, overestimating it.
        """
        if self.volume_l <= 0:
            return None
        if self.hot_water_type == "solar" and len(power_kw) and float(np.max(power_kw)) < 0.1:
            # Normal in sunny weather, unlike the other types which have to heat
            logger.info(f"The booster for hot water load '{self.name}' hasn't run in its history. If it has, check its power unit (currently {self.hw_power_unit_scale}).")
        elif not self._power_looks_valid(power_kw):
            logger.warning(
                f"Hot water load '{self.name}' had a highest power of {float(np.max(power_kw)) if len(power_kw) else 0.0:.4f} kW in its history, so its power "
                f"can't be used to improve the heat loss forecast. Check the Heater Power Entity ID and its unit (currently {self.hw_power_unit_scale})."
            )
            return None
        return self.cop * 3600.0 / (self.volume_l * 4.186)

    def build_cvxpy(self, mpc):
        n = mpc.N_5min
        dt = mpc.dt_5min
        mpc_soc = mpc.soc
        mpc_soc_min_param = mpc.soc_min_param

        self.p_hw = cp.Variable(n, nonneg=True, name=f"{self.name}_p_hw")
        self.hw_energy = cp.Variable(n + 1, name=f"{self.name}_energy")
        # Energy below the min temperature. The tank can start there, or end up there when usage exceeds the heater's power.
        self.below_min = cp.Variable(n, nonneg=True, name=f"{self.name}_below_min")
        
        self.soc_init_param = cp.Parameter(name=f"{self.name}_soc_init") # Negative when the tank is below the min temperature
        self.soc_init_param.value = 0.0 # Will be updated with actual initial charge before optimization, but must be initialized to a valid value to avoid cvxpy errors.
        self.capacity_param = cp.Parameter(nonneg=True, name=f"{self.name}_capacity")
        self.capacity_param.value = max(self.capacity_kwh, 0.001)
        # Usage and losses, and solar gains. Separate nonnegative parameters keep the problem DPP, so it isn't recompiled every run.
        self.draw_forecast_param = cp.Parameter(n, nonneg=True, name=f"{self.name}_draw_forecast")
        self.draw_forecast_param.value = np.zeros(n)
        self.solar_gain_param = cp.Parameter(n, nonneg=True, name=f"{self.name}_solar_gain")
        self.solar_gain_param.value = np.zeros(n)
        # Solar gains the tank has no room for. Without it, solar gains into a full tank would be infeasible.
        self.solar_spill = cp.Variable(n, nonneg=True, name=f"{self.name}_solar_spill")
        # Energy the tank has to reach at each timestep to sanitise it. The (expensive) short variable keeps it feasible.
        self.sanitise_energy_param = cp.Parameter(n + 1, nonneg=True, name=f"{self.name}_sanitise_energy")
        self.sanitise_energy_param.value = np.zeros(n + 1)
        self.sanitise_short = cp.Variable(nonneg=True, name=f"{self.name}_sanitise_short")
        self.p_max_limit_param = cp.Parameter(nonneg=True, name=f"{self.name}_p_max_limit")
        self.p_max_limit_param.value = 0.0
        # Limits for each timestep, used to make the plan follow an on/off schedule
        self.p_lower_param = cp.Parameter(n, nonneg=True, name=f"{self.name}_p_lower")
        self.p_upper_param = cp.Parameter(n, nonneg=True, name=f"{self.name}_p_upper")
        self.release_schedule()
        self.on_now_param = cp.Parameter(nonneg=True, name=f"{self.name}_on_now") # 1 when the heater is on, so carrying on isn't another start
        self.on_now_param.value = 0.0

        constraints = [
            self.hw_energy[0] == self.soc_init_param,
            self.hw_energy[1:] == self.hw_energy[:-1] + (self.p_hw * self.cop * dt) + (self.solar_gain_param - self.solar_spill) * dt
                                  - (self.draw_forecast_param * dt),
            self.hw_energy[1:] >= -self.below_min,
            self.hw_energy <= self.capacity_param + 0.001,
            self.p_hw <= self.p_max_limit_param,
            self.p_hw >= self.p_lower_param,
            self.p_hw <= self.p_upper_param,
            # Only solar gains can be spilled (not heat from the heater)
            self.solar_spill <= self.solar_gain_param,
            self.hw_energy + self.sanitise_short >= self.sanitise_energy_param - 0.001,
        ]
        
        # Maintenance reward: Tiny incentive to keep the tank full
        # User reward: Incentivize heating when prices are low or solar is excess
        # Below min penalty: Grows with time, so a tank below its min temperature is heated as soon as possible.
        # Spill penalty: Cancels the reward for heating that only displaces free solar heat.
        objective_term = -cp.multiply(self.reward_dollars_per_kwh, self.p_hw) * dt \
                        +cp.multiply(self.below_min, BELOW_MIN_COST)*dt \
                        +cp.multiply(self.solar_spill, max(self.reward_dollars_per_kwh, 0.0) + 0.001)*dt \
                        +self.sanitise_short * 5.0 / n # $5/kWh in total, as this is summed over every timestep

        return constraints, objective_term, self.p_hw

    def build_on_off(self, mpc):
        """Extra constraints and cost that only let the heater be off or at full power, in blocks of its minimum run time."""
        n, dt = int(mpc.N_5min), mpc.dt_5min
        block_slots = int(np.ceil(self.min_run_minutes / 60 / dt - 1e-6))
        blocks = min(int(round(ON_OFF_HOURS / dt)), n) // block_slots
        self.on_off_slots = blocks * block_slots
        self.heater_on = cp.Variable(blocks, boolean=True, name=f"{self.name}_on")
        starts = cp.Variable(blocks, nonneg=True, name=f"{self.name}_starts")
        slot_to_block = np.kron(np.eye(blocks), np.ones((block_slots, 1)))
        constraints = [
            self.p_hw[:self.on_off_slots] == self.p_max_limit_param * (slot_to_block @ self.heater_on),
            starts[0] >= self.heater_on[0] - self.on_now_param,
            starts[1:] >= self.heater_on[1:] - self.heater_on[:-1],
        ]
        return constraints, START_COST * cp.sum(starts)

    def on_off_schedule(self) -> np.ndarray:
        """Whether the heater is on in each timestep of the on/off schedule that was just solved."""
        return np.repeat(np.asarray(self.heater_on.value) > 0.5, self.on_off_slots // self.heater_on.size)

    def release_schedule(self) -> None:
        """Let the plan use any power up to the heater's rated power."""
        n = self.p_lower_param.size
        self.p_lower_param.value = np.zeros(n)
        self.p_upper_param.value = np.full(n, float(self.p_max_limit_param.value))
        self.schedule_fixed = False

    def fix_schedule(self, on: np.ndarray) -> None:
        """Make the plan follow an on/off schedule. Any power can be used after it ends."""
        rated_kw = float(self.p_max_limit_param.value)
        lower, upper = np.zeros(self.p_lower_param.size), np.full(self.p_lower_param.size, rated_kw)
        lower[:len(on)] = np.where(on, max(rated_kw - 0.002, 0.0), 0.0) # Tiny range, as solvers struggle with none
        upper[:len(on)] = np.where(on, rated_kw, 0.002)
        self.p_lower_param.value, self.p_upper_param.value = lower, upper
        self.schedule_fixed = True

    def disable_load(self, mpc):
        """Sets internal CVXPY parameters to neutral values to effectively remove the load from optimization."""
        n = int(mpc.N_5min)
        self.plan_valid = False
        self.soc_init_param.value = float(getattr(self, 'current_charge_kwh', 0.0) or 0.0)
        self.capacity_param.value = max(float(self.capacity_kwh), 0.001)
        self.p_max_limit_param.value = 0.0
        self.release_schedule()
        self.draw_forecast_param.value = np.zeros(n)
        self.solar_gain_param.value = np.zeros(n)
        self.sanitise_energy_param.value = np.zeros(n + 1)

    def update_mpc_values(self, mpc, time_index):
        self.update_data()
        n = mpc.N_5min
        
        self.soc_init_param.value = float(self.current_charge_kwh)
        self.capacity_param.value = float(self.capacity_kwh)
        self.p_max_limit_param.value = float(self.max_charge_power_limit or DEFAULT_MAX_POWER_KW)
        self.release_schedule()
        self.on_now_param.value = float(bool(self.switch_on))
        
        # Model thermal draw (usage + losses, less any solar gains) based on historical temperature deltas
        hot_water_delta_forecast = self.forecast_level_delta(time_index)

        # Convert temperature delta (°C per 5-min bin) to Power (kW)
        # Power (kW) = (delta_T * Volume * 4.186) / (3600 seconds * (5/60) hours)
        # P = (delta_T * Volume * 4.186) / 300
        # Sign is flipped because hot_water_delta_forecast is + for heating, but draw_forecast is + for cooling.
        draw_forecast = -hot_water_delta_forecast * (self.volume_l * 4.186) / 300.0
        
        self.draw_forecast_param.value = np.maximum(draw_forecast, 0.0)
        self.solar_gain_param.value = np.maximum(-draw_forecast, 0.0) # Always zero unless it's a solar system
        self.sanitise_energy_param.value = self._plan_sanitisation(mpc, draw_forecast)
        self.plan_valid = True

    def _start_sanitise_tracker(self) -> None:
        """Find when the tank last reached the sanitisation temperature from its history."""
        if self.sanitise_temp <= 0 or self.sanitise_tracker is not None:
            return
        now = time.time()
        tracker = SanitisationTracker(self.sanitise_temp, now)
        end = datetime.datetime.now(self.local_tz)
        for h in self.ha.get_history(self.level_entity_id, start_time=end - datetime.timedelta(seconds=INTERVAL_SECONDS), end_time=end):
            if h.state is not None:
                tracker.add_reading(h.state, h.time.timestamp())
        self.sanitise_tracker = tracker
        if tracker.last_reached is None:
            logger.info(f"Hot water load '{self.name}' hasn't reached {self.sanitise_temp:.0f}°C in its last 7 days of history, so sanitising it is planned within the next day or so.")
        else:
            logger.info(f"Hot water load '{self.name}' last reached {self.sanitise_temp:.0f}°C on {datetime.datetime.fromtimestamp(tracker.last_reached, self.local_tz):%a %d %b %H:%M}.")

    def _electricity_price(self, mpc, power_kw: float) -> np.ndarray:
        """Rough price ($/kWh) of running the heater in each timestep: the feed in price for the share covered by spare solar, otherwise the import price."""
        n = int(mpc.N_5min)
        spare_solar = np.clip((np.asarray(mpc.solar_5min, dtype=float) - np.asarray(mpc.load_5min, dtype=float)) / power_kw, 0.0, 1.0)
        buy = np.array(mpc.prices_buy, dtype=float)
        if mpc.demand_tarrif:
            buy += np.asarray(mpc.demand_window_forecast, dtype=float) # Avoid demand windows, as $1/kWh more
        return (spare_solar * np.asarray(mpc.prices_sell, dtype=float) + (1 - spare_solar) * buy)[:n]

    def _plan_sanitisation(self, mpc, net_loss_kw: np.ndarray) -> np.ndarray:
        """Choose when the tank should next reach the sanitisation temperature. Returns the energy it needs at each timestep (0 for none)."""
        n, dt = int(mpc.N_5min), mpc.dt_5min
        required = np.zeros(n + 1)
        self.sanitise_heating_slots = 0
        if self.sanitise_temp <= 0 or self.capacity_kwh <= 0:
            return required
        self._start_sanitise_tracker()
        tracker, now = self.sanitise_tracker, time.time()
        previous = tracker.last_reached
        tracker.add_reading(self.current_temp, now)

        power_kw = float(self.p_max_limit_param.value)
        heat_kw = power_kw * self.cop
        if self.sanitising_since is not None:
            # Twice as long as heating the whole tank should take
            if tracker.last_reached != previous:
                logger.info(f"Hot water load '{self.name}' reached its sanitisation temperature of {self.sanitise_temp:.0f}°C.")
                self.sanitising_since = None
            elif now - self.sanitising_since > max(6.0, 2 * self.capacity_kwh / heat_kw) * 3600:
                self.sanitising_since = None
                tracker.retry_later(now)
                self._warn_not_sanitised()

        target_temp = min(self.sanitise_temp + SANITISE_PLAN_MARGIN, self.temp_max)
        target = min((target_temp - self.temp_min) / (self.temp_max - self.temp_min), 1.0) * self.capacity_kwh
        if self.sanitising_since is not None:
            earliest_slot = latest_slot = 0 # Finish as soon as possible
        else:
            earliest_slot, latest_slot = (max(int((when - now) / (dt * 3600)), 0) for when in tracker.window())
        slot, heating_slots = choose_sanitise_slot(self.current_charge_kwh, self.capacity_kwh, target, net_loss_kw, heat_kw,
                                                   self._electricity_price(mpc, power_kw), dt, latest_slot, earliest_slot)
        if slot > 0:
            required[slot] = target

        if self.sanitising_since is None and 0 < slot <= heating_slots:
            logger.info(f"Heating hot water load '{self.name}' to {self.sanitise_temp:.0f}°C to sanitise it.")
            self.sanitising_since = now
        if self.sanitising_since is not None:
            self.sanitise_heating_slots = max(heating_slots, 1) # Until the sensor confirms it
        return required

    def _warn_not_sanitised(self) -> None:
        message = (
            f"Hot water load '{self.name}' didn't reach its weekly sanitisation temperature of {self.sanitise_temp:.0f}°C. "
            f"Check that the tank's thermostat is set higher than this, and that the heater and its switch are working. It will be tried again in about a day."
        )
        logger.warning(message)
        try:
            self.ha.create_persistent_notification(title="MPC Energy: Hot Water Not Sanitised", message=message, notification_id="mpc_energy_hot_water_sanitisation")
        except Exception as e:
            logger.warning(f"Couldn't send the sanitisation notification. Error: {e}")

    def _plan_switch(self, plan_kw: np.ndarray, dt: float) -> np.ndarray:
        """Work out when to switch the heater on to follow the plan, and set what it should be doing now. Returns the power (kW) in each timestep."""
        rated_kw = float(self.p_max_limit_param.value)
        if self.schedule_fixed:
            on_now = plan_kw[0] > rated_kw / 2 or self.sanitise_heating_slots > 0
            self.target_on, self.target_time = bool(on_now), time.time()
            return np.round(plan_kw, 2)

        # The on/off schedule couldn't be solved, so work one out from the average power
        min_run_slots = int(np.ceil(self.min_run_minutes / 60 / dt - 1e-6))
        schedule = on_off_schedule(plan_kw, rated_kw, dt, min_run_slots, on_now=bool(self.switch_on))

        if schedule[0] and not self.switch_on:
            # Wait for room for a whole run, rather than constantly topping up a full tank
            room_needed = min(min_run_slots * dt * rated_kw * self.cop, self.capacity_kwh / 2)
            if self.capacity_kwh - self.current_charge_kwh < room_needed:
                run_end = int(np.argmin(schedule)) if not schedule.all() else len(schedule)
                schedule[:run_end] = False

        schedule[:self.sanitise_heating_slots] = True
        self.target_on = bool(schedule[0]) if self.plan_valid else None
        self.target_time = time.time()
        return np.where(schedule, round(rated_kw, 2), 0.0)

    def update_control(self) -> None:
        """Switch the heater to follow the plan. Called every main loop while the main Automatic Control switch is on."""
        if not self.auto_control:
            return
        try:
            self._update_switch()
        except Exception as e:
            if time.time() - self.last_control_error_time > 600: # Limit log spam
                logger.error(f"Failed to control hot water load '{self.name}' with '{self.switch_entity_id}'. Error: {e}")
                self.last_control_error_time = time.time()

    def _update_switch(self) -> None:
        now = time.time()
        state = str(self.ha.get_state(self.switch_entity_id).get("state", "")).lower()
        if state not in ("on", "off"):
            return # Unavailable
        is_on = state == "on"
        if is_on != self.switch_on:
            # Also catches it being switched by someone else. The time of the last change isn't known after a restart, so don't wait.
            self.switch_changed_time = now if self.switch_on is not None else 0.0
            self.switch_on = is_on

        if self.target_on is None or now - self.target_time > MAX_PLAN_AGE_SECONDS:
            return
        wanted = self.target_on
        minutes_since_change = (now - self.switch_changed_time) / 60
        if minutes_since_change < (self.min_run_minutes if is_on else MIN_OFF_MINUTES):
            wanted = is_on
        if is_on and self.ha.get_numeric_state(self.level_entity_id) >= self.temp_max:
            wanted = False

        if wanted != is_on:
            domain = self.switch_entity_id.split(".")[0]
            self.ha.call_service(domain, "turn_on" if wanted else "turn_off", {"entity_id": self.switch_entity_id})
            logger.info(f"Switched hot water load '{self.name}' {'on' if wanted else 'off'}.")
            self.switch_on = wanted
            self.switch_changed_time = now

    def get_results(self, dt):
        p_hw = self.p_hw.value
        if p_hw is None or self.hw_energy.value is None: return {}
        p_res = [round(float(x), 2) for x in p_hw.tolist()]
        
        hw_energy_val = self.hw_energy.value
        soc_pct = [round(max(x / self.capacity_kwh, 0.0) * 100, 2) if self.capacity_kwh > 0 else 0 for x in hw_energy_val.tolist()]
        
        # Calculate temperature: T = T_min + (E/Cap) * (T_max - T_min)
        delta_t = self.temp_max - self.temp_min
        temp_c = [round(self.temp_min + (x / self.capacity_kwh) * delta_t, 1) if self.capacity_kwh > 0 else self.temp_min for x in hw_energy_val.tolist()]

        power = p_res
        if self.auto_control:
            power = self._plan_switch(p_hw, dt).tolist()

        return {
            "raw_power": p_res,
            "power": power,
            "soc_percent": soc_pct,
            "temp_c": temp_c
        }

    @classmethod
    def from_dict(cls, item: dict[str, Any]) -> "HWLoad | None":
        if not item:
            return None

        return cls(
            name=str(item.get("name", "Unknown")),
            load_type=str(item.get("load_type", "hot_water")),
            reward_cents_per_kwh=float(item.get("reward_cents_per_kwh", 0.0) or 0.0),
            debias_load=bool(item.get("debias_load", False)),
            volume_l=float(item.get("volume_l", 0.0) or 0.0),
            temp_min=float(item.get("temp_min", 0.0) or 0.0),
            temp_max=float(item.get("temp_max", 0.0) or 0.0),
            power_entity_id=str(item.get("power_entity_id", "")),
            max_charge_power_entity_id=str(item.get("max_charge_power_entity_id", "")),
            level_entity_id=str(item.get("level_entity_id", "")),
            hw_power_unit_scale=str(item.get("hw_power_unit_scale", "kW")),
            max_charge_power_kw=float(item.get("max_charge_power_kw", 0.0) or 0.0),
            hot_water_type=str(item.get("hot_water_type") or DEFAULT_HOT_WATER_TYPE),
            heat_pump_cop=float(item.get("heat_pump_cop", DEFAULT_HEAT_PUMP_COP) or DEFAULT_HEAT_PUMP_COP),
            switch_entity_id=str(item.get("switch_entity_id") or ""),
            # Sanitisation defaults to on when the heater is controlled
            sanitise_temp=float(item.get("sanitise_temp") or MIN_SANITISE_TEMP) if item.get("sanitise_enabled", item.get("auto_control", False)) else 0.0,
            auto_control=bool(item.get("auto_control", False)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "load_type": self.load_type,
            "reward_cents_per_kwh": self.reward_cents_per_kwh,
            "debias_load": self.debias_load,
            "volume_l": self.volume_l,
            "temp_min": self.temp_min,
            "temp_max": self.temp_max,
            "power_entity_id": self.power_entity_id,
            "max_charge_power_entity_id": self.max_charge_power_entity_id,
            "level_entity_id": self.level_entity_id,
            "hw_power_unit_scale": self.hw_power_unit_scale,
            "max_charge_power_kw": self.max_charge_power_kw,
            "hot_water_type": self.hot_water_type,
            "heat_pump_cop": self.heat_pump_cop,
            "switch_entity_id": self.switch_entity_id,
            "auto_control": self.auto_control,
            "sanitise_enabled": self.sanitise_temp > 0,
            "sanitise_temp": self.sanitise_temp,
        }