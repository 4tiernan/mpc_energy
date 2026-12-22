import datetime
import sys
from pathlib import Path
from types import SimpleNamespace

import cvxpy as cp
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

import loads.HW_load as hw
from loads.load_validation import validate_load
from loads.on_off_control import on_off_schedule

DT = 1 / 12
TZ = datetime.timezone.utc


def test_low_power_plan_becomes_a_short_full_power_run():
    plan = np.zeros(48)
    plan[10:22] = 1.0 # 1 kW for an hour
    schedule = on_off_schedule(plan, 3.6, DT, 3, on_now=False)
    assert np.flatnonzero(schedule).tolist() == [10, 11, 12] # 15 minutes


def test_run_is_placed_where_the_plan_wants_the_most_power():
    plan = np.full(48, 0.2)
    plan[30:36] = 2.0
    assert set(np.flatnonzero(on_off_schedule(plan, 3.6, DT, 3, on_now=False))) >= set(range(30, 34))


@pytest.mark.parametrize("remaining_kw, expected", [(3.6, True), (0.1, False)])
def test_running_heater_stops_once_the_energy_is_delivered(remaining_kw, expected):
    plan = np.zeros(48)
    plan[0] = remaining_kw
    assert bool(on_off_schedule(plan, 3.6, DT, 3, on_now=True)[0]) == expected


def test_nothing_planned_stays_off():
    assert not on_off_schedule(np.full(48, 0.01), 3.6, DT, 3, on_now=False).any()


class Tank:
    """Home Assistant with a switch and a tank temperature."""
    def __init__(self, temp=50.0, state="off"):
        self.temp, self.state, self.calls = temp, state, []

    def get_state(self, entity): return {"state": self.state}

    def get_numeric_state(self, entity): return self.temp

    def call_service(self, domain, service, data):
        self.state = service.removeprefix("turn_")
        self.calls.append((domain, service, data["entity_id"]))


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=1_000_000.0)
    monkeypatch.setattr(hw, "time", SimpleNamespace(time=lambda: clock.now))
    return clock


def make_load(tank, switch="switch.hw", auto_control=True):
    load = hw.HWLoad.from_dict({"name": "HW", "load_type": "hot_water", "volume_l": 300, "temp_min": 45, "temp_max": 65, "max_charge_power_kw": 3.6,
                                "level_entity_id": "sensor.t", "switch_entity_id": switch, "auto_control": auto_control,
                                "sanitise_enabled": False}) # Covered in test_hot_water_sanitisation.py
    load.ha, load.local_tz = tank, TZ
    return load


def set_target(load, clock, target):
    load.target_on, load.target_time = target, clock.now


def test_switches_with_minimum_run_time(clock):
    tank = Tank()
    load = make_load(tank)
    set_target(load, clock, True)
    load.update_control()
    assert tank.calls == [("switch", "turn_on", "switch.hw")]
    clock.now += 300
    set_target(load, clock, False)
    load.update_control()
    assert tank.state == "on"
    clock.now += 601
    load.update_control()
    assert tank.state == "off"


def test_max_temperature_overrides_minimum_run_time(clock):
    tank = Tank()
    load = make_load(tank)
    set_target(load, clock, True)
    load.update_control()
    tank.temp = 65
    load.update_control()
    assert tank.state == "off"


@pytest.mark.parametrize("switch, state, target, age", [
    ("", "off", True, 0), # No switch configured
    ("switch.hw", "unavailable", True, 0),
    ("switch.hw", "on", None, 0), # No valid plan
    ("switch.hw", "off", True, 3600), # Old plan
])
def test_switch_is_left_alone(clock, switch, state, target, age):
    tank = Tank(state=state)
    load = make_load(tank, switch)
    set_target(load, clock, target)
    clock.now += age
    load.update_control()
    assert tank.calls == []


def test_automatic_control_off_never_switches(clock):
    tank = Tank()
    load = make_load(tank, auto_control=False)
    set_target(load, clock, True)
    load.update_control()
    assert tank.calls == []
    assert load.to_dict()["auto_control"] is False and make_load(tank).to_dict()["auto_control"] is True


def test_automatic_control_needs_a_switch():
    config = {"name": "HW", "load_type": "hot_water", "volume_l": 300, "temp_min": 45, "temp_max": 65, "max_charge_power_kw": 3.6, "level_entity_id": "sensor.t"}
    assert validate_load(config) == [] # Off by default
    assert validate_load({**config, "auto_control": True}) == ["Heater Switch Entity ID is required."]
    assert validate_load({**config, "auto_control": True, "switch_entity_id": "switch.hw"}) == []


def test_control_errors_do_not_stop_the_main_loop(clock):
    load = make_load(None)
    load.update_control()


def test_follows_the_real_plan_for_a_day(clock):
    """Replan every 5 minutes with 1 kW of spare solar from 10am to 3pm, as in real use, with a simulated tank."""
    tank = Tank(temp=52.0)
    load = make_load(tank)
    n = 288
    kwh_per_degree = 300 * 4.186 / 3600
    draw_kw = np.zeros(n)
    draw_kw[84:87] = draw_kw[228:231] = 6.0 # 1.5 kWh at 7am and 7pm
    load.forecast_level_delta = lambda time_index: np.array([-draw_kw[(t.hour * 60 + t.minute) // 5] * DT / kwh_per_degree for t in time_index])
    mpc = SimpleNamespace(N_5min=n, dt_5min=DT, soc=None, soc_min_param=None)
    constraints, objective, power = load.build_cvxpy(mpc)
    spare_solar = cp.Parameter(n, nonneg=True)
    grid = cp.Variable(n, nonneg=True)
    problem = cp.Problem(cp.Minimize(cp.sum(objective) + 0.3 * cp.sum(grid) * DT + 0.05 * cp.sum(power) * DT), constraints + [grid >= power - spare_solar])

    start, on = datetime.datetime(2026, 1, 5, tzinfo=TZ), []
    for slot in range(n):
        times = [start + datetime.timedelta(minutes=5 * (slot + i)) for i in range(n)]
        spare_solar.value = np.array([1.0 if 10 <= t.hour < 15 else 0.0 for t in times])
        load.update_mpc_values(mpc, times)
        problem.solve(solver=cp.CLARABEL)
        assert problem.status == "optimal"
        load.get_results(DT)
        load.update_control()
        on.append(tank.state == "on")
        tank.temp += ((3.6 if on[-1] else 0.0) - draw_kw[slot]) * DT / kwh_per_degree
        assert 44 <= tank.temp <= 66
        clock.now += 300

    on = np.array(on)
    starts = int(np.sum(on[1:] & ~on[:-1]) + on[0])
    print("on slots", np.flatnonzero(on), "end temp", tank.temp)
    assert 1 <= starts <= 3
    assert on[120:180].sum() >= 0.9 * on.sum() # Runs while there's spare solar
    assert on.sum() >= 3


@pytest.mark.parametrize("start_temp", [36.0, 44.5])
def test_tank_below_min_is_heated_straight_away(clock, start_temp):
    """Even at night with cheap power later on, and the plan shows the real temperature."""
    tank = Tank(temp=start_temp)
    load = make_load(tank)
    n, kwh_per_degree = 288, 300 * 4.186 / 3600
    load.forecast_level_delta = lambda time_index: np.full(n, -0.04 * DT / kwh_per_degree) # Standing losses only
    constraints, objective, power = load.build_cvxpy(SimpleNamespace(N_5min=n, dt_5min=DT, soc=None, soc_min_param=None))
    price = np.where(np.arange(n) < 72, 0.5, 0.0) # Free in 6 hours
    problem = cp.Problem(cp.Minimize(cp.sum(objective) + cp.sum(cp.multiply(price, power)) * DT), constraints)
    needed_slots = int(np.ceil((45 - start_temp) * kwh_per_degree / (3.6 * DT)))
    for slot in range(needed_slots + 1):
        load.update_mpc_values(SimpleNamespace(N_5min=n, dt_5min=DT), range(n))
        problem.solve(solver=cp.CLARABEL)
        assert problem.status == "optimal"
        results = load.get_results(DT)
        assert results["temp_c"][0] == pytest.approx(tank.temp, abs=0.06) and min(results["soc_percent"]) >= 0
        load.update_control()
        if slot == 0:
            assert tank.state == "on"
        tank.temp += (3.6 if tank.state == "on" else 0.0) * DT / kwh_per_degree
        clock.now += 300
    assert tank.temp >= 45


@pytest.mark.parametrize("temp", [0.0, -127.0, float("nan"), 2000.0])
def test_faulty_temperature_is_not_a_cold_tank(temp):
    with pytest.raises(ValueError):
        make_load(Tank(temp=temp)).update_data()


def test_invalid_plan_leaves_the_switch_alone():
    load = make_load(Tank(state="on"))
    mpc = SimpleNamespace(N_5min=48, dt_5min=DT, soc=None, soc_min_param=None)
    load.build_cvxpy(mpc)
    load.disable_load(mpc)
    load.p_hw.value, load.hw_energy.value = np.zeros(48), np.zeros(49)
    load.get_results(DT)
    assert load.target_on is None


def test_full_tank_is_not_topped_up_constantly():
    load = make_load(Tank(temp=64.5))
    load.build_cvxpy(SimpleNamespace(N_5min=48, dt_5min=DT, soc=None, soc_min_param=None))
    load.update_data()
    load.plan_valid, load.p_max_limit_param.value = True, 3.6
    assert not load._plan_switch(np.full(48, 0.1), DT)[0]


def test_switch_must_be_switchable():
    row = {"name": "HW", "load_type": "hot_water", "temp_min": 45, "temp_max": 65, "volume_l": 300, "level_entity_id": "sensor.t", "max_charge_power_kw": 3.6}
    assert validate_load({**row, "switch_entity_id": "switch.hw"}) == []
    assert validate_load({**row, "switch_entity_id": "sensor.hw"}) == ["Heater Switch Entity ID must be a switch or input_boolean."]
