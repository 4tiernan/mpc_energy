import datetime
import time
import numpy as np
from mpc_logger import logger
import data_helpers


class PlugInForecast:
    """
    Forecasts when an EV will be plugged in from the charger's plugged in history.
    Charging patterns usually repeat weekly, so history is averaged for each 5 minute slot of each day of the week.
    """
    BIN_MINUTES = 5
    SLOTS_PER_DAY = 24 * 60 // BIN_MINUTES
    WEEK_OPTIONS = [2, 4, 6, 8]
    DEFAULT_WEEKS = 4
    MIN_DAYS_OF_HISTORY = 7 # Need at least a week to see each day of the week
    UPDATE_INTERVAL_SECONDS = 24 * 3600

    def __init__(self, name: str, ha, charger, weeks: int, local_tz) -> None:
        self.name = name
        self.ha = ha
        self.charger = charger
        self.weeks = weeks if weeks in self.WEEK_OPTIONS else self.DEFAULT_WEEKS
        self.local_tz = local_tz

        self.profile = None # [weekday, slot] -> fraction of time plugged in
        self.last_update_timestamp = 0.0

    def get_profile(self) -> np.ndarray | None:
        """The weekly plugged in profile, rebuilt from history once a day. None if there isn't enough history."""
        if time.time() - self.last_update_timestamp < self.UPDATE_INTERVAL_SECONDS:
            return self.profile
        self.last_update_timestamp = time.time() # Don't retry a failed build every MPC run

        entity_id = self.charger.plugged_in_history_entity_id() if self.charger else ""
        if not entity_id:
            logger.warning(f"EV '{self.name}' plugged in forecasting needs a plugged in entity. Using the current plugged in state only.")
            self.profile = None
            return None

        end = data_helpers.round_minutes(datetime.datetime.now(self.local_tz), self.BIN_MINUTES)
        start = end - datetime.timedelta(weeks=self.weeks)
        history = self.ha.get_history(entity_id, start_time=start, end_time=end, type=str)
        if not history:
            logger.warning(f"EV '{self.name}' plugged in forecasting found no history for '{entity_id}'. Using the current plugged in state only.")
            self.profile = None
            return None

        bins = data_helpers.bin_data(history, self.BIN_MINUTES, start, end, string_state=True)
        plugged_sum = np.zeros((7, self.SLOTS_PER_DAY))
        sample_count = np.zeros((7, self.SLOTS_PER_DAY))
        for b in bins:
            plugged = self.charger.state_means_plugged_in(b.avg_state)
            if plugged is None:
                continue # No data (before the history starts, or the entity was unavailable)
            slot = (b.time.hour * 60 + b.time.minute) // self.BIN_MINUTES
            plugged_sum[b.time.weekday(), slot] += plugged
            sample_count[b.time.weekday(), slot] += 1

        days_of_history = sample_count.sum() / self.SLOTS_PER_DAY
        if days_of_history < self.MIN_DAYS_OF_HISTORY:
            logger.warning(f"EV '{self.name}' plugged in forecasting has only {days_of_history:.1f} days of history for '{entity_id}' (needs {self.MIN_DAYS_OF_HISTORY}). Using the current plugged in state only.")
            self.profile = None
            return None

        # Slots without data for a day of the week use the average for that time across all days
        any_day_fraction = np.divide(plugged_sum.sum(axis=0), sample_count.sum(axis=0), out=np.zeros(self.SLOTS_PER_DAY), where=sample_count.sum(axis=0) > 0)
        profile = np.divide(plugged_sum, sample_count, out=np.tile(any_day_fraction, (7, 1)), where=sample_count > 0)

        if days_of_history < self.weeks * 7 - 1:
            logger.info(f"EV '{self.name}' plugged in forecast built from {days_of_history:.1f} days of history ({self.weeks} weeks requested). Home Assistant may not keep history for that long (see the recorder's purge_keep_days).")
        logger.debug(f"EV '{self.name}' plugged in forecast updated from {days_of_history:.1f} days of history. Plugged in {profile.mean() * 100:.0f}% of the time on average.")

        self.profile = profile
        return profile

    def fraction_plugged_in(self, time_index) -> np.ndarray | None:
        """Fraction of past weeks the EV was plugged in at each time, or None if there's no forecast."""
        profile = self.get_profile()
        if profile is None:
            return None
        return np.array([
            profile[t.weekday(), (t.hour * 60 + t.minute) // self.BIN_MINUTES] for t in time_index
        ], dtype=float)
