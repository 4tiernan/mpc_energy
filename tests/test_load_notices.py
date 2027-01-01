import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

from loads.EV_chargers.EV_charger import create_charger_instance
from loads.EV_load import EVLoad
from test_effective_price import make_mpc, mpc_module, solve_plan  # noqa: F401 (mpc_module is a fixture)

CONFIG = {"name": "Tesla", "load_type": "ev", "charger_model": "Tesla API", "capacity_kwh": 60, "max_level_limit": 80, "min_charge_current": 5,
          "charger_max_current": 32, "car_max_current": 32, "level_entity_id": "sensor.soc", "plugged_in_entity_id": "binary_sensor.cable"}


class FakeHA:
    def __init__(self, cable, soc="50"):
        self.states = {"binary_sensor.cable": cable, "sensor.soc": soc}

    def get_state(self, entity):
        return {"state": self.states[entity]}

    def get_numeric_state(self, entity):
        return float(self.states[entity])

    def get_boolean_state(self, entity, default=False):
        return self.states.get(entity) == "on"


def make_ev(cable, soc="50", **config):
    config = {**CONFIG, **config}
    ev = EVLoad.from_dict(config)
    ev.ha, ev.local_tz = FakeHA(cable, soc), ZoneInfo("Australia/Brisbane")
    ev.set_charger(create_charger_instance(config, ev.ha))
    ev.forecast_level_delta = lambda times: np.zeros(len(times))
    return ev


@pytest.mark.parametrize("cable, config, label, text", [
    ("on", {}, None, None),
    ("off", {}, "Unplugged", "Tesla is not plugged in. Charging won't be planned until"),
    ("unavailable", {}, "Unavailable", "'binary_sensor.cable' is unavailable"),
    ("off", {"plugged_in_entity_id": ""}, "Unplugged", "no plugged in entity is set"),
])
def test_ev_notice(cable, config, label, text):
    ev = make_ev(cable, **config)
    ev.update_data()
    notice = ev.plan_notice()
    if label is None:
        assert notice is None
    else:
        assert notice["label"] == label and text in notice["message"]


def test_ev_notice_with_plugged_in_forecast():
    ev = make_ev("off")
    ev.update_data()
    ev.plugged_in_availability = np.ones(2016)
    assert "forecast to be plugged in" in ev.plan_notice()["message"]


@pytest.mark.parametrize("cable, soc, label", [("on", "50", None), ("off", "50", "Unplugged"), ("on", "unavailable", "Unavailable")])
def test_notice_reaches_the_dashboard(mpc_module, monkeypatch, cable, soc, label):  # noqa: F811
    from web_dashboard.web_plot import load_display_name, plot_mpc_results # Needs the environment set up by mpc_module

    mpc = make_mpc(mpc_module, loads=[make_ev(cable, soc)])
    n = int(mpc.N_5min)

    def update_values(price_data, time_index):
        solve_plan(mpc, start_hour=6, soc=8, solar_peak=9, feed_in=lambda h: 0.02)
        mpc.solar_5min, mpc.load_5min = mpc.solar_forecast_param.value, mpc.load_forecast_param.value
        mpc.effective_prices_buy, mpc.effective_prices_sell = mpc.prices_buy, mpc.prices_sell
        mpc.grid_import_limit, mpc.grid_export_limit = 15.0, 10.0
        mpc.soc_init, mpc.soc_min, mpc.soc_max, mpc.daily_profit = 8.0, 2.0, 20.0, 0.0
        mpc.inverter_p_max, mpc.solar_dc_max, mpc.p_max_charge, mpc.p_max_discharge = 10.0, 10.0, 8.0, 8.0
        mpc.demand_window_forecast, mpc.demand_price, mpc.peak_demand_so_far = np.zeros(n), 0.0, 0.0
    monkeypatch.setattr(mpc, "update_values", update_values)
    monkeypatch.setattr(mpc, "determine_plan_modes", lambda output: ["Unable to determine"] * n)
    monkeypatch.setattr(mpc, "get_runtime_status", lambda: {"operating_mode": "Self Consumption"})
    client = MagicMock()
    monkeypatch.setattr(mpc_module, "mqtt_client", client, raising=False)

    mpc.run_optimisation(None)
    output = json.loads(client.publish.call_args.args[1]) # As the dashboard receives it

    notices = output["optional_load_notices"]
    assert {name: notice["label"] for name, notice in notices.items()} == ({"Tesla": label} if label else {})

    st = MagicMock()
    st.session_state = SimpleNamespace(mpc_output=output)
    st.columns.side_effect = lambda spec: [MagicMock(segmented_control=MagicMock(return_value=3)) for _ in range(spec if isinstance(spec, int) else len(spec))]
    plot_mpc_results(st, output)
    shown = [call.args[0] for call in st.info.call_args_list + st.warning.call_args_list]
    assert shown == [notice["message"] for notice in notices.values()]
    names = [trace.name for trace in st.plotly_chart.call_args.args[0].data]
    assert ("Tesla [Unplugged] Power (kW)" in names) == (label == "Unplugged")
    if label is None:
        assert "Tesla Power (kW)" in names and load_display_name(output, "Tesla") == "Tesla"
