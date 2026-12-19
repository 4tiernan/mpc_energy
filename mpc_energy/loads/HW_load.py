from typing import Any, List, Tuple, Dict
from loads.optional_loads import OptionalLoad
import cvxpy as cp
import numpy as np
from mpc_logger import logger
import datetime
import time
import data_helpers
import config_manager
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
    ):
        super().__init__(name, load_type, reward_cents_per_kwh, debias_load)
        self.reward_dollars_per_kwh = self.reward_cents_per_kwh / 100.0
        self.volume_l = float(volume_l)
        self.temp_min = float(temp_min)
        self.temp_max = float(temp_max)
        self.power_entity_id = power_entity_id
        self.max_charge_power_entity_id = max_charge_power_entity_id
        self.level_entity_id = level_entity_id
        self.hw_power_unit_scale = hw_power_unit_scale
        self.power_scale_factor = 0.001 if self.hw_power_unit_scale == "W" else 1.0

        self.max_charge_power_kw = float(max_charge_power_kw)
        if hot_water_type not in HOT_WATER_TYPES:
            logger.warning(f"Unknown hot water type '{hot_water_type}' for '{name}'. Using '{DEFAULT_HOT_WATER_TYPE}'.")
            hot_water_type = DEFAULT_HOT_WATER_TYPE
        self.hot_water_type = hot_water_type
        self.heat_pump_cop = float(heat_pump_cop) if float(heat_pump_cop) > 0 else DEFAULT_HEAT_PUMP_COP
        self.cop = self.heat_pump_cop if hot_water_type == "heat_pump" else 1.0 # Heat into the tank per kWh of electricity
        self.level_delta_keep_gains = hot_water_type == "solar" # Only solar heats the tank without using electricity

        self.solar_gain_model: SolarGainModel | None = None # Solar heating for a day's solar forecast. None uses the average day.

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
        raw_temp = ha.get_numeric_state(self.level_entity_id) if self.level_entity_id else 0.0
        
        if self.volume_l > 0 and self.temp_max > self.temp_min:
            # Energy Capacity (kWh) = (Volume * 4.186 * deltaT) / 3600
            self.capacity_kwh = (self.volume_l * 4.186 * (self.temp_max - self.temp_min)) / 3600.0
            # Calculate level based on current temperature: % = (current_T - T_min) / (T_max - T_min)
            self.current_level_percent = min(max((raw_temp - self.temp_min) / (self.temp_max - self.temp_min) * 100.0, 0.0), 100.0)
            self.current_charge_kwh = (self.current_level_percent / 100.0) * self.capacity_kwh
        else:
            self.current_level_percent = 0.0 

        logger.debug(f"Updated HWLoad '{self.name}' data: current_power_kw={self.current_power_kw:.2f}kW, max_charge_power_limit={self.max_charge_power_limit:.2f}kW, is_plugged_in={self.is_plugged_in}, raw_temp={raw_temp:.2f}°C, capacity_kwh={self.capacity_kwh:.2f}kWh, current_level_percent={self.current_level_percent:.2f}%, current_charge_kwh={self.current_charge_kwh:.2f}kWh")

    def get_historical_power(self, start=None, end=None, hours=None, bin_period=5):
        """Retrieve and bin historical power usage for this device, applying scale factor."""
        binned = super().get_historical_power(start, end, hours, bin_period)
        if binned and self.power_scale_factor != 1.0:
            for b in binned:
                if b.avg_state is not None:
                    b.avg_state *= self.power_scale_factor
        return binned

    def level_delta_history_days(self) -> int:
        """Solar needs a mix of sunny and cloudy days to learn from."""
        return 28 if self.hot_water_type == "solar" else super().level_delta_history_days()

    def _learn_from_daily_deltas(self, daily_deltas, start, end) -> None:
        if self.hot_water_type != "solar":
            return
        self.solar_gain_model = None
        try:
            entity_id = config_manager.solcast_forecast_day_entity_ids()[0]
            daily_forecast = {}
            for h in self.ha.get_history(entity_id, start_time=start, end_time=end):
                if h.state is not None and h.time.hour < 18: # The day's latest forecast, well before the sensor moves on to the next day
                    daily_forecast[h.time.date()] = h.state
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
        # shortfall represents thermal usage that couldn't be met (i.e. water is cold).
        # it prevents infeasibility when predicted usage spikes exceed heater capacity.
        self.shortfall = cp.Variable(n, nonneg=True, name=f"{self.name}_shortfall")
        
        self.soc_init_param = cp.Parameter(nonneg=True, name=f"{self.name}_soc_init")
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
        self.p_max_limit_param = cp.Parameter(nonneg=True, name=f"{self.name}_p_max_limit")
        self.p_max_limit_param.value = 0.0

        constraints = [
            self.hw_energy[0] == self.soc_init_param,
            self.hw_energy[1:] == self.hw_energy[:-1] + (self.p_hw * self.cop * dt) + (self.solar_gain_param - self.solar_spill) * dt
                                  - (self.draw_forecast_param * dt) + (self.shortfall * dt),
            self.hw_energy >= -0.001, # Small epsilon to prevent precision-based infeasibility
            self.hw_energy <= self.capacity_param + 0.001,
            self.p_hw <= self.p_max_limit_param,
            # Shortfall can only cover usage, and only solar gains can be spilled (not heat from the heater)
            self.shortfall <= self.draw_forecast_param,
            self.solar_spill <= self.solar_gain_param,
        ]
        
        # Maintenance reward: Tiny incentive to keep the tank full
        # User reward: Incentivize heating when prices are low or solar is excess
        # Shortfall penalty: High cost ensures shortfall is only used to prevent infeasibility.
        # Spill penalty: Cancels the reward for heating that only displaces free solar heat.
        objective_term = -cp.multiply(self.reward_dollars_per_kwh, self.p_hw) * dt \
                        +cp.multiply(self.shortfall, 10.0)*dt \
                        +cp.multiply(self.solar_spill, max(self.reward_dollars_per_kwh, 0.0) + 0.001)*dt

        return constraints, objective_term, self.p_hw

    def disable_load(self, mpc):
        """Sets internal CVXPY parameters to neutral values to effectively remove the load from optimization."""
        n = int(mpc.N_5min)
        self.soc_init_param.value = float(getattr(self, 'current_charge_kwh', 0.0) or 0.0)
        self.capacity_param.value = max(float(self.capacity_kwh), 0.001)
        self.p_max_limit_param.value = 0.0
        self.draw_forecast_param.value = np.zeros(n)
        self.solar_gain_param.value = np.zeros(n)

    def update_mpc_values(self, mpc, time_index):
        self.update_data()
        n = mpc.N_5min
        
        self.soc_init_param.value = float(self.current_charge_kwh)
        self.capacity_param.value = float(self.capacity_kwh)
        self.p_max_limit_param.value = float(self.max_charge_power_limit or DEFAULT_MAX_POWER_KW)
        
        # Model thermal draw (usage + losses, less any solar gains) based on historical temperature deltas
        hot_water_delta_forecast = self.forecast_level_delta(time_index)

        # Convert temperature delta (°C per 5-min bin) to Power (kW)
        # Power (kW) = (delta_T * Volume * 4.186) / (3600 seconds * (5/60) hours)
        # P = (delta_T * Volume * 4.186) / 300
        # Sign is flipped because hot_water_delta_forecast is + for heating, but draw_forecast is + for cooling.
        draw_forecast = -hot_water_delta_forecast * (self.volume_l * 4.186) / 300.0
        
        self.draw_forecast_param.value = np.maximum(draw_forecast, 0.0)
        self.solar_gain_param.value = np.maximum(-draw_forecast, 0.0) # Always zero unless it's a solar system

    def get_results(self, dt):
        p_hw = self.p_hw.value
        if p_hw is None or self.hw_energy.value is None: return {}
        p_res = [round(float(x), 2) for x in p_hw.tolist()]
        
        hw_energy_val = self.hw_energy.value
        soc_pct = [round((x / self.capacity_kwh) * 100, 2) if self.capacity_kwh > 0 else 0 for x in hw_energy_val.tolist()]
        
        # Calculate temperature: T = T_min + (E/Cap) * (T_max - T_min)
        delta_t = self.temp_max - self.temp_min
        temp_c = [round(self.temp_min + (x / self.capacity_kwh) * delta_t, 1) if self.capacity_kwh > 0 else self.temp_min for x in hw_energy_val.tolist()]

        return {
            "raw_power": p_res,
            "power": p_res,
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
        }