import time
from mpc_logger import logger


class SinglePhaseDetector:
    """
    Works out whether an EV on a three phase charger only charges on one phase, by comparing the measured charge power
    to the power one phase would draw at the current limit (1.0 = one phase at full current, 3.0 = three phases).
    Three phases are assumed until single phase is confirmed. That's the safe way around, as the EV then draws less than planned.
    """
    MIN_RATIO = 0.6 # Below this the EV is limiting itself, so only a power too low for three phases is conclusive
    MIN_POWER_KW = 1.0 # Below this the EV is barely charging, so the reading isn't conclusive
    THREE_PHASE_MIN_CURRENT = 6.0 # Lowest current per phase an EV can be told to charge at (IEC 61851)
    MAX_RATIO = 1.4 # A single phase EV can't draw more than this, allowing for high grid voltage
    START_SETTLE_TIME = 30.0 # Seconds for the EV to ramp up after charging starts
    CURRENT_SETTLE_TIME = 20.0 # Seconds for the EV to follow a new current limit
    CONFIRM_TIME = 45.0 # Seconds the power must stay in the single phase range

    def __init__(self, name: str):
        self.name = name
        self.reset()

    def reset(self):
        """Forget the EV, e.g. when it's unplugged."""
        self.single_phase = False
        self.charging_stopped()

    def charging_stopped(self):
        """Keep the result, but measure again when charging restarts in case a quick swap to another EV was missed."""
        self.multi_phase_seen = False
        self.single_since = None
        self.last_current = None
        self.settled_at = None

    def update(self, power_kw: float, current: float, nominal_voltage: float):
        """Add a reading taken while the EV is charging."""
        now = time.time()
        if self.settled_at is None:
            self.settled_at = now + self.START_SETTLE_TIME
        elif current != self.last_current:
            self.settled_at = max(self.settled_at, now + self.CURRENT_SETTLE_TIME)
        self.last_current = current
        if now < self.settled_at or current <= 0 or nominal_voltage <= 0:
            return

        three_phase_min_kw = 3 * nominal_voltage * self.THREE_PHASE_MIN_CURRENT / 1000.0 * 0.95 # Margin for low grid voltage
        ratio = power_kw * 1000.0 / (nominal_voltage * current)
        if ratio > self.MAX_RATIO:
            if self.single_phase:
                logger.info(f"EV Charger '{self.name}': EV is drawing {power_kw:.2f} kW at {current:.0f}A, so it isn't single phase. Planning with three phases.")
            self.single_phase = False
            self.multi_phase_seen = True # Don't mistake a three phase EV slowing down when nearly full for a single phase EV
            self.single_since = None
        elif self.multi_phase_seen or power_kw < self.MIN_POWER_KW or (ratio < self.MIN_RATIO and power_kw >= three_phase_min_kw):
            self.single_since = None
        elif not self.single_phase:
            if self.single_since is None:
                self.single_since = now
            elif now - self.single_since >= self.CONFIRM_TIME:
                self.single_phase = True
                logger.info(f"EV Charger '{self.name}': Single phase EV detected ({power_kw:.2f} kW at {current:.0f}A). Planning with one phase until it's unplugged.")
