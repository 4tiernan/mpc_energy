import time
from mpc_logger import NO_BANNER, logger


class ControlModeOverrideManager:
    """Manage manual control overrides and their expiry behaviour for the plant."""

    def __init__(self, ha_mqtt: object, plant: object) -> None:
        self.ha_mqtt = ha_mqtt
        self.plant = plant
        self.reset()

    def parse_override_duration_minutes(self) -> tuple[str, int | None]:
        """Return the selected duration label and numeric minutes for an override."""
        selected_duration = self.ha_mqtt.control_mode_override_duration_selector.state
        if(selected_duration is None):
            selected_duration = "15"

        if(selected_duration == "Till Price Change"):
            return selected_duration, None

        try:
            duration_minutes = int(selected_duration)
        except ValueError:
            logger.warning(f"Invalid override duration '{selected_duration}'. Falling back to 15 minutes.")
            return "15", 15

        if(duration_minutes not in [5, 15, 30, 60, 120, 240, 360]):
            logger.warning(f"Unsupported override duration '{duration_minutes}'. Falling back to 15 minutes.")
            return "15", 15

        return str(duration_minutes), duration_minutes

    def get_expiry_timestamp(self, duration_minutes: int | None) -> float:
        """Return the UNIX timestamp when the override should expire."""
        if(duration_minutes is None):
            return 0.0
        return time.time() + duration_minutes * 60

    def apply_override_mode(self, mode: str) -> None:
        """Apply the selected plant mode immediately to force a manual override."""
        if(mode == "Dispatching"):
            self.plant.dispatch()
        elif(mode == "Exporting All Solar"):
            self.plant.export_all_solar()
        elif(mode == "Exporting Excess Solar"):
            self.plant.export_excess_solar()
        elif(mode == "Self Consumption"):
            self.plant.self_consumption()
        elif(mode == "Grid Import"):
            self.plant.import_power()
        elif(mode == "Partial Grid Import"):
            self.plant.partial_grid_import()
        elif(mode == "Solar To Load"):
            self.plant.solar_to_load()
        else:
            raise Exception(f"Unsupported control mode override '{mode}'")

    def reset(self) -> None:
        """Clear any active override and reset HA selector state to disabled."""
        self.state = {
            "active": False,
            "mode": None,
            "expiry_timestamp": 0,
            "start_price": None,
            "duration_selection": None
        }
        self.ha_mqtt.control_mode_override_selector.set_state("Disabled", publish_command=True)

    def get_price_for_mode(self, mode: str, price_data: object) -> float:
        """Return the relevant current price benchmark for the requested mode."""
        import_price_modes = ["Grid Import"]

        if(mode in import_price_modes):
            return price_data.general_price

        return price_data.feedIn_price

    def run(self, price_data: object) -> bool:
        """Check whether an active override should continue, and apply it if needed."""
        requested_mode = self.ha_mqtt.control_mode_override_selector.state

        # Keep active override latched if selector state briefly drops to None.
        if(self.state["active"] and requested_mode is None):
            requested_mode = self.state["mode"]

        if(requested_mode is None or requested_mode == "Disabled"):
            if(self.state["active"]):
                logger.warning("Control mode override disabled by user.", extra=NO_BANNER)
                self.reset()
            return False

        duration_selection, duration_minutes = self.parse_override_duration_minutes()

        if(not self.state["active"] or self.state["mode"] != requested_mode): # Initalise the override
            current_price = self.get_price_for_mode(requested_mode, price_data)
            self.state = {
                "active": True,
                "mode": requested_mode,
                "expiry_timestamp": self.get_expiry_timestamp(duration_minutes),
                "start_price": current_price,
                "duration_selection": duration_selection
            }

            if(duration_minutes is None):
                logger.warning(f"Control mode override started: {requested_mode} until price changes.", extra=NO_BANNER)
            else:
                logger.warning(f"Control mode override started: {requested_mode} for {duration_minutes} minutes.", extra=NO_BANNER)

        elif(self.state["duration_selection"] != duration_selection): # If the override is in progress but the duration changes, update the duration and log the change. 
            self.state["duration_selection"] = duration_selection
            self.state["expiry_timestamp"] = self.get_expiry_timestamp(duration_minutes)

            if(duration_minutes is None):
                logger.warning(f"Control mode override updated: {requested_mode} now running until price changes.", extra=NO_BANNER)
            else:
                logger.warning(f"Control mode override updated: {requested_mode} timer reset to {duration_minutes} minutes.", extra=NO_BANNER)

        current_price = self.get_price_for_mode(self.state["mode"], price_data)

        if(self.ha_mqtt.control_mode_override_duration_selector.state == "Till Price Change" and current_price != self.state["start_price"]): # If the price trigger is selected and the price changes, end the override
            logger.warning(f"Control mode override ended due to price change from {self.state['start_price']} to {current_price} c/kWh.", extra=NO_BANNER)
            self.reset()
            return False

        if(self.state["expiry_timestamp"] > 0 and time.time() >= self.state["expiry_timestamp"]): # If the expiry timestamp is set and its expired, end the override. 
            logger.warning(f"Control mode override ended after requested duration in mode {self.state['mode']}.", extra=NO_BANNER)
            self.reset()
            return False

        self.apply_override_mode(self.state["mode"])
        return True
