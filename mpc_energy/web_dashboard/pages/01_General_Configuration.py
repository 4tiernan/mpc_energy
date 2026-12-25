import streamlit as st
import config_manager
from web_dashboard.common import docs_link, render_sidebar
import migration
import const

st.set_page_config(page_title="General Configuration", layout="wide", initial_sidebar_state="collapsed")
render_sidebar()

st.title("⚙️ General Configuration")
st.write("Configure core system settings, safety acknowledgements, and connectivity.")
docs_link("configuration/#general", "General settings documentation")

if st.button("🔄 Sync from HA Options", help="Imports settings from the Home Assistant Add-on configuration tab into the new Web UI format. Use this if you have settings in config.yaml that aren't showing here."):
    migration.migrate_config()
    st.success("Migration check complete! Please review the settings below and save.")
    st.rerun()

config = config_manager.load_config()

with st.form("general_settings"):
    st.subheader("⚠️ Safety & Risk Acknowledgement")
    accepted = st.checkbox("I acknowledge and accept the risks associated with the use of this software as outlined in the documentation.", 
                           value=config.get("accepted_risks", False))
    docs_link("safety/", "Read the safety notice")
    
    st.subheader("🌐 MQTT Credentials")
    st.info("Provide the credentials for your Home Assistant MQTT broker (Mosquitto).")
    mqtt_user = st.text_input("MQTT Username", value=config.get("ha_mqtt_user", ""), help="This should be the username for your MQTT broker, if using the default mosquitto broker, check the mosquito add-on config page.")
    mqtt_pass = st.text_input("MQTT Password", value=config.get("ha_mqtt_pass", ""), type="password", help="This should be the password for your MQTT broker, if using the default mosquitto broker, check the mosquito add-on config page.")
    
    st.subheader("🔔 Notifications & Logging")
    col1, col2 = st.columns(2)
    spike_level = col1.number_input("Spike Price Warning Level (c/kWh)", value=int(config.get("spike_price_warning_level", 50)), help="Set a feed in price threshold to receive notifications when the forecasted feed in price is expected to spike. Amber only.")
    log_levels = ["debug", "info", "warning"]
    log_level = col2.selectbox("System Log Level", log_levels, index=log_levels.index(config.get("log_level", "info")), help="How much detail is written to the app's log. Takes effect after restarting MPC Energy.")
    
    notification_target = st.text_input(
        "Notification Target (Mobile App Entity ID)", 
        value=config.get("notification_target", ""),
        help="Set this to the HA entity ID of a device you want to receive notifications on for spikes in feed in price, e.g. a mobile phone (notify.mobile_app_pixel_10_pro). (Leave blank to not receive notifications)"
    )
    notif_options = ["none", "price_spike_warning", "error_warning", "both"]
    notification_option = st.selectbox(
        "Notification Types",
        notif_options,
        index=notif_options.index(config.get("notification_target_option", "none")),
        help=f"Error warnings are only sent when {const.ERROR_NOTIFICATION_MIN_COUNT} or more errors occur within {const.ERROR_NOTIFICATION_WINDOW_S//60} minutes, so one-off glitches (e.g. the plant dropping out for a second) don't trigger a notification. The Home Assistant persistent notification follows the same rule."
    )
    st.caption(f"ℹ️ Error notifications are only sent after {const.ERROR_NOTIFICATION_MIN_COUNT} or more errors within {const.ERROR_NOTIFICATION_WINDOW_S//60} minutes. Single, short-lived errors are logged but not notified.")

    submitted = st.form_submit_button("Save General Configuration")
    if submitted:
        new_cfg = {
            "accepted_risks": accepted,
            "ha_mqtt_user": mqtt_user,
            "ha_mqtt_pass": mqtt_pass,
            "spike_price_warning_level": spike_level,
            "notification_target": notification_target,
            "notification_target_option": notification_option,
            "log_level": log_level
        }
        config_manager.save_local_config(new_cfg)
        st.success("General configuration saved. Changes will take effect after restarting the integration; you can continue configuring other pages and restart when ready.")
        st.session_state["general_saved"] = True

if st.session_state.get("general_saved"):
    next_step = config_manager.get_next_setup_step()
    if next_step and next_step != "pages/01_General_Configuration.py":
        if st.button(f"Proceed to {config_manager.get_page_title(next_step)}"):
            st.session_state["general_saved"] = False
            st.switch_page(next_step)
    else:
        if st.button("🔄 Restart Now", help="Restart the integration to apply changes. You may also restart later when finished configuring other pages."):
            config_manager.trigger_restart()
            st.info("Restarting...")
