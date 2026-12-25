import datetime
import sys
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import cvxpy as cp
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

from loads.HW_load import HWLoad
from test_effective_price import make_mpc, mpc_module, solve_plan  # noqa: F401 (mpc_module is a fixture)

TZ = ZoneInfo("Australia/Brisbane")
KWH_PER_DEGREE = 300 * 4.186 / 3600
START = datetime.datetime(2026, 1, 5, 6, tzinfo=TZ)
PLAN = dict(start_hour=6, soc=8, solar_peak=9, feed_in=lambda h: 0.02)


def plan(mpc_module, temp, auto_control=True):  # noqa: F811
    """Plan a week with a hot water tank that uses 2 kWh at 7am and 7pm."""
    load = HWLoad.from_dict({"name": "HW", "load_type": "hot_water", "volume_l": 300, "temp_min": 50, "temp_max": 75, "max_charge_power_kw": 3.6,
                             "level_entity_id": "sensor.t", "switch_entity_id": "switch.hw", "auto_control": auto_control, "sanitise_enabled": False})
    load.ha, load.local_tz = SimpleNamespace(get_numeric_state=lambda entity: temp), TZ
    load.forecast_level_delta = lambda times: np.array([-(8.0 if t.hour in (7, 19) and t.minute < 15 else 0.05) / 12 / KWH_PER_DEGREE for t in times])
    mpc = make_mpc(mpc_module, loads=[load])
    load.update_mpc_values(mpc, [START + datetime.timedelta(minutes=5 * i) for i in range(int(mpc.N_5min))])
    solve_plan(mpc, **PLAN)
    return mpc, load


def assert_balanced(mpc, load):
    """The heater's power is supplied by the grid or inverter in every timestep."""
    supplied = mpc.grid_import.value + mpc.inverter_power.value - mpc.grid_export.value - mpc.load_forecast_param.value
    np.testing.assert_allclose(supplied, load.p_hw.value, atol=1e-3)


@pytest.mark.parametrize("temp", [42.0, 52.0, 74.9])
def test_heater_is_planned_as_on_or_off(mpc_module, temp):  # noqa: F811
    mpc, load = plan(mpc_module, temp)
    mpc._plan_on_off_loads()
    assert mpc.prob.status == "optimal" and load.schedule_fixed

    results = load.get_results(mpc.dt_5min)
    assert results["power"] == results["raw_power"] # What's plotted is what's in the plan
    today = np.array(results["power"][:288])
    assert np.all((today < 0.05) | (today > 3.55))
    on = today > 1
    changes = np.flatnonzero(np.diff(on.astype(int), prepend=0, append=0))
    assert np.all(changes[1::2] - changes[::2] >= 3) # At least 15 minutes each
    assert_balanced(mpc, load)
    assert load.target_on == on[0]
    if temp < 50:
        assert on[0]
    else:
        assert min(results["temp_c"]) >= 49.5
    assert max(results["temp_c"]) <= 75.1


def test_schedule_is_released_for_the_next_plan(mpc_module):  # noqa: F811
    mpc, load = plan(mpc_module, 42.0)
    mpc._plan_on_off_loads()
    load.update_mpc_values(mpc, [START + datetime.timedelta(minutes=5 * i) for i in range(int(mpc.N_5min))])
    assert not load.schedule_fixed
    assert not load.p_lower_param.value.any() and np.all(load.p_upper_param.value == 3.6)


def test_falls_back_to_the_average_power(mpc_module, monkeypatch):  # noqa: F811
    mpc, load = plan(mpc_module, 42.0)
    before = load.p_hw.value.copy()

    def fail(**kwargs): raise cp.SolverError("failed")
    monkeypatch.setattr(mpc.on_off_problem.prob, "solve", fail)
    mpc._plan_on_off_loads()
    assert mpc.prob.status == "optimal" and not load.schedule_fixed
    np.testing.assert_allclose(load.p_hw.value, before, atol=1e-3)
    load.get_results(mpc.dt_5min)
    assert load.target_on # Still heats a cold tank


def test_uncontrolled_heater_is_not_on_off(mpc_module):  # noqa: F811
    mpc, load = plan(mpc_module, 52.0, auto_control=False)
    assert mpc.on_off_problem is None
    mpc._plan_on_off_loads()
    assert not load.schedule_fixed
