from typing import Any, Tuple, List
from loads.optional_loads import OptionalLoad
from loads.EV_chargers.EV_charger import EVCharger
from loads.EV_override import EVChargeOverride
from loads.EV_plug_forecast import PlugInForecast
import cvxpy as cp
import numpy as np
from datetime import datetime, timedelta
from mpc_logger import logger
import data_helpers
import time

class EVLoad(OptionalLoad):
    EV_MODE_DISABLED = "Charging Disabled"
    EV_MODE_SOLAR_SMART = "Solar Smart"
    EV_MODE_READY_BY_TIME = "Ready by Time"
    EV_MODE_FORCE_ON = "Force On"
    EV_MODE_GUEST_SOLAR_SMART = "Guest Solar Smart"
    EV_MODE_GUEST_FORCE_ON = "Guest Force On"
    GUEST_MODES = (EV_MODE_GUEST_SOLAR_SMART, EV_MODE_GUEST_FORCE_ON)

    # SOC loss profile tuning (see OptionalLoad)
    level_delta_max_step = 20.0 # % SOC per 5 minutes. Larger steps are sensor glitches, as even DC fast charging is slower.
    level_delta_post_charge_bins = 6 # 30 minutes for the SOC sensor to catch up after charging stops
    level_delta_net_gains = True # Charging away from home offsets the drive that used it
    level_delta_by_weekday = True # Driving usually repeats weekly (e.g. commuting on weekdays)
    LEVEL_DELTA_MIN_HISTORY_DAYS = 28 # At least 4 samples of each day of the week, where Home Assistant keeps the history

    def __init__(
        self,
        name: str,
        load_type: str,
        reward_cents_per_kwh: float,

        power_entity_id: str,
        level_entity_id: str,
        capacity_kwh: float,
        min_level_limit: float,
        optimal_daily_min_soc: float,
        max_level_limit: float,
        charger_model: str,
        nominal_ac_voltage: float,
        min_charge_current: float,
        charger_max_current: float,
        car_max_current: float,
        charger_three_phase: bool,
        car_three_phase: bool,
        charge_current_entity_id: str,
        charge_enable_entity_id: str,
        debias_load: bool,
        plug_forecast_enabled: bool = False,
        plug_forecast_weeks: int = PlugInForecast.DEFAULT_WEEKS,
        power_unit: str = "kW",
    ):
        # Optional load required params
        super().__init__(name, load_type, reward_cents_per_kwh, debias_load, power_unit)
        
        # EV specific params
        self.power_entity_id = power_entity_id
        self.level_entity_id = level_entity_id
        self.capacity_kwh = capacity_kwh
        self.min_level_limit = min_level_limit
        self.optimal_daily_min_soc = optimal_daily_min_soc
        self.max_level_limit = max_level_limit
        self.charger_model = charger_model
        self.nominal_ac_voltage = nominal_ac_voltage
        self.min_charge_current = min_charge_current
        # The charger and car limits are kept separate, as only the charger's apply to a guest EV (see EVCharger)
        self.charger_max_current = charger_max_current
        self.car_max_current = car_max_current
        self.charger_three_phase = charger_three_phase
        self.car_three_phase = car_three_phase
        self.charge_current_entity_id = charge_current_entity_id
        self.charge_enable_entity_id = charge_enable_entity_id
        self.plug_forecast_enabled = plug_forecast_enabled
        self.plug_forecast_weeks = plug_forecast_weeks if plug_forecast_weeks in PlugInForecast.WEEK_OPTIONS else PlugInForecast.DEFAULT_WEEKS
        self.plug_forecast: PlugInForecast | None = None # Created when first needed, once the charger and HA are set
        self.plugged_in_availability = None # Forecast plugged in mask for the last plan, for plotting
        
        self.charger = None
        self.min_charge_power_kw = 0.0
        self.max_charge_power_kw = 0.0
        self.last_charge_mode = None
        self.target_charge_rate = 0.0 # Charge rate from the MPC plan

        # Manual charge override
        self.charge_override: EVChargeOverride | None = None
        self.override_target_rate = None # Charge rate set by an active override, None when no override is active
        self.override_mode_sent = None
        self.excess_solar_above_min_since = None # Excess Solar override start/stop debounce timestamps
        self.excess_solar_below_min_since = None

        logger.debug(f"Initialized EV Load '{name}' with capacity {capacity_kwh} kWh," 
                     f" current level limits {min_level_limit}% to {max_level_limit}%,"
                     f" Power entity: '{power_entity_id}', Level entity: '{level_entity_id}'."
                     )

    def level_delta_history_days(self) -> int:
        """Use at least 4 weeks of SOC history for the weekly drain profile, or the plugged in forecast's weeks if longer."""
        forecast_days = self.plug_forecast_weeks * 7 if self.plug_forecast_enabled else 0
        return max(self.LEVEL_DELTA_MIN_HISTORY_DAYS, forecast_days)

    def history_entities(self) -> dict[str, int]:
        entities = super().history_entities()
        plugged_in_entity_id = self.charger.plugged_in_history_entity_id() if self.plug_forecast_enabled and self.charger else ""
        if plugged_in_entity_id:
            entities[plugged_in_entity_id] = max(self.plug_forecast_weeks * 7, entities.get(plugged_in_entity_id, 0))
        return entities

    def set_charger(self, charger: EVCharger):
        """Sets the specific EVCharger object and updates power limits."""
        self.charger: EVCharger = charger
        if self.charger:
            self.min_charge_power_kw = self.charger.min_charge_power_kw
            self.max_charge_power_kw = self.charger.max_charge_power_kw

    def setup_mqtt(self):
        """Creates the ha_mqtt entities required for this EV instance."""
        if self.ha_mqtt is None:
            return

        from ha_mqtt import CreateSelectInput
        
        # Instance-specific Charging Mode Selector
        self.ev_charging_mode_selector = CreateSelectInput(
            name=f"{self.name} Charging Mode",
            unique_id=f"ev_charging_mode_{self.name.lower().replace(' ', '_')}",
            options=[
                self.EV_MODE_DISABLED,
                self.EV_MODE_SOLAR_SMART,
                self.EV_MODE_READY_BY_TIME,
                self.EV_MODE_FORCE_ON,
                self.EV_MODE_GUEST_SOLAR_SMART,
                self.EV_MODE_GUEST_FORCE_ON,
            ]
        )
        self.ev_charging_mode_selector.set_state(self.EV_MODE_SOLAR_SMART)

        # Instance-specific Ready By Time Selector
        self.ready_by_time_selector = CreateSelectInput(
            name=f"{self.name} Ready By Time",
            unique_id=f"ev_ready_by_time_{self.name.lower().replace(' ', '_')}",
            options=[
                "NA", "00:00", "00:30", "01:00", "01:30", "02:00", "02:30",
                "03:00", "03:30", "04:00", "04:30", "05:00", "05:30",
                "06:00", "06:30", "07:00", "07:30", "08:00", "08:30",
                "09:00", "09:30", "10:00", "10:30", "11:00", "11:30",
                "12:00", "12:30", "13:00", "13:30", "14:00", "14:30",
                "15:00", "15:30", "16:00", "16:30", "17:00", "17:30",
                "18:00", "18:30", "19:00", "19:30", "20:00", "20:30",
                "21:00", "21:30", "22:00", "22:30", "23:00", "23:30"
            ]
        )
        self.ready_by_time_selector.set_state("NA")

        # Instance-specific manual charge override and duration selectors
        self.charge_override = EVChargeOverride(self.name, self.ha_mqtt)

    def settings_changed(self) -> bool:
        """Detects if EV settings have changed via MQTT selectors."""
        if not hasattr(self, "ev_charging_mode_selector"):
            return False
            
        current_mode = self.ev_charging_mode_selector.state
        current_time = self.ready_by_time_selector.state
        self._sync_guest_mode()
        
        if not hasattr(self, "_last_mqtt_mode"):
            self._last_mqtt_mode = current_mode
            self._last_mqtt_time = current_time
            return False
            
        changed = False
        if current_mode != self._last_mqtt_mode or current_time != self._last_mqtt_time:
            self._last_mqtt_mode = current_mode
            self._last_mqtt_time = current_time
            changed = True
            
        if current_mode != self.EV_MODE_READY_BY_TIME and current_time != "NA":
            self.ready_by_time_selector.set_state("NA")

        if self.charge_override is not None and self.charge_override.consume_changed():
            changed = True # Replan when an override starts, changes or ends

        phases = getattr(self.charger, "available_phases", None)
        if self._is_guest_mode(current_mode) and phases != getattr(self, "_last_guest_phases", phases):
            changed = True # Replan with the new power limits when a single phase guest EV is detected
        self._last_guest_phases = phases
            
        return changed

    # $/kWh for each 5 minute step the EV is below a target. Only needs to be well above any electricity price: a much larger
    # penalty swamps the real costs when a target can't be met, and the solver can then return an inaccurate plan.
    UNACHIEVABLE_PENALTY = 100.0

    def build_cvxpy(self, mpc):
        self.ev_charge_reward = np.zeros(int(mpc.N_5min), dtype=float)
        reward_steps = max(int(mpc.N_5min) - int(mpc.steps_per_hr*24), 0) # Only reward EV charging up to 1 day before the end of the horizon (6 days for 7), to avoid charging near the end of the forecast horizon.
        self.ev_charge_reward[:reward_steps] = self.reward_cents_per_kwh / 100.0

        divisor = max(int(mpc.N_5min) * mpc.dt_5min * (self.capacity_kwh), 1.0)
        self.charge_maintain_reward = 0.20 / divisor # The numerator is the total reward we want to provide for maintaining charge over the entire forecast horizon

        n = int(mpc.N_5min)
        self.p_ev = cp.Variable(n, nonneg=True, name=f"{self.name}_p_ev")
        self.ev_soc = cp.Variable(n + 1, name=f"{self.name}_ev_soc")
        self.unachievable_kwh = cp.Variable(n, nonneg=True, name=f"{self.name}_unachievable_kwh")
        
        self.p_max_param = cp.Parameter(n, nonneg=True, name=f"{self.name}_p_max_param")
        self.p_max_param.value = np.zeros(n)
        self.soc_init_param = cp.Parameter(nonneg=True, name=f"{self.name}_soc_init_param")
        self.soc_init_param.value = 0.0
        self.soc_upper_limit_param = cp.Parameter(nonneg=True, name=f"{self.name}_soc_upper_limit_param")
        self.soc_upper_limit_param.value = max(self.capacity_kwh, 0.0)
        self.soc_min_required_param = cp.Parameter(n, nonneg=True, name=f"{self.name}_soc_min_required_param")
        self.soc_min_required_param.value = np.zeros(n)
        self.soc_optimal_min_param = cp.Parameter(n, nonneg=True, name=f"{self.name}_soc_optimal_min_param")
        self.soc_optimal_min_param.value = np.zeros(n)
        self.draw_forecast_param = cp.Parameter(n, name=f"{self.name}_draw_forecast")
        self.draw_forecast_param.value = np.zeros(n)
        # Minimum charge power, used to model a manual override. The shortfall slack keeps the problem feasible when the
        # EV can't take the power (e.g. it's full).
        self.p_min_param = cp.Parameter(n, nonneg=True, name=f"{self.name}_p_min_param")
        self.p_min_param.value = np.zeros(n)
        self.p_min_shortfall = cp.Variable(n, nonneg=True, name=f"{self.name}_p_min_shortfall")

        constraints = [
            self.ev_soc[0] == self.soc_init_param,
            self.ev_soc[1:] == self.ev_soc[:-1] + (mpc.dt_5min * self.p_ev) - (mpc.dt_5min * self.draw_forecast_param),
            self.ev_soc[1:] >= 0 - self.unachievable_kwh, # to prevent infeasibility
            self.ev_soc[1:] <= self.soc_upper_limit_param,
            self.ev_soc[1:] >= self.soc_min_required_param - self.unachievable_kwh,
            self.ev_soc[1:] >= self.soc_optimal_min_param - self.unachievable_kwh,
            self.p_ev >= 0,
            self.p_ev <= self.p_max_param,
            self.p_ev >= self.p_min_param - self.p_min_shortfall,
        ]

        objective_term = (
            - cp.sum(cp.multiply(self.ev_charge_reward, self.p_ev)) * mpc.dt_5min
            - cp.sum(cp.multiply(self.charge_maintain_reward, self.ev_soc[0:-1])) * mpc.dt_5min
            + cp.sum(self.unachievable_kwh) * self.UNACHIEVABLE_PENALTY  # Penalty for missing user targets
            + cp.sum(self.p_min_shortfall) * mpc.dt_5min * 100.0 # Penalty for not following a manual override
        )

        return constraints, objective_term, self.p_ev

    def disable_load(self, mpc):
        """Sets internal CVXPY parameters to neutral values to effectively remove the load from optimization."""
        n = int(mpc.N_5min)
        self.p_max_param.value = np.zeros(n, dtype=float)
        self.p_min_param.value = np.zeros(n, dtype=float)
        soc_init = float(getattr(self, 'current_ev_soc_kWh', 0.0) or 0.0)
        self.soc_init_param.value = soc_init
        self.soc_upper_limit_param.value = max(soc_init, 0.001)
        self.soc_min_required_param.value = np.zeros(n, dtype=float)
        self.soc_optimal_min_param.value = np.zeros(n, dtype=float)
        self.draw_forecast_param.value = np.zeros(n, dtype=float)
    
    def _normalise_ev_mode(self):
        mode = self.EV_MODE_SOLAR_SMART
        if hasattr(self, "ev_charging_mode_selector"):
            selected_mode = self.ev_charging_mode_selector.state
            if(selected_mode is not None and str(selected_mode).strip() != ""):
                mode = str(selected_mode).strip()
        allowed_modes = {
            self.EV_MODE_DISABLED,
            self.EV_MODE_SOLAR_SMART,
            self.EV_MODE_READY_BY_TIME,
            self.EV_MODE_FORCE_ON,
            self.EV_MODE_GUEST_SOLAR_SMART,
            self.EV_MODE_GUEST_FORCE_ON,
        }
        if(mode not in allowed_modes):
            logger.warning(f"Unknown EV charging mode '{mode}', defaulting to '{self.EV_MODE_SOLAR_SMART}'.")
            mode = self.EV_MODE_SOLAR_SMART
        return mode

    def _is_guest_mode(self, mode: str | None = None) -> bool:
        """Whether a guest EV mode is selected. A guest EV is assumed to be connected and its SOC is unknown."""
        return (mode or self._normalise_ev_mode()) in self.GUEST_MODES

    def _sync_guest_mode(self):
        """Pass the guest mode state to the charger so it treats a guest EV as connected."""
        if self.charger:
            self.charger.set_guest_mode(self._is_guest_mode())

    def _apply_guest_mpc_values(self, mode, p_max_arr, mpc):
        """
        Set the MPC parameters for a guest EV. The home EV's SOC entity doesn't apply to a guest EV, so the guest EV
        is modelled as starting empty and accepting up to the configured battery capacity, with no SOC targets.
        """
        n = int(mpc.N_5min)
        guest_capacity_kwh = max(float(self.capacity_kwh), 0.001)

        required_soc_arr = np.zeros(n, dtype=float)
        if not self.is_plugged_in:
            p_max_arr = np.zeros(n, dtype=float)
            logger.debug(f"Guest EV is not currently plugged in to '{self.name}'. Ignoring EV load in MPC optimization.")
        elif mode == self.EV_MODE_GUEST_FORCE_ON:
            # Require charging at (just under) the max available rate until the assumed capacity is reached.
            required_soc_arr = np.minimum(np.cumsum(p_max_arr) * 0.95 * mpc.dt_5min, guest_capacity_kwh)

        self.p_max_param.value = p_max_arr
        self.soc_init_param.value = 0.0
        self.soc_upper_limit_param.value = guest_capacity_kwh
        self.soc_min_required_param.value = required_soc_arr
        self.soc_optimal_min_param.value = np.zeros(n, dtype=float)
        self.draw_forecast_param.value = np.zeros(n, dtype=float)
        logger.debug(f"EV '{self.name}' in '{mode}' mode. Modelling a guest EV with up to {guest_capacity_kwh:.1f} kWh of charge.")
    
    def update_mpc_values(self, mpc, time_index):
        self.update_data()
        self.plugged_in_availability = None
        self.p_min_param.value = np.zeros(int(mpc.N_5min), dtype=float)
        self._update_mode_mpc_values(mpc, time_index)
        self._apply_override_mpc_values(mpc, time_index)

    def _charge_power_limits(self, mpc, time_index) -> np.ndarray:
        """Max charge power for each timestep, limited by the grid import limit and cut off after the last 6am in the plan."""
        p_max_arr = np.zeros(int(mpc.N_5min), dtype=float)
        for i, load in enumerate(mpc.load_5min):
            max_avail = mpc.grid_import_limit - load
            p_max_arr[i] = max(0.0, min(self.max_charge_power_kw, max_avail))

        # Constrain EV charging power to 0 after the last 6am timestep present in the plot
        last_6am_idx = None
        for i in range(len(time_index) - 1, -1, -1):
            if time_index[i].hour == 6 and time_index[i].minute == 0:
                last_6am_idx = i
                break

        if last_6am_idx is not None:
            p_max_arr[last_6am_idx + 1:] = 0.0
        return p_max_arr

    def _apply_override_mpc_values(self, mpc, time_index):
        """Model an active manual override in the plan for the remainder of its duration."""
        override = self.charge_override
        if override is None or not override.active:
            return

        n = int(mpc.N_5min)
        if override.expiry_timestamp > 0:
            window = np.array([t.timestamp() < override.expiry_timestamp for t in time_index[:n]], dtype=bool)
        else:
            window = np.ones(n, dtype=bool) # Until unplugged
        if self.plugged_in_availability is not None:
            available = self._charge_power_limits(mpc, time_index) * self.plugged_in_availability # Only while the EV is expected to be plugged in
        elif self.is_plugged_in:
            available = self._charge_power_limits(mpc, time_index)
        else:
            available = np.zeros(n, dtype=float)

        p_max_arr = np.array(self.p_max_param.value, dtype=float)
        p_min_arr = np.zeros(n, dtype=float)
        if override.mode == EVChargeOverride.OFF:
            p_max_arr[window] = 0.0
        elif override.mode == EVChargeOverride.FULL_POWER:
            p_max_arr[window] = available[window]
            p_min_arr[window] = available[window]
        elif override.mode == EVChargeOverride.MIN_POWER:
            p_max_arr[window] = np.minimum(available[window], self.min_charge_power_kw)
            p_min_arr[window] = p_max_arr[window]
        elif override.mode == EVChargeOverride.EXCESS_SOLAR:
            # Exported solar depends on the plan itself, so approximate it by charging from the forecast solar surplus
            # whenever that's enough to run the charger.
            surplus = np.maximum(np.array(mpc.solar_5min[:n], dtype=float) - np.array(mpc.load_5min[:n], dtype=float), 0.0)
            excess = np.minimum(available, surplus)
            excess[excess < self.min_charge_power_kw] = 0.0
            p_max_arr[window] = excess[window]
            p_min_arr[window] = excess[window]

        self.p_max_param.value = p_max_arr
        self.p_min_param.value = p_min_arr
        logger.debug(f"EV '{self.name}' charge override '{override.mode}' modelled for {int(window.sum())} timesteps.")

    PLUG_FORECAST_THRESHOLD = 0.5 # Treat the EV as plugged in when it was plugged in at least this often in past weeks
    PLUG_FORECAST_HOLD_STEPS = 12 # Trust an unexpected plugged in state for this many 5 minute steps (1 hour)

    def _plugged_in_availability(self, time_index, n) -> np.ndarray | None:
        """
        Forecast whether the EV will be plugged in at each timestep, or None if plugged in forecasting is off or has no data.
        The forecast follows the usual weekly pattern, but the current plugged in state always applies now. If the EV is somewhere
        the pattern doesn't expect (home when usually away, or away when usually home) that state is assumed to last an hour.
        """
        if not self.plug_forecast_enabled or self.charger is None:
            return None
        if self.plug_forecast is None:
            self.plug_forecast = PlugInForecast(self.name, self.ha, self.charger, self.plug_forecast_weeks, self.local_tz)

        fraction = self.plug_forecast.fraction_plugged_in(time_index[:n])
        if fraction is None:
            return None

        availability = fraction >= self.PLUG_FORECAST_THRESHOLD
        plugged_now = bool(self.is_plugged_in)
        if availability[0] != plugged_now:
            availability[:min(self.PLUG_FORECAST_HOLD_STEPS, n)] = plugged_now
        availability[0] = plugged_now
        return availability.astype(float)

    def _update_mode_mpc_values(self, mpc, time_index):
        # Mode detection via HA MQTT
        mode = self._normalise_ev_mode()

        if mode == self.EV_MODE_DISABLED:
            n = int(mpc.N_5min)
            self.p_max_param.value = np.zeros(n, dtype=float)
            self.soc_init_param.value = float(self.current_ev_soc_kWh or 0.0)
            self.soc_upper_limit_param.value = max(float((self.max_level_limit / 100.0) * self.capacity_kwh), float(self.current_ev_soc_kWh or 0.0))
            self.soc_min_required_param.value = np.zeros(n, dtype=float)
            self.soc_optimal_min_param.value = np.zeros(n, dtype=float)
            self.draw_forecast_param.value = np.zeros(n, dtype=float)
            return

        # Build power limits
        p_max_arr = self._charge_power_limits(mpc, time_index)

        if self._is_guest_mode(mode):
            self._apply_guest_mpc_values(mode, p_max_arr, mpc)
            return
        

        # Background Degradation
        # Convert SOC% delta to Power (kW): P = -deltaSOC * Capacity * (60/5) / 100
        soc_delta_forecast = self.forecast_level_delta(time_index)
        draw_forecast = -soc_delta_forecast * self.capacity_kwh * 0.12
        #draw_forecast[int(mpc.steps_per_hr*48):-1] = 0.0 # Only consider the first 48 hours of the forecast for EV load impact
        
        
        logger.debug(f"EVLoad '{self.name}' drain forecast: avg={np.mean(draw_forecast)*1000:.1f}W")
        

        self.min_target_kwh = (self.min_level_limit / 100.0) * self.capacity_kwh
        self.optimal_min_kwh = (self.optimal_daily_min_soc / 100.0) * self.capacity_kwh
        self.max_target_kwh = (self.max_level_limit / 100.0) * self.capacity_kwh

        # SOC constraints
        ev_soc_min_required_arr = np.ones(int(mpc.N_5min), dtype=float) * self.min_target_kwh
        ev_soc_optimal_min_arr = np.zeros(int(mpc.N_5min), dtype=float)

        # Plugged in forecasting: only charge when the EV is expected to be plugged in, and keep the minimum SOC
        # through the times it's expected to be away.
        availability = self._plugged_in_availability(time_index, int(mpc.N_5min))
        self.plugged_in_availability = availability
        if availability is not None:
            p_max_arr = p_max_arr * availability
            logger.debug(f"EV '{self.name}' plugged in forecast: expected plugged in for {availability.mean() * 100:.0f}% of the plan.")

        ignore_ev = not self.is_plugged_in and availability is None
        if ignore_ev:
            # If the EV is not connected, zero out all power limits and SOC targets to remove EV impact from the optimization.
            p_max_arr[:] = 0.0
            # The EV can't be charged in this plan, so stop the drain once it would be empty. Going below 0 kWh would be
            # penalised for the rest of the plan with nothing the optimiser can do about it.
            soc_left = np.maximum(float(self.current_ev_soc_kWh or 0.0) - np.cumsum(draw_forecast) * mpc.dt_5min, 0.0)
            draw_forecast = -np.diff(soc_left, prepend=float(self.current_ev_soc_kWh or 0.0)) / mpc.dt_5min
            ev_soc_min_required_arr[:] = 0.0
            ev_soc_optimal_min_arr[:] = 0.0
            logger.debug(f"EV '{self.name}' is not currently plugged in. Ignoring EV load in MPC optimization.")

        # If the EV soc is below the minimum soc target, charge asap reguardless of the selected mode. 
        elif (self.current_ev_soc_kWh is not None and self.current_ev_soc_kWh < self.min_target_kwh):
            logger.debug(f"EV SOC of {self.current_ev_soc_kWh:.2f} kWh is below the minimum SOC target of {self.min_target_kwh:.2f} kWh. The MPC will attempt to charge the EV as soon as possible to reach the minimum SOC target.")
            ev_soc_min_required_arr = self.build_ev_min_soc_constraint(target_soc=self.min_target_kwh, p_max_arr=p_max_arr, mpc=mpc)
        else:
            if(mode == self.EV_MODE_SOLAR_SMART):
                pass # No minimum SOC constraint, let the optimiser decide when to charge based on the solar forecast and prices.
            elif(mode == self.EV_MODE_READY_BY_TIME):
                ev_soc_min_required_arr = self.build_ev_ready_by_time_min_soc_mask(time_index, mpc)
            elif(mode == self.EV_MODE_FORCE_ON and self.is_plugged_in):
                ev_soc_min_required_arr = self.build_ev_min_soc_constraint(target_soc=self.max_target_kwh, p_max_arr=p_max_arr, mpc=mpc)
                logger.debug("EV Force On Mode Active. required SOC array: " + str(ev_soc_min_required_arr))
            elif(mode != self.EV_MODE_FORCE_ON):
                logger.warning(f"Unknown EV charging mode '{mode}', defaulting to 'Solar Smart' (no minimum SOC constraint).")

        # Apply Optimal Daily Min (Target by EOD)
        if self.optimal_daily_min_soc > 0 and not ignore_ev:
            ev_soc_optimal_min_arr = self.build_ev_optimal_daily_min_mask(time_index, mpc)
        
        self.draw_forecast_param.value = draw_forecast
        self.p_max_param.value = p_max_arr
        self.soc_init_param.value = float(self.current_ev_soc_kWh or 0.0)
        # Ensure upper limit is at least as high as current SOC to prevent solver infeasibility if car is over-charged
        self.soc_upper_limit_param.value = max(float((self.max_level_limit / 100.0) * self.capacity_kwh), float(self.current_ev_soc_kWh or 0.0))
        self.soc_min_required_param.value = ev_soc_min_required_arr # Set the minimum SOC constraint array based on the selected mode and current SOC
        self.soc_optimal_min_param.value = ev_soc_optimal_min_arr
        
    def update_data(self) -> None:
        """Collects and updates real-time data from Home Assistant."""
        self.current_ev_soc_percent = self.ha.get_numeric_state(self.level_entity_id) if self.level_entity_id else None
        if self.current_ev_soc_percent is not None:
            self.current_ev_soc_kWh = (self.current_ev_soc_percent / 100.0) * self.capacity_kwh
        else:
            self.current_ev_soc_kWh = None
        
        if self.charger:
            self._sync_guest_mode()
            self.charger.update_state()
            self.min_charge_power_kw = self.charger.min_charge_power_kw
            self.max_charge_power_kw = self.charger.max_charge_power_kw
            self.is_plugged_in = self.charger.car_plugged_in
        else:
            self.is_plugged_in = True  # Fallback to always connected

    def plan_notice(self) -> dict[str, str] | None:
        """Tell the user when the EV isn't plugged in, as that's usually why no charging is planned."""
        if self.is_plugged_in:
            return None

        name = f"Guest EV ({self.name} charger)" if self._is_guest_mode() else self.name
        if self.plugged_in_availability is not None:
            effect = "Charging is only planned for times it's forecast to be plugged in."
        else:
            effect = "Charging won't be planned until it's plugged in. The plan updates every 5 minutes."

        entity_id = self.charger.plugged_in_history_entity_id()
        if not entity_id:
            return {"label": "Unplugged", "message": f"{name} is treated as unplugged because no plugged in entity is set. {effect}"}
        try:
            state = str((self.ha.get_state(entity_id) or {}).get("state", "")).strip().lower()
        except Exception:
            state = "unavailable"
        if state in self.charger.NO_DATA_STATES:
            return {"label": "Unavailable", "message": f"{name} is treated as unplugged because '{entity_id}' is {state or 'unavailable'}. {effect}"}
        return {"label": "Unplugged", "message": f"{name} is not plugged in. {effect}"}

    def build_ev_min_soc_constraint(self, target_soc, p_max_arr, mpc):
        target_soc = max(min(target_soc, self.capacity_kwh), 0.0)
        ev_soc_min_required_arr = [min(self.current_ev_soc_kWh + i*p_max_arr[i]*0.95 * mpc.dt_5min, target_soc) for i in range(int(mpc.N_5min))] *np.ones(int(mpc.N_5min), dtype=float) # Force minimum SOC constraint based on max charge rate but allow a slight reductuion to ensure feasibility
        return ev_soc_min_required_arr
    
    def build_ev_ready_by_time_min_soc_mask(self, time_index, mpc):
        self.ev_full_by_time = self.ready_by_time_selector.state if hasattr(self, "ready_by_time_selector") else self.ev_full_by_time

        required_mask = np.zeros(int(mpc.N_5min), dtype=float)
        if(self.capacity_kwh <= 0):
            return required_mask

        try:
            full_hour, full_minute = [int(v) for v in self.ev_full_by_time.split(":")]
            target_clock = datetime.now(self.local_tz).replace(
                hour=full_hour,
                minute=full_minute,
                second=0,
                microsecond=0,
            )
        except Exception:
            logger.warning(f"Invalid ev_full_by_time '{self.ev_full_by_time}'. Expected HH:MM, defaulting to 07:00.")
            target_clock = datetime.now(self.local_tz).replace(hour=7, minute=0, second=0, microsecond=0)

        if(target_clock < mpc.sim_start):
            target_clock = target_clock + timedelta(days=1)

        hours_until_target = (target_clock - mpc.sim_start).total_seconds() / 3600
        energy_needed = self.max_target_kwh - self.current_ev_soc_kWh
        charge_duration_at_max_rate = energy_needed / self.max_charge_power_kw if self.max_charge_power_kw > 0 else float('inf')
        logger.debug(f"EV charge-by time: {target_clock.strftime('%Y-%m-%d %H:%M')}, which is {hours_until_target:.2f} hours from sim start. Energy needed: {energy_needed:.2f} kWh, Charge duration at max rate: {charge_duration_at_max_rate:.2f} hours.")
        if(hours_until_target < charge_duration_at_max_rate):
            logger.warning(f"Target ready-by time of {target_clock.strftime('%H:%M')} is only {hours_until_target:.2f} hours away, which is less than the {charge_duration_at_max_rate:.2f} hours required to fully charge the EV at max rate. The MPC will attempt to charge as much as possible by the target time, but may not reach full charge.")
            target_clock = target_clock + timedelta(hours=charge_duration_at_max_rate - hours_until_target) # Adjust the target clock to account for the time needed to charge

        hold_end = target_clock + timedelta(hours=1)
        for idx, step_time in enumerate(time_index):
            if(target_clock <= step_time <= hold_end):
                required_mask[idx] = self.max_target_kwh

        return required_mask

    def build_ev_optimal_daily_min_mask(self, time_index, mpc):
        """Encourages hitting the Optimal Daily Min SOC by 10 PM each day."""
        required_mask = np.zeros(int(mpc.N_5min), dtype=float)
        if self.capacity_kwh <= 0 or self.optimal_daily_min_soc <= 0:
            return required_mask

        target_kwh = (self.optimal_daily_min_soc / 100.0) * self.capacity_kwh

        achieve_optimal_by_index = 48 * mpc.steps_per_hr

        required_mask[achieve_optimal_by_index] = target_kwh
        logger.debug(f"Optimal Daily Min SOC constraint set to {target_kwh:.2f} kWh at index {achieve_optimal_by_index}") 

        return required_mask

    def get_results(self, dt):
        p_ev = self.p_ev.value
        soc_ev = self.ev_soc.value
        if p_ev is None: return {}

        p_res = [round(float(x), 2) for x in p_ev.tolist()]
        if self.min_charge_power_kw > 0:
            for i, p in enumerate(p_res):
                if p < self.min_charge_power_kw:
                    p_res[i] = 0.0

        # If there is a single timestep with a charge power that sits below the min charge power
        # but is surrounded by timesteps with charge power above the min charge power, 
        # set that single timestep to the min charge power to avoid chatter.
        for i, p in enumerate(p_res):
            if i > 0 and p  == 0.0 and p_res[i-1] > 0.0 and p_res[i+1] > 0.0: # If the last and next timesteps are charging, make the current timestep charge too.
                p_res[i] = self.min_charge_power_kw

            elif i == 0 and p == 0.0 and self.target_charge_rate > 0.0 and p_res[i+1] > 0.0: # If we were charging and are only going to stop for one timestep, just keep charging.
                p_res[i] = self.min_charge_power_kw

        self.target_charge_rate = p_res[0]
        soc_pct = [max(round((x / self.capacity_kwh) * 100, 2),0) if self.capacity_kwh > 0 else 0 for x in soc_ev.tolist()]

        mode = self._normalise_ev_mode()
        if(mode in (self.EV_MODE_FORCE_ON, self.EV_MODE_GUEST_FORCE_ON) and self.is_plugged_in):
            self.target_charge_rate = self.max_charge_power_kw

        if(not self._is_guest_mode(mode) and soc_pct[0] >= self.max_level_limit-5):
            self.target_charge_rate = self.min_charge_power_kw # If the EV battery is at its maximum, keep it there. 

        if self.override_target_rate is None: # An active override controls the charger directly (see run_override)
            if(self._normalise_ev_mode() == self.EV_MODE_DISABLED and self.last_charge_mode != self.EV_MODE_DISABLED):
                self.charger.set_target_charge_rate(0.0, None) # Set charge rate to 0 immediately when switching to disabled mode to ensure the charger stops charging as soon as possible.

            self.charger.set_target_charge_rate(self.target_charge_rate, self._normalise_ev_mode()) # Update the charger with the new target charge rate for real-time control

        # Update the last charge mode
        self.last_charge_mode = self._normalise_ev_mode()

        results = {
            "power": p_res,
            "raw_power": p_ev.tolist(),
            "soc_percent": soc_pct
        }
        if self.plugged_in_availability is not None:
            results["plugged_in_forecast"] = [round(float(a) * 100, 1) for a in self.plugged_in_availability]

        display_name = self.name
        if self._is_guest_mode(mode):
            # The guest EV's SOC is unknown, so the SOC trace shows the planned charge added as a percentage of the configured capacity.
            display_name = f"Guest EV ({self.name} charger)"
            results["soc_label"] = "Charge Added (%)"
        if self.charge_override is not None and self.charge_override.active:
            display_name += f" [Override: {self.charge_override.mode}]"
        if display_name != self.name:
            results["display_name"] = display_name
        return results

    # --- Manual charge override ---
    EXCESS_SOLAR_MARGIN_KW = 0.1 # Keep a small export so the EV doesn't draw from the grid or battery
    EXCESS_SOLAR_START_DELAY = 60.0 # Seconds of enough excess solar before starting
    EXCESS_SOLAR_STOP_DELAY = 120.0 # Seconds of too little excess solar before stopping, to ride through passing clouds

    def run_override(self, plant) -> None:
        """Apply the manual charge override, if one is active. Called every main loop, before the charger updates."""
        if self.charge_override is None or self.charger is None:
            return

        mode = self.charge_override.update(self.charger.car_plugged_in)
        if mode is None:
            if self.override_target_rate is not None:
                # Override ended. Stop charging and hand control back to the MPC, which replans without the override.
                # The last plan was made with the override, so its charge rate doesn't apply.
                self.override_target_rate = None
                self.override_mode_sent = None
                self.excess_solar_above_min_since = None
                self.excess_solar_below_min_since = None
                self.target_charge_rate = 0.0
                ev_mode = self._normalise_ev_mode()
                self.charger.set_target_charge_rate(0.0, None if ev_mode == self.EV_MODE_DISABLED else ev_mode) # None so a disabled charger is still stopped
            return

        if mode == EVChargeOverride.FULL_POWER:
            target = self.max_charge_power_kw
        elif mode == EVChargeOverride.MIN_POWER:
            target = self.min_charge_power_kw
        elif mode == EVChargeOverride.EXCESS_SOLAR:
            target = self._excess_solar_target(plant)
        else:
            target = 0.0
        target = round(float(target), 2)

        if target != self.override_target_rate or mode != self.override_mode_sent:
            self.charger.set_target_charge_rate(target, f"Override: {mode}")
        self.override_target_rate = target
        self.override_mode_sent = mode

    def _excess_solar_target(self, plant) -> float:
        """Charge rate that uses only solar that would otherwise be exported."""
        now = time.time()
        current_target = self.override_target_rate or 0.0
        try:
            grid_kw = float(plant.grid_power) # + import, - export
        except Exception as e:
            logger.warning(f"EV '{self.name}' Excess Solar override can't read grid power ({e}). Stopping charging.")
            return 0.0

        ev_kw = current_target
        if self.power_entity_id:
            try:
                ev_kw = max(self.get_power_kw(), 0.0)
            except Exception:
                pass # Fall back to the last target

        # Solar being exported, plus what the EV is already using
        available = ev_kw - grid_kw - self.EXCESS_SOLAR_MARGIN_KW
        min_kw = self.min_charge_power_kw

        if available >= min_kw and available > 0:
            self.excess_solar_below_min_since = None
            if current_target > 0:
                return min(available, self.max_charge_power_kw)
            if self.excess_solar_above_min_since is None:
                self.excess_solar_above_min_since = now
            if now - self.excess_solar_above_min_since >= self.EXCESS_SOLAR_START_DELAY:
                logger.info(f"EV '{self.name}' Excess Solar override starting charging with {available:.2f} kW of excess solar.")
                return min(available, self.max_charge_power_kw)
            return 0.0

        self.excess_solar_above_min_since = None
        if current_target > 0:
            if self.excess_solar_below_min_since is None:
                self.excess_solar_below_min_since = now
            if now - self.excess_solar_below_min_since >= self.EXCESS_SOLAR_STOP_DELAY:
                logger.info(f"EV '{self.name}' Excess Solar override stopping charging, only {max(available, 0):.2f} kW of excess solar (min {min_kw:.2f} kW).")
                self.excess_solar_below_min_since = None
                return 0.0
            return min_kw # Ride through a short dip at min power
        return 0.0
    
    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "load_type": self.load_type,
            "reward_cents_per_kwh": self.reward_cents_per_kwh,

            "power_entity_id": self.power_entity_id,
            "power_unit": self.power_unit,
            "level_entity_id": self.level_entity_id,
            "capacity_kwh": self.capacity_kwh,
            "min_level_limit": self.min_level_limit,
            "optimal_daily_min_soc": self.optimal_daily_min_soc,
            "max_level_limit": self.max_level_limit,
            "charger_model": self.charger_model,
            "nominal_ac_voltage": self.nominal_ac_voltage,
            "min_charge_current": self.min_charge_current,
            "charger_max_current": self.charger_max_current,
            "car_max_current": self.car_max_current,
            "charger_three_phase": self.charger_three_phase,
            "car_three_phase": self.car_three_phase,
            "charge_current_entity_id": self.charge_current_entity_id,
            "charge_enable_entity_id": self.charge_enable_entity_id,
            "three_phase_available_entity_id": getattr(self.charger, 'three_phase_available_entity_id', None) if self.charger else None,
            "debias_load": self.debias_load,
            "charge_start_entity_id": getattr(self.charger, 'charge_start_entity_id', "") if self.charger else "",
            "charge_stop_entity_id": getattr(self.charger, 'charge_stop_entity_id', "") if self.charger else "",
            "plug_forecast_enabled": self.plug_forecast_enabled,
            "plug_forecast_weeks": self.plug_forecast_weeks,
        }

    @classmethod
    def from_dict(cls, item: dict[str, Any]) -> "EVLoad | None":  
        """
        Base from_dict. If called on OptionalLoad, acts as a factory. 
        If called on a subclass, instantiates that subclass.
        """
        if not item:
            return None

        return cls(
            name=str(item.get("name", "")).strip(),
            load_type=str(item.get("load_type", "ev")).strip(),
            reward_cents_per_kwh=float(item.get("reward_cents_per_kwh", 0.0) or 0.0),

            power_entity_id=str(item.get("power_entity_id", "")).strip(),
            power_unit=str(item.get("power_unit") or "kW"),
            level_entity_id=str(item.get("level_entity_id", "")).strip(),
            capacity_kwh=float(item.get("capacity_kwh", 0.0) or 0.0),
            min_level_limit=float(item.get("min_level_limit", 0.0) or 0.0),
            optimal_daily_min_soc=float(item.get("optimal_daily_min_soc", 0.0) or 0.0),
            max_level_limit=float(item.get("max_level_limit", 100.0) or 100.0),
            charger_model=str(item.get("charger_model", "Generic")).strip(),
            nominal_ac_voltage=float(item.get("nominal_ac_voltage", 230.0) or 230.0),
            min_charge_current=float(item.get("min_charge_current", 0.0) or 0.0),
            charger_max_current=float(item.get("charger_max_current", 0.0) or 0.0),
            car_max_current=float(item.get("car_max_current", 0.0) or 0.0),
            charger_three_phase=bool(item.get("charger_three_phase", False)),
            car_three_phase=bool(item.get("car_three_phase", False)),
            charge_current_entity_id=str(item.get("charge_current_entity_id", "")).strip(),
            charge_enable_entity_id=str(item.get("charge_enable_entity_id", "")).strip(),
            #three_phase_available_entity_id=str(item.get("three_phase_available_entity_id", "")).strip(),
            debias_load=bool(item.get("debias_load", True)),
            plug_forecast_enabled=bool(item.get("plug_forecast_enabled", False)),
            plug_forecast_weeks=int(item.get("plug_forecast_weeks", PlugInForecast.DEFAULT_WEEKS) or PlugInForecast.DEFAULT_WEEKS),
        )
    
