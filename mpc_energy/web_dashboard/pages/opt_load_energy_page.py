import datetime
import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import numpy as np
from loads.optional_loads import load_optional_load_instances
from ha_api import HomeAssistantAPI
import const
import entity_history
from web_dashboard.common import docs_link, render_sidebar
from loads.EV_plug_forecast import PlugInForecast

st.set_page_config(page_title="Opt Load Energy", layout="wide", initial_sidebar_state="collapsed")
render_sidebar()

st.title("🔌 Optional Load Energy")
docs_link("dashboard/#opt-load-energy", "Optional Load Energy documentation")
st.caption("Daily energy used by each optional load (EV driving or hot water losses) and its day of the week averages, the loss profiles the MPC forecasts with, and EV plugged in forecasts.")

if "ha" not in st.session_state:
    st.session_state.ha = HomeAssistantAPI(base_url=const.HA_API_URL, token=const.HA_TOKEN)
    st.session_state.ha.history_store = entity_history.shared_store()

ha = st.session_state.ha
opt_loads = load_optional_load_instances(ha, ha.local_tz, None)

if not opt_loads:
    st.info("No optional loads configured. Please add one in the 'Optional Loads' page.")
    st.stop()

selected_load_name = st.selectbox("Select Load to Diagnose", options=[l.name for l in opt_loads])
load = next(l for l in opt_loads if l.name == selected_load_name)

is_ev = load.load_type == "ev"
is_solar_hw = getattr(load, "hot_water_type", None) == "solar" # Gains heat on its own, so its losses are net of solar and can be negative
default_days = min(load.level_delta_history_days(), 56)
c_days, c_day = st.columns([3, 1])
days_to_analyze = c_days.slider("Historical Days to Analyze", 1, 56, default_days, key=f"days_{selected_load_name}",
                                help=f"The MPC uses {load.level_delta_history_days()} days for this load. Older days may be missing until MPC Energy has been running for that long.")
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
    progress_bar = st.progress(0.0, text="Fetching history from Home Assistant...")
    avg_delta_dict = load.get_level_delta_avg(
        days_ago=days_to_analyze,
        hours_update_interval=0,
        progress=lambda fraction, text: progress_bar.progress(fraction, text=text),
    )
    progress_bar.empty()
    st.session_state.debugger_profile_cache["last_key"] = cache_key
    st.session_state.debugger_profile_cache["avg_delta_dict"] = avg_delta_dict
    st.session_state.debugger_profile_cache["weekday_profile"] = load.weekday_delta_profile if avg_delta_dict else None
    st.session_state.debugger_profile_cache["solar_gain_model"] = getattr(load, "solar_gain_model", None) if avg_delta_dict else None
    st.session_state.debugger_profile_cache["daily_level_loss"] = dict(load.daily_level_loss) if avg_delta_dict else {}
    st.session_state.debugger_profile_cache["daily_charged"] = dict(load.daily_charged_kwh) if avg_delta_dict else {}
else:
    avg_delta_dict = st.session_state.debugger_profile_cache.get("avg_delta_dict")
weekday_profile = st.session_state.debugger_profile_cache.get("weekday_profile")
daily_level_loss = st.session_state.debugger_profile_cache.get("daily_level_loss", {})
daily_charged = st.session_state.debugger_profile_cache.get("daily_charged", {})

if not avg_delta_dict:
    st.error("No historical data found. Ensure the 'Level Entity ID' is correct and has history.")
    st.stop()

# kWh per unit of level lost
if load.load_type == "hot_water":
    kwh_per_level_unit = float(getattr(load, 'volume_l', 0)) * 4.186 / 3600.0 # per °C
    loss_label = "Net Heat Lost (after solar)" if is_solar_hw else "Heat Lost"
else:
    kwh_per_level_unit = float(getattr(load, 'capacity_kwh', 0)) / 100.0 # per % SOC
    loss_label = "Energy Used (driving)" if is_ev else "Energy Lost"

# --- Each day's energy ---
st.subheader(f"Daily Energy: {selected_load_name}")
if not daily_level_loss:
    st.info("No full days of level history to show daily energy for yet.")
else:
    loss_dates = sorted(daily_level_loss)
    loss_kwh = [daily_level_loss[d] * kwh_per_level_unit for d in loss_dates]
    charged_kwh = [daily_charged.get(d, 0.0) for d in loss_dates]
    labels = [d.strftime("%a %d %b") for d in loss_dates]

    dfig = go.Figure()
    dfig.add_trace(go.Bar(x=labels, y=loss_kwh, name=loss_label, marker_color="firebrick",
                          hovertemplate=f"%{{x}}<br>{loss_label}: %{{y:.1f}} kWh<extra></extra>"))
    if daily_charged:
        dfig.add_trace(go.Bar(x=labels, y=charged_kwh, name="Energy Charged", marker_color="seagreen",
                              hovertemplate="%{x}<br>Charged: %{y:.1f} kWh<extra></extra>"))
    dfig.add_hline(y=float(np.mean(loss_kwh)), line_dash="dash", line_color="gray",
                   annotation_text=f"Avg {loss_label.lower()} {np.mean(loss_kwh):.1f} kWh", annotation_position="top left")
    dfig.update_layout(barmode="group", yaxis_title="Energy (kWh)", hovermode="x unified",
                       legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
    st.plotly_chart(dfig, width='stretch')

    # Day of the week averages, with what the MPC forecasts for each day
    st.subheader("Average by Day of the Week")
    by_weekday = [[kwh for d, kwh in zip(loss_dates, loss_kwh) if d.weekday() == w] for w in range(7)]
    weekday_labels = [f"{name} ({len(v)} day{'s' if len(v) != 1 else ''})" for name, v in zip(day_names, by_weekday)]
    if is_solar_hw:
        forecast_kwh = [-float(np.sum(list(avg_delta_dict.values()))) * kwh_per_level_unit] * 7
    elif weekday_profile is not None:
        forecast_kwh = [max(-float(np.sum(weekday_profile[w])), 0.0) * kwh_per_level_unit for w in range(7)]
    else:
        forecast_kwh = [max(-float(np.sum(list(avg_delta_dict.values()))), 0.0) * kwh_per_level_unit] * 7

    wfig = go.Figure()
    wfig.add_trace(go.Bar(x=weekday_labels, y=[float(np.mean(v)) if v else 0.0 for v in by_weekday], name=f"{loss_label} (history average)",
                          marker_color="firebrick", hovertemplate="%{x}<br>Average: %{y:.1f} kWh<extra></extra>"))
    if daily_charged:
        charged_by_weekday = [[c for d, c in zip(loss_dates, charged_kwh) if d.weekday() == w] for w in range(7)]
        wfig.add_trace(go.Bar(x=weekday_labels, y=[float(np.mean(v)) if v else 0.0 for v in charged_by_weekday], name="Energy Charged (history average)",
                              marker_color="seagreen", hovertemplate="%{x}<br>Charged: %{y:.1f} kWh<extra></extra>"))
    wfig.add_trace(go.Scatter(x=weekday_labels, y=forecast_kwh, name=f"{loss_label} (MPC forecast)", mode="markers",
                              marker=dict(symbol="diamond", size=12, color="black"), hovertemplate=f"%{{x}}<br>{loss_label}, MPC forecast: %{{y:.1f}} kWh<extra></extra>"))
    wfig.update_layout(barmode="group", yaxis_title="Energy (kWh)", hovermode="x unified",
                       legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
    st.plotly_chart(wfig, width='stretch')
    st.caption("The number after each day is how many days of history it has." + (
        " EV forecasts blend each day of the week with the all-days average, so days with little history stay close to the average." if is_ev
        else " This load's forecast uses the same profile every day."))

st.divider()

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
c1.metric("Avg Daily Net Loss (kWh)" if is_solar_hw else "Avg Daily Loss (kWh)", round(sum(powers) * (5/60), 2))
c2.metric("Peak Loss Power (W)", round(max(powers)*1000 if powers else 0, 1))
c3.metric(f"Max 5m {unit} Drop", round(-min(deltas) if deltas else 0, 3))

if is_solar_hw:
    st.subheader("Solar Heating Forecast")
    solar_model = st.session_state.debugger_profile_cache.get("solar_gain_model")
    if solar_model is None:
        st.info("Not enough solar forecast and tank temperature history yet (at least 3 full days are needed), so the MPC uses the average day shown above.")
    else:
        st.caption(f"The charts above show an average day. The MPC adjusts each day's solar heating to its solar production forecast, learned from {solar_model.days} past days.")
        st.dataframe(pd.DataFrame([
            {
                "Day": date.strftime("%a %d %b"),
                "Solar Production Forecast (kWh)": round(kwh, 1),
                "Predicted Solar Heating (kWh)": round(solar_model.daily_gain(kwh) * kwh_per_level_unit, 1),
                "Predicted Solar Heating (°C)": round(solar_model.daily_gain(kwh), 1),
            }
            for date, kwh in load.solar_forecast_by_date().items()
        ]), width='stretch', hide_index=True)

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
