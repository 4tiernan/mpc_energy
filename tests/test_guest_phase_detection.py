import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

from loads.EV_chargers import phase_detection, sigenergy_ac_charger
from loads.EV_chargers.EV_charger import create_charger_instance
from loads.EV_load import EVLoad

CONFIG = {"name": "Guest", "load_type": "ev", "charger_model": "SigEnergy AC Charger", "capacity_kwh": 60, "min_charge_current": 6, "charger_max_current": 16, "car_max_current": 16,
          "charger_three_phase": True, "car_three_phase": True, "plugged_in_entity_id": "state", "power_entity_id": "power", "charge_current_entity_id": "current"}


class Rig:
    def __init__(self, monkeypatch, guest=True, **config):
        self.now = 1000.0
        clock = SimpleNamespace(time=lambda: self.now)
        monkeypatch.setattr(phase_detection, "time", clock)
        monkeypatch.setattr(sigenergy_ac_charger, "time", clock)
        self.states = {}
        ha = SimpleNamespace(get_state=lambda e: {"state": self.states[e]}, get_numeric_state=lambda e: float(self.states[e]))
        self.config = {**CONFIG, **config}
        self.charger = create_charger_instance(self.config, ha)
        self.charger.set_guest_mode(guest)

    def run(self, seconds, power, current, state="charging"):
        """Poll every 10 seconds, as the main loop does."""
        self.states = {"state": state, "power": power, "current": current}
        for _ in range(int(seconds / 10)):
            self.charger.update_state()
            self.now += 10
        return self.charger.available_phases


# Readings from a real single phase EV and a three phase Tesla
@pytest.mark.parametrize("power, current, phases", [(1.25, 6, 1), (1.39, 7, 1), (1.84, 9, 1), (4.40, 6, 3), (6.60, 9, 3), (0.3, 6, 3),
                                                    (3.66, 32, 1), (1.8, 32, 1), (11.0, 32, 3), (4.4, 32, 3)]) # EVs limiting themselves below the set current
def test_phases_from_real_readings(monkeypatch, power, current, phases):
    assert Rig(monkeypatch).run(120, power, current) == phases


def test_power_limits_follow_the_detected_phases(monkeypatch):
    rig = Rig(monkeypatch)
    assert rig.run(60, 1.25, 6) == 3 # Not confirmed yet
    rig.run(60, 1.25, 6)
    assert (rig.charger.min_charge_power_kw, rig.charger.max_charge_power_kw) == pytest.approx((1.38, 3.68))


def test_result_kept_until_unplugged(monkeypatch):
    rig = Rig(monkeypatch)
    rig.run(120, 1.25, 6)
    assert rig.run(600, 0, 6, "ev_ready") == 1
    assert rig.run(60, 0, 6, "unavailable") == 1
    assert rig.run(10, 0, 6, "not_connected") == 3


def test_three_phase_ev_tapering_is_not_single_phase(monkeypatch):
    rig = Rig(monkeypatch)
    rig.run(120, 11, 16)
    assert rig.run(600, 3.5, 16) == 3


def test_missed_ev_swap_is_corrected(monkeypatch):
    rig = Rig(monkeypatch)
    rig.run(120, 1.25, 6)
    rig.run(20, 0, 6, "preparing")
    assert rig.run(60, 4.4, 6) == 3
    rig.run(20, 0, 6, "preparing")
    assert rig.run(120, 1.25, 6) == 1


def test_lagging_power_after_current_drop_is_ignored(monkeypatch):
    rig = Rig(monkeypatch)
    rig.run(120, 3.5, 16)
    assert rig.run(10, 3.5, 6) == 1
    assert rig.run(60, 1.25, 6) == 1


@pytest.mark.parametrize("guest, config", [(False, {}), (True, {"power_entity_id": ""})])
def test_not_detected_without_guest_mode_or_power(monkeypatch, guest, config):
    assert Rig(monkeypatch, guest, **config).run(120, 1.25, 6) == 3


def test_detection_triggers_one_replan(monkeypatch):
    rig = Rig(monkeypatch)
    ev = EVLoad.from_dict(rig.config)
    ev.set_charger(rig.charger)
    ev.ev_charging_mode_selector = SimpleNamespace(state=EVLoad.EV_MODE_GUEST_SOLAR_SMART)
    ev.ready_by_time_selector = SimpleNamespace(state="NA")
    rig.run(20, 1.25, 6)
    ev.settings_changed()
    assert not ev.settings_changed()
    rig.run(120, 1.25, 6)
    assert ev.settings_changed()
    assert not ev.settings_changed()
