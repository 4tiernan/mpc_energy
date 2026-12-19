import datetime
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

import config_manager
from ha_api import History
from loads.HW_load import HWLoad
from loads.solar_gain import fit_solar_gain

TZ = datetime.timezone(datetime.timedelta(hours=10))
DEGREES_PER_KWH = 0.8 # Solar heating per kWh of solar forecast
LOSS_PER_DAY = 20.0
ENTITIES = [f"sensor.day_{i}" for i in range(1, 8)]


def day_deltas(forecast_kwh, usage=1.0):
    """Tank temperature changes for a day: morning and evening usage, with solar heating from 8am to 4pm."""
    deltas = np.zeros(288)
    deltas[84:90] -= LOSS_PER_DAY * usage / 12
    deltas[234:240] -= LOSS_PER_DAY * usage / 12
    sun = np.sin(np.linspace(0, np.pi, 96))
    deltas[96:192] += DEGREES_PER_KWH * forecast_kwh * sun / sun.sum()
    return deltas


def history(forecasts, usage=None):
    dates = [datetime.date(2026, 1, 1) + datetime.timedelta(days=i) for i in range(len(forecasts))]
    usage = usage if usage is not None else np.ones(len(forecasts))
    return {d: day_deltas(f, u) for d, f, u in zip(dates, forecasts, usage)}, dict(zip(dates, forecasts))


def test_learns_solar_heating_with_varying_usage():
    rng = np.random.default_rng(1)
    model = fit_solar_gain(*history(rng.uniform(5, 40, 10), rng.uniform(0.5, 1.5, 10)))
    for kwh in (5, 20, 40):
        assert model.daily_gain(kwh) == pytest.approx(DEGREES_PER_KWH * kwh, rel=0.1, abs=0.5)
    assert model.profile(20).sum() == pytest.approx(DEGREES_PER_KWH * 20 - LOSS_PER_DAY, abs=3)


def test_alike_days_scale_in_proportion():
    model = fit_solar_gain(*history([30, 30, 30, 30]))
    assert model.daily_gain(15) == pytest.approx(model.daily_gain(30) / 2)


def test_needs_enough_matching_days():
    deltas, forecast = history([10, 20, 30])
    forecast.popitem()
    assert fit_solar_gain(deltas, forecast) is None


def make_load(forecast_history=True, hot_water_type="solar"):
    """A tank with two weeks of history, and forecasts of 40 kWh today, 5 kWh tomorrow, then nothing available."""
    load = HWLoad.from_dict({"name": "HW", "load_type": "hot_water", "volume_l": 300, "temp_min": 40, "temp_max": 65, "power_entity_id": "power",
                             "level_entity_id": "temp", "hot_water_type": hot_water_type})
    load.local_tz = TZ
    today = datetime.datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    start, rng = today - datetime.timedelta(days=15), np.random.default_rng(2)
    temps, forecasts, temp = [], [], 55.0
    for day in range(15):
        kwh = rng.uniform(5, 45)
        midnight = start + datetime.timedelta(days=day)
        forecasts += [History(kwh * 0.9, midnight + datetime.timedelta(minutes=1)), History(kwh, midnight + datetime.timedelta(hours=12)),
                      History(999.0, midnight + datetime.timedelta(hours=23, minutes=59))] # Already moved on to the next day
        for slot, delta in enumerate(day_deltas(kwh)):
            temp += delta
            temps.append(History(temp, midnight + datetime.timedelta(minutes=5 * slot)))
    data = {"temp": temps, "power": [History(0.0, start)], ENTITIES[0]: forecasts if forecast_history else []}

    def numeric_state(entity):
        return {ENTITIES[0]: 40.0, ENTITIES[1]: 5.0}[entity]

    load.ha = SimpleNamespace(get_numeric_state=numeric_state, get_history=lambda entity, start_time=None, end_time=None, **_: [
        History(h.state, h.time) for h in data[entity] if start_time <= h.time <= end_time])
    return load, [today + datetime.timedelta(minutes=5 * i) for i in range(288 * 8)]


@pytest.fixture(autouse=True)
def solcast_entities(monkeypatch):
    monkeypatch.setattr(config_manager, "solcast_forecast_day_entity_ids", lambda: ENTITIES)


def test_each_day_uses_its_own_solar_forecast():
    load, time_index = make_load()
    days = load.forecast_level_delta(time_index).reshape(8, 288)
    assert days[0].sum() == pytest.approx(DEGREES_PER_KWH * 40 - LOSS_PER_DAY, abs=1.5)
    assert days[1].sum() == pytest.approx(DEGREES_PER_KWH * 5 - LOSS_PER_DAY, abs=1.5)
    average = load.solar_gain_model.profile(load.solar_gain_model.average_forecast_kwh)
    assert np.allclose(days[2:], average) # No forecast available


def test_uses_average_day_without_forecast_history():
    load, time_index = make_load(forecast_history=False)
    days = load.forecast_level_delta(time_index).reshape(8, 288)
    assert load.solar_gain_model is None
    assert np.allclose(days, days[0]) and days[0].max() > 0


def test_other_types_ignore_the_solar_forecast():
    load, time_index = make_load(hot_water_type="electric")
    assert load.forecast_level_delta(time_index).max() <= 0
    assert load.solar_gain_model is None
