from loads.EV_chargers.EV_charger import EVCharger
from ha_api import HomeAssistantAPI
from loads.EV_load import EVLoad
from mpc_logger import logger
import time

class TeslaAPICharger(EVCharger):
    """
    EV Charger implementation for Tesla vehicles using the Tesla API.
    """
    controls_home_car = True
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
            three_phase_available_entity_id: str,

            charge_current_entity_id: str,
            charge_enable_entity_id: str,
            charger_model: str,
            debias_load: bool
            ):
        
        
        self.plugged_in_entity_id = plugged_in_entity_id
        self.nominal_ac_voltage = nominal_ac_voltage
        self.min_charge_current = min_charge_current
        self.set_limits(charger_max_current, car_max_current, charger_three_phase, car_three_phase)

        self.min_charge_power_kw = (self.nominal_ac_voltage * self.min_charge_current) / 1000.0
        self.max_charge_power_kw = (self.nominal_ac_voltage * self.max_charge_current) / 1000.0

        super().__init__(name, ha, self.min_charge_power_kw, self.max_charge_power_kw, debias_load)

        self.three_phase_available_entity_id = three_phase_available_entity_id
        self.power_entity_id = power_entity_id
        self.charge_current_entity_id = charge_current_entity_id
        self.charge_enable_entity_id = charge_enable_entity_id
        self.charger_model = charger_model

        self.last_control_entity_update_time = 0.0 # Timestamp of the last time we sent a control command to the charger, used to rate limit calls
        self.min_time_between_control_updates = 30.0 # Minimum time in seconds between control updates to avoid hitting the charger controls to frequently.
    
    def update_state(self):
        """
        Update the charger state by fetching the latest data from Home Assistant and checking whether a car is plugged in and adapting power limits.
        """
        self.car_plugged_in = self.ha.get_boolean_state(self.plugged_in_entity_id)

        if self.three_phase_available_entity_id: # Reports the phases really in use, so it's used instead of the configured capabilities
            three_phase = self.car_plugged_in and self.ha.get_boolean_state(self.three_phase_available_entity_id)
        else:
            three_phase = self.three_phase_capable
        self.available_phases = 3 if three_phase else 1

        self.min_charge_power_kw = (self.available_phases * self.nominal_ac_voltage * self.min_charge_current) / 1000.0
        self.max_charge_power_kw = (self.available_phases * self.nominal_ac_voltage * self.max_charge_current) / 1000.0

    def update(self):
        """
        Update the charger state by fetching the latest data from Home Assistant and checking wheather a car is plugged in and adapting charge rate as needed.
        """
        self.update_state()

        if self.car_plugged_in and self.target_charge_rate is not None:
            if(self.target_charge_rate != 0):
                target_charge_current = round((self.target_charge_rate * 1000) / (self.available_phases * self.nominal_ac_voltage))
            else: 
                target_charge_current = self.min_charge_current # Set to min charge current when target charge rate is 0 to avoid errors with some chargers when trying to set 0A charge current. 

            if(target_charge_current < self.min_charge_current or target_charge_current > self.max_charge_current):
                logger.debug(f"Calculated target charge current {target_charge_current:.2f}A is out of bounds for charger {self.name}. Setting it within the {self.min_charge_current:.2f}-{self.max_charge_current:.2f}A range limits.")
            target_charge_current = max(self.min_charge_current, min(self.max_charge_current, target_charge_current))
            
            desired_switch_state = self.target_charge_rate > 0
            desired_current_input_state = target_charge_current if target_charge_current > 0 else 0.0


        else:
            desired_switch_state = False
            desired_current_input_state = self.min_charge_current # Set to min charge current when not plugged in to avoid errors


        if(self.charging_mode != EVLoad.EV_MODE_DISABLED):
            switch_entity_state = self.ha.get_boolean_state(self.charge_enable_entity_id)
            current_input_entity_state = self.ha.get_numeric_state(self.charge_current_entity_id)

            if((switch_entity_state != desired_switch_state or current_input_entity_state != desired_current_input_state) and (time.time() - self.last_control_entity_update_time) < self.min_time_between_control_updates):
                self.log_rate_limited(f"Rate limiting control updates for {self.name}. Desired switch state: {desired_switch_state}, current switch state: {switch_entity_state}, desired current input: {desired_current_input_state:.2f}A, current input state: {current_input_entity_state:.2f}A. Will attempt to update again in {(self.min_time_between_control_updates - (time.time() - self.last_control_entity_update_time)):.2f} seconds.")
                return

            if(switch_entity_state != desired_switch_state):
                try:
                    self.ha.set_switch_state(self.charge_enable_entity_id, desired_switch_state)
                    logger.debug(f"Set switch state for {self.name} to {desired_switch_state}. (Plugged in: {self.car_plugged_in}, Target: {self.target_charge_rate:.2f} kW)")
                    self.control_command_sent()
                except Exception as e:
                    logger.warning(f"Failed to set switch state for Tesla Charger '{self.name}': {e}. This is common if the car is already full or asleep.")
            
            if(current_input_entity_state != desired_current_input_state):
                try:
                    self.ha.set_number(self.charge_current_entity_id, desired_current_input_state)
                    logger.debug(f"Set charge current for {self.name} to {desired_current_input_state:.2f} A. (Plugged in: {self.car_plugged_in}, Target: {self.target_charge_rate:.2f} kW)")
                    self.control_command_sent()
                except Exception as e:
                    logger.warning(f"Failed to set charge current for Tesla Charger '{self.name}': {e}. This is common if the car is already full or asleep.")
        
