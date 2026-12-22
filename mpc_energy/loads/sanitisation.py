# Keeps a hot water tank sanitised by making sure it reaches a set temperature at least once a week. Times are in seconds since the epoch.
import numpy as np

MIN_SANITISE_TEMP = 65.0 # °C
INTERVAL_SECONDS = 7 * 24 * 3600
MARGIN_SECONDS = 12 * 3600 # Plan to finish this long before it's due, as plans don't always go to plan
EARLY_SECONDS = 60 * 3600 # How long before it's due heating for it can start, which leaves 2 days to pick the cheapest time from
UNKNOWN_DUE_SECONDS = 36 * 3600 # When it's due if the tank isn't known to have reached the temperature
RETRY_AFTER_SECONDS = 24 * 3600 # How long to wait before trying again if the tank didn't reach the temperature
CONFIRM_SECONDS = 300 # The temperature has to hold (within CONFIRM_DROP) for this long, so a sensor glitch doesn't count
CONFIRM_DROP = 1.0


class SanitisationTracker:
    """Tracks when the tank last reached the sanitisation temperature, and when it has to again."""

    def __init__(self, temp: float, now: float):
        self.temp = temp
        self.last_reached: float | None = None
        self._hot_since: float | None = None
        self._unknown_due = now + UNKNOWN_DUE_SECONDS
        self._retry_from = 0.0

    def add_reading(self, temp: float, when: float) -> None:
        """Add a temperature reading. Readings hold until the next one."""
        if self._hot_since is not None and when - self._hot_since >= CONFIRM_SECONDS:
            self.last_reached = when
        if self._hot_since is None:
            if temp >= self.temp:
                self._hot_since = when
        elif temp < self.temp - CONFIRM_DROP:
            self._hot_since = None

    def window(self) -> tuple[float, float]:
        """When heating to the temperature can start, and when it should have been reached by."""
        due = self._unknown_due if self.last_reached is None else self.last_reached + INTERVAL_SECONDS
        start, end = due - EARLY_SECONDS, due - MARGIN_SECONDS
        if self._retry_from > start:
            return self._retry_from, max(end, self._retry_from + RETRY_AFTER_SECONDS)
        return start, end

    def retry_later(self, now: float) -> None:
        self._retry_from = now + RETRY_AFTER_SECONDS


def choose_sanitise_slot(energy_now: float, capacity: float, target: float, net_loss_kw: np.ndarray, heat_kw: float, price: np.ndarray,
                         dt: float, latest_slot: int, earliest_slot: int = 0) -> tuple[int, int]:
    """
    Pick the cheapest time to have the tank at the target energy (kWh), no later than latest_slot and without heating for it before
    earliest_slot. Without an earliest time, a tank that was only just sanitised would be kept hot, as that's always cheap.
    net_loss_kw: forecast usage and losses less solar gains. Sunny days need less heating, so they cost less.
    Returns the slot to reach it by, and how many slots of full power heating that needs beforehand. (0, 0) if
    it doesn't have to happen within the forecast.
    """
    n = len(price)
    energy = np.empty(n + 1) # Without heating
    energy[0] = energy_now
    floor = min(energy_now, 0.0) # The plan heats the tank to stop it cooling below its min temperature (0 kWh)
    for i in range(n):
        energy[i + 1] = min(max(energy[i] - net_loss_kw[i] * dt, floor), capacity)

    slots = np.arange(n + 1)
    deficit = np.maximum(target - energy, 0.0)
    heating_slots = np.ceil(deficit / max(heat_kw * dt, 1e-6) - 1e-6).astype(int)

    # Solar gets it there on its own
    reached = np.flatnonzero((energy[1:] >= target) & (energy[:-1] < target)) + 1
    if len(reached) and reached[0] <= latest_slot:
        return int(reached[0]), 0

    if earliest_slot >= n:
        return 0, 0
    possible = (slots - heating_slots >= max(earliest_slot, 0)) & (slots > 0)
    if not possible.any():
        return (0, 0) if earliest_slot > 0 else (n, n)
    allowed = possible & (slots <= latest_slot)
    if not allowed.any(): # Due, so as soon as possible
        slot = int(np.argmax(possible))
        return slot, int(heating_slots[slot])

    total = np.concatenate([[0.0], np.cumsum(price)])
    cost = np.full(n + 1, np.inf)
    cost[allowed] = total[slots[allowed]] - total[slots[allowed] - heating_slots[allowed]]
    cheapest = cost.min()
    slot = int(np.argmax(cost <= cheapest + 0.02 * abs(cheapest) + 1e-9)) # The earliest of the best
    return slot, int(heating_slots[slot])
