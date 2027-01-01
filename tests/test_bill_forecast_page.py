import datetime
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import streamlit
from streamlit.testing.v1 import AppTest

os.environ.setdefault("SUPERVISOR_TOKEN", "test")

from billing.history import DayCosts

APP = Path(__file__).resolve().parents[1] / "mpc_energy"
SETTINGS = {
    "energy_retailer": "amber", "billing_frequency": "monthly", "billing_daily_charge": 110.0,
    "billing_fees": [{"name": "Subscription", "amount": 25.0, "per": "month"}], "billing_grants": [{"name": "Rebate", "amount": 75.0, "per": "quarter"}],
}


@pytest.fixture
def page(monkeypatch):
    """The page, 10 days into a monthly bill. Change `app.config` and `app.history` before running it."""
    monkeypatch.syspath_prepend(str(APP))
    monkeypatch.setenv("SUPERVISOR_TOKEN", "test")
    tz = datetime.timezone.utc
    today = datetime.datetime.now(tz).date()
    costs = DayCosts([0.0] * 36 + [4.0] * 2 + [0.0] * 10, [0.0] * 36 + [2.0] * 2 + [0.0] * 10, [0.0] * 48, [0.0] * 48, [0.1] * 36 + [0.5] * 2 + [0.1] * 10)
    dates = [(today + datetime.timedelta(days=n)).isoformat() for n in range(7)]
    output = {"time_index": [f"{date}T00:00:00+00:00" for date in dates], "grid_net": [48.0] * 7, "prices_buy": [0.5] * 7, "prices_sell": [0.1] * 7, # $2 a day
              "import_cost_today": 1.5, "export_profit_today": 0.5, "daily_profit_forecast": [{"date": date, "profit": -2.0} for date in dates]}
    client = MagicMock()
    client.loop_start.side_effect = lambda: client.on_message(None, None, MagicMock(topic="home/mpc/output", payload=json.dumps(output)))
    save = MagicMock()
    with patch("paho.mqtt.client.Client", return_value=client), patch("billing.history.load_billing_history", side_effect=lambda: (app.history, tz)), \
            patch("config_manager.load_config", side_effect=lambda: app.config), patch("config_manager.save_local_config", save), \
            patch("web_dashboard.common.render_sidebar"):
        streamlit.cache_data.clear()
        app = AppTest.from_file(str(APP / "web_dashboard" / "pages" / "bill_forecast_page.py"), default_timeout=30)
        app.save = save
        app.config = {**SETTINGS, "billing_start_date": (today - datetime.timedelta(days=10)).isoformat()}
        app.history = {today - datetime.timedelta(days=n): costs for n in range(1, 11)}
        yield app


def text(app):
    return "\n".join(item.value for item in [*app.markdown, *app.caption, *app.info]).replace("\\", "") # Without the Markdown escapes


def test_bill_and_costliest_times(page):
    app = page.run()
    assert not app.exception
    metrics = {metric.label: metric.value for metric in app.metric}
    days = int(metrics["Days Recorded"].split(" of ")[1])
    expected = 10 * 4 + 3 + 6 * 2 + (days - 17) * 4 + days * 1.10 + 25 - 25
    assert metrics["Predicted Bill"] == f"${expected:,.2f}"
    assert metrics["Days Left"] == str(days - 10)
    assert "18:00 to 19:00" in text(app) and "8.0 kWh" in text(app) and "$3.20" in text(app)
    assert len(app.get("plotly_chart")) == 1
    assert "only an estimate" in app.warning[0].value


def test_first_visit_asks_for_settings_and_saves_them(page):
    page.config = {"energy_retailer": "generic"}
    page.history = {}
    app = page.run()
    assert not app.exception and not app.metric
    assert "Save your billing settings" in text(app) and "including GST" in text(app)
    next(box for box in app.number_input if box.label == "Number of grants").set_value(1).run()
    next(box for box in app.number_input if box.label == "Amount ($, inc. GST)").set_value(50.0).run()
    next(button for button in app.button if button.label == "Save Billing Settings").click().run()
    saved = page.save.call_args[0][0]
    assert saved["billing_grants"] == [{"name": "Energy rebate", "amount": 50.0, "per": "bill"}] and saved["billing_fees"] == []
    json.dumps(saved)


def test_amber_demand_charge_is_noted(page):
    page.config.update(demand_tariff_enabled=True, demand_price="2", demand_window_start="16:00", demand_window_end="21:00")
    assert "demand charge isn't included" in text(page.run())
    page.config["energy_retailer"] = "generic"
    app = page.run()
    assert "Demand charge" in text(app) and "isn't included" not in text(app)
