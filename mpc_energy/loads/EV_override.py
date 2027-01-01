import time
from mpc_logger import NO_BANNER, logger


class EVChargeOverride:
    """Manage a timed manual override of an EV charger, set from Home Assistant."""

    DISABLED = "Disabled"
    FULL_POWER = "Full Power"
    MIN_POWER = "Min Power"
    EXCESS_SOLAR = "Excess Solar"
    OFF = "Off"
    MODES = [DISABLED, FULL_POWER, MIN_POWER, EXCESS_SOLAR, OFF]

    UNTIL_UNPLUGGED = "Until Unplugged"
    DURATIONS = ["15", "30", "60", "120", "240", "360", "480", "720", UNTIL_UNPLUGGED]
    DEFAULT_DURATION = "60"

    def __init__(self, load_name: str, ha_mqtt: object) -> None:
        from ha_mqtt import CreateSelectInput

        self.load_name = load_name
        uid_name = load_name.lower().replace(" ", "_")
        self.mode_selector = CreateSelectInput(
            name=f"{load_name} Charge Override",
            unique_id=f"ev_charge_override_{uid_name}",
            options=self.MODES,
        )
        self.duration_selector = CreateSelectInput(
            name=f"{load_name} Charge Override Duration",
            unique_id=f"ev_charge_override_duration_{uid_name}",
            options=self.DURATIONS,
        )
        if self.duration_selector.state not in self.DURATIONS:
            self.duration_selector.set_state(self.DEFAULT_DURATION)

        self.changed = False # Set when the override starts, changes or ends, so the MPC can replan
        self.reset() # Don't resume an override from before a restart

    def reset(self) -> None:
        """Clear any active override and set the HA selector back to disabled."""
        self.active = False
        self.mode = None
        self.duration_selection = None
        self.expiry_timestamp = 0.0
        self.seen_plugged_in = False
        self.mode_selector.set_state(self.DISABLED, publish_command=True)

    def _end(self, reason: str) -> None:
        logger.warning(f"EV charge override for '{self.load_name}' ended: {reason}", extra=NO_BANNER)
        self.reset()
        self.changed = True

    def parse_duration_minutes(self) -> tuple[str, int | None]:
        """Return the selected duration label and minutes (None until the EV is unplugged)."""
        selected = self.duration_selector.state
        if selected == self.UNTIL_UNPLUGGED:
            return selected, None
        if selected not in self.DURATIONS:
            logger.warning(f"Invalid EV charge override duration '{selected}' for '{self.load_name}'. Falling back to {self.DEFAULT_DURATION} minutes.")
            selected = self.DEFAULT_DURATION
        return selected, int(selected)

    def remaining_seconds(self) -> float | None:
        """Seconds until the override expires, or None if it runs until the EV is unplugged."""
        if not self.active or self.expiry_timestamp <= 0:
            return None
        return max(self.expiry_timestamp - time.time(), 0.0)

    def update(self, car_plugged_in: bool) -> str | None:
        """Start, update or end the override from the HA selectors. Returns the active override mode, or None."""
        requested_mode = self.mode_selector.state

        # Keep an active override latched if the selector state briefly drops to None.
        if self.active and requested_mode is None:
            requested_mode = self.mode

        if requested_mode is None or requested_mode == self.DISABLED:
            if self.active:
                self._end("disabled by user.")
            return None

        duration_selection, duration_minutes = self.parse_duration_minutes()
        expiry_timestamp = time.time() + duration_minutes * 60 if duration_minutes is not None else 0.0
        duration_text = "until the EV is unplugged" if duration_minutes is None else f"for {duration_minutes} minutes"

        if not self.active or self.mode != requested_mode:
            self.active = True
            self.mode = requested_mode
            self.duration_selection = duration_selection
            self.expiry_timestamp = expiry_timestamp
            self.seen_plugged_in = False
            self.changed = True
            logger.warning(f"EV charge override for '{self.load_name}' started: {requested_mode} {duration_text}.", extra=NO_BANNER)

        elif self.duration_selection != duration_selection:
            self.duration_selection = duration_selection
            self.expiry_timestamp = expiry_timestamp
            self.changed = True
            logger.warning(f"EV charge override for '{self.load_name}' updated: {requested_mode} now running {duration_text}.", extra=NO_BANNER)

        if self.expiry_timestamp > 0 and time.time() >= self.expiry_timestamp:
            self._end(f"{self.mode} ran for the requested duration.")
            return None

        if car_plugged_in:
            self.seen_plugged_in = True
        elif self.seen_plugged_in:
            # The override may be started before the EV is plugged in, so only end it once a connected EV is unplugged.
            self._end("EV unplugged.")
            return None

        return self.mode

    def consume_changed(self) -> bool:
        """Return whether the override changed since the last call."""
        changed = self.changed
        self.changed = False
        return changed
