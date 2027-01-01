# Keeps each finished day's grid energy and cost in /data, as Home Assistant deletes its history (after 10 days by default)
# well before the end of most billing periods. The controller records it, and the Bill Forecast page reads it.
import bisect
import datetime
import json
import os
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

import const
from mpc_logger import logger

HISTORY_PATH = "/data/billing_history.json"
VERSION = 2 # Days saved by version 1 can have missing energy or the wrong prices, so they're recorded again
SLOT_MINUTES = 30
SLOTS_PER_DAY = 24 * 60 // SLOT_MINUTES
IMPORT_PRICE_ENTITY_ID = "sensor.mpc_energy_manager_device_general_price"
EXPORT_PRICE_ENTITY_ID = "sensor.mpc_energy_manager_device_feed_in_price"
# Includes the grid power, price and today's profit, so it changes every few minutes while energy is bought or sold
RUNNING_ENTITY_ID = "sensor.mpc_energy_manager_device_system_state"
PriceAt = Callable[[datetime.datetime], float] # Price (c/kWh) at a time

COVERAGE_TOLERANCE = datetime.timedelta(minutes=60) # A day is only recorded if its history starts within this of midnight
DAY_FINISHED_DELAY = datetime.timedelta(minutes=10) # Gives Home Assistant time to save the last readings of the day

STOPPED = object() # MPC Energy wasn't running for some of the day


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


def _has_reset(readings: list[Any], index: int, highest: float) -> bool:
    """
    Whether the drop at this reading is the sensor starting a new day, rather than briefly reading low. It can happen at any
    time, as some inverters' clocks are wrong or don't follow daylight saving.
    """
    if readings[index].state > max(highest * 0.1, 0.5):
        return False
    for previous, current in zip(readings[index:], readings[index + 1:]):
        if current.state >= highest * 0.98: # Back to where it was. Jumping there means it never reset.
            return current.state - previous.state < (highest - readings[index].state) / 2
    return True


def energy_increases(readings: list[Any], start: datetime.datetime) -> Iterator[tuple[datetime.datetime, float]]:
    """
    When a daily energy sensor went up, and by how much (kWh). Only counts energy above the highest reading since it last
    reset, so a sensor that briefly drops to 0 isn't counted twice.
    """
    highest = None
    last_time = start
    for index, reading in enumerate(readings):
        if highest is None or (reading.state < highest and _has_reset(readings, index, highest)):
            highest = reading.state
        elif reading.state > highest:
            hours = max((reading.time - last_time).total_seconds() / 3600, 5 / 60)
            if reading.state - highest > const.BILLING_MAX_GRID_KW * hours:
                continue
            yield reading.time, reading.state - highest
            highest = reading.state
        last_time = reading.time


def build_day(date: datetime.date, tz: datetime.tzinfo, import_kwh: list[Any], export_kwh: list[Any],
              import_price: list[Any], export_price: list[Any], tariff: tuple[PriceAt, PriceAt] | None = None) -> DayCosts | None:
    """
    Work out a day's costs from Home Assistant history (prices in c/kWh), or None if it doesn't cover the day. tariff is the
    import and export prices to use instead of the price history, if they're fixed.
    """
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
    if tariff:
        buy_at, sell_at = ((lambda when, price_at=price_at: price_at(when) / 100) for price_at in tariff)
    steps = range(0, SLOT_MINUTES, 5)
    slot_prices = [
        sum(buy_at(start + datetime.timedelta(minutes=slot * SLOT_MINUTES + step)) for step in steps) / len(steps)
        for slot in range(SLOTS_PER_DAY)
    ]
    return DayCosts(*totals(import_kwh, buy_at), *totals(export_kwh, sell_at), [round(p, 4) for p in slot_prices])


def tariff_applied(tariff: tuple[PriceAt, PriceAt], start: datetime.datetime, import_price: list[Any], export_price: list[Any]) -> bool:
    """
    Whether the day used these fixed prices, and not ones from before the user changed them or their retailer. The price
    sensors are rounded to a cent. Their first reading is left out, as it can be left over from before.
    """
    times = [start + datetime.timedelta(minutes=5 * step) for step in range(24 * 12)]
    for price_at, history in zip(tariff, (import_price, export_price)):
        expected = {round(price_at(when)) for when in times}
        if any(h.state is not None and round(h.state) not in expected for h in history[1:]):
            return False
    return True


def unpriced_kwh(readings: list[Any], running: list[Any], start: datetime.datetime) -> float:
    """Energy bought or sold while MPC Energy wasn't running, as its price sensors then stay at their last price."""
    times = [h.time for h in running if h.state not in (None, "unknown", "unavailable")]
    stale_after = datetime.timedelta(seconds=const.BILLING_PRICE_STALE_S)
    total = 0.0
    for when, kwh in energy_increases([h for h in readings if h.state is not None], start):
        latest = bisect.bisect_right(times, when) - 1
        if latest < 0 or when - times[latest] > stale_after:
            total += kwh
    return total


def _read(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_billing_history(path: str = HISTORY_PATH) -> tuple[dict[datetime.date, DayCosts], datetime.tzinfo | None]:
    """The recorded days, and Home Assistant's timezone (None if nothing has been saved yet)."""
    if not os.path.exists(path):
        return {}, None
    saved = _read(path)
    return {datetime.date.fromisoformat(date): DayCosts(**day) for date, day in saved["days"].items()}, ZoneInfo(saved["timezone"])


class BillingRecorder:
    """Records finished days from Home Assistant's history, including any from while MPC Energy wasn't running."""

    def __init__(self, ha, import_kwh_entity_id: str, export_kwh_entity_id: str, tariff: tuple[PriceAt, PriceAt] | None = None, path: str = HISTORY_PATH):
        """tariff is the import and export price at any time, for a retailer with fixed prices."""
        self.ha = ha
        self.tariff = tariff
        self.path = path
        self.entity_ids = (import_kwh_entity_id, export_kwh_entity_id, IMPORT_PRICE_ENTITY_ID, EXPORT_PRICE_ENTITY_ID)
        self.skipped: set[datetime.date] = set() # No full day of history. Checked again after a restart.
        self.paused_until = 0.0
        self.retry_at: dict[datetime.date, float] = {}
        self.days: dict[datetime.date, DayCosts] = {}
        self.outdated: set[datetime.date] = set() # Saved by an older version and not recorded again yet
        try:
            self.days, _ = load_billing_history(path)
            if self.days and _read(path).get("version", 1) < VERSION:
                self.outdated = set(self.days)
        except Exception as e:
            self.days = {}
            logger.warning(f"Couldn't read the saved billing history, so it's being rebuilt from Home Assistant's history. The old file was kept as '{path}.bad'. Error: {e}")
            try:
                os.replace(path, f"{path}.bad")
            except OSError:
                pass

    def next_day(self, now: datetime.datetime) -> datetime.date | None:
        """The oldest day still to record, as Home Assistant deletes the oldest history first."""
        last = (now - DAY_FINISHED_DELAY).date() - datetime.timedelta(days=1)
        recent = {last - datetime.timedelta(days=days_ago) for days_ago in range(const.BILLING_BACKFILL_DAYS)}
        for date in sorted((recent - self.days.keys() - self.skipped) | self.outdated):
            if time.time() >= self.retry_at.get(date, 0):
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
            outdated = date in self.outdated
            if day is None:
                self.skipped.add(date)
                if not outdated:
                    return
                self.outdated.discard(date) # Home Assistant no longer has the whole day, so keep what was saved
            elif day is STOPPED:
                self.skipped.add(date)
                self.outdated.discard(date)
                if self.days.pop(date, None) is None:
                    return
            else:
                self.days[date] = day
                self.outdated.discard(date)
                logger.debug(f"Recorded the grid costs for {date}: ${day.net_cost:.2f}")
            self._save()
        except Exception as e:
            self.paused_until = time.time() + const.BILLING_RETRY_S
            if date is not None:
                self.retry_at[date] = time.time() + const.BILLING_RETRY_DAY_S
            logger.warning(f"Couldn't record the grid costs for {date} for the bill forecast. It'll be tried again later. Error: {e}")

    def _fetch_day(self, date: datetime.date) -> DayCosts | object | None:
        """None if Home Assistant doesn't have the whole day, or STOPPED if MPC Energy wasn't running to record the prices."""
        tz = self.ha.local_tz
        start = datetime.datetime.combine(date, datetime.time.min, tzinfo=tz)
        end = datetime.datetime.combine(date + datetime.timedelta(days=1), datetime.time.min, tzinfo=tz)
        histories = []
        for entity_id in self.entity_ids:
            history = self.ha.get_history(entity_id, start_time=start, end_time=end, warn_if_empty=False)
            if not history:
                return None
            histories.append(history)
        import_kwh, export_kwh, import_price, export_price = histories

        tariff = self.tariff if self.tariff and tariff_applied(self.tariff, start, import_price, export_price) else None
        day = build_day(date, tz, *histories, tariff=tariff)
        if day is not None and tariff is None:
            running = self.ha.get_history(RUNNING_ENTITY_ID, start_time=start, end_time=end, type=str, warn_if_empty=False)
            if running: # Otherwise it's left out of Home Assistant's history, so there's no way to tell
                unpriced = sum(unpriced_kwh(readings, running, start) for readings in (import_kwh, export_kwh))
                if unpriced > const.BILLING_MAX_UNPRICED_KWH:
                    logger.info(f"The grid costs for {date} weren't recorded, as MPC Energy wasn't running for {unpriced:.1f} kWh of it. The bill forecast will estimate the day instead.")
                    return STOPPED
        return day

    def _save(self) -> None:
        """Written to another file first, so the dashboard never reads half a file."""
        oldest = max(self.days, default=datetime.date.min + datetime.timedelta(days=const.BILLING_HISTORY_KEEP_DAYS)) - datetime.timedelta(days=const.BILLING_HISTORY_KEEP_DAYS)
        self.days = {date: day for date, day in sorted(self.days.items()) if date >= oldest}
        temp_path = f"{self.path}.tmp"
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump({"version": 1 if self.outdated else VERSION, "timezone": str(self.ha.local_tz), "days": {date.isoformat(): asdict(day) for date, day in self.days.items()}}, f)
        os.replace(temp_path, self.path)
