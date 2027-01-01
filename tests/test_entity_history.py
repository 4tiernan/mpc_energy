import datetime
import math
import random
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

import const
import data_helpers
import entity_history
from entity_history import EntityHistoryStore, HistoryBackfill, get_binned_history
from ha_api import History
from plants.load_history import LoadHistory
from test_hot_water_load import KWH_PER_DEGREE, make_load, simulate
from test_main_loop import load_functions

TZ = ZoneInfo("Australia/Sydney")
NOW = datetime.datetime(2026, 6, 20, 15, 2, 10, tzinfo=TZ)
MINUTE, DAY = datetime.timedelta(minutes=1), datetime.timedelta(days=1)


class FakeHA:
    """Answers history requests like Home Assistant: the state at the start, then each change. Only keeps the last keep_days."""
    local_tz = TZ

    def __init__(self, entities, keep_days=100):
        self.entities, self.keep_days = entities, keep_days
        self.requests, self.fail = [], False
        self.history_store = self.history_backfill = None

    def check_api_running(self): return not self.fail

    def get_history(self, entity_id, start_time, end_time, type=float, warn_if_empty=True):
        if self.fail:
            raise RuntimeError("Home Assistant is down")
        self.requests.append((entity_id, start_time, end_time))
        kept = [(t, s) for t, s in self.entities.get(entity_id, []) if t >= CLOCK.now() - DAY * self.keep_days and t <= CLOCK.now()]
        before = [s for t, s in kept if t < start_time]
        rows = ([(start_time, before[-1])] if before else []) + [(t, s) for t, s in kept if start_time <= t < end_time]
        if type is str:
            return [History(s, t) for t, s in rows]
        return [History(entity_history._number(s), t) for t, s in rows]

    def requested_hours(self):
        return sum((end - start).total_seconds() for _, start, end in self.requests) / 3600


class Clock:
    def now(self): return self.time_now
    def set(self, now): self.time_now = now
CLOCK = Clock()


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    CLOCK.set(NOW)
    fake_time = SimpleNamespace(time=lambda: CLOCK.now().timestamp(), sleep=lambda s: None)
    monkeypatch.setattr(entity_history, "time", fake_time)
    return CLOCK


@pytest.fixture
def store(tmp_path):
    store = EntityHistoryStore(str(tmp_path / "history.db"), can_replace=True)
    yield store
    store._close()


def readings(every_minutes, days=6, seed=1, unavailable=0.0, states=None, until=NOW):
    """Random readings at irregular times, never exactly on a 5 minute boundary."""
    rng, t, rows = random.Random(seed), until - DAY * days, []
    while t < until:
        t += MINUTE * rng.uniform(0.3, 1.7) * every_minutes
        state = rng.choice(states) if states else str(round(rng.uniform(0, 5), 3))
        rows.append((t, "unavailable" if rng.random() < unavailable else state))
    return rows


def old_bins(ha, entity_id, start, end, method="linear", string_state=False, zero=False):
    """How history was binned before the database."""
    history = ha.get_history(entity_id, start, end, type=str if string_state else float)
    if zero:
        history = data_helpers.power_history_unavailable_as_zero(history)
    return [b.avg_state for b in data_helpers.bin_data(history, 5, start, end, string_state=string_state, interpolation_method=method)]


@pytest.mark.parametrize("every_minutes", [0.5, 4, 70, 900])
@pytest.mark.parametrize("new, old", [
    ({}, {}),
    ({"interpolation_method": "step"}, {"method": "step"}),
    ({"interpolation_method": "step", "unavailable_as_zero": True}, {"method": "step", "zero": True}),
    ({"string_state": True}, {"string_state": True}),
])
def test_matches_binning_the_history_directly(store, every_minutes, new, old):
    ha = FakeHA({"sensor.a": readings(every_minutes, unavailable=0.1)})
    start, end = data_helpers.round_minutes(NOW - DAY * 4, 5), data_helpers.round_minutes(NOW, 5)
    expected = old_bins(ha, "sensor.a", start, end, **old)

    def check():
        actual = [b.avg_state for b in get_binned_history(ha, "sensor.a", start, end, **new).bins]
        assert actual == (expected if old.get("string_state") else pytest.approx(expected, abs=0.0101))

    check() # Straight from Home Assistant
    ha.history_store = store
    check() # Filling the database
    ha.requests.clear()
    check() # From the database
    assert ha.requested_hours() <= 1.2


def test_units_and_sign_are_converted_when_reading(store):
    ha = FakeHA({"sensor.a": [(NOW - DAY * 2, "1500"), (NOW - DAY, "-500")]})
    ha.history_store = store
    start, end = data_helpers.round_minutes(NOW - DAY * 1.5, 5), data_helpers.round_minutes(NOW, 5)
    for scale, expected in ((1, [1500, -500]), (0.001, [1.5, -0.5]), (-0.001, [-1.5, 0.5])):
        bins = get_binned_history(ha, "sensor.a", start, end, interpolation_method="step", scale=scale).bins
        assert [bins[0].avg_state, bins[-1].avg_state] == expected


def test_a_restart_only_requests_new_history(store, clock):
    ha = FakeHA({"sensor.a": readings(3, until=NOW + DAY)})
    ha.history_store = store
    start = data_helpers.round_minutes(NOW - DAY * 4, 5)
    get_binned_history(ha, "sensor.a", start, data_helpers.round_minutes(NOW, 5))
    ha.requests.clear()

    clock.set(NOW + datetime.timedelta(hours=3))
    store._close()
    ha.history_store = EntityHistoryStore(store.path)
    get_binned_history(ha, "sensor.a", start, data_helpers.round_minutes(clock.now(), 5))
    assert 3 <= ha.requested_hours() <= 4.2
    ha.history_store._close()


def test_history_home_assistant_has_deleted_is_kept(store, clock):
    ha = FakeHA({"sensor.a": readings(3)}, keep_days=5)
    ha.history_store = store
    start, end = data_helpers.round_minutes(NOW - DAY * 4, 5), data_helpers.round_minutes(NOW - DAY * 2, 5)
    before = get_binned_history(ha, "sensor.a", start, end).bins
    clock.set(NOW + DAY * 10)
    assert ha.get_history("sensor.a", start, end) == []
    assert get_binned_history(ha, "sensor.a", start, end).bins == before


def test_an_interrupted_fill_continues(store):
    ha = FakeHA({"sensor.a": readings(3)})
    ha.history_store = store
    start, end = data_helpers.round_minutes(NOW - DAY * 4, 5), data_helpers.round_minutes(NOW, 5)
    working, calls = ha.get_history, []
    def fails_on_the_third(*args, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise RuntimeError("timed out")
        return working(*args, **kwargs)
    ha.get_history = fails_on_the_third
    with pytest.raises(RuntimeError):
        get_binned_history(ha, "sensor.a", start, end)
    ha.get_history = working
    ha.requests.clear()
    get_binned_history(ha, "sensor.a", start, end)
    assert ha.requested_hours() == pytest.approx(48, abs=0.1)


def test_recent_history_is_not_saved_until_it_is_complete(store):
    """Home Assistant saves readings in batches, so the newest can be missing."""
    ha = FakeHA({"sensor.a": [(NOW - DAY, "1")]})
    ha.history_store = store
    start, end = data_helpers.round_minutes(NOW - MINUTE * 180, 5), data_helpers.round_minutes(NOW, 5)
    assert get_binned_history(ha, "sensor.a", start, end, interpolation_method="step").bins[-1].avg_state == 1
    ha.entities["sensor.a"].append((NOW - MINUTE * 20, "5")) # Saved late
    assert get_binned_history(ha, "sensor.a", start, end, interpolation_method="step").bins[-1].avg_state == 5


def test_times_without_history(store, clock):
    ha = FakeHA({"sensor.a": [(NOW - DAY, "2")]})
    ha.history_store = store
    start, end = data_helpers.round_minutes(NOW - DAY * 3, 5), data_helpers.round_minutes(NOW, 5)
    gaps = [b.avg_state for b in get_binned_history(ha, "sensor.a", start, end, gaps_as_none=True).bins]
    filled = [b.avg_state for b in get_binned_history(ha, "sensor.a", start, end).bins]
    assert gaps[0] is None and gaps[-1] == 2 and set(filled) == {2}
    ha.requests.clear()
    get_binned_history(ha, "sensor.a", start, end)
    assert ha.requested_hours() < 2 # Not asked for again straight away
    assert not store.needs_fetch("sensor.a", entity_history.to_slot(start), entity_history.to_slot(start) + 288)
    clock.set(NOW + DAY * 1.1)
    assert store.needs_fetch("sensor.a", entity_history.to_slot(start), entity_history.to_slot(start) + 288)

    missing = get_binned_history(ha, "sensor.missing", start, end, warn_if_empty=False)
    assert missing.first_reading_time is None and all(math.isnan(b.avg_state) for b in missing.bins)


@pytest.mark.parametrize("date", [datetime.date(2026, 4, 5), datetime.date(2026, 10, 4)]) # Daylight saving ends and starts
def test_daylight_saving_days_have_every_bin(store, clock, date):
    midnight = datetime.datetime.combine(date, datetime.time.min, tzinfo=TZ)
    clock.set(midnight + DAY * 3)
    ha = FakeHA({"sensor.a": [(midnight - DAY, "1"), (midnight + datetime.timedelta(hours=12, minutes=1), "2")]})
    ha.history_store = store
    bins = get_binned_history(ha, "sensor.a", midnight, midnight + DAY, interpolation_method="step").bins
    assert len(bins) == 289
    noon = next(i for i, b in enumerate(bins) if b.time.hour == 12)
    assert {b.avg_state for b in bins[:noon]} == {1} and {b.avg_state for b in bins[noon:]} == {2}


def test_a_damaged_database_is_replaced(store, monkeypatch):
    Path(store.path).write_bytes(b"not a database" * 500)
    monkeypatch.setattr(entity_history, "logger", MagicMock())
    ha = FakeHA({"sensor.a": readings(3)})
    ha.history_store = store
    start, end = data_helpers.round_minutes(NOW - DAY * 2, 5), data_helpers.round_minutes(NOW, 5)
    expected = old_bins(ha, "sensor.a", start, end)
    for _ in range(2):
        ha.requests.clear()
        assert [b.avg_state for b in get_binned_history(ha, "sensor.a", start, end).bins] == pytest.approx(expected, abs=0.0101)
    assert ha.requested_hours() < 2
    assert Path(store.path + ".bad").exists()


def test_home_assistant_is_used_if_the_database_cannot_be(tmp_path, monkeypatch):
    logger = MagicMock()
    monkeypatch.setattr(entity_history, "logger", logger)
    ha = FakeHA({"sensor.a": readings(3)})
    ha.history_store = EntityHistoryStore(str(tmp_path / "missing" / "history.db"), can_replace=True)
    ha.history_backfill = HistoryBackfill(ha.history_store, lambda: ha)
    ha.history_backfill.set_entities({"sensor.a": 28})
    start, end = data_helpers.round_minutes(NOW - DAY * 2, 5), data_helpers.round_minutes(NOW, 5)
    expected = old_bins(ha, "sensor.a", start, end)
    for _ in range(3):
        assert [b.avg_state for b in get_binned_history(ha, "sensor.a", start, end).bins] == pytest.approx(expected, abs=0.0101)
    assert logger.warning.call_count == 1
    assert entity_history.ready_from(ha, ["sensor.a"], start, end) == start # Not left waiting for the background reader


def test_old_history_is_deleted(store, clock):
    ha = FakeHA({"sensor.a": readings(30)})
    ha.history_store = store
    start = data_helpers.round_minutes(NOW - DAY * 4, 5)
    get_binned_history(ha, "sensor.a", start, data_helpers.round_minutes(NOW, 5))
    clock.set(NOW + DAY * (const.HISTORY_KEEP_DAYS - 2))
    store.prune()
    first, last = entity_history.to_slot(start), entity_history.to_slot(NOW)
    saved = store._read("sensor.a", first, last)
    assert min(saved) == pytest.approx(first + 2 * 288, abs=1)


@pytest.fixture
def load_days(monkeypatch):
    """Household load history with 10 days of different loads, and the clock used to work out today."""
    import plants.load_history as module
    class FakeDatetime(datetime.datetime):
        @classmethod
        def now(cls, tz=None): return CLOCK.now()
    monkeypatch.setattr(module, "datetime", SimpleNamespace(datetime=FakeDatetime, date=datetime.date, timedelta=datetime.timedelta, time=datetime.time))
    midnight = NOW.replace(hour=0, minute=0, second=0)
    rows = []
    for days_ago in range(10, 0, -1):
        rows += [(midnight - DAY * days_ago + MINUTE * (20 * i + 1.1), str(1000 * days_ago + i % 2)) for i in range(72)]
    return rows


def start_backfill(ha, store, days):
    ha.history_store = store
    ha.history_backfill = HistoryBackfill(store, lambda: ha)
    ha.history_backfill.set_entities(days)
    return ha.history_backfill


def test_load_forecast_starts_with_recent_days_then_gets_the_rest(store, load_days):
    ha = FakeHA({"sensor.load": load_days})
    backfill = start_backfill(ha, store, {"sensor.load": 10})
    history = LoadHistory(ha, "sensor.load", TZ, power_scale_factor=0.001)
    assert [round(d.total.mean()) for d in history.get_days(10)] == [3, 2, 1]
    assert ha.requested_hours() == pytest.approx(72, abs=1)
    assert entity_history.backfill_pending(ha)

    version = backfill.version
    assert backfill.run_pass()
    assert backfill.version > version and not entity_history.backfill_pending(ha)
    ha.requests.clear()
    days = history.get_days(10)
    assert len(days) >= 9 and [round(d.total.mean()) for d in days] == list(range(len(days), 0, -1))
    assert not ha.requests

    # After a restart, all of it is ready straight away
    start_backfill(ha, store, {"sensor.load": 10})
    assert len(LoadHistory(ha, "sensor.load", TZ, power_scale_factor=0.001).get_days(10)) == len(days)
    assert ha.requested_hours() < 1


def test_backfill_is_retried_and_keeps_up_to_date(store, load_days, clock, monkeypatch):
    monkeypatch.setattr(entity_history, "logger", MagicMock())
    ha = FakeHA({"sensor.load": load_days, "sensor.short": load_days})
    backfill = start_backfill(ha, store, {"sensor.load": 9, "sensor.short": 1})
    ha.fail = True
    assert not backfill.run_pass() and not backfill.finished
    ha.fail = False
    assert backfill.run_pass()
    assert sum((end - start) / DAY for entity, start, end in ha.requests if entity == "sensor.short") == pytest.approx(2)
    version = backfill.version
    ha.requests.clear()
    clock.set(NOW + datetime.timedelta(hours=1))
    assert backfill.run_pass()
    assert ha.requested_hours() == pytest.approx(2, abs=0.2) # An hour for each
    assert backfill.version == version # Not enough to build the forecasts again


def test_hot_water_forecast_is_learned_from_what_is_ready(store, clock):
    """A day of history to begin with, then all of it. Each day is the same, so they should agree."""
    load = make_load("electric")
    actual = simulate(load)
    clock.set(datetime.datetime.now(TZ))
    ha = FakeHA({name: [(h.time + MINUTE * 0.01, str(h.state)) for h in load.ha.get_history(name)] for name in ("temp", "power")})
    load.ha, load.local_tz = ha, TZ
    backfill = start_backfill(ha, store, load.history_entities())
    assert backfill.days == {"temp": 14, "power": 14}

    def net_loss(): return -sum(load.get_level_delta_avg(days_ago=14).values()) * KWH_PER_DEGREE
    assert net_loss() == pytest.approx(actual, rel=0.15)
    assert ha.requested_hours() == pytest.approx(48, abs=1) # A day of each
    assert backfill.run_pass()
    ha.requests.clear()
    assert net_loss() == pytest.approx(actual, rel=0.1)
    assert len(load.daily_level_loss) >= 5 and ha.requested_hours() < 3
    ha.requests.clear()
    net_loss()
    assert not ha.requests # Not built again until there's more


def test_forecast_is_not_read_again_while_the_database_is_broken(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(entity_history, "logger", MagicMock())
    load = make_load("electric")
    simulate(load)
    clock.set(datetime.datetime.now(TZ))
    ha = FakeHA({name: [(h.time, str(h.state)) for h in load.ha.get_history(name)] for name in ("temp", "power")})
    load.ha, load.local_tz = ha, TZ
    store = EntityHistoryStore(str(tmp_path / "missing" / "history.db"))
    backfill = start_backfill(ha, store, load.history_entities())
    load.get_level_delta_avg(days_ago=14)
    backfill.run_pass()
    load.get_level_delta_avg(days_ago=14)
    ha.requests.clear()
    for _ in range(4):
        clock.set(clock.now() + datetime.timedelta(seconds=const.HISTORY_DB_RETRY_S + 1))
        load.get_level_delta_avg(days_ago=14)
        backfill.run_pass()
        load.get_level_delta_avg(days_ago=14)
    assert not ha.requests


@pytest.mark.parametrize("states, calls", [((True, True), 1), ((False, True), 1), ((False, False), 0)]) # Before and after loading the history
def test_self_consumption_is_set_once_on_startup(states, calls):
    plant, ha_mqtt = MagicMock(working_mode=None), MagicMock()
    def self_consumption(): plant.working_mode = "Self Consumption"
    plant.self_consumption.side_effect = self_consumption
    main = load_functions("start_in_self_consumption", ha_mqtt=ha_mqtt, logger=MagicMock())
    for state in states:
        ha_mqtt.automatic_control_switch.state = state
        main["start_in_self_consumption"](plant)
    assert plant.self_consumption.call_count == calls


PLANT_CONFIG = {
    "battery_power_sign_convention": "+ Charge, - Discharge", "grid_power_sign_convention": "- Import, + Export", "power_unit_scale": "W",
    "battery_rated_capacity_entry": "20", "backup_soc_entry": "10", "charge_cutoff_soc_entry": "100",
    **{f"{name}_power_limit_entry": "10" for name in ("battery_max_discharge", "battery_max_charge", "inverter_max", "pv_max", "export_max", "import_max")},
    **{f"{name}_entity_id": name for name in (
        "battery_soc", "battery_power", "solar_power", "inverter_power", "grid_power", "load_power", "battery_kwh_till_full", "battery_stored_energy",
        "plant_daily_import_kwh", "plant_daily_export_kwh", "ems_control_mode")},
}

@pytest.mark.parametrize("brand", ["sigenergy", "goodwe"])
def test_plant_history_is_only_loaded_after_it_can_be_controlled(store, monkeypatch, brand):
    import importlib
    module = importlib.import_module(f"plants.{brand}_plant")
    plant_class = {"sigenergy": "SigEnergyPlant", "goodwe": "GoodWePlant"}[brand]
    monkeypatch.setattr(getattr(module, plant_class), "check_for_enabled_entities", lambda self: None)
    start = NOW.replace(hour=0, minute=0, second=0)
    names = [v for k, v in PLANT_CONFIG.items() if k.endswith("_entity_id")] + [f"sensor.mpc_energy_manager_device_{n}" for n in ("feed_in_price", "general_price")]
    ha = FakeHA({name: readings(3, days=2, seed=i) for i, name in enumerate(names)})
    ha.entities["sensor.mpc_energy_manager_device_working_mode"] = [(NOW - DAY, "Dispatching")]
    ha.get_state = lambda entity_id: {"state": "50"}
    plant = getattr(module, plant_class)(ha, [], PLANT_CONFIG)
    assert not ha.requests # So self consumption isn't held up
    assert plant.history_entities()["load_power"] == const.LOAD_FORECAST_HISTORY_DAYS and plant.history_entities()["battery_power"] == 1

    ha.history_store = store
    end = data_helpers.round_minutes(NOW, 5)
    output = plant.historical_data(start_datetime=start, end_datetime=end)
    def expected(name, scale=1, method="linear"):
        history = [History(h.state * scale, h.time) for h in ha.get_history(name, start, end)]
        return pytest.approx([b.avg_state for b in data_helpers.bin_data(history, 5, start, end, interpolation_method=method)], abs=0.0101)
    assert output["battery_power"] == expected("battery_power", -0.001)
    assert output["grid_power"] == expected("grid_power", -0.001)
    assert output["load_power"] == expected("load_power", 0.001)
    assert output["grid_import_kwh"] == expected("plant_daily_import_kwh")
    assert [p * 100 for p in output["prices_buy"]] == expected("sensor.mpc_energy_manager_device_general_price", method="step")
    assert set(output["plan_modes"]) == {"Dispatching"}
