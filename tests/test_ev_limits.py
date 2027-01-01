import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

from loads import optional_loads
from loads.EV_chargers.EV_charger import create_charger_instance

BASE = {"name": "EV", "load_type": "ev", "nominal_ac_voltage": "230", "min_charge_current": "6", "plugged_in_entity_id": "plug", "charge_enable_entity_id": "switch",
        "charge_current_entity_id": "current"}
MODELS = ["SigEnergy AC Charger", "Generic Binary", "Tesla API"]


def make_charger(model, guest=False, states=None, **limits):
    states = {"plug": "on", "switch": "off", **(states or {})}
    ha = SimpleNamespace(get_state=lambda e: {"state": states[e]}, get_boolean_state=lambda e, default=False: states[e] == "on")
    charger = create_charger_instance({**BASE, "charger_model": model, **limits}, ha)
    charger.set_guest_mode(guest)
    charger.update_state()
    return charger


def limits(charger_a, car_a, charger_3ph, car_3ph):
    return {"charger_max_current": charger_a, "car_max_current": car_a, "charger_three_phase": charger_3ph, "car_three_phase": car_3ph}


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("config, kw", [
    (limits(32, 16, True, True), 11.04), (limits(16, 32, True, True), 11.04),
    (limits(32, 32, True, False), 7.36), (limits(32, 32, False, True), 7.36), (limits(32, 16, True, False), 3.68),
])
def test_home_ev_uses_the_lower_limits(model, config, kw):
    assert make_charger(model, **config).max_charge_power_kw == pytest.approx(kw)


@pytest.mark.parametrize("model, kw", [("SigEnergy AC Charger", 22.08), ("Generic Binary", 22.08), ("Tesla API", 3.68)]) # The Tesla API only controls the home car
def test_guest_ev_is_only_limited_by_the_charger(model, kw):
    charger = make_charger(model, guest=True, **limits(32, 16, True, False))
    assert charger.max_charge_power_kw == pytest.approx(kw)
    charger.set_guest_mode(False)
    charger.update_state()
    assert charger.max_charge_power_kw == pytest.approx(3.68)


@pytest.mark.parametrize("state, kw", [("on", 11.04), ("off", 3.68)])
def test_tesla_phase_entity_overrides_the_settings(state, kw):
    charger = make_charger("Tesla API", states={"phases": state}, three_phase_available_entity_id="phases", **limits(16, 16, state == "off", state == "off"))
    assert charger.max_charge_power_kw == pytest.approx(kw)


@pytest.mark.parametrize("model, old, kw", [
    ("SigEnergy AC Charger", {"three_phase_available": True}, 11.04), ("SigEnergy AC Charger", {}, 3.68),
    ("Generic Binary", {"three_phase_available": True}, 3.68), ("Tesla API", {"three_phase_available": True}, 3.68),
    ("Tesla API", {"three_phase_available_entity_id": "phases"}, 11.04),
])
def test_saved_loads_keep_their_power(tmp_path, monkeypatch, model, old, kw):
    path = tmp_path / "loads.json"
    monkeypatch.setenv("MPC_OPTIONAL_LOADS_PATH", str(path))
    path.write_text(json.dumps([{**BASE, "charger_model": model, "max_charge_current": "16", **old}, {"name": "HW", "load_type": "hot_water"}]))

    ev, hot_water = optional_loads.load_optional_loads()
    assert hot_water == {"name": "HW", "load_type": "hot_water"}
    assert (ev["charger_max_current"], ev["car_max_current"]) == ("16", "16") and "max_charge_current" not in ev
    assert make_charger(model, states={"phases": "on"}, **ev).max_charge_power_kw == pytest.approx(kw)

    optional_loads.save_optional_loads([{**ev, "charger_max_current": "32"}]) # Changes aren't overwritten when loaded again
    assert optional_loads.load_optional_loads()[0]["charger_max_current"] == "32"


@pytest.mark.parametrize("model", MODELS)
def test_configurator_page_shows_and_converts_limits(tmp_path, monkeypatch, model):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "test")
    from streamlit.testing.v1 import AppTest
    path = tmp_path / "loads.json"
    monkeypatch.setenv("MPC_OPTIONAL_LOADS_PATH", str(path))
    path.write_text(json.dumps([{**BASE, "charger_model": model, "level_entity_id": "sensor.soc", "capacity_kwh": "60", "max_charge_current": "16"}]))
    page = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "mpc_energy/web_dashboard/pages/optional_loads_page.py"), default_timeout=30)
    monkeypatch.setattr("web_dashboard.common.render_sidebar", lambda: None)
    page.run()
    assert not page.exception
    assert (page.text_input(key="ev_charger_max_a_0").value, page.text_input(key="ev_car_max_a_0").value) == ("16", "16")
    page.text_input(key="ev_charger_max_a_0").set_value("32")
    page.checkbox(key="ev_charger_3ph_0").check()
    page.run()
    row = page.session_state["optional_load_rows"][0]
    assert (row["charger_max_current"], row["car_max_current"], row["charger_three_phase"], row["car_three_phase"]) == ("32", "16", True, False)
