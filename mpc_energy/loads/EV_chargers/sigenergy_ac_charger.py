from loads.EV_chargers.EV_charger import EVCharger
from loads.EV_chargers.phase_detection import SinglePhaseDetector
from loads.EV_load import EVLoad
from ha_api import HomeAssistantAPI
from mpc_logger import logger
import time

class SigEnergyACCharger(EVCharger):
    """
    EV Charger implementation for SigEnergy AC chargers.
    """
    plugged_in_entity_is_charger = True # The charger state entity reports any connected EV, including a guest EV
    PLUGGED_IN_STATES = ["ev_ready", "charging", "reserving", "preparing"] # Charger states that mean an EV is connected
    def __init__(
            self, 
            name: str, 
            ha: HomeAssistantAPI,
            
            plugged_in_entity_id: str,
            nominal_ac_voltage: float,
            min_charge_current: float,
            charger_max_current: float,
            car_max_current: float,
            charger_three_phase: bool,
            car_three_phase: bool,

            power_entity_id: str,

            charge_current_entity_id: str,
            charge_enable_entity_id: str,
            charger_model: str,
            debias_load: bool,
            charge_start_entity_id: str = "",
            charge_stop_entity_id: str = ""
            ):
        
        
        self.charger_state_entity_id = plugged_in_entity_id
        self.nominal_ac_voltage = nominal_ac_voltage
        self.min_charge_current = min_charge_current
        self.set_limits(charger_max_current, car_max_current, charger_three_phase, car_three_phase)

        self.available_phases = 3 if self.three_phase_capable else 1
        self.min_charge_power_kw = self.available_phases * (self.nominal_ac_voltage * self.min_charge_current) / 1000.0
        self.max_charge_power_kw = self.available_phases * (self.nominal_ac_voltage * self.max_charge_current) / 1000.0

        super().__init__(name, ha, self.min_charge_power_kw, self.max_charge_power_kw, debias_load)

        self.phase_detector = SinglePhaseDetector(name)
        self.power_entity_id = power_entity_id
        self.charge_current_entity_id = charge_current_entity_id
        self.charge_enable_entity_id = charge_enable_entity_id
        self.charger_model = charger_model
        self.charge_start_entity_id = charge_start_entity_id
        self.charge_stop_entity_id = charge_stop_entity_id

        self.use_buttons = bool(charge_start_entity_id and charge_stop_entity_id)
        self.use_enable_switch = bool(charge_enable_entity_id)
        if self.use_buttons:
            logger.debug(f"Using buttons for EV charger {self.name} (start: {self.charge_start_entity_id}, stop: {self.charge_stop_entity_id})")
        elif self.use_enable_switch:
            logger.debug(f"Using switch for EV charger {self.name} (enable: {self.charge_enable_entity_id})")
        else:
            logger.warning(f"No control entities configured for EV charger {self.name}")

        self.last_control_entity_update_time = 0.0 # Timestamp of the last time we sent a control command to the charger, used to rate limit calls
        self.min_time_between_control_updates = 60.0 # Minimum time in seconds between control updates to avoid hitting the charger controls to frequently.

        # Back off when starting charging doesn't take effect, e.g. the EV is full or is waiting on its own charge schedule.
        self.failed_start_attempts = 0
        self.last_start_attempt_time = 0.0
        self.max_start_attempts = 3 # Start attempts before backing off
        self.start_retry_backoff = 900.0 # Seconds between start attempts once backed off

    def plugged_in_history_entity_id(self) -> str:
        return self.charger_state_entity_id or ""

    def state_means_plugged_in(self, state) -> bool | None:
        state = str(state).strip() if state is not None else ""
        if state.lower() in self.NO_DATA_STATES:
            return None
        return state in self.PLUGGED_IN_STATES

    def update_state(self):
        """
        Update the charger state by fetching the latest data from Home Assistant and checking whether a car is plugged in and adapting power limits.
        """
        state_payload = self.ha.get_state(self.charger_state_entity_id)
        self.charger_state = state_payload.get("state", "") if isinstance(state_payload, dict) else ""
        # For SigEnergy AC Chargers, these strings indicate a connection
        self.car_plugged_in = self.charger_state in self.PLUGGED_IN_STATES
        self.car_charging = self.charger_state in ["charging", "preparing"]

        self._detect_guest_phases()
        self.available_phases = 3 if self.three_phase_capable and not self.phase_detector.single_phase else 1

        self.min_charge_power_kw = (self.available_phases * self.nominal_ac_voltage * self.min_charge_current) / 1000.0
        self.max_charge_power_kw = (self.available_phases * self.nominal_ac_voltage * self.max_charge_current) / 1000.0

    def _detect_guest_phases(self):
        """Detect a single phase guest EV from its charge power. The home EV's phases are configured."""
        if not self.guest_mode:
            self.phase_detector.reset()
        elif not self.car_plugged_in:
            if str(self.charger_state).strip().lower() not in self.NO_DATA_STATES: # Keep the result through a connection dropout
                self.phase_detector.reset()
        elif self.charger_state != "charging":
            self.phase_detector.charging_stopped()
        elif self.charger_three_phase and self.power_entity_id:
            try:
                power_kw = self.ha.get_numeric_state(self.power_entity_id)
                current = self.ha.get_numeric_state(self.charge_current_entity_id)
            except Exception as e:
                logger.debug(f"EV Charger '{self.name}': Can't read the charge power and current to detect the EV's phases: {e}")
                return
            self.phase_detector.update(power_kw, current, self.nominal_ac_voltage)

    def update(self):
        """
        Update the charger state by fetching the latest data from Home Assistant and checking wheather a car is plugged in and adapting charge rate as needed.
        """
        self.update_state()

        if self.car_plugged_in and self.target_charge_rate is not None:
            if(self.target_charge_rate != 0):
                target_charge_current = int((self.target_charge_rate * 1000) / (self.available_phases * self.nominal_ac_voltage))
            else: 
                target_charge_current = self.min_charge_current # Set to min charge current when target charge rate is 0 to avoid errors with some chargers when trying to set 0A charge current. 

            if(target_charge_current < self.min_charge_current or target_charge_current > self.max_charge_current):
                logger.debug(f"Calculated target charge current {target_charge_current:.2f}A is out of bounds for charger {self.name}. Setting it within the {self.min_charge_current:.2f}-{self.max_charge_current:.2f}A range limits.")
            target_charge_current = max(self.min_charge_current, min(self.max_charge_current, target_charge_current))
            
            desired_charging_state = self.target_charge_rate > 0
            desired_current_input_state = target_charge_current if target_charge_current > 0 else 0.0


        else:
            desired_charging_state = False
            desired_current_input_state = self.min_charge_current # Set to min charge current when not plugged in to avoid errors

        if(self.car_charging or not desired_charging_state):
            self.failed_start_attempts = 0 # Charging started, or is no longer wanted

        if(self.charging_mode != EVLoad.EV_MODE_DISABLED):
            current_input_entity_state = self.ha.get_numeric_state(self.charge_current_entity_id)

            charging_state_change_needed = self.car_charging != desired_charging_state
            start_backed_off = (
                desired_charging_state
                and self.failed_start_attempts >= self.max_start_attempts
                and (time.time() - self.last_start_attempt_time) < self.start_retry_backoff
            )
            if(charging_state_change_needed and start_backed_off):
                charging_state_change_needed = False

            current_change_needed = current_input_entity_state != desired_current_input_state

            if((charging_state_change_needed or current_change_needed) and (time.time() - self.last_control_entity_update_time) < self.min_time_between_control_updates):
                self.log_rate_limited(f"Rate limiting control updates for {self.name}. Desired charging state: {desired_charging_state}, current charging state: {self.car_charging}, current charger state: '{self.charger_state}', desired current input: {desired_current_input_state:.2f}A, current input state: {current_input_entity_state:.2f}A. Will attempt to update again in {(self.min_time_between_control_updates - (time.time() - self.last_control_entity_update_time)):.2f} seconds.")
                return

            if(charging_state_change_needed):
                try:
                    if self.use_buttons:
                        if desired_charging_state:
                            self.ha.call_service("button", "press", {"entity_id": self.charge_start_entity_id})
                            logger.debug(f"Pressed start button for {self.name} (Entity: {self.charge_start_entity_id})")
                        else:
                            self.ha.call_service("button", "press", {"entity_id": self.charge_stop_entity_id})
                            logger.debug(f"Pressed stop button for {self.name} (Entity: {self.charge_stop_entity_id})")
                    else:
                        self.ha.set_switch_state(self.charge_enable_entity_id, desired_charging_state)
                        logger.debug(f"Set switch state for {self.name} to {desired_charging_state} from {self.car_charging} (Plugged in: {self.car_plugged_in}, Target: {self.target_charge_rate:.2f} kW)")
                    self.control_command_sent()
                    if desired_charging_state:
                        self.failed_start_attempts += 1 # Reset once the charger reports charging
                        self.last_start_attempt_time = time.time()
                        if self.failed_start_attempts == self.max_start_attempts:
                            logger.info(f"SigEnergy Charger '{self.name}' has not started charging after {self.max_start_attempts} attempts (charger state: '{self.charger_state}'). The EV may be full or waiting on its own schedule. Retrying every {self.start_retry_backoff / 60:.0f} minutes.")
                except Exception as e:
                    control_method = "button press" if self.use_buttons else "switch state"
                    logger.warning(f"Failed to set {control_method} for SigEnergy Charger '{self.name}': {e}.")
            
            if(current_change_needed):
                try:
                    self.ha.set_number(self.charge_current_entity_id, desired_current_input_state)
                    logger.debug(f"Set charge current for {self.name} to {desired_current_input_state:.2f} A from {current_input_entity_state:.2f} A. (Plugged in: {self.car_plugged_in}, Target: {self.target_charge_rate:.2f} kW)")
                    self.control_command_sent()
                except Exception as e:
                    logger.warning(f"Failed to set charge current for SigEnergy Charger '{self.name}': {e}.")
        
