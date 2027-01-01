# MPC Energy's own copy of the Home Assistant history its forecasts use, in 5 minute steps. History is read from the database first, and
# only what's missing is requested from Home Assistant. This makes restarts quick, and keeps history for longer than Home Assistant does.
#
# The database is only a cache: if it can't be used, everything still works by asking Home Assistant.
import datetime
import math
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

import const
import data_helpers
from mpc_logger import logger

DATABASE_PATH = "/data/entity_history.db"
SCHEMA_VERSION = 1
SLOT_SECONDS = 5 * 60 # Slots are numbered from the Unix epoch, so they don't depend on the timezone
SLOTS_PER_DAY = 24 * 60 * 60 // SLOT_SECONDS


@dataclass(slots=True)
class Slot:
    """An entity's readings over 5 minutes, as reported by Home Assistant. Units and signs are converted when reading it."""
    mean: float | None = None # Average of the numeric readings
    count: int = 0 # Numeric readings
    unavailable: int = 0 # Other readings, e.g. unavailable or text
    last: str | None = None # Last reading of any kind. None if there weren't any, so the previous one still holds.
    last_value: float | None = None # Last numeric reading
    checked: int | None = None # When Home Assistant had no history at all for this time (Unix time), otherwise None

    @property
    def is_gap(self) -> bool:
        return self.checked is not None


@dataclass
class BinnedHistory:
    """An entity's history in 5 minute bins, like data_helpers.bin_data returns."""
    bins: list[data_helpers.BinnedStateClass] = field(default_factory=list)
    first_reading_time: datetime.datetime | None = None # To the nearest 5 minutes. None if there are no readings.
    first_valid_time: datetime.datetime | None = None # The same, but only for numeric readings
    last_valid_time: datetime.datetime | None = None


def to_slot(when: datetime.datetime) -> int:
    return int(when.timestamp() // SLOT_SECONDS)


def from_slot(slot: int, tz: datetime.tzinfo | None) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(slot * SLOT_SECONDS, tz or datetime.timezone.utc)


def _number(state: Any) -> float | None:
    try:
        value = float(state)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _fetch(ha, entity_id: str, start_slot: int, end_slot: int, tz, held_state: str | None = None) -> dict[int, Slot]:
    """
    Get an entity's history from Home Assistant, as every slot from start_slot up to (not including) end_slot.
    held_state: the last reading before start_slot, if it's known. Home Assistant repeats it as the first reading.
    """
    start_time = from_slot(start_slot, tz)
    readings = ha.get_history(entity_id, start_time=start_time, end_time=from_slot(end_slot, tz), type=str, warn_if_empty=False)
    if not readings:
        return {slot: Slot(checked=int(time.time())) for slot in range(start_slot, end_slot)}
    if held_state is not None and readings[0].time == start_time and str(readings[0].state) == held_state:
        readings = readings[1:]

    slots = {slot: Slot() for slot in range(start_slot, end_slot)}
    totals: dict[int, float] = {}
    for reading in readings:
        slot_number = to_slot(reading.time)
        slot = slots.get(slot_number)
        if slot is None:
            continue
        slot.last = str(reading.state)
        value = _number(reading.state)
        if value is None:
            slot.unavailable += 1
        else:
            slot.count += 1
            slot.last_value = value
            totals[slot_number] = totals.get(slot_number, 0.0) + value
    for slot_number, total in totals.items():
        slots[slot_number].mean = total / slots[slot_number].count
    return slots


class EntityHistoryStore:
    """
    The SQLite database. Used by the controller and dashboard processes, and safe to use from several threads.
    Database problems are logged and never raised.
    """

    def __init__(self, path: str = DATABASE_PATH, can_replace: bool = False):
        self.path = path
        self.can_replace = can_replace # Whether to start again if the database is damaged. Only the controller does, so they can't both.
        self._lock = threading.RLock()
        self._connection: sqlite3.Connection | None = None
        self._entity_keys: dict[str, int] = {}
        self._disabled_until = 0.0
        self._problem_logged = False

    @property
    def available(self) -> bool:
        return time.time() >= self._disabled_until

    # --- Database ---
    def _connect(self) -> sqlite3.Connection:
        if self._connection is None:
            if not os.path.isdir(os.path.dirname(self.path) or "."):
                raise sqlite3.OperationalError(f"'{os.path.dirname(self.path)}' doesn't exist")
            connection = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
            try:
                connection.execute("PRAGMA journal_mode=WAL") # Lets one process read while the other writes
                connection.execute("PRAGMA synchronous=NORMAL")
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, SCHEMA_VERSION):
                    raise sqlite3.DatabaseError(f"unknown database version {version}")
                with connection:
                    connection.execute("CREATE TABLE IF NOT EXISTS entities (id INTEGER PRIMARY KEY, entity_id TEXT UNIQUE NOT NULL)")
                    connection.execute(
                        "CREATE TABLE IF NOT EXISTS slots (entity INTEGER, slot INTEGER, mean REAL, count INTEGER, unavailable INTEGER, "
                        "last TEXT, last_value REAL, checked INTEGER, PRIMARY KEY (entity, slot)) WITHOUT ROWID")
                    connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            except Exception:
                connection.close()
                raise
            self._connection = connection
        return self._connection

    def _run(self, action: Callable[[sqlite3.Connection], Any], default: Any = None) -> Any:
        """Run a database action, returning the default if the database can't be used."""
        if not self.available:
            return default
        with self._lock:
            try:
                return action(self._connect())
            except (sqlite3.Error, OSError) as e:
                self._disabled_until = time.time() + const.HISTORY_DB_RETRY_S
                if not self._problem_logged:
                    self._problem_logged = True
                    logger.warning(f"Couldn't use the saved entity history, so history is being read from Home Assistant instead. This is slower. Error: {e}")
                self._close()
                if self.can_replace and isinstance(e, sqlite3.DatabaseError) and not isinstance(e, sqlite3.OperationalError):
                    self._replace()
                return default

    def _close(self) -> None:
        if self._connection is not None:
            try:
                self._connection.close()
            except sqlite3.Error:
                pass
        self._connection = None
        self._entity_keys = {}

    def _replace(self) -> None:
        """Start a new database, as this one is damaged. The old file is kept."""
        try:
            os.replace(self.path, f"{self.path}.bad")
            for suffix in ("-wal", "-shm"):
                if os.path.exists(self.path + suffix):
                    os.remove(self.path + suffix)
            self._disabled_until = 0.0
            logger.warning(f"The saved entity history was damaged, so it's being rebuilt from Home Assistant. The old file was kept as '{self.path}.bad'.")
        except OSError as e:
            logger.debug(f"Couldn't replace the damaged entity history. Error: {e}")

    def _key(self, connection: sqlite3.Connection, entity_id: str) -> int:
        if entity_id not in self._entity_keys:
            row = connection.execute("SELECT id FROM entities WHERE entity_id = ?", (entity_id,)).fetchone()
            if row is None:
                with connection:
                    connection.execute("INSERT OR IGNORE INTO entities (entity_id) VALUES (?)", (entity_id,))
                row = connection.execute("SELECT id FROM entities WHERE entity_id = ?", (entity_id,)).fetchone()
            self._entity_keys[entity_id] = row[0]
        return self._entity_keys[entity_id]

    def _read(self, entity_id: str, start_slot: int, end_slot: int) -> dict[int, Slot]:
        def action(connection):
            rows = connection.execute(
                "SELECT slot, mean, count, unavailable, last, last_value, checked FROM slots WHERE entity = ? AND slot >= ? AND slot < ? ORDER BY slot",
                (self._key(connection, entity_id), start_slot, end_slot))
            return {row[0]: Slot(*row[1:]) for row in rows}
        return self._run(action, {})

    def _save(self, entity_id: str, slots: dict[int, Slot]) -> None:
        """Save finished slots. Recent ones are left out, as Home Assistant may not have saved all of their readings yet."""
        settled_end = int((time.time() - const.HISTORY_SETTLE_S) // SLOT_SECONDS)
        settled = {number: slot for number, slot in slots.items() if number < settled_end}
        if not settled:
            return
        def action(connection):
            key = self._key(connection, entity_id)
            with connection:
                connection.executemany("INSERT OR REPLACE INTO slots VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [
                    (key, number, s.mean, s.count, s.unavailable, s.last, s.last_value, s.checked) for number, s in settled.items()])
        self._run(action)

    def prune(self) -> None:
        """Delete history that's too old to be used."""
        oldest = int((time.time() - const.HISTORY_KEEP_DAYS * 24 * 3600) // SLOT_SECONDS)
        def action(connection):
            with connection:
                connection.execute("DELETE FROM slots WHERE slot < ?", (oldest,))
        self._run(action)

    # --- History ---
    @staticmethod
    def _missing(slots: dict[int, Slot], start_slot: int, end_slot: int, recheck: bool) -> list[tuple[int, int]]:
        """
        The times to request from Home Assistant, in chunks of up to a day. Times it had no history for are only requested again if they're
        recent or recheck is set, and not straight away.
        """
        now = time.time()
        recent = (now - 2 * 24 * 3600) // SLOT_SECONDS
        chunks: list[tuple[int, int]] = []
        for number in range(start_slot, end_slot):
            slot = slots.get(number)
            if slot is not None:
                if not slot.is_gap or not (recheck or number >= recent):
                    continue
                if now - slot.checked < (const.HISTORY_RECHECK_RECENT_S if number >= recent else const.HISTORY_RECHECK_S):
                    continue
            if chunks and chunks[-1][1] == number and number - chunks[-1][0] < SLOTS_PER_DAY:
                chunks[-1] = (chunks[-1][0], number + 1)
            else:
                chunks.append((number, number + 1))
        return chunks

    def needs_fetch(self, entity_id: str, start_slot: int, end_slot: int) -> bool:
        return bool(self._missing(self._read(entity_id, start_slot, end_slot), start_slot, end_slot, recheck=True))

    def get_slots(self, ha, entity_id: str, start_slot: int, end_slot: int, tz, recheck: bool = False) -> dict[int, Slot]:
        """Every slot from start_slot up to (not including) end_slot. Raises if Home Assistant has to be asked and can't be."""
        slots = self._read(entity_id, start_slot, end_slot)
        for start, end in self._missing(slots, start_slot, end_slot, recheck):
            number = start - 1
            while number in slots and slots[number].last is None and not slots[number].is_gap:
                number -= 1
            held_state = slots[number].last if number in slots else self.held_state(entity_id, start) # It may be before the first slot
            fetched = _fetch(ha, entity_id, start, end, tz, held_state=held_state)
            slots.update(fetched)
            self._save(entity_id, fetched) # After each chunk, so an interrupted start continues from here
        return slots

    def held_state(self, entity_id: str, slot: int) -> str | None:
        """The last reading before a slot, or None if it isn't known or there's missing history since."""
        def action(connection):
            key = self._key(connection, entity_id)
            row = connection.execute("SELECT slot, last FROM slots WHERE entity = ? AND slot < ? AND last IS NOT NULL ORDER BY slot DESC LIMIT 1", (key, slot)).fetchone()
            if row is None:
                return None
            saved = connection.execute("SELECT COUNT(*) FROM slots WHERE entity = ? AND slot >= ? AND slot < ? AND checked IS NULL", (key, row[0], slot)).fetchone()[0]
            return row[1] if saved == slot - row[0] else None
        return self._run(action)

    def saved_from(self, entity_id: str, start_slot: int, end_slot: int) -> int:
        """The first slot that everything up to end_slot is saved from."""
        def action(connection):
            expected = end_slot - 1
            for (number,) in connection.execute("SELECT slot FROM slots WHERE entity = ? AND slot >= ? AND slot < ? ORDER BY slot DESC",
                                                (self._key(connection, entity_id), start_slot, end_slot)):
                if number != expected:
                    break
                expected -= 1
            return expected + 1
        return self._run(action, start_slot)


_shared_store: EntityHistoryStore | None = None
_shared_store_lock = threading.Lock()

def shared_store(can_replace: bool = False) -> EntityHistoryStore:
    """This process's connection to the database."""
    global _shared_store
    with _shared_store_lock:
        if _shared_store is None:
            _shared_store = EntityHistoryStore(DATABASE_PATH, can_replace=can_replace)
        return _shared_store


def get_binned_history(
    ha,
    entity_id: str,
    start: datetime.datetime,
    end: datetime.datetime,
    interpolation_method: str = "linear",
    string_state: bool = False,
    scale: float = 1.0,
    unavailable_as_zero: bool = False,
    gaps_as_none: bool = False,
    warn_if_empty: bool = True,
) -> BinnedHistory:
    """
    An entity's history in 5 minute bins from start to end (both on a 5 minute boundary), from the database where possible. The bin at the
    end has only just started, so it's filled from the one before.

    scale: converts the units, and the sign if it's negative.
    unavailable_as_zero: count unavailable readings as 0, for devices that go unavailable when they're idle.
    gaps_as_none: use None for times Home Assistant had no history for, rather than filling them from the readings either side.
    """
    start_slot, end_slot = to_slot(start), to_slot(end)
    store = getattr(ha, "history_store", None)
    held_state = None
    if store is not None and store.available:
        slots = store.get_slots(ha, entity_id, start_slot, end_slot, start.tzinfo)
        held_state = store.held_state(entity_id, start_slot)
    else:
        slots = _fetch(ha, entity_id, start_slot, end_slot, start.tzinfo)

    bin_length = datetime.timedelta(seconds=SLOT_SECONDS)
    times = [start + bin_length * i for i in range(int((end - start) / bin_length) + 1)]
    history = BinnedHistory()
    bin_slots = [slots.get(to_slot(t)) for t in times]
    for t, slot in zip(times, bin_slots):
        if slot is None:
            continue
        if slot.last is not None and history.first_reading_time is None:
            history.first_reading_time = t
        if slot.count:
            history.first_valid_time = history.first_valid_time or t
            history.last_valid_time = t + bin_length
    if held_state is not None: # The last reading before the start still holds
        history.first_reading_time = start
        if _number(held_state) is not None:
            history.first_valid_time = start
            history.last_valid_time = history.last_valid_time or start
    if history.first_reading_time is None and warn_if_empty:
        logger.warning(f"No history returned for '{entity_id}' between the times of Start: {start} and End: {end}. If sensor is new, please wait until history can fill up.")

    if string_state:
        values: list[Any] = _string_values(bin_slots, held_state)
    else:
        held = _number(held_state)
        if held is None and held_state is not None and unavailable_as_zero:
            held = 0.0
        values = _numeric_values(bin_slots, held, interpolation_method, scale, unavailable_as_zero)
    if gaps_as_none:
        values = [None if slot is not None and slot.is_gap else value for slot, value in zip(bin_slots, values)]
    history.bins = [data_helpers.BinnedStateClass(avg_state=value, states=[], time=t) for t, value in zip(times, values)]
    return history


def _string_values(bin_slots: list[Slot | None], held_state: str | None) -> list[str]:
    values, last = [], held_state if held_state is not None else "Unknown"
    for slot in bin_slots:
        if slot is not None and slot.last is not None:
            last = slot.last
        values.append(last)
    return values


def _numeric_values(bin_slots: list[Slot | None], held: float | None, interpolation_method: str, scale: float, unavailable_as_zero: bool) -> list[float]:
    """The average of each bin, filling the empty ones the same way as data_helpers.bin_data."""
    step = interpolation_method == "step"
    values: list[float | None] = []
    for i, slot in enumerate(bin_slots):
        readings = 0 if slot is None else slot.count + (slot.unavailable if unavailable_as_zero else 0)
        if readings:
            values.append(round((slot.mean or 0.0) * slot.count / readings * scale, 2))
            held = 0.0 if unavailable_as_zero and _number(slot.last) is None else slot.last_value
        elif held is not None and (step or i == 0): # Step holds the last reading, not the last bin's average (see bin_data)
            values.append(held * scale)
        else:
            values.append(None)
            if step and slot is not None and slot.is_gap:
                held = None
    return [round(value, 2) for value in data_helpers.interpolate_values(values, method=interpolation_method)]


class HistoryBackfill:
    """
    Fills the database in the background, newest first, so the app can start before all of the history has been read. Then keeps it topped
    up, so later starts only need what was missed while the app was off.
    """

    def __init__(self, store: EntityHistoryStore, connect: Callable[[], Any]):
        self.store = store
        self.connect = connect # Returns a new HomeAssistantAPI, so requests aren't shared with the controller's
        self.days: dict[str, int] = {} # Days of history to keep filled, by entity
        self.version = 0 # Goes up when there's enough new history to be worth building the forecasts again
        self.finished = False # Whether all of the history has been read at least once
        self._ha = None
        self._thread: threading.Thread | None = None
        self._failure_logged = False
        self._last_prune = 0.0
        self._gave_up = False # Whether the database failed before all of the history was read

    @property
    def active(self) -> bool:
        return self.store.available and (self._thread is None or self._thread.is_alive())

    def set_entities(self, days: dict[str, int]) -> None:
        self.days = {entity_id: d for entity_id, d in days.items() if entity_id}

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="history-backfill", daemon=True)
            self._thread.start()

    def _loop(self) -> None:
        while True:
            try:
                complete = self.run_pass()
                if time.time() - self._last_prune > 24 * 3600:
                    self._last_prune = time.time()
                    self.store.prune()
            except Exception as e:
                self._log_failure(e)
                complete = False
            time.sleep(const.HISTORY_TOP_UP_S if complete else const.HISTORY_BACKFILL_RETRY_S)

    def _log_failure(self, e: Exception) -> None:
        log = logger.debug if self._failure_logged else logger.warning
        self._failure_logged = True
        log(f"Couldn't read some history from Home Assistant in the background. It'll be tried again every {const.HISTORY_BACKFILL_RETRY_S // 60} minutes. Error: {e}")

    def _windows(self) -> Iterator[tuple[int, list[tuple[str, int, int]]]]:
        """Each day back from now, with the entities that need it."""
        end = int((time.time() - const.HISTORY_SETTLE_S) // SLOT_SECONDS)
        for day in range(max(self.days.values(), default=0) + 1): # One extra, as forecasts use whole days
            yield day, [(entity_id, end - (day + 1) * SLOTS_PER_DAY, end - day * SLOTS_PER_DAY) for entity_id, days in list(self.days.items()) if day <= days]

    def _give_up(self) -> None:
        """Have forecasts built once more, straight from Home Assistant, rather than leave them with only recent history."""
        if not self.finished and not self._gave_up:
            self._gave_up = True
            self.version += 1

    def run_pass(self) -> bool:
        """Read all of the missing history. Returns whether everything was read."""
        started, complete, changed, total_days = time.time(), True, False, max(self.days.values(), default=0)
        for day, windows in self._windows():
            for entity_id, start, end in windows:
                needed = self.store.needs_fetch(entity_id, start, end)
                if not self.store.available: # There's nowhere to save it
                    self._give_up()
                    return False
                if not needed:
                    continue
                try:
                    if self._ha is None:
                        self._ha = self.connect()
                    if not self._ha.check_api_running():
                        return False # Home Assistant is probably restarting
                    slots = self.store.get_slots(self._ha, entity_id, start, end, self._ha.local_tz, recheck=True)
                except Exception as e:
                    self._log_failure(e)
                    complete = False
                    continue
                if not self.store.available:
                    self._give_up()
                    return False
                if day > 0 and any(not slot.is_gap for slot in slots.values()):
                    changed = True
                time.sleep(const.HISTORY_BACKFILL_PAUSE_S) # Leave time for Home Assistant's other work
            if changed and day and day % 7 == 0:
                logger.info(f"Reading older history from Home Assistant in the background: {day}/{total_days} days ({time.time() - started:.0f} s)")
                self.version += 1
                changed = False
        if complete and not self.finished:
            logger.info(f"All of the history for the forecasts is saved ({time.time() - started:.0f} s). Later starts only read what's new.")
            changed = True
        if changed:
            self.finished = self.finished or complete # Before the version, as forecasts built from it check whether there's more to come
            self.version += 1
        return complete


def active_backfill(ha) -> HistoryBackfill | None:
    """The background reader, if it's being used. Otherwise all history has to be requested when it's needed."""
    backfill = getattr(ha, "history_backfill", None)
    return backfill if backfill is not None and backfill.active else None


def backfill_version(ha) -> int:
    """
    Changes when forecasts should be built again, as more history has been read in the background. Doesn't change just because the
    database stopped working, or forecasts would read everything from Home Assistant each time it's tried again.
    """
    backfill = getattr(ha, "history_backfill", None)
    return backfill.version if backfill is not None else 0


def backfill_pending(ha) -> bool:
    """Whether more history is still being read in the background."""
    backfill = active_backfill(ha)
    return backfill is not None and not backfill.finished


def ready_from(ha, entity_ids: list[str], start: datetime.datetime, end: datetime.datetime) -> datetime.datetime:
    """
    The earliest time from start that these entities' history can be used from without a long wait, as the rest is being read in the
    background. That's always start if there's no background reader. Up to the last day is left to be requested when it's used.
    """
    backfill = active_backfill(ha)
    if backfill is None:
        return start
    start_slot, recent_slot = to_slot(start), to_slot(end) - SLOTS_PER_DAY
    ready = max((backfill.store.saved_from(entity_id, start_slot, recent_slot) for entity_id in entity_ids if entity_id in backfill.days), default=start_slot)
    return start if ready <= start_slot else from_slot(ready, start.tzinfo)
