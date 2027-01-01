# Keeps each finished day's grid energy and cost in /data, as Home Assistant deletes its history (after 10 days by default)
# well before the end of most billing periods. The controller records it, and the Bill Forecast page reads it.
import bisect
import datetime
import json
import os
import time
from dataclasses import asdict, dataclass
from typing import Any, Iterator
from zoneinfo import ZoneInfo

import const
from mpc_logger import logger

HISTORY_PATH = "/data/billing_history.json"
SLOT_MINUTES = 30
SLOTS_PER_DAY = 24 * 60 // SLOT_MINUTES
IMPORT_PRICE_ENTITY_ID = "sensor.mpc_energy_manager_device_general_price"
EXPORT_PRICE_ENTITY_ID = "sensor.mpc_energy_manager_device_feed_in_price"

COVERAGE_TOLERANCE = datetime.timedelta(minutes=60) # A day is only recorded if its history starts within this of midnight
RESET_WINDOW = datetime.timedelta(minutes=60) # The daily energy sensors can reset up to this long after midnight
MAX_GRID_KW = 100 # An energy reading that needs more power than this is a sensor glitch
DAY_FINISHED_DELAY = datetime.timedelta(minutes=10) # Gives Home Assistant time to save the last readings of the day
RETRY_S = 30 * 60 # Wait this long after a failure before trying another day
RETRY_DAY_S = 6 * 60 * 60 # And this long before trying the day that failed, so it can't hold up the others


@dataclass
class DayCosts:
    """One day's grid energy (kWh), cost ($) and import price ($/kWh), in half hours from midnight."""
    import_kwh: list[float]
    import_cost: list[float]
    export_kwh: list[float]
    export_credit: list[float]
    import_price: list[float]

    @property
    def net_cost(self) -> float:
        """Negative if more was earned than spent."""
        return sum(self.import_cost) - sum(self.export_credit)


def energy_increases(readings: list[Any], start: datetime.datetime) -> Iterator[tuple[datetime.datetime, float]]:
    """
    When a daily energy sensor went up, and by how much (kWh). Only counts energy above the day's highest reading, so a
    sensor that briefly drops to 0 isn't counted twice.
    """
    highest = None
    last_time = start
    for reading in readings:
        if highest is None or (reading.state < highest and reading.time - start <= RESET_WINDOW): # Still yesterday's total until it resets
            highest = reading.state
        elif reading.state > highest:
            hours = max((reading.time - last_time).total_seconds() / 3600, 5 / 60)
            if reading.state - highest > MAX_GRID_KW * hours:
                continue
            yield reading.time, reading.state - highest
            highest = reading.state
        last_time = reading.time


def build_day(date: datetime.date, tz: datetime.tzinfo, import_kwh: list[Any], export_kwh: list[Any],
              import_price: list[Any], export_price: list[Any]) -> DayCosts | None:
    """Work out a day's costs from Home Assistant history (prices in c/kWh), or None if it doesn't cover the day."""
    start = datetime.datetime.combine(date, datetime.time.min, tzinfo=tz)
    end = datetime.datetime.combine(date + datetime.timedelta(days=1), datetime.time.min, tzinfo=tz)

    def clean(history: list[Any]) -> list[Any] | None:
        readings = [h for h in history if h.state is not None and h.time < end]
        return readings if readings and readings[0].time <= start + COVERAGE_TOLERANCE else None

    histories = [clean(history) for history in (import_kwh, export_kwh, import_price, export_price)]
    if any(history is None for history in histories):
        return None
    import_kwh, export_kwh, import_price, export_price = histories

    def price_lookup(history: list[Any]):
        times = [h.time for h in history]
        return lambda when: history[max(bisect.bisect_right(times, when) - 1, 0)].state / 100 # $/kWh

    def totals(readings: list[Any], price_at) -> tuple[list[float], list[float]]:
        energy, value = [0.0] * SLOTS_PER_DAY, [0.0] * SLOTS_PER_DAY
        for when, kwh in energy_increases(readings, start):
            slot = (when.hour * 60 + when.minute) // SLOT_MINUTES
            energy[slot] += kwh
            value[slot] += kwh * price_at(when)
        return [round(v, 3) for v in energy], [round(v, 4) for v in value]

    buy_at, sell_at = price_lookup(import_price), price_lookup(export_price)
    steps = range(0, SLOT_MINUTES, 5)
    slot_prices = [
        sum(buy_at(start + datetime.timedelta(minutes=slot * SLOT_MINUTES + step)) for step in steps) / len(steps)
        for slot in range(SLOTS_PER_DAY)
    ]
    return DayCosts(*totals(import_kwh, buy_at), *totals(export_kwh, sell_at), [round(p, 4) for p in slot_prices])


def load_billing_history(path: str = HISTORY_PATH) -> tuple[dict[datetime.date, DayCosts], datetime.tzinfo | None]:
    """The recorded days, and Home Assistant's timezone (None if nothing has been saved yet)."""
    if not os.path.exists(path):
        return {}, None
    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    return {datetime.date.fromisoformat(date): DayCosts(**day) for date, day in saved["days"].items()}, ZoneInfo(saved["timezone"])


class BillingRecorder:
    """Records finished days from Home Assistant's history, including any from while MPC Energy wasn't running."""

    def __init__(self, ha, import_kwh_entity_id: str, export_kwh_entity_id: str, path: str = HISTORY_PATH):
        self.ha = ha
        self.path = path
        self.entity_ids = (import_kwh_entity_id, export_kwh_entity_id, IMPORT_PRICE_ENTITY_ID, EXPORT_PRICE_ENTITY_ID)
        self.skipped: set[datetime.date] = set() # No full day of history. Checked again after a restart.
        self.paused_until = 0.0
        self.retry_at: dict[datetime.date, float] = {}
        self.days: dict[datetime.date, DayCosts] = {}
        try:
            self.days, _ = load_billing_history(path)
        except Exception as e:
            logger.warning(f"Couldn't read the saved billing history, so it's being rebuilt from Home Assistant's history. The old file was kept as '{path}.bad'. Error: {e}")
            try:
                os.replace(path, f"{path}.bad")
            except OSError:
                pass

    def next_day(self, now: datetime.datetime) -> datetime.date | None:
        """The oldest day still to record, as Home Assistant deletes the oldest history first."""
        last = (now - DAY_FINISHED_DELAY).date() - datetime.timedelta(days=1)
        for days_ago in range(const.BILLING_BACKFILL_DAYS - 1, -1, -1):
            date = last - datetime.timedelta(days=days_ago)
            if date not in self.days and date not in self.skipped and time.time() >= self.retry_at.get(date, 0):
                return date
        return None

    def run_pending(self) -> None:
        """
        Record one day, if there's one to do. Only does one so the controller isn't held up. Never raises, as an error
        in the main loop puts the plant into self consumption.
        """
        if time.time() < self.paused_until:
            return
        date = None
        try:
            date = self.next_day(datetime.datetime.now(self.ha.local_tz))
            if date is None:
                return
            day = self._fetch_day(date)
            if day is None:
                self.skipped.add(date)
                return
            self.days[date] = day
            self._save()
            logger.debug(f"Recorded the grid costs for {date}: ${day.net_cost:.2f}")
        except Exception as e:
            self.paused_until = time.time() + RETRY_S
            if date is not None:
                self.days.pop(date, None)
                self.retry_at[date] = time.time() + RETRY_DAY_S
            logger.warning(f"Couldn't record the grid costs for {date} for the bill forecast. It'll be tried again later. Error: {e}")

    def _fetch_day(self, date: datetime.date) -> DayCosts | None:
        tz = self.ha.local_tz
        start = datetime.datetime.combine(date, datetime.time.min, tzinfo=tz)
        end = datetime.datetime.combine(date + datetime.timedelta(days=1), datetime.time.min, tzinfo=tz)
        histories = []
        for entity_id in self.entity_ids:
            history = self.ha.get_history(entity_id, start_time=start, end_time=end, warn_if_empty=False)
            if not history:
                return None
            histories.append(history)
        return build_day(date, tz, *histories)

    def _save(self) -> None:
        """Written to another file first, so the dashboard never reads half a file."""
        oldest = max(self.days) - datetime.timedelta(days=const.BILLING_HISTORY_KEEP_DAYS)
        self.days = {date: day for date, day in sorted(self.days.items()) if date >= oldest}
        temp_path = f"{self.path}.tmp"
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump({"timezone": str(self.ha.local_tz), "days": {date.isoformat(): asdict(day) for date, day in self.days.items()}}, f)
        os.replace(temp_path, self.path)
