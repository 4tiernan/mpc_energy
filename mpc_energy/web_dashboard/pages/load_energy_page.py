import datetime

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import const
import entity_history
from ha_api import HomeAssistantAPI
from loads.optional_loads import load_optional_load_instances
from plants.load_history import DAY_NAMES, DayLoad, LoadHistory, build_load_profiles
from plants.plant_manager import load_plant_config
from web_dashboard.common import docs_link, render_sidebar

st.set_page_config(page_title="Load Energy", layout="wide", initial_sidebar_state="collapsed")
render_sidebar()

st.title("📈 Load Energy")
docs_link("dashboard/#load-energy", "Load Energy documentation")

LEGEND = dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1)

# Keep the load history between reruns so only new days are read. The load entity and units come straight from the
# plant config: creating a plant would check and read all of its entities.
if "load_energy_history" not in st.session_state:
    plant_config = load_plant_config()
    if not plant_config.get("load_power_entity_id"):
        st.error("Plant not configured. Please go to Plant Configuration first.")
        st.stop()
    with st.spinner("Connecting to Home Assistant..."):
        ha = HomeAssistantAPI(base_url=const.HA_API_URL, token=const.HA_TOKEN)
        ha.history_store = entity_history.shared_store()
        opt_loads = load_optional_load_instances(ha, ha.local_tz, None)
    st.session_state.load_energy_history = LoadHistory(
        ha=ha,
        load_power_entity_id=plant_config["load_power_entity_id"],
        local_tz=ha.local_tz,
        optional_loads=opt_loads,
        power_scale_factor=0.001 if plant_config.get("power_unit_scale", "kW") == "W" else 1.0, # Same as BasePlant
    )
    st.session_state.load_energy_tz = ha.local_tz
history: LoadHistory = st.session_state.load_energy_history
local_tz = st.session_state.load_energy_tz

c_days, c_refresh = st.columns([3, 1])
days_to_show = c_days.slider(
    "Days of history", 7, 56, const.LOAD_FORECAST_HISTORY_DAYS,
    help=f"The MPC uses {const.LOAD_FORECAST_HISTORY_DAYS} days. Older days may be missing until MPC Energy has been running for that long.",
)
if c_refresh.button("Refresh History Data", width="stretch"):
    history._days.clear()

progress_bar = st.progress(0.0, text="Fetching load history from Home Assistant...")
days = history.get_days(
    days_to_show,
    progress=lambda done, total: progress_bar.progress(done / total, text=f"Fetching load history from Home Assistant: day {done} of {total}"),
)
progress_bar.empty()
profiles = build_load_profiles(days, const.LOAD_FORECAST_WEEKDAY_PRIOR_DAYS)

if not days or profiles is None:
    st.error(f"No full days of load history found for '{history.load_power_entity_id}' in the last {days_to_show} days.")
    st.stop()

optional_names = sorted({name for day in days for name in day.optional})
household_kwh = [DayLoad.energy_kwh(day.base) for day in days] # Excludes optional loads debiased from the forecast
optional_kwh = {name: [DayLoad.energy_kwh(day.optional[name]) if name in day.optional else 0.0 for day in days] for name in optional_names}
total_kwh = [DayLoad.energy_kwh(day.total) for day in days]
today_weekday = datetime.datetime.now(local_tz).weekday()

# Optional loads that debias the forecast are shown separately; the forecast covers the rest of the household
household_label = "Household (excl. optional loads)" if optional_names else "Household Usage"
st.caption(
    "Daily household energy use, and the day of the week averages the MPC uses to forecast it."
    + (f" Optional loads set to debias the load forecast ({', '.join(optional_names)}) are shown separately, as the MPC plans them itself."
       if optional_names else "")
)

m1, m2, m3, m4 = st.columns(4)
m1.metric("Full Days of History", len(days))
m2.metric("Avg Daily Usage", f"{np.mean(total_kwh):.1f} kWh")
m3.metric("Avg Daily Optional Loads", f"{sum(np.mean(v) for v in optional_kwh.values()):.1f} kWh" if optional_kwh else "None")
m4.metric(f"Forecast for a {DAY_NAMES[today_weekday]}", f"{profiles.weekday_energy_kwh()[today_weekday]:.1f} kWh",
          help="What the MPC forecasts for a whole day like today" + (" (excluding optional loads)" if optional_names else "") + ", before the load inflation is added.")

# --- Each day's energy ---
st.subheader("Daily Usage")
day_labels = [day.date.strftime("%a %d %b") for day in days]
fig = go.Figure()
fig.add_trace(go.Bar(x=day_labels, y=household_kwh, name=household_label, marker_color="#4c78a8",
                     hovertemplate=f"%{{x}}<br>{household_label}: %{{y:.1f}} kWh<extra></extra>"))
for name in optional_names:
    fig.add_trace(go.Bar(x=day_labels, y=optional_kwh[name], name=name,
                         hovertemplate=f"%{{x}}<br>{name}: %{{y:.1f}} kWh<extra></extra>"))
fig.add_hline(y=float(np.mean(total_kwh)), line_dash="dash", line_color="gray",
              annotation_text=f"Average {np.mean(total_kwh):.1f} kWh/day", annotation_position="top left")
fig.update_layout(barmode="stack", yaxis_title="Energy (kWh)", hovermode="x unified", legend=LEGEND)
st.plotly_chart(fig, width="stretch")

# --- Day of the week averages ---
st.subheader("Average Daily Usage by Day of the Week")
counts = [sum(1 for day in days if day.date.weekday() == w) for w in range(7)]
weekday_labels = [f"{name} ({n} day{'s' if n != 1 else ''})" for name, n in zip(DAY_NAMES, counts)]

def weekday_average(values: list[float]) -> list[float]:
    by_weekday = [[v for day, v in zip(days, values) if day.date.weekday() == w] for w in range(7)]
    return [float(np.mean(v)) if v else 0.0 for v in by_weekday]

wfig = go.Figure()
wfig.add_trace(go.Bar(x=weekday_labels, y=weekday_average(household_kwh), name=f"{household_label}, average", marker_color="#4c78a8",
                      hovertemplate=f"%{{x}}<br>{household_label}: %{{y:.1f}} kWh<extra></extra>"))
for name in optional_names:
    wfig.add_trace(go.Bar(x=weekday_labels, y=weekday_average(optional_kwh[name]), name=f"{name}, average",
                          hovertemplate=f"%{{x}}<br>{name}: %{{y:.1f}} kWh<extra></extra>"))
wfig.add_trace(go.Scatter(x=weekday_labels, y=profiles.weekday_energy_kwh(), name=f"{household_label}, MPC forecast",
                          mode="markers", marker=dict(symbol="diamond", size=12, color="black"),
                          hovertemplate=f"%{{x}}<br>{household_label}, MPC forecast: %{{y:.1f}} kWh<extra></extra>"))
wfig.update_layout(barmode="stack", yaxis_title="Energy (kWh)", hovermode="x unified", legend=LEGEND)
st.plotly_chart(wfig, width="stretch")
st.caption(
    "Bars are the average of the past Mondays, Tuesdays, etc. in the history (the number of days is shown under each). "
    "The diamond is what the MPC forecasts for that day: the average for that day of the week, nudged towards the "
    "average of every day so a day of the week with little history isn't thrown off by one unusual day."
)

# --- Time of day profile ---
selected_day = st.selectbox("Day of Week", options=list(range(7)), index=today_weekday, format_func=lambda d: DAY_NAMES[d])
day_name = DAY_NAMES[selected_day]
st.subheader(f"Time of Day Profile: {day_name}s")
slot_times = [(datetime.datetime.min + datetime.timedelta(minutes=5 * j)).strftime("%H:%M") for j in range(len(profiles.all_days))]

pfig = go.Figure()
first = True
for day in days:
    if day.date.weekday() == selected_day:
        pfig.add_trace(go.Scatter(x=slot_times, y=day.base, name=f"Each past {day_name}", legendgroup="each_day", showlegend=first,
                                  mode="lines", line=dict(width=1, color="rgba(100, 100, 100, 0.35)"),
                                  hovertemplate=f"{day.date.strftime('%d %b')}: %{{y:.2f}} kW<extra></extra>"))
        first = False
pfig.add_trace(go.Scatter(x=slot_times, y=profiles.all_days, name="Average of every day (Mon to Sun)", mode="lines",
                          line=dict(color="royalblue", width=2, dash="dot")))
pfig.add_trace(go.Scatter(x=slot_times, y=profiles.weekday[selected_day], name=f"MPC forecast for {day_name}s", mode="lines",
                          line=dict(color="green", width=3)))
pfig.update_layout(xaxis_title="Time of Day", yaxis_title=f"{household_label} (kW)", hovermode="x unified", legend=LEGEND)
st.plotly_chart(pfig, width="stretch")
st.caption(
    f"Grey lines are each past {day_name} in the history. The dotted line averages every day regardless of the day of the "
    f"week. The green line is what the MPC plans with for a {day_name}: the past {day_name}s averaged together with "
    f"{const.LOAD_FORECAST_WEEKDAY_PRIOR_DAYS:g} day's worth of the every-day average."
)

with st.expander("Daily Data Table"):
    table = {"Date": [day.date.isoformat() for day in days], "Day": [DAY_NAMES[day.date.weekday()] for day in days]}
    if optional_names:
        table[f"{household_label} (kWh)"] = [round(v, 2) for v in household_kwh]
        for name in optional_names:
            table[f"{name} (kWh)"] = [round(v, 2) for v in optional_kwh[name]]
    table["Total Usage (kWh)"] = [round(v, 2) for v in total_kwh]
    st.dataframe(pd.DataFrame(table), hide_index=True, width="stretch")
