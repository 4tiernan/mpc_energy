import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

from loads.load_validation import validate_load

HOT_WATER = {"name": "HW", "load_type": "hot_water", "temp_min": "40", "temp_max": "65", "volume_l": "300",
             "level_entity_id": "sensor.tank", "max_charge_power_kw": "3.6", "power_entity_id": "", "reward_cents_per_kwh": "0.0"}
EV = {"name": "EV", "load_type": "ev", "level_entity_id": "sensor.soc", "capacity_kwh": "60", "min_level_limit": "0.0",
      "max_level_limit": "80", "nominal_ac_voltage": "230", "charger_max_current": "32", "car_max_current": "16", "min_charge_current": "6",
      "charge_enable_entity_id": "switch.ev", "charge_current_entity_id": "number.amps", "plugged_in_entity_id": "binary_sensor.plug"}
TIMED = {"name": "Pool", "load_type": "timed", "power_kw": "1", "run_duration_hours": "4", "cycle_hours": 24.0}
SIGENERGY = {**EV, "charger_model": "SigEnergy AC Charger", "charge_enable_entity_id": ""}
BUTTONS = {"charge_start_entity_id": "button.start", "charge_stop_entity_id": "button.stop"}
GENERIC = {**EV, "charger_model": "Generic Binary", "charge_current_entity_id": "", "plugged_in_entity_id": ""}


@pytest.mark.parametrize("row", [HOT_WATER, {**EV, "charger_model": "Tesla API"}, GENERIC, {**SIGENERGY, **BUTTONS}, TIMED])
def test_complete_loads_are_valid(row):
    assert validate_load(row) == []


@pytest.mark.parametrize("row, problem", [
    ({**HOT_WATER, "volume_l": "0.0"}, "Tank Volume must be more than 0."),
    ({**HOT_WATER, "volume_l": ""}, "Tank Volume is required."),
    ({**HOT_WATER, "volume_l": "300L"}, "Tank Volume must be a number."),
    ({**HOT_WATER, "volume_l": "nan"}, "Tank Volume must be a number."),
    ({**HOT_WATER, "temp_max": "40"}, "Max Tank Temp must be higher than Min Tank Temp."),
    ({**HOT_WATER, "level_entity_id": ""}, "Tank Temperature Entity ID is required."),
    ({**HOT_WATER, "level_entity_id": "tank"}, "Tank Temperature Entity ID 'tank' isn't a valid entity ID (e.g. sensor.my_sensor)."),
    ({**HOT_WATER, "name": " "}, "Load Name is required."),
    ({**EV, "capacity_kwh": "0.0"}, "Battery Capacity must be more than 0."),
    ({**EV, "car_max_current": ""}, "Car Max Current is required."),
    ({**EV, "car_max_current": "5"}, "Car Max Current can't be lower than Min Charge Current."),
    ({**EV, "charger_max_current": "5"}, "Charger Max Current can't be lower than Min Charge Current."),
    ({**GENERIC, "charge_enable_entity_id": ""}, "Switch Entity ID is required."),
    (SIGENERGY, "Set both the Charge Start and Charge Stop Button Entity IDs, or the Charge Enable Switch Entity ID."),
    ({**TIMED, "run_duration_hours": "30"}, "Required Runtime can't be longer than the Cycle Period."),
])
def test_problem_is_reported(row, problem):
    assert validate_load(row) == [problem]
