import datetime
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

import unit_check
from ha_api import History
from loads.EV_chargers.EV_charger import create_charger_instance
from loads.optional_loads import create_load_instance
from unit_check import EntityUnit, find_unit_problems, load_entities, plant_entities, retailer_entities, unit_problem

TIMED = {"name": "Workshop", "load_type": "timed", "power_kw": 1, "run_duration_hours": 4, "cycle_hours": 24, "power_entity_id": "sensor.plug"}
EV = {"name": "EV", "load_type": "ev", "charger_model": "Generic Binary", "power_entity_id": "sensor.plug", "charge_enable_entity_id": "switch.ev",
      "charger_max_current": 32, "car_max_current": 32}
HOT_WATER = {"name": "HW", "load_type": "hot_water", "volume_l": 300, "temp_min": 40, "temp_max": 65, "power_entity_id": "sensor.plug"}


class FakeHA:
    def __init__(self, power):
        self.power = power

    def get_numeric_state(self, entity_id):
        return self.power

    def get_history(self, entity_id, start_time=None, end_time=None, **kwargs):
        return [History(state=self.power, time=start_time)]


@pytest.mark.parametrize("config, unit_key", [(TIMED, "power_unit"), (EV, "power_unit"), (HOT_WATER, "hw_power_unit_scale")])
@pytest.mark.parametrize("unit, power", [("W", 2000.0), ("kW", 2.0), (None, 2.0)]) # Loads saved before the setting existed are in kW
def test_load_power_is_converted_to_kw(config, unit_key, unit, power):
    load = create_load_instance({**config, unit_key: unit} if unit else config)
    load.ha, load.local_tz = FakeHA(power), datetime.timezone.utc
    assert load.get_power_kw() == pytest.approx(2.0)
    assert [b.avg_state for b in load.get_historical_power(hours=0.25)] == pytest.approx([2.0] * 4)


def test_charger_power_is_converted_to_kw():
    assert create_charger_instance({**EV, "power_unit": "W"}, FakeHA(2000.0)).get_power_kw() == pytest.approx(2.0)
    assert create_charger_instance(EV, FakeHA(2.0)).get_power_kw() == pytest.approx(2.0)


def state(unit):
    return {"attributes": {"unit_of_measurement": unit} if unit else {}}


@pytest.mark.parametrize("units, actual, ok", [
    (("kW",), "kW", True), (("kW",), "W", False), (("W",), "kW", False), (("kW",), "MW", False),
    (("°C",), "°C", True), (("°C",), "°F", False), (("%",), "kWh", False), (("$/kWh",), "$ / kWh", True),
    (("kW",), None, True), # No unit to compare
])
def test_unit_problem(units, actual, ok):
    problem = unit_problem(EntityUnit("Power", "sensor.x", units), state(actual))
    assert (problem is None) == ok


def test_problem_messages():
    entity = EntityUnit("Workshop: Power Entity ID", "sensor.plug", ("kW",))
    assert unit_problem(entity, state("W")) == ("Workshop: Power Entity ID 'sensor.plug' is in W, but kW is expected. "
                                               "Change its unit setting to W, or its power will be read as 1000 times too high.")
    assert "was not found" in unit_problem(entity, None)


def test_expected_units_follow_the_settings():
    assert load_entities({**TIMED, "power_unit": "W"}) == [EntityUnit("Workshop: Power Entity ID", "sensor.plug", ("W",))]
    assert load_entities({**TIMED, "power_entity_id": ""}) == []
    # Numbers can be entered instead of an entity
    plant = plant_entities({"power_unit_scale": "W", "export_max_power_limit_entry": "5.5", "load_power_entity_id": "sensor.load"})
    assert plant == [EntityUnit("Load Power Entity", "sensor.load", ("W",))]
    assert retailer_entities({"energy_retailer": "amber", "flow_import_price_entity_id": "sensor.price"}) == []


def test_find_unit_problems(monkeypatch):
    class Response:
        def __init__(self, status_code, body=None):
            self.status_code, self.body = status_code, body

        def raise_for_status(self):
            if self.status_code >= 400:
                raise requests.HTTPError(str(self.status_code))

        def json(self):
            return self.body

    responses = {"sensor.good": Response(200, state("kW")), "sensor.bad": Response(200, state("W")), "sensor.gone": Response(404), "sensor.down": Response(502)}
    monkeypatch.setitem(sys.modules, "const", SimpleNamespace(HA_TOKEN="test", HA_API_URL="http://ha"))
    monkeypatch.setattr(unit_check.requests, "get", lambda url, **kwargs: responses[url.rsplit("/", 1)[1]])

    def check(*ids):
        return find_unit_problems([EntityUnit("Power", f"sensor.{i}", ("kW",)) for i in ids])

    assert [("is in W" in p, "not found" in p) for p in check("good", "bad", "gone")] == [(True, False), (False, True)]
    assert check("down", "bad") == [] # Home Assistant isn't available, so nothing can be said about the units
