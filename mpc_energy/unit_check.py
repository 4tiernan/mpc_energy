# Checks that the entities entered in the Web UI are in the units MPC Energy expects, as a wrong unit isn't otherwise
# noticed: e.g. a plug reporting 5 W read as 5 kW hides the whole house load from the plan.
from dataclasses import dataclass
from typing import Any

import requests

from mpc_logger import STICKY, logger

POWER_UNITS = ("kW", "W")
REQUEST_TIMEOUT_S = 5


@dataclass(frozen=True)
class EntityUnit:
    """An entity entered by the user, and the units it can be in."""
    label: str
    entity_id: str
    units: tuple[str, ...]


def power_scale_factor(unit: Any) -> float:
    """Converts a power in this unit to kW."""
    return 0.001 if unit == "W" else 1.0


def _expected(config: dict[str, Any], fields: list[tuple[str, str, tuple[str, ...]]], prefix: str = "") -> list[EntityUnit]:
    """The (key, label, units) fields that are set to an entity. Blank fields and numbers typed instead of an entity are left out."""
    expected = []
    for key, label, units in fields:
        entity_id = str(config.get(key) or "").strip()
        try:
            float(entity_id)
        except ValueError:
            if "." in entity_id:
                expected.append(EntityUnit(prefix + label, entity_id, units))
    return expected


def load_entities(row: dict[str, Any]) -> list[EntityUnit]:
    """Entities with a unit in an optional load's settings."""
    load_type = row.get("load_type")
    power_unit = (row.get("power_unit") or "kW",)
    if load_type == "ev":
        fields = [("level_entity_id", "Battery SOC Entity ID", ("%",)), ("power_entity_id", "Charger Power Entity ID", power_unit)]
        if row.get("charger_model") != "Generic Binary":
            fields.append(("charge_current_entity_id", "Charge Current Entity ID", ("A",)))
    elif load_type == "hot_water":
        fields = [("level_entity_id", "Tank Temperature Entity ID", ("°C",)),
                  ("power_entity_id", "Heater Power Entity ID", (row.get("hw_power_unit_scale") or "kW",))]
    elif load_type == "timed":
        fields = [("power_entity_id", "Power Entity ID", power_unit)]
    else:
        fields = []
    return _expected(row, fields, prefix=f"{row.get('name') or 'Optional load'}: ")


def plant_entities(config: dict[str, Any]) -> list[EntityUnit]:
    """Entities with a unit on the Plant Configuration page."""
    power = (config.get("power_unit_scale") or "kW",)
    return _expected(config, [
        ("pv_max_power_limit_entry", "PV Max Power Limit", power),
        ("import_max_power_limit_entry", "Import Max Power Limit", power),
        ("export_max_power_limit_entry", "Export Max Power Limit", power),
        ("battery_max_discharge_power_limit_entry", "Battery Max Discharge", power),
        ("battery_max_charge_power_limit_entry", "Battery Max Charge", power),
        ("inverter_max_power_limit_entry", "Inverter Max Power", power),
        ("load_power_entity_id", "Load Power Entity", power),
        ("solar_power_entity_id", "Solar Power Entity", power),
        ("battery_power_entity_id", "Battery Power Entity", power),
        ("grid_power_entity_id", "Grid Power Entity", power),
        ("inverter_power_entity_id", "Inverter Power Entity", power),
        ("battery_soc_entity_id", "Battery SOC Entity", ("%",)),
        ("backup_soc_entry", "Backup SOC", ("%",)),
        ("charge_cutoff_soc_entry", "Charge Cutoff SOC", ("%",)),
        ("battery_rated_capacity_entry", "Battery Rated Capacity", ("kWh",)),
        ("battery_kwh_till_full_entity_id", "Battery kWh Till Full Entity", ("kWh",)),
        ("battery_stored_energy_entity_id", "Battery Stored Energy Entity", ("kWh",)),
        ("plant_daily_import_kwh_entity_id", "Daily Import kWh Entity", ("kWh",)),
        ("plant_daily_export_kwh_entity_id", "Daily Export kWh Entity", ("kWh",)),
        ("pv_limiter_entity_id", "PV Limiter Entity", power),
        ("battery_discharge_limiter_entity_id", "Battery Discharge Limiter", power),
        ("battery_charge_limiter_entity_id", "Battery Charge Limiter", power),
        ("export_limiter_entity_id", "Export Limiter Entity", power),
        ("import_limiter_entity_id", "Import Limiter Entity", power),
        ("ems_power_limit_entity_id", "EMS Power Limit Entity", power),
    ])


def solar_entities(config: dict[str, Any]) -> list[EntityUnit]:
    """Entities with a unit on the Solar Forecast Configuration page. Power This Hour isn't used, so it isn't checked."""
    return _expected(config, [
        ("solcast_forecast_today_entity_id", "Today's Forecast Entity", ("kWh",)),
        ("solcast_forecast_tomorrow_entity_id", "Tomorrow's Forecast Entity", ("kWh",)),
        *((f"solcast_forecast_day_{day}_entity_id", f"Day {day} Forecast Entity", ("kWh",)) for day in range(3, 8)),
        ("solcast_solar_kwh_remaining_today_entity_id", "Remaining Today Entity", ("kWh",)),
    ])


def retailer_entities(config: dict[str, Any]) -> list[EntityUnit]:
    """Entities with a unit on the Retailer Configuration page. Only Flow Power uses entities."""
    if config.get("energy_retailer") != "flow":
        return []
    price = ("$/kWh",) # The only unit Flow Power prices are converted from
    return _expected(config, [
        ("flow_import_price_entity_id", "Import Price Entity ID", price),
        ("flow_export_price_entity_id", "Export Price Entity ID", price),
        ("flow_price_forecast_entity_id", "Price Forecast Entity ID", price),
    ])


def _normalise(unit: str) -> str:
    return unit.replace(" ", "").replace("º", "°")


def unit_problem(entity: EntityUnit, state: dict[str, Any] | None) -> str | None:
    """What's wrong with an entity's unit, worded for the user. state is its Home Assistant state, or None if it doesn't exist."""
    if state is None:
        return f"{entity.label} '{entity.entity_id}' was not found in Home Assistant. Check the entity ID, and that it isn't disabled."
    unit = (state.get("attributes") or {}).get("unit_of_measurement")
    if not unit: # e.g. an input_number or template sensor without a unit, so there's nothing to compare
        return None
    if _normalise(str(unit)) in entity.units: # Case matters, e.g. mW and MW
        return None
    problem = f"{entity.label} '{entity.entity_id}' is in {unit}, but {' or '.join(entity.units)} is expected."
    if unit in POWER_UNITS and entity.units[0] in POWER_UNITS:
        return f"{problem} Change its unit setting to {unit}, or its power will be read as 1000 times too {'high' if unit == 'W' else 'low'}."
    return f"{problem} Its values will be read incorrectly."


def find_unit_problems(entities: list[EntityUnit]) -> list[str]:
    """
    Check entities against Home Assistant. Makes its own requests with a timeout, rather than using HomeAssistantAPI, as
    that waits for Home Assistant to come back if it's down, which would hang a settings page.
    """
    import const # Needs the Home Assistant token, which the rest of this module (used by every load) does not

    problems = []
    headers = {"Authorization": f"Bearer {const.HA_TOKEN}"}
    for entity in entities:
        try:
            response = requests.get(f"{const.HA_API_URL}/api/states/{entity.entity_id}", headers=headers, timeout=REQUEST_TIMEOUT_S)
            if response.status_code != 404:
                response.raise_for_status()
            state = None if response.status_code == 404 else response.json()
        except (requests.RequestException, ValueError) as e:
            logger.info(f"Couldn't check the units of the configured entities. Error: {e}")
            break # The rest would fail too
        problem = unit_problem(entity, state)
        if problem:
            problems.append(problem)
    return problems


def log_unit_problems(entities: list[EntityUnit]) -> list[str]:
    """Check entities, and log an error for each problem."""
    problems = find_unit_problems(entities)
    for problem in problems:
        logger.error(problem, extra=STICKY)
    return problems
