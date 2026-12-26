import datetime
import json
import threading
import time
import uuid

import paho.mqtt.client as mqtt
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

import config_manager
import const
from decision_explainer import topics
from web_dashboard.common import docs_link, escape_markdown, render_sidebar

ANSWER_TIMEOUT_S = 90 # Questions wait while the plan is being updated

st.set_page_config(page_title="Decision Explainer", layout="wide", initial_sidebar_state="collapsed")
render_sidebar()


class ExplainerClient:
    """Asks the controller questions over MQTT. Shared by every open page."""

    def __init__(self):
        self.menu = None
        self.waiting: dict[str, dict] = {} # By request ID. None until it's answered.
        self.changed = threading.Condition()
        self.client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
        self.client.username_pw_set(config_manager.MQTT_USER, config_manager.MQTT_PASS)
        self.client.on_connect = lambda client, *args: client.subscribe([(topics.MENU, 1), (f"{topics.RESPONSE}/+", 1)])
        self.client.on_message = self.on_message
        self.client.connect_async(const.MQTT_HOST, const.MQTT_PORT)
        self.client.loop_start()

    def on_message(self, client, userdata, message):
        payload = json.loads(message.payload)
        with self.changed:
            if message.topic == topics.MENU:
                self.menu = payload
            else:
                request_id = message.topic.rsplit("/", 1)[-1]
                if request_id in self.waiting: # Otherwise it's for another dashboard, or it took too long
                    self.waiting[request_id] = payload
            self.changed.notify_all()

    def wait_for_menu(self, timeout: float = 5):
        with self.changed:
            self.changed.wait_for(lambda: self.menu is not None, timeout)
            return self.menu

    def ask(self, block: str, question: str, alternative: str) -> dict:
        request_id = uuid.uuid4().hex
        with self.changed:
            self.waiting[request_id] = None
        try:
            self.client.publish(topics.REQUEST, json.dumps({"id": request_id, "block": block, "question": question, "alternative": alternative}), qos=1)
            with self.changed:
                self.changed.wait_for(lambda: self.waiting[request_id] is not None, ANSWER_TIMEOUT_S)
                return self.waiting[request_id] or {"error": "MPC Energy didn't answer. Check that it's running, then try again."}
        finally:
            with self.changed:
                self.waiting.pop(request_id, None)


@st.cache_resource(show_spinner=False)
def get_client() -> ExplainerClient:
    return ExplainerClient()


def render_table(table: dict) -> None:
    rows = [table["columns"], ["---"] * len(table["columns"])]
    for row in table["rows"]:
        cells = [escape_markdown(cell) for cell in row]
        rows.append([f"**{cell}**" for cell in cells] if row[0] == "Result" else cells)
    rows[0] = [escape_markdown(cell) for cell in rows[0]]
    st.markdown("\n".join(f"| {' | '.join(row)} |" for row in rows))


def render_chart(chart: dict) -> None:
    times = [datetime.datetime.fromisoformat(value) for value in chart["time"]]
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.08, row_heights=[0.6, 0.4], subplot_titles=("Home battery (kWh)", "Prices (c/kWh)"))
    fig.add_trace(go.Scatter(x=times, y=chart["plan_soc"], name="The plan", line=dict(color="purple", width=3)), row=1, col=1)
    fig.add_trace(go.Scatter(x=times, y=chart["alternative_soc"], name=chart["alternative"], line=dict(color="darkorange", width=3, dash="dash")), row=1, col=1)
    fig.add_trace(go.Scatter(x=times, y=chart["prices_buy"], name="Buy price", line=dict(color="green", shape="hv")), row=2, col=1) # Colours match the dashboard's plot
    fig.add_trace(go.Scatter(x=times, y=chart["prices_sell"], name="Sell price", line=dict(color="red", shape="hv")), row=2, col=1)
    fig.update_yaxes(range=[0, chart["soc_max"] * 1.05], row=1, col=1)
    fig.update_layout(template="plotly_white", height=480, hovermode="x unified", margin=dict(t=40, b=20), legend=dict(orientation="h", yanchor="bottom", y=1.06, xanchor="right", x=1))
    st.plotly_chart(fig, width="stretch")


def render_answer(answer: dict) -> None:
    if "error" in answer:
        st.warning(escape_markdown(answer["error"]))
        return
    st.divider()
    st.subheader(escape_markdown(answer["title"]))
    if answer.get("notice"):
        st.warning(escape_markdown(answer["notice"]))
    st.markdown(f"#### {escape_markdown(answer['headline'])}")
    st.markdown("\n\n".join(escape_markdown(line) for line in answer["summary"] if line))
    if "table" in answer:
        render_table(answer["table"])
    if "chart" in answer:
        render_chart(answer["chart"])
    for follow_up in answer.get("follow_ups", []):
        st.markdown(f"**{escape_markdown(follow_up['question'])}**  \n{escape_markdown(follow_up['answer'])}")
    for note in answer["notes"]:
        st.caption(escape_markdown(note))
    st.caption(f"Based on the plan made at {answer['plan_time']}, using the forecasts it had then. Daily supply charges and retailer fees aren't included.")


st.title("🤔 Decision Explainer")
st.write("Choose what you'd like explained. MPC Energy then works out what would have happened if it had done something else, and compares the two.")
docs_link("dashboard/#decision-explainer", "Decision Explainer documentation")

client = get_client()
menu = client.wait_for_menu()
if not menu or not menu["blocks"]:
    st.info("Waiting for the first plan from MPC Energy. If this message stays for more than a few minutes, check the MPC Energy log.")
    if st.button("Check again"):
        st.rerun()
    st.stop()

# Keyed by what's being asked about, so choices are kept when the plan updates
blocks = {block["key"]: block for block in menu["blocks"]}
block_key = st.selectbox("When?", list(blocks), format_func=lambda key: blocks[key]["label"], key="explainer_block")
questions = {question["id"]: question for question in blocks[block_key]["questions"]}
question_id = st.selectbox("What do you want to know?", list(questions), format_func=lambda key: questions[key]["label"], key=f"explainer_question_{block_key}")
alternatives = {alternative["id"]: alternative["label"] for alternative in questions[question_id]["alternatives"]}
alternative_id = next(iter(alternatives), "")
if len(alternatives) > 1:
    alternative_id = st.selectbox("Compare it with", list(alternatives), format_func=alternatives.get, key=f"explainer_alternative_{block_key}_{question_id}")

choice = (block_key, question_id, alternative_id)
if st.button("Explain", type="primary"):
    with st.spinner("Working it out. This usually takes a few seconds, or up to a minute if the plan is being updated..."):
        st.session_state.explainer_answer = (choice, client.ask(*choice))

saved = st.session_state.get("explainer_answer")
if saved and saved[0] == choice: # Hide the answer once another question is chosen
    render_answer(saved[1])
