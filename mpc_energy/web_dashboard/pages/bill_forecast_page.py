import datetime
import json
import threading

import paho.mqtt.client as mqtt
import plotly.graph_objects as go
import streamlit as st

import config_manager
import const
from billing.forecast import AMOUNT_PERIODS, FREQUENCIES, billing_period, costliest_times, forecast_bill, money, read_plan, slot_range
from billing.history import SLOTS_PER_DAY, load_billing_history
from web_dashboard.common import docs_link, escape_markdown, render_sidebar

MAX_ITEMS = 10
COST_COLOURS = ["#cce3fd", "#84b9f3", "#338ced", "#1b64be", "#0e3d7e"] # Light to dark, as more cost

st.set_page_config(page_title="Bill Forecast", layout="wide", initial_sidebar_state="collapsed")
render_sidebar()


@st.cache_data(ttl=60, show_spinner=False)
def get_plan_output() -> dict | None:
    """The controller's latest plan, which MQTT sends as soon as we subscribe. None if it doesn't arrive."""
    received = threading.Event()
    output = {}

    def on_message(client, userdata, message):
        output.update(json.loads(message.payload))
        received.set()

    client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
    client.username_pw_set(config_manager.MQTT_USER, config_manager.MQTT_PASS)
    client.on_connect = lambda client, *args: client.subscribe("home/mpc/output")
    client.on_message = on_message
    try:
        client.connect(const.MQTT_HOST, const.MQTT_PORT)
        client.loop_start()
        received.wait(3)
    except OSError:
        return None
    finally:
        client.loop_stop()
        client.disconnect()
    return output or None


def date_text(date: datetime.date) -> str:
    return f"{date.day} {date:%b %Y}"


def edit_items(label: str, key: str, saved: list[dict], example: str) -> list[dict]:
    """Inputs for a list of named amounts."""
    count = st.number_input(f"Number of {label}", min_value=0, max_value=MAX_ITEMS, value=min(len(saved), MAX_ITEMS), key=f"{key}_count")
    items = []
    for i in range(int(count)):
        item = saved[i] if i < len(saved) else {"name": example, "amount": 0.0, "per": "bill"}
        name, amount, per = st.columns([3, 1, 1])
        items.append({
            "name": name.text_input("Name", value=item["name"], key=f"{key}_{i}_name").strip() or example,
            "amount": amount.number_input("Amount ($, inc. GST)", min_value=0.0, value=float(item["amount"]), step=1.0, key=f"{key}_{i}_amount"),
            "per": per.selectbox("Per", AMOUNT_PERIODS, index=AMOUNT_PERIODS.index(item["per"]), key=f"{key}_{i}_per"),
        })
    return items


def render_settings(config: dict, today: datetime.date) -> None:
    is_set = bool(config.get("billing_start_date"))
    with st.expander("⚙️ Billing settings", expanded=not is_set):
        st.info(
            "**Enter every amount including GST.** Many bills list prices without GST and add it at the end. If yours does, multiply them by 1.1, "
            "e.g. a \\$1.50 daily charge becomes 165 c. This includes any grants your bill adds GST to.", icon="ℹ️")
        start_col, frequency_col, charge_col = st.columns(3)
        start = start_col.date_input(
            "First Day of a Bill", value=datetime.date.fromisoformat(config["billing_start_date"]) if is_set else today.replace(day=1),
            min_value=today - datetime.timedelta(days=5 * 365), max_value=today + datetime.timedelta(days=365), format="DD/MM/YYYY",
            help="The first day of any billing period, such as the one on your last bill. The others are worked out from it.",
        )
        frequency = frequency_col.selectbox("Billing Frequency", FREQUENCIES, index=FREQUENCIES.index(config.get("billing_frequency", "monthly")), format_func=str.capitalize)
        daily_charge = charge_col.number_input(
            "Daily Charge (c/day, inc. GST)", min_value=0.0, value=float(config.get("billing_daily_charge", 0.0)), step=1.0,
            help="Your daily supply or usage charge in cents, including GST. If your bill lists it without GST, multiply it by 1.1.",
        )
        st.markdown("**Other fees**, such as a retailer subscription or metering.")
        fees = edit_items("fees", "billing_fee", config.get("billing_fees", []), "Subscription")
        st.markdown("**Government grants**, such as rebates and concessions. These are taken off your bill.")
        grants = edit_items("grants", "billing_grant", config.get("billing_grants", []), "Energy rebate")
        if st.button("Save Billing Settings", type="primary"):
            config_manager.save_local_config({
                "billing_start_date": start.isoformat(), "billing_frequency": frequency, "billing_daily_charge": daily_charge,
                "billing_fees": fees, "billing_grants": grants,
            })
            st.session_state.billing_saved = True
            st.rerun()
    if st.session_state.pop("billing_saved", False):
        st.success("Billing settings saved. You don't need to restart MPC Energy for these.")


def demand_settings(config: dict) -> dict | None:
    """The demand tariff, if its times are known here. Amber sends its own times, which aren't recorded."""
    if config.get("energy_retailer") == "amber" or not config_manager.get_demand_tariff_enabled(config):
        return None
    try:
        demand = {"price": float(config["demand_price"]), "start": config["demand_window_start"], "end": config["demand_window_end"]}
        for value in (demand["start"], demand["end"]):
            datetime.datetime.strptime(value, "%H:%M")
        return demand
    except (KeyError, TypeError, ValueError):
        return None


def render_bill(bill, period, today: datetime.date) -> None:
    finished = period.end < today
    total_col, days_col, source_col = st.columns(3)
    total_col.metric("Estimated Bill" if finished else "Predicted Bill", money(bill.total), help="A negative amount is a credit.")
    days_col.metric("Days Left", 0 if finished else (period.end - today).days + 1, help="Including today.")
    source_col.metric("Days Recorded", f"{bill.actual_days} of {period.days}", help="The rest are forecast or estimated, so the prediction gets better as more days are recorded.")

    rows = ["| | | Amount |", "|---|---|---:|"]
    rows += [f"| {escape_markdown(name)} | {escape_markdown(detail)} | {escape_markdown(money(amount))} |" for name, detail, amount in bill.lines]
    rows.append(f"| **Total** | | **{escape_markdown(money(bill.total))}** |")
    st.markdown("\n".join(rows))


def render_heatmap(days: dict) -> None:
    dates = sorted(days)
    times = [slot_range(slot, slot + 1) for slot in range(SLOTS_PER_DAY)]
    hover = [[
        f"{date:%a} {date.day} {date:%b}, {times[slot]}<br>{days[date].import_kwh[slot]:.2f} kWh at {days[date].import_price[slot] * 100:.1f} c/kWh"
        f"<br><b>{money(days[date].import_cost[slot])}</b>" for date in dates] for slot in range(SLOTS_PER_DAY)]
    fig = go.Figure(go.Heatmap(
        x=[f"{date:%a} {date.day} {date:%b}" for date in dates], y=[time.split(" ")[0] for time in times],
        z=[[max(days[date].import_cost[slot], 0) for date in dates] for slot in range(SLOTS_PER_DAY)],
        text=hover, hovertemplate="%{text}<extra></extra>", colorscale=COST_COLOURS, zmin=0, xgap=2, ygap=1,
        colorbar=dict(title="Cost", tickprefix="$", tickformat=".2f"),
    ))
    fig.update_yaxes(type="category", autorange="reversed", tickvals=[f"{hour:02d}:00" for hour in range(0, 24, 3)], showgrid=False)
    fig.update_xaxes(type="category", nticks=16, showgrid=False)
    fig.update_layout(template="plotly_white", height=480, margin=dict(t=20, b=20))
    st.plotly_chart(fig, width="stretch")


def render_costliest_times(days: dict) -> None:
    st.subheader("When Your Power Cost the Most")
    times = costliest_times(days)
    if not times:
        st.info("No paid imports have been recorded in this billing period yet. Each day is added after midnight.")
        return
    worst = times[0]
    total = sum(sum(day.import_cost) for day in days.values())
    share = f", {worst.cost / total:.0%} of your import costs" if total > 0 and worst.cost <= total else ""
    st.markdown(escape_markdown(
        f"Your most expensive time was {worst.date:%A} {date_text(worst.date)}, {slot_range(worst.start_slot, worst.end_slot)}. "
        f"You used {worst.kwh:.1f} kWh from the grid at an average of {worst.price * 100:.1f} c/kWh, costing {money(worst.cost)}{share}."
    ))
    rows = ["| When | Energy | Average price | Cost | Possible saving |", "|---|---:|---:|---:|---:|"]
    for t in times:
        cells = [f"{t.date:%a} {t.date.day} {t.date:%b}, {slot_range(t.start_slot, t.end_slot)}", f"{t.kwh:.1f} kWh", f"{t.price * 100:.1f} c/kWh", money(t.cost), money(t.saving)]
        rows.append(f"| {' | '.join(escape_markdown(cell) for cell in cells)} |")
    st.markdown("\n".join(rows))
    st.caption(
        "Possible saving is what you'd have saved by buying the same energy in the cheapest 2 hours of that day. Where it's high, try moving "
        "flexible use such as EV charging, hot water, the dishwasher or the dryer. Grid energy used to charge your battery is included."
    )
    st.markdown("**Import cost by time of day.** Darker is more expensive, so a dark band across many days is a habit worth shifting.")
    render_heatmap(days)


st.title("🧾 Bill Forecast")
docs_link("dashboard/#bill-forecast", "Bill Forecast documentation")
st.warning("**This is only an estimate.** Use the costs and savings on this page as an approximate guide, and don't rely on them. Your real bill may be different, so check it with your retailer.", icon="⚠️")

try:
    history, local_tz = load_billing_history()
except Exception as e:
    st.error(f"Couldn't read the billing history. Error: {escape_markdown(str(e))}")
    st.stop()
output = get_plan_output()
if local_tz is None and output and output.get("time_index"): # Nothing recorded yet, but the plan has Home Assistant's timezone too
    local_tz = datetime.datetime.fromisoformat(output["time_index"][0]).tzinfo
today = datetime.datetime.now(local_tz).date()

config = config_manager.load_config()
render_settings(config, today)
if not config.get("billing_start_date"):
    st.info("Save your billing settings to see your bill forecast.")
    st.stop()

def period_for(date: datetime.date):
    return billing_period(datetime.date.fromisoformat(config["billing_start_date"]), config["billing_frequency"], date)

current = period_for(today)
periods = sorted({current, *(period_for(date) for date in history)}, key=lambda p: p.start, reverse=True)
period = periods[0]
if len(periods) > 1:
    period = st.selectbox("Billing period", periods, format_func=lambda p: f"{date_text(p.start)} to {date_text(p.end)}{' (current)' if p == current else ''}")
else:
    st.markdown(f"**Billing period:** {date_text(period.start)} to {date_text(period.end)}")

plan = read_plan(output, today)
bill = forecast_bill(period, today, history, plan, {
    "daily_charge": config.get("billing_daily_charge", 0.0), "fees": config.get("billing_fees", []), "grants": config.get("billing_grants", []),
}, demand_settings(config))
if bill is None:
    st.info("There isn't enough data to predict your bill yet. It needs a plan from MPC Energy, or a full day of history.")
else:
    render_bill(bill, period, today)
    if plan is None and period == current:
        st.caption("The latest plan isn't available, so the days left use your average day.")
    if bill.estimated_days:
        st.caption("MPC Energy has only recorded your daily costs since the 2.1.0 update. Days without a record are from before then or before MPC Energy was installed, and had already been deleted from Home Assistant, weren't complete, or MPC Energy was stopped for some of the day. They use the average of this bill's recorded days, or the nearest ones if it only has a few.")
    if config_manager.get_demand_tariff_enabled(config) and demand_settings(config) is None:
        st.caption("Your demand charge isn't included, as its times aren't known here. You can add an estimate to your other fees.")

render_costliest_times({date: history[date] for date in period.dates() if date in history and date < today})
