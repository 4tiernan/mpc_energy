# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

MPC Energy is a Home Assistant add-on that controls a home battery/inverter (and EV chargers, hot water and timed loads). Every 5 minutes it solves a 7 day plan in 5 minute steps, then applies the first step. It controls real hardware, so mistakes can cost users money.

## Commands

```powershell
pip install -r mpc_energy/requirements.txt pytest
$env:PYTHONPATH = "mpc_energy"        # Needed by some tests. In bash: PYTHONPATH=mpc_energy python -m pytest tests
python -m pytest tests
python -m pytest tests/test_ev_limits.py                 # One file
python -m pytest tests/test_solver_fallback.py -k retried  # Matching tests
```

There's no linter or local build step. The add-on is built by Home Assistant from `mpc_energy/Dockerfile` (Python 3.13). The full app can't run outside Home Assistant: it needs `SUPERVISOR_TOKEN`, the supervisor API and the `core-mosquitto` MQTT broker. `mpc_energy/run.sh` is from an old non-add-on install.

## Architecture

`docs/DEVELOPMENT.md` has the file map, the steps to add a plant, charger, load or retailer, the mapping from working modes to inverter modes, and the MQTT payload. `docs/HOW_IT_WORKS.md` explains the forecasts, objective and fallbacks.

**Two processes.** `main.py` is the controller, and starts the Streamlit dashboard (`web_dashboard/webserver.py`) as a subprocess. They share no memory, and communicate only through:
- MQTT: the plan (`home/mpc/output`) and Decision Explainer requests and responses (`home/mpc/explainer/*`)
- JSON files in `/data`: `mpc_config.json`, `plant_config.json`, `optional_loads.json`. Dashboard pages write them, and the controller reads them at startup.
- `/data/entity_history.db`: saved entity history (`entity_history.py`), which both read and fill
- `/data/restart_signal`: written by the dashboard's restart button, and makes the controller re-exec itself
- A temp file of recent warnings and errors, shown as dashboard banners (`recent_issues.py`)

`config_manager.py` reads settings into module-level variables on import, so changes need a restart. Later files override earlier ones: `options.json` (Home Assistant options), `mpc_config.json`, `plant_config.json`.

**Control flow.** `main_loop_code` in `main.py` runs about every 10 seconds, and when a price update is due:
1. `plant.update_data()` reads the system's state.
2. When prices are due, the retailer's `get_data` returns a `price_data` (defined in `External_Interfaces/amber_api.py`, used by every retailer).
3. `MPC.run` solves the plan, then `determine_control_mode` turns step 0 into a `BasePlant` method call such as `dispatch` or `self_consumption`. That sets the inverter's mode and limits.
4. Between plans, `plant.run()` maintains the mode, and optional loads and chargers are updated.

`determine_control_mode` infers the mode by comparing the plan's power values, so it's sensitive to `POWER_THRESHOLD_KW` and the order of its branches. It's also called for every step with `control_active=False` to label the plan, and must not control the plant then.

**The optimisation.** `MPC.build_optimisation_template` builds the CVXPY problem once, and each run only changes parameter values. New inputs should be `cp.Parameter`s set in `run_optimisation`. Optional loads add their own variables, constraints and costs through `build_cvxpy`, update them in `update_mpc_values`, and must be able to drop out with `disable_load`. The effective price calculation solves the same problem again, which overwrites the CVXPY variables, so read everything needed from the plan first.

**Legacy code.** `PlantControl.py` and `energy_controller.py` are the old controller. They're still imported (`MPC.py` also imports `energy_controller`) but not used. Make changes in `plants/` instead.

## Conventions that matter

- **Never control hardware while `ha_mqtt.automatic_control_switch.state` is off.** This includes fallbacks and startup. On errors, the safe state is `plant.self_consumption()`.
- **Units:** `price_data` and user settings are in c/kWh, while the MPC and its MQTT payload use $/kWh. Power is in kW, but user entities may be in W, so use the existing scale factors.
- **Signs:** battery + is discharge, grid + is import, inverter + is output to AC.
- **Logging:** warnings and errors also appear as dashboard banners. Pass `extra=NO_BANNER` for normal events, or `extra=STICKY` for problems logged once that last until a restart (both in `mpc_logger.py`).
- **Expected failures** should raise a subclass of `MPCEnergyError`. Anything else also prints a traceback.
- **Saved settings** must keep working after an update. Convert old formats when loading, as `split_ev_limits` in `loads/optional_loads.py` does.
- Tuning values go in `const.py`.
- `demand_tarrif` is misspelt throughout the code and the MQTT payload. Match it.

## Testing

Several modules have side effects on import: `main.py` starts the app, `MPC.py` and `ha_mqtt.py` connect to MQTT, and `const.py` raises without `SUPERVISOR_TOKEN`. Reuse the existing workarounds:
- `main.py` functions: `load_functions` in `tests/test_main_loop.py` extracts them with `ast`.
- `MPC.py`: the `mpc_module` fixture and `make_mpc` in `tests/test_effective_price.py`.
- Dashboard pages: Streamlit's `AppTest`, as in `tests/test_decision_explainer_page.py`.

## Documentation

Any change to features, settings or behaviour that users would notice must update `docs/` in the same change, without being asked. This includes removing or correcting text that's no longer true. Search `docs/` and `README.md` for the feature, setting or entity name, as most are mentioned on several pages. Internal refactors only need `DEVELOPMENT.md`, and only if it describes what changed.

| Change | Update |
|---|---|
| General, plant, retailer or solar setting | `CONFIGURATION.md` |
| EV, hot water or timed load setting or behaviour | `OPTIONAL_LOADS.md` |
| Dashboard page or plot | `DASHBOARD.md` |
| MQTT entity or working mode | `DESCRIPTION.md` (published as "Sensors & Controls") |
| Forecasts, objective, price handling, timing or fallbacks | `HOW_IT_WORKS.md` |
| Warning or error the user has to act on | `FAQ.md`, under "Log messages" with the message's wording |
| Requirements, installation or setup wizard | `ONBOARDING.md` |
| New risk, or a change to what the app controls | `SAFETY.md` and the notice in `README.md` |
| Code layout, MQTT payload, extension steps or tests | `DEVELOPMENT.md` |
| Supported hardware or retailer, or a headline feature | The matching lists in both `README.md` and `index.md`, plus the relevant pages above |

- Also add user-facing changes to `mpc_energy/CHANGELOG.md`, and mark anything that breaks existing automations or settings. Check whether `yaml_examples/` needs updating when entities change.
- A new page needs front matter (`title`, `nav_order`, `permalink`) and a row in the documentation tables in `README.md` and `index.md`.
- Renaming a heading breaks links to it. Check the other docs, the contents list at the top of the page, and `docs_link(...)` calls in `web_dashboard/`. New dashboard pages should have a `docs_link` to their section.
- Write for Home Assistant users, not developers (except `DEVELOPMENT.md`): short, plain sentences, with settings in tables named exactly as in the web UI.

## Releases

- Work happens on `dev` and is released from `main`. The add-on's name in `mpc_energy/config.yaml` and `repository.yaml` differ between the two branches, so take care when merging.
- Versions are `MAJOR.MINOR.DEV`, set in `mpc_energy/config.yaml`. `DEV` is only for `dev` builds.
