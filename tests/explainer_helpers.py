"""Runs real plans through the MPC and Decision Explainer, with made up prices and forecasts."""
import datetime
import json
import types
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import numpy as np

TZ = ZoneInfo("Australia/Brisbane")
MODES = types.SimpleNamespace(
    SELF_CONSUMPTION="Self Consumption", EXPORT_EXCESS_SOLAR="Exporting Excess Solar", EXPORT_ALL_SOLAR="Exporting All Solar", DISPATCH="Dispatching",
    GRID_IMPORT="Grid Import", SOLAR_TO_LOAD="Solar To Load", PARTIAL_GRID_IMPORT="Partial Grid Import",
)


class FakeClient:
    """Stands in for the MQTT client and keeps what's published."""

    def __init__(self):
        self.published = {}

    def publish(self, topic, payload, **kwargs):
        self.published[topic] = json.loads(payload)


def make_explainer(service, mpc, automatic_control=True, override=None):
    ha_mqtt = MagicMock()
    ha_mqtt.automatic_control_switch.state = automatic_control
    ha_mqtt.energy_controller_selector.state = "MPC"
    return service.DecisionExplainer(mpc, ha_mqtt, MagicMock(state={"active": bool(override), "mode": override}), client=FakeClient())


def run_plan(mpc_module, mpc, monkeypatch, hour, soc, buy, sell, solar_peak=7.0, load=0.8, demand_price=None, uncertainty=0.0, day=6):
    """Run a full optimisation as if it's the given hour. buy and sell are $/kWh for each hour of the day."""
    now = datetime.datetime(2026, 1, day, tzinfo=TZ) + datetime.timedelta(hours=hour)

    class FixedDatetime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return now
    monkeypatch.setattr(mpc_module, "datetime", FixedDatetime)
    monkeypatch.setattr(mpc_module, "mqtt_client", MagicMock())

    def update_values(price_data, time_index):
        n = int(mpc.N_5min)
        mpc.update_limits()
        ahead = np.arange(n) / 12
        hour_of_day = (hour + ahead) % 24
        mpc.soc_init, mpc.daily_profit, mpc.demand_tarrif_price = soc, 0.0, demand_price or 0.0
        mpc.load_5min = [load] * n
        mpc.solar_5min = list(np.maximum(0, np.sin((hour_of_day - 6) / 12 * np.pi)) * solar_peak)
        mpc.demand_window_forecast = ((hour_of_day >= 17) & (hour_of_day < 20)).astype(float) * bool(demand_price)
        mpc.prices_buy, mpc.prices_sell = np.vectorize(buy)(hour_of_day).astype(float), np.vectorize(sell)(hour_of_day).astype(float)
        factor = np.minimum(ahead * uncertainty / 100, 0.3)
        mpc.effective_prices_buy, mpc.effective_prices_sell = mpc.prices_buy * (1 + factor), mpc.prices_sell * (1 - factor) + 0.00001

    monkeypatch.setattr(mpc, "update_values", update_values)
    mpc.plant.ControlMode = MODES
    mpc.plant.working_mode = "Self Consumption"
    return mpc.run_optimisation(None)[0]
