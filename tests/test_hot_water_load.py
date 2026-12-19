import datetime
import sys
from pathlib import Path
from types import SimpleNamespace

import cvxpy as cp
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

from ha_api import History
from loads.HW_load import HWLoad

TZ = datetime.timezone(datetime.timedelta(hours=10))
VOLUME_L = 300
KWH_PER_DEGREE = VOLUME_L * 4.186 / 3600
DAYS = 7


def make_load(hot_water_type, **config):
    load = HWLoad.from_dict({
        "name": "HW", "load_type": "hot_water", "volume_l": VOLUME_L, "temp_min": 40, "temp_max": 65,
        "level_entity_id": "temp", "power_entity_id": "power", "hw_power_unit_scale": "kW",
        "max_charge_power_kw": "2.4", "hot_water_type": hot_water_type, **config,
    })
    load.local_tz = TZ
    return load


def simulate(load, rated_kw=3.6, cop=1.0, solar_kw=0.0, unit=1.0, standby_kw=0.0):
    """Simulate a thermostat tank, give its history to the load and return the actual net heat loss (kWh/day)."""
    end = datetime.datetime.now(TZ).replace(second=0, microsecond=0)
    start = end - datetime.timedelta(days=DAYS)
    temp, heating, net_loss, temps, powers = 58.0, False, 0.0, [], []
    for minute in range(DAYS * 1440):
        t = start + datetime.timedelta(minutes=minute)
        hour = t.hour + t.minute / 60
        loss = 0.1 + (12 if 7 <= hour < 7.2 or 19 <= hour < 19.25 else 0)
        loss -= solar_kw * np.sin((hour - 8) / 8 * np.pi) if 8 < hour < 16 else 0
        if temp < 52: heating = True
        if temp > 62: heating = False
        temp += ((rated_kw * cop if heating else 0) - loss) / 60 / KWH_PER_DEGREE
        net_loss += loss / 60
        temps.append(History(round(temp, 1), t))
        powers.append(History((rated_kw if heating else standby_kw) * unit, t))
    history = {"temp": temps, "power": powers}
    load.ha = SimpleNamespace(
        get_history=lambda entity, **_: [History(h.state, h.time) for h in history[entity]],
        get_numeric_state=lambda entity: 64.5,
    )
    return net_loss / DAYS


def forecast_net_loss(load):
    return -sum(load.get_level_delta_avg(days_ago=DAYS).values()) * KWH_PER_DEGREE


@pytest.mark.parametrize("hot_water_type, config, tank", [
    ("electric", {}, {}),
    ("electric", {"hw_power_unit_scale": "W"}, {"unit": 1000, "standby_kw": 0.002}),
    ("heat_pump", {"heat_pump_cop": 3.5}, {"rated_kw": 0.9, "cop": 3.5}),
    ("solar", {}, {"solar_kw": 1.0}),
    ("solar", {"hw_power_unit_scale": "W"}, {"solar_kw": 3.0, "rated_kw": 0.0, "unit": 1000, "standby_kw": 0.002}), # Booster never runs
])
def test_forecast_matches_actual_heat_loss(hot_water_type, config, tank):
    load = make_load(hot_water_type, **config)
    actual = simulate(load, **tank)
    assert forecast_net_loss(load) == pytest.approx(actual, rel=0.07, abs=0.1)


@pytest.mark.parametrize("hot_water_type, warms_up", [("electric", False), ("heat_pump", False), ("solar", True)])
def test_only_solar_warms_up_on_its_own(hot_water_type, warms_up):
    load = make_load(hot_water_type)
    simulate(load, solar_kw=1.0)
    assert (max(load.get_level_delta_avg(days_ago=DAYS).values()) > 0.01) == warms_up


def test_wrong_power_unit_still_forecasts_losses():
    load = make_load("electric", hw_power_unit_scale="W") # The sensor is really in kW
    simulate(load)
    assert forecast_net_loss(load) > 1


def solve(load, price=0.3, hours=24):
    mpc = SimpleNamespace(N_5min=hours * 12, dt_5min=1 / 12, soc=None, soc_min_param=None)
    constraints, objective, power = load.build_cvxpy(mpc)
    problem = cp.Problem(cp.Minimize(cp.sum(objective) + cp.sum(cp.multiply(price, power)) / 12), constraints)
    start = datetime.datetime(2026, 1, 5, tzinfo=TZ)
    load.update_mpc_values(mpc, [start + datetime.timedelta(minutes=5 * i) for i in range(mpc.N_5min)])
    assert problem.is_dcp(dpp=True)
    problem.solve(solver=cp.CLARABEL)
    assert problem.status == "optimal"
    return float(np.sum(power.value)) / 12


def test_solar_gain_into_a_full_tank_is_feasible():
    load = make_load("solar")
    simulate(load, solar_kw=3.0)
    solve(load)
    assert float(np.sum(load.solar_spill.value)) > 0


def test_heat_pump_uses_less_electricity():
    used = {}
    for hot_water_type in ("electric", "heat_pump"):
        load = make_load(hot_water_type, heat_pump_cop=3)
        load.forecast_level_delta = lambda time_index: np.full(len(time_index), -0.1)
        load.ha = SimpleNamespace(get_numeric_state=lambda entity: 40.0)
        used[hot_water_type] = solve(load)
    assert used["heat_pump"] == pytest.approx(used["electric"] / 3, rel=0.01)


def test_rated_power_setting_limits_the_plan():
    load = make_load("electric")
    load.forecast_level_delta = lambda time_index: np.full(len(time_index), -0.1)
    load.ha = SimpleNamespace(get_numeric_state=lambda entity: 40.0)
    solve(load, price=np.where(np.arange(288) < 12, 0.01, 1.0)) # Heats as hard as it can in the cheap hour
    assert float(np.max(load.p_hw.value)) == pytest.approx(2.4, abs=0.01)


def test_old_config_defaults_to_electric_and_round_trips():
    load = HWLoad.from_dict({"name": "HW", "volume_l": "300", "temp_min": "40", "temp_max": "65"})
    assert load.hot_water_type == "electric" and load.cop == 1.0
    solar = make_load("solar")
    assert HWLoad.from_dict(solar.to_dict()).to_dict() == solar.to_dict()
