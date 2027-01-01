import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import streamlit
from streamlit.testing.v1 import AppTest

APP = Path(__file__).resolve().parents[1] / "mpc_energy"
MENU = {"blocks": [
    {"key": "now", "label": "Now: Dispatching until 9:00 pm", "questions": [
        {"id": "sell_tonight", "label": "Why is it selling?", "alternatives": [{"id": "keep_tonight", "label": "Keep it"}, {"id": "sell_nothing", "label": "Sell nothing"}]},
        {"id": "sell_wait", "label": "Why not wait?", "alternatives": [{"id": "sell_later", "label": "Wait"}]}]},
    {"key": "past x", "label": "Earlier", "questions": [{"id": "overview", "label": "What was it doing?", "alternatives": []}]},
]}
ANSWER = {
    "title": "Why is it selling?", "headline": "Because it'd leave you $1.48 worse off.", "summary": ["Sold for 45c, bought for $0.25 or $0.30."], "plan_time": "5:00 pm", "notes": ["A note"],
    "table": {"columns": ["Time", "The plan", "Keep it"], "rows": [["Sold", "13.9 kWh, +$6.27", "6.5 kWh, +$2.94"], ["Result", "+$3.29", "+$1.81"]]},
    "chart": {"time": ["2026-01-06T17:00:00+10:00", "2026-01-06T17:05:00+10:00"], "plan_soc": [19, 18], "alternative_soc": [19, 19], "alternative": "Keep it",
              "prices_buy": [55, 55], "prices_sell": [45, 45], "soc_min": 2, "soc_max": 20},
    "follow_ups": [{"question": "What would change its mind?", "answer": "Below 25c."}],
}


@pytest.fixture
def page(monkeypatch):
    """The page with its MQTT client replaced, opened from the dashboard as in the app so its links are checked too."""
    monkeypatch.syspath_prepend(str(APP))
    monkeypatch.setenv("SUPERVISOR_TOKEN", "test")
    client = MagicMock()
    with patch("config_manager.get_next_setup_step", return_value=None), patch("paho.mqtt.client.Client", return_value=client):
        streamlit.cache_resource.clear()
        app = AppTest.from_file(str(APP / "web_dashboard" / "webserver.py"), default_timeout=30)
        app.mqtt = client
        client.replies = {"menu": MENU, "answer": ANSWER}

        def deliver(topic, payload):
            client.on_message(None, None, MagicMock(topic=topic, payload=json.dumps(payload)))

        def publish(topic, payload, **kwargs):
            request = json.loads(payload)
            client.asked = {key: request[key] for key in ("block", "question", "alternative")}
            deliver(f"home/mpc/explainer/response/{request['id']}", client.replies["answer"])
        client.publish.side_effect = publish

        def loop_start():
            if hasattr(client.on_message, "__self__"): # Not the dashboard's own client
                deliver("home/mpc/explainer/menu", client.replies["menu"])
        client.loop_start.side_effect = loop_start
        yield app


def open_page(app):
    return app.switch_page("pages/decision_explainer_page.py").run()


def press_explain(app):
    next(button for button in app.button if button.label == "Explain").click().run()


def test_choosing_and_asking(page):
    app = open_page(page)
    assert not app.exception
    assert [box.label for box in app.selectbox] == ["When?", "What do you want to know?", "Compare it with"]
    press_explain(app)
    assert not app.exception
    assert page.mqtt.asked == {"block": "now", "question": "sell_tonight", "alternative": "keep_tonight"}
    text = "\n".join(item.value for item in app.markdown)
    assert "\\$1.48 worse off" in text and "| **Result** |" in text and "What would change its mind?" in text

    app.selectbox[1].select("sell_wait").run() # The answer goes once something else is chosen, and there's only one alternative
    assert len(app.selectbox) == 2 and "worse off" not in "\n".join(item.value for item in app.markdown)
    app.selectbox[0].select("past x").run()
    press_explain(app)
    assert page.mqtt.asked == {"block": "past x", "question": "overview", "alternative": ""} and not app.exception


def test_errors_are_shown(page):
    page.mqtt.replies["answer"] = {"error": "Please choose again."}
    app = open_page(page)
    press_explain(app)
    assert app.warning[0].value == "Please choose again." and not app.exception


def test_waiting_for_the_first_plan(page):
    page.mqtt.replies["menu"] = {"blocks": []}
    app = open_page(page)
    assert "Waiting for the first plan" in app.info[0].value and not app.selectbox and not app.exception
