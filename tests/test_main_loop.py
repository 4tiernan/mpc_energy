import ast
import datetime
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

MAIN = Path(__file__).resolve().parents[1] / "mpc_energy" / "main.py"


def load_functions(*names, **variables):
    """Load functions from main.py on their own, as importing it starts the app."""
    tree = ast.parse(MAIN.read_text(encoding="utf-8"))
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    namespace = {"time": time, "datetime": datetime, **variables}
    exec(compile(tree, str(MAIN), "exec"), namespace)
    return namespace


@pytest.mark.parametrize("automatic_control, minutes, controlled", [(False, 11, False), (True, 11, True), (True, 5, False)])
def test_stale_prices_only_control_the_plant_with_automatic_control_on(automatic_control, minutes, controlled):
    plant, ha_mqtt, amber, ha = MagicMock(), MagicMock(), MagicMock(), MagicMock()
    ha_mqtt.automatic_control_switch.state = automatic_control
    amber.get_data.return_value.prices_estimated = True
    ha.ha_api_went_down.return_value = False
    main = load_functions(
        "main_loop_code", plant=plant, ha_mqtt=ha_mqtt, amber=amber, ha=ha, mpc=MagicMock(), logger=MagicMock(), opt_loads=[],
        config_manager=MagicMock(energy_retailer="amber"), next_amber_update_timestamp=0, partial_update=False,
        last_real_price_timestamp=time.time() - minutes * 60, start_timer=MagicMock(), elapsed_time=MagicMock(),
        set_sensor_if_changed=MagicMock(), run_controller=MagicMock(), update_sensors=MagicMock(),
    )
    main["main_loop_code"]()
    assert plant.self_consumption.called == controlled


@pytest.mark.parametrize("retailer, remaining, published", [("amber", 42, [42]), ("amber", None, []), ("generic", 42, [])])
def test_remaining_api_calls_sensor(retailer, remaining, published):
    sent = []
    ha_mqtt, plant, mpc = MagicMock(), MagicMock(), MagicMock()
    for name in ("grid_power", "kwh_till_full", "stored_available_kwh", "daily_import_cost", "daily_export_profit", "daily_net_profit", "avg_daily_load"):
        setattr(plant, name, 1.0)
    plant.kwh_required_remaining.return_value = plant.kwh_required_till_sundown.return_value = 1.0
    plant.working_mode = "Self Consumption"
    plant.system_curtailing.return_value = {"curtailing": False, "reason": ""}
    mpc.next_grid_interaction_kwh = mpc.profit_remaining_today = mpc.profit_tomorrow = mpc.current_effective_price = 1.0
    mpc.excess_solar_kwh = [0, 0, 0]
    variables = dict(
        plant=plant, ha_mqtt=ha_mqtt, mpc=mpc, control_mode_override_manager=MagicMock(state={"active": False, "mode": None}),
        config_manager=MagicMock(energy_retailer=retailer), profit_forecast_attributes=MagicMock(), set_attributes_if_changed=MagicMock(),
        set_sensor_if_changed=lambda sensor, value: sent.append(value) if sensor is ha_mqtt.amber_api_calls_remaining_sensor else None,
    )
    if retailer == "amber": # Only created for Amber
        variables["amber"] = MagicMock(rate_limit_remaining=remaining)
    main = load_functions("update_sensors", **variables)
    main["update_sensors"](MagicMock(feedIn_max_forecast_price=1, feedIn_price=1, general_price=1))
    assert sent == published
