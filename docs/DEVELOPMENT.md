---
title: Development
nav_order: 9
permalink: /development/
---

# Development

## Overview
`main.py` runs the controller and starts the Streamlit dashboard as a separate process. The controller talks to Home Assistant over its REST API and publishes entities and the plan over MQTT. The dashboard reads the plan from MQTT, and saves settings as JSON files in `/data`. Its restart button writes `/data/restart_signal`, which the main loop checks for.

## Code layout
Paths are inside `mpc_energy/`.

| Path | Purpose |
|---|---|
| `main.py` | Startup checks, main loop, sensors and notifications |
| `MPC.py` | Builds and solves the plan, and turns it into working modes |
| `const.py` | Tuning values, such as the horizon, load margin and notification limits |
| `config_manager.py`, `migration.py` | Loads settings, and imports old Home Assistant options |
| `ha_api.py`, `ha_mqtt.py` | Home Assistant API client, and MQTT entities |
| `control_mode_override.py` | Manual working mode override |
| `recorder_check.py` | Checks how much history Home Assistant keeps |
| `unit_check.py` | Checks configured entities are in the expected units |
| `recent_issues.py` | Passes warnings and errors to the dashboard's banners |
| `decision_explainer/` | Answers questions from the Decision Explainer page |
| `billing/` | Records each day's grid costs, and works out the bill forecast for its dashboard page |
| `entity_history.py` | Saved history database, and filling it in the background |
| `data_helpers.py` | Puts history into 5 minute bins |
| `plants/` | Base plant with the load and solar forecasts, and a class for each brand |
| `loads/` | Base optional load, and the EV, hot water and timed loads |
| `loads/EV_chargers/` | Charger models, and single phase guest EV detection |
| `External_Interfaces/` | Amber, Flow Power and Generic prices |
| `web_dashboard/` | Dashboard, plot and settings pages |

`PlantControl.py` and `energy_controller.py` are the old controller. `main.py` still imports them but doesn't use them.

## Adding support for new hardware
- **Plant:** subclass `BasePlant`, then put current readings in `update_state`, which must not load history as it runs before the battery is put into self consumption. Then add it to `plants/plant_manager.py` and `plant_config_page.py`.
- **EV charger:** subclass `EVCharger` and call `set_limits` before `super().__init__`. Set `controls_home_car` if it controls the car and not the charger. Then add it to `charger_models` and `create_charger_instance` in `EV_charger.py`, `load_validation.py` and `optional_loads_page.py`.
- **Optional load:** subclass `OptionalLoad`, then add it to `create_load_instance` in `optional_loads.py`, `load_validation.py` and `optional_loads_page.py`.
- **Retailer:** return a `price_data` object from `get_data`, then add it to `main.py` and `02_Retailer_Configuration.py`.

## Entity history
Use `entity_history.get_binned_history` for anything in 5 minute bins. It reads `/data/entity_history.db` (SQLite) first, and only requests what's missing from Home Assistant. Use `ha.get_history` directly only when exact readings are needed.

- Each 5 minutes has the average, the last reading and how many readings there were, as Home Assistant reported them. Units and signs are converted when reading, so changing a setting doesn't affect what's saved.
- The last hour is never saved, as Home Assistant can be slow to record it.
- Times with no history in Home Assistant are saved as gaps, and checked again daily.
- `HistoryBackfill` is a thread in the controller that reads older history, newest first, then tops it up hourly. Entities come from `history_entities()` on the plant and optional loads, so add any new long forecasts there.
- While it's running, `ready_from` says how far back a forecast can read without waiting, and `backfill_version` changes when it should be built again.
- The dashboard uses the same database, without the background thread.

## Inverter control modes

| Working mode | Sigenergy EMS mode | GoodWe EMS mode |
|---|---|---|
| Self Consumption | Maximum Self Consumption | `auto` |
| Exporting Excess Solar | Command Charging (PV First) | `auto` |
| Exporting All Solar | Command Discharging (PV First), or Command Charging (PV First) when solar is less than 2 kW above load | `discharge_pv` |
| Dispatching | Command Discharging (PV First) | `sell_power` |
| Grid Import | Command Charging (PV First) | `buy_power` |
| Partial Grid Import | Maximum Self Consumption, no discharge | `buy_power` at 0 kW |
| Solar To Load | Command Charging (PV First), no charge | `battery_standby` |

## Solving the plan
The plan is a CVXPY problem that's built once and reused with new parameter values. It's solved with CLARABEL, with HiGHS as a fallback.

Automatically controlled hot water can only be on or off, which is slow to solve. A shorter 36 hour problem picks the on/off runs first (up to 20 seconds, using HiGHS), then the full plan is solved around them.

## Explaining decisions
`MPC.plan_listener` passes each plan to `decision_explainer/`, which keeps the latest one and the one behind each change of mode over the last 24 hours, in memory.

| File | Purpose |
|---|---|
| `plan_record.py` | A plan's inputs and results, the history, and splitting plans into blocks |
| `comparison.py` | Solves a plan again with a different choice forced, and compares the money |
| `answers.py` | The questions, when each one applies, and the wording |
| `service.py` | Handles requests over MQTT |

The comparison uses its own copy of the problem, so it never changes the live plan. Optional loads are left out of it, and their planned power is added to the load. Requests wait for a gap in the main loop, and are only solved when someone asks.

To add a question, add it to `QUESTIONS` and `questions_for` in `answers.py`, with a function in `comparison.py` that forces the alternative.

| Topic | Payload |
|---|---|
| `home/mpc/explainer/menu` | Retained. What can be asked about. |
| `home/mpc/explainer/request` | `{id, block, question, alternative}` |
| `home/mpc/explainer/response/<id>` | The answer, or `{error}` |

## MQTT plan payload
Each plan is published as retained JSON to `home/mpc/output`. Lists have one value for each 5 minute step unless noted.

| Key | Unit | Description |
|---|---|---|
| `time_index` | – | Start of each step, ISO 8601 |
| `battery_power` | kW | + discharge, − charge |
| `soc` | kWh | Home battery state of charge (SOC), with one extra end value |
| `grid_net` | kW | + import, − export |
| `inverter_power` | kW | + output to AC, − charging from AC |
| `solar_forecast`, `solar_used` | kW | Available and used solar |
| `load_power` | kW | Household load with the 20% margin, plus optional loads |
| `prices_buy`, `prices_sell` | $/kWh | Real prices |
| `effective_prices_buy`, `effective_prices_sell` | $/kWh | Prices adjusted for uncertainty |
| `plan_modes` | – | Working mode |
| `soc_min`, `soc_max` | kWh | Battery limits (single values) |
| `profit_already_today`, `profit_remaining_today`, `profit_tomorrow` | $ | Single values |
| `import_cost_today`, `export_profit_today` | $ | So far today (single values) |
| `daily_profit_forecast` | $ | List of `{date, profit}` for each day, starting today |
| `operating_mode` | – | Mode running when the plan was made |
| `manual_override`, `override_mode`, `override_remaining_seconds` | – | Control mode override status |
| `optional_loads` | – | Results by load name, see below |
| `optional_load_notices` | – | `{label, message}` by load name, for loads not planned normally |
| `demand_tarrif` | – | Whether there's a demand tariff |
| `demand_window_forecast` | 0/1 | Whether each step is in a demand window (demand tariff only) |
| `peak_demand` | kW | Highest planned import in a demand window (demand tariff only) |
| `historical_data_length` | – | Always 0 |

Each entry in `optional_loads` can have:

| Key | Description |
|---|---|
| `power` | Power the device will run at (kW) |
| `raw_power` | Power in the solved plan (kW) |
| `soc_percent` | EV charge or tank level, with one extra end value. For timed loads, 100 when running and 0 when not. |
| `temp_c` | Tank temperature, with one extra end value |
| `plugged_in_forecast` | 100 when the EV is expected to be plugged in, otherwise 0 |
| `display_name`, `soc_label` | Replacement plot labels |

## Tests
```sh
pip install -r mpc_energy/requirements.txt pytest
PYTHONPATH=mpc_energy python -m pytest tests
```
In PowerShell, run `$env:PYTHONPATH = "mpc_energy"` first instead. Some tests can't find the app's modules without it.

## Versions
Work happens on the `dev` branch and is released from `main`. Versions are `MAJOR.MINOR.DEV`:
- **MAJOR:** breaking or significant changes
- **MINOR:** compatible features and fixes
- **DEV:** `dev` branch builds only

Update `version` in `config.yaml`, and add user-facing changes to `CHANGELOG.md`.
