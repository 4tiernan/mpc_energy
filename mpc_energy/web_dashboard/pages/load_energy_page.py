import datetime

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import const
from ha_api import HomeAssistantAPI
from loads.optional_loads import load_optional_load_instances
from plants.load_history import DAY_NAMES, DayLoad, LoadHistory, build_load_profiles
from plants.plant_manager import GetPlant
from web_dashboard.common import render_sidebar

st.set_page_config(page_title="Load Energy", layout="wide", initial_sidebar_state="collapsed")
render_sidebar()

st.title("📈 Load Energy")
st.caption(
    "Daily household energy use, and the day of the week averages the MPC uses to forecast the load. "
    "Base load is the household load with the optional loads set to debias the load forecast taken out."
)

# Keep the load history between reruns so only new days are fetched
if "load_energy_history" not in st.session_state:
    ha = HomeAssistantAPI(base_url=const.HA_API_URL, token=const.HA_TOKEN)
    opt_loads = load_optional_load_instances(ha, ha.local_tz, None)
    plant = GetPlant(ha, opt_loads)
    if not plant:
        st.error("Plant not configured. Please go to Plant Configuration first.")
        st.stop()
    st.session_state.load_energy_history = LoadHistory(
        ha=ha,
        load_power_entity_id=plant.load_power_entity_id,
        local_tz=ha.local_tz,
        optional_loads=opt_loads,
        power_scale_factor=plant.power_scale_factor,
    )
    st.session_state.load_energy_tz = ha.local_tz
history: LoadHistory = st.session_state.load_energy_history
local_tz = st.session_state.load_energy_tz

c_days, c_refresh = st.columns([3, 1])
days_to_show = c_days.slider(
    "Days of history", 7, 56, const.LOAD_FORECAST_HISTORY_DAYS,
    help=f"The MPC uses {const.LOAD_FORECAST_HISTORY_DAYS} days. Home Assistant keeps 10 days of history by default, so older days may be missing.",
)
if c_refresh.button("Refresh History Data", width="stretch"):
    history._days.clear()

with st.spinner("Fetching load history (only days not already fetched)..."):
    days = history.get_days(days_to_show)
profiles = build_load_profiles(days, const.LOAD_FORECAST_WEEKDAY_PRIOR_DAYS)

if not days or profiles is None:
    st.error(f"No full days of load history found for '{history.load_power_entity_id}' in the last {days_to_show} days.")
    st.stop()

optional_names = sorted({name for day in days for name in day.optional})
base_kwh = [DayLoad.energy_kwh(day.base) for day in days]
optional_kwh = {name: [DayLoad.energy_kwh(day.optional[name]) if name in day.optional else 0.0 for day in days] for name in optional_names}
today_weekday = datetime.datetime.now(local_tz).weekday()

m1, m2, m3, m4 = st.columns(4)
m1.metric("Full Days of History", len(days))
m2.metric("Avg Daily Base Load", f"{np.mean(base_kwh):.1f} kWh")
m3.metric("Avg Daily Optional Loads", f"{sum(np.mean(v) for v in optional_kwh.values()):.1f} kWh" if optional_kwh else "None")
m4.metric(f"Forecast Base Load ({DAY_NAMES[today_weekday]})", f"{profiles.weekday_energy_kwh()[today_weekday]:.1f} kWh",
          help="What the MPC forecasts for a whole day like today, before the load inflation is added.")

# --- Each day's energy ---
st.subheader("Daily Energy")
day_labels = [day.date.strftime("%a %d %b") for day in days]
fig = go.Figure()
fig.add_trace(go.Bar(x=day_labels, y=base_kwh, name="Base Load", marker_color="#4c78a8",
                     hovertemplate="%{x}<br>Base Load: %{y:.1f} kWh<extra></extra>"))
for name in optional_names:
    fig.add_trace(go.Bar(x=day_labels, y=optional_kwh[name], name=name,
                         hovertemplate=f"%{{x}}<br>{name}: %{{y:.1f}} kWh<extra></extra>"))
fig.add_hline(y=float(np.mean(base_kwh)), line_dash="dash", line_color="gray",
              annotation_text=f"Avg base load {np.mean(base_kwh):.1f} kWh", annotation_position="top left")
fig.update_layout(barmode="stack", yaxis_title="Energy (kWh)", hovermode="x unified",
                  legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
st.plotly_chart(fig, width="stretch")

# --- Day of the week averages ---
st.subheader("Average by Day of the Week")
weekday_base = [[kwh for day, kwh in zip(days, base_kwh) if day.date.weekday() == w] for w in range(7)]
avg_base = [float(np.mean(v)) if v else 0.0 for v in weekday_base]
counts = [len(v) for v in weekday_base]
weekday_labels = [f"{name[:3]} ({n})" for name, n in zip(DAY_NAMES, counts)]

wfig = go.Figure()
wfig.add_trace(go.Bar(x=weekday_labels, y=avg_base, name="Base Load (history average)", marker_color="#4c78a8",
                      hovertemplate="%{x}<br>Base Load: %{y:.1f} kWh<extra></extra>"))
for name in optional_names:
    avg_opt = [float(np.mean([kwh for day, kwh in zip(days, optional_kwh[name]) if day.date.weekday() == w] or [0.0])) for w in range(7)]
    wfig.add_trace(go.Bar(x=weekday_labels, y=avg_opt, name=name, hovertemplate=f"%{{x}}<br>{name}: %{{y:.1f}} kWh<extra></extra>"))
wfig.add_trace(go.Scatter(x=weekday_labels, y=profiles.weekday_energy_kwh(), name="Forecast Base Load", mode="markers",
                          marker=dict(symbol="diamond", size=12, color="black"),
                          hovertemplate="%{x}<br>Forecast: %{y:.1f} kWh<extra></extra>"))
wfig.update_layout(barmode="stack", yaxis_title="Energy (kWh)", hovermode="x unified",
                   legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
st.plotly_chart(wfig, width="stretch")
st.caption(
    "The number after each day is how many days of history it has. The forecast blends each day of the week with "
    f"{const.LOAD_FORECAST_WEEKDAY_PRIOR_DAYS:g} day of the all-days average, so days with little history stay close to the average."
)

# --- Time of day profile ---
st.subheader("Time of Day Profile")
selected_day = st.selectbox("Day of Week", options=list(range(7)), index=today_weekday, format_func=lambda d: DAY_NAMES[d])
slot_times = [(datetime.datetime.min + datetime.timedelta(minutes=5 * j)).strftime("%H:%M") for j in range(len(profiles.all_days))]

pfig = go.Figure()
for day in days:
    if day.date.weekday() == selected_day:
        pfig.add_trace(go.Scatter(x=slot_times, y=day.base, name=day.date.strftime("%d %b"), mode="lines",
                                  line=dict(width=1, color="rgba(100, 100, 100, 0.35)"), hoverinfo="skip"))
pfig.add_trace(go.Scatter(x=slot_times, y=profiles.all_days, name="All Days Average", mode="lines",
                          line=dict(color="royalblue", width=2, dash="dot")))
pfig.add_trace(go.Scatter(x=slot_times, y=profiles.weekday[selected_day], name=f"Forecast ({DAY_NAMES[selected_day]})", mode="lines",
                          line=dict(color="green", width=3)))
pfig.update_layout(xaxis_title="Time of Day", yaxis_title="Base Load (kW)", hovermode="x unified",
                   legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
st.plotly_chart(pfig, width="stretch")

with st.expander("Daily Data Table"):
    table = {"Date": [day.date.isoformat() for day in days], "Day": [DAY_NAMES[day.date.weekday()] for day in days],
             "Base Load (kWh)": [round(v, 2) for v in base_kwh]}
    for name in optional_names:
        table[f"{name} (kWh)"] = [round(v, 2) for v in optional_kwh[name]]
    table["Total (kWh)"] = [round(DayLoad.energy_kwh(day.total), 2) for day in days]
    st.dataframe(pd.DataFrame(table), hide_index=True, width="stretch")
