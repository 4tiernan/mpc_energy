import streamlit as st
import config_manager
import unit_check
from web_dashboard.common import docs_link, render_sidebar, report_unit_problems

st.set_page_config(page_title="Solar Forecast Configuration", layout="wide", initial_sidebar_state="collapsed")
render_sidebar()

st.title("☀️ Solar Forecast Configuration")
docs_link("configuration/#solar-forecast", "Solar forecast settings documentation")

config = config_manager.load_config()

st.info("Ensure the Solcast integration is installed and the Forecast Day 3 to Day 7 entities are enabled. MPC Energy plans 7 days ahead. Leave Day 5, 6 and 7 empty to have them worked out from the Day 4 entity: they're filled in here on startup once they've been checked in Home Assistant.")

new_config = {}
new_config["solcast_forecast_today_entity_id"] = st.text_input("Today's Forecast Entity", value=config.get("solcast_forecast_today_entity_id", "sensor.solcast_pv_forecast_forecast_today"))
new_config["solcast_forecast_tomorrow_entity_id"] = st.text_input("Tomorrow's Forecast Entity", value=config.get("solcast_forecast_tomorrow_entity_id", "sensor.solcast_pv_forecast_forecast_tomorrow"))
new_config["solcast_forecast_day_3_entity_id"] = st.text_input("Day 3 Forecast Entity", value=config.get("solcast_forecast_day_3_entity_id", "sensor.solcast_pv_forecast_forecast_day_3"))
new_config["solcast_forecast_day_4_entity_id"] = st.text_input("Day 4 Forecast Entity", value=config.get("solcast_forecast_day_4_entity_id", "sensor.solcast_pv_forecast_forecast_day_4"))
for day in (5, 6, 7):
    key = f"solcast_forecast_day_{day}_entity_id"
    new_config[key] = st.text_input(
        f"Day {day} Forecast Entity",
        value=config.get(key, "") or "",
        placeholder="Filled in on startup from the Day 4 entity once checked",
    ).strip()
new_config["solcast_solar_kwh_remaining_today_entity_id"] = st.text_input("Remaining Today Entity", value=config.get("solcast_solar_kwh_remaining_today_entity_id", "sensor.solcast_pv_forecast_forecast_remaining_today"))
new_config["solcast_solar_power_this_hour_entity_id"] = st.text_input("Power This Hour Entity", value=config.get("solcast_solar_power_this_hour_entity_id", "sensor.solcast_pv_forecast_forecast_this_hour"))

if st.button("Save Solar Configuration"):
    config_manager.save_local_config(new_config)
    st.success("Configuration saved. Changes will take effect after restarting the add-on; you can continue configuring other pages and restart when ready.")
    report_unit_problems(unit_check.solar_entities(new_config))
    st.session_state["solar_saved"] = True

if st.session_state.get("solar_saved"):
    st.balloons()
    next_step = config_manager.get_next_setup_step()
    if next_step and next_step != "pages/03_Solar_Forecast_Configuration.py":
        if st.button(f"Proceed to {config_manager.get_page_title(next_step)}"):
            st.session_state["solar_saved"] = False
            st.switch_page(next_step)
    else:
        if st.button("🔄 Restart Now", help="Restart the integration to apply changes. You may also restart later when finished configuring other pages."):
            config_manager.trigger_restart()
            st.info("Restarting...")
