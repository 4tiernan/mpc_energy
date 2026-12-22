import datetime
import sys
from pathlib import Path
from types import SimpleNamespace

import cvxpy as cp
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

import loads.HW_load as hw
from ha_api import History
from loads.load_validation import validate_load
from loads.sanitisation import INTERVAL_SECONDS, SanitisationTracker, choose_sanitise_slot

TZ = datetime.timezone.utc
HOUR = 3600
DAY = 24 * HOUR
KWH_PER_DEGREE = 300 * 4.186 / 3600
CONFIG = {"name": "HW", "load_type": "hot_water", "volume_l": 300, "temp_min": 45, "temp_max": 70, "max_charge_power_kw": 3.6,
          "level_entity_id": "sensor.t", "switch_entity_id": "switch.hw", "auto_control": True, "sanitise_enabled": True, "sanitise_temp": 65}


def test_tracker_needs_the_temperature_to_hold():
    tracker = SanitisationTracker(60, now=0)
    tracker.add_reading(85, 100) # Glitch
    tracker.add_reading(50, 130)
    assert tracker.last_reached is None
    tracker.add_reading(60, 1000)
    tracker.add_reading(59.5, 1400) # Cooling after the heater stopped right at the temperature
    assert tracker.last_reached == 1400
    start, end = tracker.window()
    assert 4 * DAY < start - 1400 < end - 1400 < INTERVAL_SECONDS


def test_slot_is_the_cheapest_before_the_deadline():
    price = np.full(100, 0.3)
    price[40:50], price[80:90] = 0.1, 0.01
    assert choose_sanitise_slot(2, 10, 5, np.zeros(100), 3.6, price, 1 / 12, latest_slot=60) == (50, 10)
    assert choose_sanitise_slot(2, 10, 5, np.zeros(100), 3.6, price, 1 / 12, latest_slot=0) == (10, 10) # Due now
    assert choose_sanitise_slot(2, 10, 5, np.zeros(100), 3.6, price, 1 / 12, latest_slot=99, earliest_slot=60) == (90, 10)
    assert choose_sanitise_slot(2, 10, 5, np.zeros(100), 3.6, price, 1 / 12, latest_slot=200, earliest_slot=150) == (0, 0) # After the forecast


def test_solar_is_used_instead_of_heating():
    solar = np.zeros(100)
    solar[30:60] = -2.0
    slot, heating = choose_sanitise_slot(2, 10, 5, solar, 3.6, np.full(100, 0.3), 1 / 12, latest_slot=90)
    assert heating == 0 and 45 <= slot <= 55


class Tank:
    def __init__(self, clock, temp=50.0, thermostat=80.0, history=()):
        self.clock, self.temp, self.thermostat, self.history = clock, temp, thermostat, history
        self.state, self.notifications = "off", []

    def get_state(self, entity): return {"state": self.state}

    def get_numeric_state(self, entity): return self.temp

    def get_history(self, entity, **_): return [History(temp, datetime.datetime.fromtimestamp(t, TZ)) for temp, t in self.history]

    def call_service(self, domain, service, data): self.state = service.removeprefix("turn_")

    def create_persistent_notification(self, **kwargs): self.notifications.append(self.clock.now)


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=float(datetime.datetime(2026, 1, 5, tzinfo=TZ).timestamp()))
    monkeypatch.setattr(hw, "time", SimpleNamespace(time=lambda: clock.now))
    return clock


def run(clock, tank, days, horizon_days, step_slots=1, **config):
    """Run the real plan and switch control against a simulated tank with cheap power from 11am to 2pm. Returns the temperature every 5 minutes."""
    load = hw.HWLoad.from_dict({**CONFIG, **config})
    load.ha, load.local_tz = tank, TZ
    n, dt = horizon_days * 288, 1 / 12

    def draw_kw(when):
        hour = when % DAY / HOUR
        return 6.0 if 7 <= hour < 7.25 or 19 <= hour < 19.25 else 0.1

    load.forecast_level_delta = lambda times: np.array([-draw_kw(t.timestamp()) * dt / KWH_PER_DEGREE for t in times])
    mpc = SimpleNamespace(N_5min=n, dt_5min=dt, soc=None, soc_min_param=None, demand_tarrif=False, solar_5min=np.zeros(n), load_5min=np.zeros(n),
                          prices_sell=np.zeros(n))
    constraints, objective, power = load.build_cvxpy(mpc)
    price = cp.Parameter(n, nonneg=True)
    problem = cp.Problem(cp.Minimize(cp.sum(objective) + cp.sum(cp.multiply(price, power)) * dt), constraints)
    assert problem.is_dcp(dpp=True)
    temps, planned_max = [], []
    for step in range(days * 288):
        if step % step_slots == 0:
            times = [datetime.datetime.fromtimestamp(clock.now + 300 * i, TZ) for i in range(n)]
            mpc.prices_buy = price.value = np.array([0.1 if 11 <= t.hour < 14 else 0.3 for t in times])
            load.update_mpc_values(mpc, times)
            problem.solve(solver=cp.CLARABEL)
            assert problem.status == "optimal"
            planned_max.append(max(load.get_results(dt)["temp_c"]))
        load.update_control()
        heat = 3.6 if tank.state == "on" and tank.temp < tank.thermostat else 0.0
        tank.temp += (heat - draw_kw(clock.now)) * dt / KWH_PER_DEGREE
        temps.append(tank.temp)
        clock.now += 300
    return load, np.array(temps), np.array(planned_max)


@pytest.mark.parametrize("sanitise_temp, temp_max", [(65, 70), (65, 65), (70, 75)])
def test_tank_is_sanitised_at_a_cheap_time(clock, sanitise_temp, temp_max):
    tank = Tank(clock)
    load, temps, _ = run(clock, tank, days=2, horizon_days=2, sanitise_temp=sanitise_temp, temp_max=temp_max)
    reached = np.flatnonzero(temps >= sanitise_temp)
    assert len(reached) and 11 <= reached[0] % 288 / 12 <= 14.5
    assert load.sanitise_tracker.last_reached is not None and load.sanitising_since is None
    assert temps.max() <= temp_max + 1


def test_every_seven_day_plan_reaches_the_temperature(clock):
    """Reached 2 days ago, or just now: either way each 7 day plan includes it."""
    for days_ago in (2, 0):
        start = clock.now - days_ago * DAY - HOUR
        tank = Tank(clock, history=[(66, start), (50, start + HOUR)])
        _, _, planned_max = run(clock, tank, days=1, horizon_days=7, step_slots=144)
        assert planned_max.min() >= 65


def test_not_repeated_straight_after(clock):
    """Keeping a hot tank hot is cheap, but it's only needed weekly."""
    tank = Tank(clock, temp=65.0, history=[(66, clock.now - HOUR)])
    load, temps, _ = run(clock, tank, days=2, horizon_days=2, step_slots=2)
    assert load.sanitising_since is None and not load.sanitise_energy_param.value.any()
    assert temps[-1] < 65


def test_weekly_deadline_is_kept(clock):
    """The plan keeps moving forward, but it can't keep putting it off."""
    start = clock.now - 6 * DAY
    tank = Tank(clock, history=[(66, start), (50, start + HOUR)])
    _, temps, _ = run(clock, tank, days=2, horizon_days=2)
    assert np.argmax(temps >= 65) * 300 <= DAY + HOUR and temps.max() >= 65


def test_low_thermostat_is_reported_and_retried(clock):
    tank = Tank(clock, thermostat=55.0)
    load, temps, _ = run(clock, tank, days=2, horizon_days=2)
    assert temps.max() < 65 and len(tank.notifications) >= 1
    assert all(gap >= DAY for gap in np.diff(tank.notifications)) # Not retried constantly


def test_defaults_to_on_with_automatic_control():
    config = {k: v for k, v in CONFIG.items() if k not in ("sanitise_enabled", "sanitise_temp")}
    assert hw.HWLoad.from_dict(config).sanitise_temp == 65
    assert hw.HWLoad.from_dict({**config, "auto_control": False}).sanitise_temp == 0
    assert hw.HWLoad.from_dict({**config, "sanitise_enabled": False}).sanitise_temp == 0 # Turned off by the user


def test_off_by_default(clock):
    load, _, _ = run(clock, Tank(clock), days=1, horizon_days=1, step_slots=48, sanitise_enabled=False)
    assert load.sanitise_temp == 0 and not load.sanitise_energy_param.value.any()


def test_temperature_below_65_is_rejected():
    assert validate_load(CONFIG) == []
    assert validate_load({**CONFIG, "sanitise_temp": 64}) == ["Min Weekly Sanitisation Temp can't be less than 65°C."]
    assert validate_load({**CONFIG, "temp_max": 64}) == ["Max Tank Temp can't be lower than the Min Weekly Sanitisation Temp."]
    assert hw.HWLoad.from_dict({**CONFIG, "sanitise_temp": 60}).sanitise_temp == 65


def test_startup_builds_the_forecast(clock):
    load = hw.HWLoad.from_dict(CONFIG)
    load.ha, load.local_tz = Tank(clock), TZ
    calls = []
    load.get_level_delta_avg = lambda **kwargs: calls.append(kwargs) or {}
    load.prepare_forecast()
    assert calls == [{"days_ago": load.level_delta_history_days()}] and load.sanitise_tracker is not None

    def fail(**_): raise RuntimeError("no history")
    load.get_level_delta_avg = fail
    load.prepare_forecast() # Doesn't stop startup
