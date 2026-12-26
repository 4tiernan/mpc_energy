from abc import ABC, abstractmethod
from ha_api import HomeAssistantAPI
from mpc_logger import logger
from unit_check import power_scale_factor
from typing import Any
import time


charger_models = ["Tesla API", "SigEnergy AC Charger", "Generic Binary"]

class EVCharger(ABC):
    """
    Base class for EV Chargers.
    Specific charger models should inherit from this class.
    """
    # True when the plugged in state comes from the charger itself, so it already detects any EV (including a guest EV).
    plugged_in_entity_is_charger = False
    # True when the car is controlled rather than the charger, so the home EV's limits always apply.
    controls_home_car = False
    power_scale_factor = 1.0 # Converts the power entity to kW, set from the load's settings

    def __init__(self, name: str, ha: HomeAssistantAPI, min_charge_power_kw: float, max_charge_power_kw: float, debias_load: bool):
        self.name = name
        self.ha: HomeAssistantAPI = ha
        self.min_charge_power_kw = min_charge_power_kw
        self.max_charge_power_kw = max_charge_power_kw
        self.target_charge_rate = 0.0 # Current target charge rate in kW
        self.charging_mode = "Charging Disabled"
        self.debias_load = debias_load # Whether to debias the home load history to the EV charger load history, IE is the charger power counted in the home load power. 
        self.last_update_error_time = 0.0
        self.guest_mode = False # When True, a guest EV is assumed to be connected unless the charger itself reports the plugged in state
        self.car_plugged_in = False
        self.rate_limit_logged = False # Only log the first rate limited control update until a control command is sent

        logger.debug(f"Initialized EV Charger '{self.name}' with min_charge_power_kw={self.min_charge_power_kw} kW, max_charge_power_kw={self.max_charge_power_kw} kW, debias_load={self.debias_load}")

    def get_power_kw(self) -> float:
        """The power entity's current power, in kW."""
        return self.ha.get_numeric_state(self.power_entity_id) * self.power_scale_factor

    def set_limits(self, charger_max_current: float, car_max_current: float, charger_three_phase: bool, car_three_phase: bool):
        """Set what the charger and the home EV can each do. Call before super().__init__, as the power limits depend on it."""
        self.charger_max_current = float(charger_max_current)
        self.car_max_current = float(car_max_current)
        self.charger_three_phase = bool(charger_three_phase)
        self.car_three_phase = bool(car_three_phase)

    @property
    def car_limits_apply(self) -> bool:
        """Whether the home EV's limits apply. A guest EV's limits are unknown, so only the charger limits it."""
        return self.controls_home_car or not getattr(self, "guest_mode", False)

    @property
    def max_charge_current(self) -> float:
        """Max current per phase (A): the lower of the charger's and the car's."""
        return min(self.charger_max_current, self.car_max_current) if self.car_limits_apply else self.charger_max_current

    @property
    def three_phase_capable(self) -> bool:
        """Three phase charging needs both the charger and the car to support it."""
        return self.charger_three_phase and (self.car_three_phase or not self.car_limits_apply)

    @property
    def car_plugged_in(self) -> bool:
        """
        Whether a car is connected. In guest mode a guest EV is assumed to be connected, since the
        configured plugged in entity may belong to the home EV rather than the charger. Chargers that report
        the plugged in state themselves are trusted as they detect any EV.
        Subclasses set this from their plugged in entity, which stores the raw reading in home_car_plugged_in.
        """
        if self.guest_mode and not self.plugged_in_entity_is_charger:
            return True
        return self.home_car_plugged_in

    @car_plugged_in.setter
    def car_plugged_in(self, value: bool):
        self.home_car_plugged_in = bool(value)

    def set_guest_mode(self, enabled: bool):
        """Enable or disable guest EV mode."""
        enabled = bool(enabled)
        if enabled != self.guest_mode:
            logger.info(f"EV Charger '{self.name}': Guest EV mode {'enabled' if enabled else 'disabled'}.")
            if enabled and getattr(self, "charger_model", "") == "Tesla API":
                logger.warning(f"EV Charger '{self.name}' uses the Tesla API charger model, which controls the home Tesla rather than the charger. A guest EV can't be controlled with this charger model.")
        self.guest_mode = enabled

    # States of a boolean plugged in entity that mean an EV is connected (as for HomeAssistantAPI.get_boolean_state)
    PLUGGED_IN_TRUE_STATES = {"on", "true", "home", "connected", "plugged", "plugged_in", "yes"}
    NO_DATA_STATES = {"", "unknown", "unavailable", "none"}

    def plugged_in_history_entity_id(self) -> str:
        """Entity whose history records when an EV was plugged in, used for plugged in forecasting. Empty if there isn't one."""
        return getattr(self, "plugged_in_entity_id", "") or ""

    def state_means_plugged_in(self, state: Any) -> bool | None:
        """Whether a historical state of the plugged in entity means an EV was connected. None if the state is unknown."""
        state = str(state).strip().lower() if state is not None else ""
        if state in self.NO_DATA_STATES:
            return None
        return state in self.PLUGGED_IN_TRUE_STATES

    def log_rate_limited(self, message: str):
        """Log a rate limited control update once, rather than on every loop until the next command is sent."""
        if not self.rate_limit_logged:
            logger.debug(message)
            self.rate_limit_logged = True

    def control_command_sent(self):
        """Record that a control command was sent, for rate limiting."""
        self.last_control_entity_update_time = time.time()
        self.rate_limit_logged = False

    def set_target_charge_rate(self, kw: float, charging_mode: str):
        """
        Sets the charging rate of the EV charger in kW.
        """
        self.target_charge_rate = kw
        self.charging_mode = charging_mode
        logger.debug(f"Set target charge rate for '{self.name}' to {self.target_charge_rate} kW in mode '{self.charging_mode}'")
            
    @abstractmethod
    def update_state(self):
        """
        Update the charger's internal state (like power limits) by fetching the latest data from Home Assistant.
        This should not perform any control actions.
        """
        raise NotImplementedError("Subclasses must implement update_state")

    @abstractmethod    
    def update(self):
        """
        Update the charger state by fetching the latest data from Home Assistant and syncing with the Tesla API if needed.
        This is a placeholder implementation and should be replaced with actual API calls and logic.
        """
        raise NotImplementedError("Subclasses must implement update")

def create_charger_instance(config: dict[str, Any], ha: HomeAssistantAPI) -> "EVCharger | None":
    """
    Factory function to create a specific EVCharger instance based on a configuration dictionary.
    """
    charger_model = config.get("charger_model", "")
    limits = {
        "charger_max_current": float(config.get("charger_max_current", 0.0) or 0.0),
        "car_max_current": float(config.get("car_max_current", 0.0) or 0.0),
        "charger_three_phase": bool(config.get("charger_three_phase", False)),
        "car_three_phase": bool(config.get("car_three_phase", False)),
    }

    if charger_model == "Tesla API":
        from loads.EV_chargers.teslaAPI_charger import TeslaAPICharger
        charger = TeslaAPICharger(
            name=config.get("name", ""),
            ha=ha,
            plugged_in_entity_id=config.get("plugged_in_entity_id", ""),
            nominal_ac_voltage=float(config.get("nominal_ac_voltage", 230.0) or 230.0),
            min_charge_current=float(config.get("min_charge_current", 0.0) or 0.0),
            **limits,
            power_entity_id=config.get("power_entity_id", ""),
            three_phase_available_entity_id=config.get("three_phase_available_entity_id", ""),
            charge_current_entity_id=config.get("charge_current_entity_id", ""),
            charge_enable_entity_id=config.get("charge_enable_entity_id", ""),
            charger_model=charger_model,
            debias_load=config.get("debias_load", True)
        )
    elif charger_model == "SigEnergy AC Charger":
        from loads.EV_chargers.sigenergy_ac_charger import SigEnergyACCharger
        charger = SigEnergyACCharger(
            name=config.get("name", ""),
            ha=ha,
            plugged_in_entity_id=config.get("plugged_in_entity_id", ""),
            nominal_ac_voltage=float(config.get("nominal_ac_voltage", 230.0) or 230.0),
            min_charge_current=float(config.get("min_charge_current", 0.0) or 0.0),
            **limits,
            power_entity_id=config.get("power_entity_id", ""),
            charge_current_entity_id=config.get("charge_current_entity_id", ""),
            charge_enable_entity_id=config.get("charge_enable_entity_id", ""),
            charger_model=charger_model,
            debias_load=config.get("debias_load", False),
            charge_start_entity_id=config.get("charge_start_entity_id", ""),
            charge_stop_entity_id=config.get("charge_stop_entity_id", "")
        )
    elif charger_model == "Generic Binary":
        from loads.EV_chargers.generic_binary import GenericBinaryCharger
        charger = GenericBinaryCharger(
            name=config.get("name", ""),
            ha=ha,
            switch_entity_id=config.get("charge_enable_entity_id", ""),
            nominal_voltage=float(config.get("nominal_ac_voltage", 230.0) or 230.0),
            **limits,
            debias_load=config.get("debias_load", True),
            plugged_in_entity_id=config.get("plugged_in_entity_id", ""),
            power_entity_id=config.get("power_entity_id", "")
        )
    else:
        logger.warning(f"Unknown charger model '{charger_model}' for load '{config.get('name', 'Unknown')}'. Skipping charger instantiation.")
        return None

    charger.power_scale_factor = power_scale_factor(config.get("power_unit"))
    return charger
