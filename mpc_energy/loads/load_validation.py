# Checks an optional load's settings before they're saved, so a missed field is caught on the config page rather than
# quietly breaking the load's forecast (e.g. a hot water tank with a volume of 0 L).
import math
import re
from typing import Any

from loads.sanitisation import MIN_SANITISE_TEMP

ENTITY_ID_PATTERN = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")


def validate_load(row: dict[str, Any]) -> list[str]:
    """Problems that stop this load from working, worded for the user. Empty if it's ready to save."""
    problems: list[str] = []

    def number(key: str, label: str, positive: bool = True) -> float | None:
        """Check a number. Blank is only allowed if it doesn't have to be positive. Returns None if it isn't valid."""
        text = str(row.get(key) if row.get(key) is not None else "").strip()
        if not text and not positive:
            return 0.0
        try:
            value = float(text)
        except ValueError:
            value = math.nan
        if not math.isfinite(value):
            problems.append(f"{label} must be a number." if text else f"{label} is required.")
            return None
        if value < 0 or (positive and value == 0):
            problems.append(f"{label} must be more than 0." if positive else f"{label} can't be negative.")
            return None
        return value

    def entity(key: str, label: str, required: bool = True) -> None:
        text = str(row.get(key) or "").strip()
        if not text:
            if required:
                problems.append(f"{label} is required.")
        elif not ENTITY_ID_PATTERN.match(text):
            problems.append(f"{label} '{text}' isn't a valid entity ID (e.g. sensor.my_sensor).")

    if not str(row.get("name") or "").strip():
        problems.append("Load Name is required.")

    load_type = row.get("load_type")
    if load_type == "hot_water":
        temp_min = number("temp_min", "Min Tank Temp")
        temp_max = number("temp_max", "Max Tank Temp")
        if temp_min is not None and temp_max is not None and temp_max <= temp_min:
            problems.append("Max Tank Temp must be higher than Min Tank Temp.")
        entity("level_entity_id", "Tank Temperature Entity ID")
        number("volume_l", "Tank Volume")
        number("max_charge_power_kw", "Rated Power")
        entity("power_entity_id", "Heater Power Entity ID", required=False)
        if row.get("sanitise_enabled"):
            sanitise_temp = number("sanitise_temp", "Min Weekly Sanitisation Temp")
            if sanitise_temp is not None and sanitise_temp < MIN_SANITISE_TEMP:
                problems.append(f"Min Weekly Sanitisation Temp can't be less than {MIN_SANITISE_TEMP:.0f}°C.")
            elif sanitise_temp is not None and temp_max is not None and temp_max < sanitise_temp:
                problems.append("Max Tank Temp can't be lower than the Min Weekly Sanitisation Temp.")
        entity("switch_entity_id", "Heater Switch Entity ID", required=bool(row.get("auto_control"))) # Only needed to control the heater
        switch = str(row.get("switch_entity_id") or "").strip()
        if "." in switch and switch.split(".")[0] not in ("switch", "input_boolean"):
            problems.append("Heater Switch Entity ID must be a switch or input_boolean.")

    elif load_type == "ev":
        entity("level_entity_id", "Battery SOC Entity ID")
        number("capacity_kwh", "Battery Capacity")
        level_min = number("min_level_limit", "Min Battery SOC", positive=False)
        number("optimal_daily_min_soc", "Optimal Daily Min SOC", positive=False)
        level_max = number("max_level_limit", "Max Battery SOC")
        if level_min is not None and level_max is not None and level_max <= level_min:
            problems.append("Max Battery SOC must be higher than Min Battery SOC.")

        number("nominal_ac_voltage", "Nominal AC Voltage")
        charger_model = row.get("charger_model")
        if charger_model == "Generic Binary":
            number("charger_max_current", "Charger Rated Current")
            number("car_max_current", "Car Max Current")
            entity("charge_enable_entity_id", "Switch Entity ID")
            entity("plugged_in_entity_id", "EV Plugged In Entity ID", required=False)
        else:
            current_min = number("min_charge_current", "Min Charge Current", positive=False)
            for key, label in (("charger_max_current", "Charger Max Current"), ("car_max_current", "Car Max Current")):
                current_max = number(key, label)
                if current_min is not None and current_max is not None and current_max < current_min:
                    problems.append(f"{label} can't be lower than Min Charge Current.")
            entity("charge_current_entity_id", "Charge Current Entity ID")
            if charger_model == "SigEnergy AC Charger":
                entity("plugged_in_entity_id", "Charger State Entity ID")
                entity("charge_enable_entity_id", "Charge Enable Switch Entity ID", required=False)
                entity("charge_start_entity_id", "Charge Start Button Entity ID", required=False)
                entity("charge_stop_entity_id", "Charge Stop Button Entity ID", required=False)
                has_buttons = row.get("charge_start_entity_id") and row.get("charge_stop_entity_id")
                if not has_buttons and not row.get("charge_enable_entity_id"):
                    problems.append("Set both the Charge Start and Charge Stop Button Entity IDs, or the Charge Enable Switch Entity ID.")
            else:
                entity("plugged_in_entity_id", "EV Plugged In Entity ID")
                entity("charge_enable_entity_id", "Charge Enable Entity ID")
        entity("power_entity_id", "Charger Power Entity ID", required=False)

    elif load_type == "timed":
        number("power_kw", "Device Power")
        duration = number("run_duration_hours", "Required Runtime")
        cycle = number("cycle_hours", "Cycle Period")
        if duration is not None and cycle is not None and duration > cycle:
            problems.append("Required Runtime can't be longer than the Cycle Period.")
        entity("switch_entity_id", "Switch Entity ID", required=False)
        entity("power_entity_id", "Power Entity ID", required=False)

    number("reward_cents_per_kwh", "Run Reward" if load_type == "timed" else "Charge Reward", positive=False)
    return problems
