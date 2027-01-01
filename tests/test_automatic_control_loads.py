import datetime
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

from loads.EV_chargers.EV_charger import create_charger_instance
from loads.EV_load import EVLoad
from loads.timed_load import TimedLoad

TZ = datetime.timezone.utc


class FakeHA:
    def __init__(self, switch="off", history=()):
        self.switch, self.history, self.commands, self.requested = switch, list(history), [], []

    def get_state(self, entity_id):
        return {"state": self.switch}

    def set_switch_state(self, entity_id, state):
        self.commands.append(state)
        self.switch = "on" if state else "off"

    def get_history(self, entity_id, start_time=None, end_time=None, type=float, warn_if_empty=True):
        self.requested.append(entity_id)
        now = datetime.datetime.now(TZ)
        return [SimpleNamespace(state=s, time=now - datetime.timedelta(hours=h)) for s, h in self.history]

    def get_numeric_state(self, entity_id):
        return 0.0


def timed_load(ha, **config):
    load = TimedLoad.from_dict({"name": "Pump", "power_kw": 1, "run_duration_hours": 4, "cycle_hours": 24, "switch_entity_id": "switch.pump", **config})
    load.ha, load.local_tz = ha, TZ
    return load


def generic_charger(ha):
    return create_charger_instance({"name": "EV", "charger_model": "Generic Binary", "charge_enable_entity_id": "switch.ev", "charger_max_current": 10, "car_max_current": 10}, ha)


# --- Timed load ---
def test_timed_load_switch_waits_for_automatic_control():
    ha = FakeHA()
    load = timed_load(ha)
    load.p_timed = SimpleNamespace(value=np.array([1.0, 0.0]))
    load.get_results(5 / 60)
    assert ha.commands == [] # Planning never touches the switch
    load.update_control()
    load.update_control()
    assert ha.commands == [True] # Sent once for each plan


@pytest.mark.parametrize("history, remaining", [
    ([("off", 24), ("on", 5), ("off", 3.5)], 2.5),
    ([("on", 30), ("off", 23)], 3.0), # Only the part inside the cycle counts
    ([("off", 24), ("on", 1)], 3.0), # Still running
    ([("off", 24), ("on", 2), ("unavailable", 1)], 3.0),
    ([("off", 24), ("on", 6), ("off", 1)], 0.0),
    ([("off", 24), ("on", 4), ("off", 0.02)], 0.0), # A minute short is too little to plan
    ([], 4.0),
])
def test_timed_load_runtime_comes_from_the_switch(history, remaining):
    ha = FakeHA(history=history)
    load = timed_load(ha, power_entity_id="sensor.pump")
    load.update_data()
    assert load.remaining_runtime_needed == pytest.approx(remaining)
    assert ha.requested == ["switch.pump"]


def test_timed_load_without_a_switch_uses_the_power_entity():
    ha = FakeHA(history=[(0.0, 24), (1.0, 5), (0.0, 3)])
    load = timed_load(ha, switch_entity_id="", power_entity_id="sensor.pump")
    load.update_data()
    assert load.remaining_runtime_needed == pytest.approx(2.0, abs=0.1)


# --- Generic Binary charger ---
def test_generic_charger_switch_waits_for_automatic_control():
    ha = FakeHA()
    charger = generic_charger(ha)
    charger.set_target_charge_rate(2.3, EVLoad.EV_MODE_SOLAR_SMART)
    charger.update_state()
    assert ha.commands == []
    charger.update() # Only called while Automatic Control is on
    charger.update()
    assert ha.commands == [True]
    charger.set_target_charge_rate(0.0, EVLoad.EV_MODE_SOLAR_SMART)
    charger.update()
    assert ha.commands == [True] # Too soon after the last command
    charger.last_control_entity_update_time = 0.0
    charger.update()
    assert ha.commands == [True, False]


def disable(charger):
    """What EVLoad.get_results sends when the mode changes to Charging Disabled."""
    charger.set_target_charge_rate(0.0, None)
    charger.set_target_charge_rate(2.3, EVLoad.EV_MODE_DISABLED)


def test_generic_charger_disabled_stops_once_then_allows_manual_control():
    ha = FakeHA("on")
    charger = generic_charger(ha)
    disable(charger)
    charger.update()
    assert ha.commands == [False]
    ha.switch = "on" # Turned on manually
    charger.last_control_entity_update_time = 0.0
    charger.set_target_charge_rate(0.0, EVLoad.EV_MODE_DISABLED)
    charger.update()
    assert ha.commands == [False]


def test_old_stop_request_does_not_stop_a_manual_charge():
    ha = FakeHA("on")
    charger = generic_charger(ha)
    disable(charger) # While Automatic Control was off
    charger.stop_requested_time = time.time() - 600
    charger.update()
    assert ha.commands == []
