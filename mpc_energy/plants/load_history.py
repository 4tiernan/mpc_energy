# Household load history by day, and the time of day / day of the week profiles built from it.
# Used by the plant's load forecast and the Load Energy dashboard page.
import datetime
import time
from dataclasses import dataclass, field

import numpy as np

import data_helpers
from mpc_logger import logger

BIN_MINUTES = 5
BINS_PER_DAY = 24 * 60 // BIN_MINUTES
COVERAGE_TOLERANCE = datetime.timedelta(minutes=60) # A day counts if its history starts and ends within this of midnight
DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
PROGRESS_LOG_MIN_DAYS = 3 # Log progress when fetching more days than this (startup), not for the daily one day update
PROGRESS_LOG_EVERY_DAYS = 4


def _progress_bar(done: int, total: int, width: int = 20) -> str:
    filled = round(width * done / total) if total else width
    return "[" + "#" * filled + "-" * (width - filled) + "]"


@dataclass
class DayLoad:
    """One full day of load history in 5 minute bins (kW)."""
    date: datetime.date
    total: np.ndarray # Whole household load
    optional: dict[str, np.ndarray] = field(default_factory=dict) # Optional loads debiased from the load forecast, by name

    @property
    def base(self) -> np.ndarray:
        """Household load without the debiased optional loads, which is what the load forecast uses."""
        optional_total = sum(self.optional.values()) if self.optional else 0.0
        return np.maximum(self.total - optional_total, 0.0)

    @staticmethod
    def energy_kwh(power_kw: np.ndarray) -> float:
        return float(np.sum(power_kw) * BIN_MINUTES / 60)


class LoadHistory:
    """Fetches the household load history one day at a time and keeps finished days, so later updates only fetch new days."""

    def __init__(self, ha, load_power_entity_id: str, local_tz, optional_loads=None, power_scale_factor: float = 1.0):
        self.ha = ha
        self.load_power_entity_id = load_power_entity_id
        self.local_tz = local_tz
        self.optional_loads = optional_loads or []
        self.power_scale_factor = power_scale_factor
        self._days: dict[datetime.date, DayLoad | None] = {} # None: checked and no full day of history
        self._no_history_dates: set[datetime.date] = set() # Days Home Assistant had no history for at all
        self.history_warning_logged = False

    def get_days(self, days_ago: int, progress=None) -> list[DayLoad]:
        """
        Full days of load history from the last `days_ago` days (yesterday back), oldest first.
        progress: optional callback(days fetched, days to fetch), e.g. for a dashboard progress bar.
        """
        today = datetime.datetime.now(self.local_tz).date()
        dates = [today - datetime.timedelta(days=d) for d in range(days_ago, 0, -1)]
        to_fetch = [date for date in dates if date not in self._days]

        show_progress = len(to_fetch) > PROGRESS_LOG_MIN_DAYS
        if show_progress:
            logger.info(f"Fetching {len(to_fetch)} days of load history from Home Assistant for the load forecast. This can take a few minutes on first start; later updates only fetch new days.")
        started = time.time()
        for i, date in enumerate(to_fetch, start=1):
            try:
                self._days[date] = self._fetch_day(date)
            except Exception as e:
                logger.warning(f"Failed to get the load history for {date}, skipping it. Error: {e}") # Not cached, so it's tried again next time
            if progress is not None:
                progress(i, len(to_fetch))
            if show_progress and (i % PROGRESS_LOG_EVERY_DAYS == 0 or i == len(to_fetch)):
                logger.info(f"Load history: {_progress_bar(i, len(to_fetch))} {i}/{len(to_fetch)} days ({time.time() - started:.0f} s)")

        days = [self._days[date] for date in dates if self._days.get(date) is not None]
        if show_progress:
            logger.info(f"Load history fetched: {len(days)} full days found in the last {days_ago} days.")

        # One warning for the days Home Assistant has no history for, rather than one per day
        missing = [date for date in dates if date in self._no_history_dates]
        if missing and not self.history_warning_logged:
            with_history = [date for date in dates if date not in self._no_history_dates]
            since = f" (since {with_history[0].isoformat()})" if with_history else ""
            logger.warning(
                f"Home Assistant only has load history for {len(with_history)} of the last {days_ago} days{since} for "
                f"'{self.load_power_entity_id}'. The load forecast works with less, but is most accurate with {days_ago} days: "
                f"if the sensor isn't new, increase the recorder's purge_keep_days."
            )
            self.history_warning_logged = True
        return days

    def _fetch_day(self, date: datetime.date) -> DayLoad | None:
        start = datetime.datetime.combine(date, datetime.time.min, tzinfo=self.local_tz)
        next_midnight = datetime.datetime.combine(date + datetime.timedelta(days=1), datetime.time.min, tzinfo=self.local_tz)
        last_bin = datetime.datetime.combine(date, datetime.time(23, 60 - BIN_MINUTES), tzinfo=self.local_tz)

        history = self.ha.get_history(self.load_power_entity_id, start_time=start, end_time=next_midnight, warn_if_empty=False) # get_days sums up missing days
        valid = [h for h in history if h.state is not None]
        if not valid:
            self._no_history_dates.add(date)
            return None
        if valid[0].time > start + COVERAGE_TOLERANCE or valid[-1].time < next_midnight - COVERAGE_TOLERANCE:
            logger.debug(f"Load history for {date} only covers {valid[0].time.time()} to {valid[-1].time.time()}, skipping the day.")
            return None

        if self.power_scale_factor != 1.0:
            for h in history:
                try:
                    h.state = float(h.state) * self.power_scale_factor
                except (TypeError, ValueError):
                    pass

        binned = data_helpers.bin_data(history, BIN_MINUTES, start, last_bin)[:BINS_PER_DAY]
        if len(binned) < BINS_PER_DAY:
            return None # e.g. a daylight saving change
        total = np.array([b.avg_state if b.avg_state is not None else np.nan for b in binned], dtype=float)
        if np.isnan(total).all():
            return None
        total = np.nan_to_num(np.maximum(total, 0.0))

        optional = {}
        for load in self.optional_loads:
            if not getattr(load, "debias_load", False):
                continue
            try:
                opt_history = load.get_historical_power(start=start, end=last_bin, bin_period=BIN_MINUTES)
            except Exception as e:
                logger.warning(f"Failed to get the power history of optional load '{load.name}' for {date}. Error: {e}")
                opt_history = None
            if opt_history:
                values = np.array([b.avg_state or 0.0 for b in opt_history[:BINS_PER_DAY]], dtype=float)
                optional[load.name] = np.pad(values, (0, BINS_PER_DAY - len(values)))

        return DayLoad(date=date, total=total, optional=optional)


@dataclass
class LoadProfiles:
    """Average base load (kW) for each 5 minute slot of the day, over all days and for each day of the week."""
    all_days: np.ndarray # [slot]
    weekday: np.ndarray # [weekday, slot], Monday first
    weekday_counts: np.ndarray # Days of history behind each day of the week

    def daily_energy_kwh(self) -> float:
        return DayLoad.energy_kwh(self.all_days)

    def weekday_energy_kwh(self) -> list[float]:
        return [DayLoad.energy_kwh(day) for day in self.weekday]


def build_load_profiles(days: list[DayLoad], weekday_prior_days: float) -> LoadProfiles | None:
    """
    Build the average base load profiles from full days of history. Each day of the week is blended with
    `weekday_prior_days` days of the all-days average, so a day of the week with little history (or one unusual day)
    doesn't dominate, the same way the EV forecast steadies its day of the week profiles.
    """
    if not days:
        return None
    base = np.array([day.base for day in days])
    all_days = base.mean(axis=0)

    weekday = np.zeros((7, BINS_PER_DAY))
    counts = np.zeros(7)
    for w in range(7):
        same_weekday = [day.base for day in days if day.date.weekday() == w]
        counts[w] = len(same_weekday)
        if not same_weekday:
            weekday[w] = all_days
            continue
        weekday[w] = (np.sum(same_weekday, axis=0) + weekday_prior_days * all_days) / (len(same_weekday) + weekday_prior_days)

    return LoadProfiles(all_days=all_days, weekday=weekday, weekday_counts=counts)
