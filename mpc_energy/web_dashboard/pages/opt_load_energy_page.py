import datetime
import streamlit as st
import pandas as pd
import plotly.graph_objects as go
from loads.optional_loads import load_optional_load_instances
from ha_api import HomeAssistantAPI
import const
from web_dashboard.common import render_sidebar
from loads.EV_plug_forecast import PlugInForecast

st.set_page_config(page_title="Opt Load Debugger", layout="wide", initial_sidebar_state="collapsed")
render_sidebar()

st.title("🧪 Optional Load Loss Debugger")
st.caption("Analyze background degradation for EVs or thermal losses for Hot Water, and EV plugged in forecasts.")

if "ha" not in st.session_state:
    st.session_state.ha = HomeAssistantAPI(base_url=const.HA_API_URL, token=const.HA_TOKEN)

ha = st.session_state.ha
opt_loads = load_optional_load_instances(ha, ha.local_tz, None)

if not opt_loads:
    st.info("No optional loads configured. Please add one in the 'Optional Loads' page.")
    st.stop()

selected_load_name = st.selectbox("Select Load to Diagnose", options=[l.name for l in opt_loads])
load = next(l for l in opt_loads if l.name == selected_load_name)

is_ev = load.load_type == "ev"
default_days = min(load.level_delta_history_days(), 56)
c_days, c_day = st.columns([3, 1])
days_to_analyze = c_days.slider("Historical Days to Analyze", 1, 56, default_days, key=f"days_{selected_load_name}",
                                help=f"The MPC uses {load.level_delta_history_days()} days for this load. Home Assistant keeps 10 days of history by default.")
day_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
selected_day = datetime.datetime.now(ha.local_tz).weekday()
if is_ev:
    selected_day = c_day.selectbox("Day of Week", options=list(range(7)), index=selected_day, format_func=lambda d: day_names[d],
                                   help="EV forecasts are learned for each day of the week, as driving and charging usually repeat weekly. Defaults to today.")

# Store the last computed profile and its parameters in session state
if "debugger_profile_cache" not in st.session_state:
    st.session_state.debugger_profile_cache = {}

cache_key = (selected_load_name, days_to_analyze)

# Check if we need to recalculate
if (cache_key != st.session_state.debugger_profile_cache.get("last_key") or 
    st.button("Refresh History Data")):
    with st.spinner("Fetching and processing historical deltas..."):
        avg_delta_dict = load.get_level_delta_avg(days_ago=days_to_analyze, hours_update_interval=0)
        st.session_state.debugger_profile_cache["last_key"] = cache_key
        st.session_state.debugger_profile_cache["avg_delta_dict"] = avg_delta_dict
        st.session_state.debugger_profile_cache["weekday_profile"] = load.weekday_delta_profile if avg_delta_dict else None
else:
    avg_delta_dict = st.session_state.debugger_profile_cache.get("avg_delta_dict")
weekday_profile = st.session_state.debugger_profile_cache.get("weekday_profile")

if not avg_delta_dict:
    st.error("No historical data found. Ensure the 'Level Entity ID' is correct and has history.")
    st.stop()

# Calculate Power equivalent of the loss
sorted_times = sorted(avg_delta_dict.keys())
deltas = [avg_delta_dict[t] for t in sorted_times]
profile_label = "All Days"
if is_ev and weekday_profile is not None:
    deltas = [float(d) for d in weekday_profile[selected_day]] # Slots are in time of day order, matching sorted_times
    profile_label = day_names[selected_day]

if load.load_type == "hot_water":
    unit = "°C"
    powers = [(-d * float(getattr(load, 'volume_l', 0)) * 4.186) / 300.0 for d in deltas]
else:
    unit = "% SOC"
    powers = [(-d * float(getattr(load, 'capacity_kwh', 0)) * 0.12) for d in deltas]

df = pd.DataFrame({
    "Time": [t.strftime("%H:%M") for t in sorted_times],
    f"Delta ({unit}/5m)": deltas,
    "Estimated Loss Power (kW)": powers
})

st.subheader(f"24-Hour Average Loss Profile: {selected_load_name} ({profile_label})")
fig = go.Figure()
fig.add_trace(go.Scatter(x=df["Time"], y=df[f"Delta ({unit}/5m)"], name=f"Delta ({unit}/5min)", line=dict(color='royalblue', width=2)))
fig.add_trace(go.Scatter(
    x=df["Time"], y=df["Estimated Loss Power (kW)"], 
    name="Estimated Loss (kW)", 
    line=dict(color='firebrick', width=2, dash='dot'),
    yaxis="y2"
))

fig.update_layout(
    xaxis_title="Time of Day",
    yaxis=dict(title=f"Change rate ({unit} per 5 min)"),
    yaxis2=dict(title="Loss Power (kW)", overlaying="y", side="right"),
    hovermode="x unified",
    legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1)
)
st.plotly_chart(fig, width='stretch')

c1, c2, c3 = st.columns(3)
c1.metric("Avg Daily Loss (kWh)", round(sum(powers) * (5/60), 2))
c2.metric("Peak Loss Power (W)", round(max(powers)*1000 if powers else 0, 1))
c3.metric(f"Max 5m {unit} Drop", round(-min(deltas) if deltas else 0, 3))

with st.expander("Raw Data Table"):
    st.dataframe(df, width='stretch')


# --- EV plugged in forecast ---
if is_ev:
    st.divider()
    st.subheader(f"Plugged In Forecast: {selected_load_name} ({day_names[selected_day]})")
    if not load.plug_forecast_enabled:
        st.info("Plugged In Forecasting is off for this EV, so the MPC isn't using this forecast. Turn it on in Optional Loads to use it for planning.")

    forecast_weeks = st.selectbox("Forecast History (weeks)", options=PlugInForecast.WEEK_OPTIONS,
                                  index=PlugInForecast.WEEK_OPTIONS.index(load.plug_forecast_weeks), key=f"plug_weeks_{selected_load_name}")
    plug_cache_key = (selected_load_name, forecast_weeks)
    plug_cache = st.session_state.setdefault("debugger_plug_cache", {})
    if plug_cache_key not in plug_cache or st.button("Refresh Plugged In History"):
        with st.spinner("Fetching plugged in history..."):
            forecast = PlugInForecast(load.name, ha, load.charger, forecast_weeks, ha.local_tz)
            plug_cache[plug_cache_key] = forecast.get_profile()
    plug_profile = plug_cache[plug_cache_key]

    if plug_profile is None:
        st.warning("Not enough plugged in history to build a forecast (at least 7 days are needed). Check the plugged in entity and the log for details.")
    else:
        threshold_pct = load.PLUG_FORECAST_THRESHOLD * 100
        day_pct = [round(float(f) * 100, 1) for f in plug_profile[selected_day]]
        slot_times = [(datetime.datetime.min + datetime.timedelta(minutes=5 * j)).strftime("%H:%M") for j in range(len(day_pct))]
        expected = [p if p >= threshold_pct else 0 for p in day_pct]

        plug_fig = go.Figure()
        plug_fig.add_trace(go.Scatter(x=slot_times, y=expected, name="Expected Plugged In (charging allowed)",
                                      line=dict(width=0, shape="hv"), fill="tozeroy", fillcolor="rgba(46, 139, 87, 0.25)", hoverinfo="skip"))
        plug_fig.add_trace(go.Scatter(x=slot_times, y=day_pct, name="Plugged In (% of past weeks)",
                                      line=dict(color="seagreen", width=2, shape="hv"), hovertemplate="%{y:.0f}%<extra></extra>"))
        plug_fig.add_hline(y=threshold_pct, line_dash="dash", line_color="gray",
                           annotation_text=f"{threshold_pct:.0f}% threshold", annotation_position="top left")
        plug_fig.update_layout(xaxis_title="Time of Day", yaxis=dict(title="Plugged In (%)", range=[0, 105]), hovermode="x unified",
                               legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
        st.plotly_chart(plug_fig, width='stretch')

        # Summarise the expected plugged in periods
        periods, start = [], None
        for j, p in enumerate(day_pct + [0]):
            if p >= threshold_pct and start is None:
                start = j
            elif p < threshold_pct and start is not None:
                end_time = "24:00" if j >= len(day_pct) else slot_times[j]
                periods.append(f"{slot_times[start]}–{end_time}")
                start = None
        p1, p2 = st.columns(2)
        p1.metric("Expected Plugged In", f"{sum(1 for p in day_pct if p >= threshold_pct) * 5 / 60:.1f} hrs")
        p2.metric("Weekly Average Plugged In", f"{plug_profile.mean() * 100:.0f}%")
        st.caption("Expected plugged in: " + (", ".join(periods) if periods else "never on this day"))
