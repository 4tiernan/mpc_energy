
from mpc_logger import NO_BANNER, logger
from recent_issues import RecentIssuesHandler

logger.addHandler(RecentIssuesHandler()) # Added first, so problems during startup are shown on the dashboard too

logger.info("------------------------  Starting MPC Energy App  ------------------------")

import subprocess
import sys
import time
import datetime
import traceback
import const
from exceptions import MPCEnergyError, HAAPIError
import loads.optional_loads
import config_manager
import entity_history
import recorder_check
import unit_check
import json
import os
from plants.plant_manager import load_plant_config


started = False

streamlit_proc = None

def start_streamlit_dashboard():
    """Start the Streamlit dashboard used to display the app UI and configuration pages."""
    return subprocess.Popen([
        sys.executable,
        "-m",
        "streamlit",
        "run",
        "web_dashboard/webserver.py",
        "--server.headless=true",
        "--server.port=8501",
        "--server.address=0.0.0.0",
        "--server.enableCORS=false",
        "--server.enableXsrfProtection=false",
        "--server.fileWatcherType=none",
        "--browser.gatherUsageStats=false",
        "--theme.base=light",
        "--client.showSidebarNavigation=false"
    ])

# Start Streamlit dashboard
streamlit_proc = start_streamlit_dashboard()
logger.info("Streamlit dashboard started") 


def handle_restart() -> None:
    """Terminate the dashboard and restart the service when a config-triggered restart is requested."""
    if os.path.exists(config_manager.RESTART_SIGNAL_PATH):
        logger.info("Restart signal received from dashboard. Performing in-place restart...")
        os.remove(config_manager.RESTART_SIGNAL_PATH)
        if streamlit_proc:
            streamlit_proc.terminate()
            streamlit_proc.wait()  # Wait for Streamlit to release the port
        os.execv(sys.executable, [sys.executable] + sys.argv)

# Initialize globals as None so error handlers can safely check them if startup fails early
ha = None
ha_mqtt = None
plant = None
mpc = None
decision_explainer = None
billing_recorder = None
history_backfill = None

app_start_timestamp = time.time()
def start_timer() -> float:
    """Start a timing context and return the current wall-clock timestamp."""
    global start_time
    start_time = time.time()
    return start_time

def elapsed_time(code_block_name: str = "Code Block") -> float:
    """Log and return the elapsed time since the previous timer start."""
    global start_time
    elapsed = time.time() - start_time
    logger.debug(f"{code_block_name} took {round(elapsed, 2)} seconds")
    start_time = time.time()
    return elapsed

if(not config_manager.accepted_risks):
    logger.error("Risk acknowledgement required! Please open the web dashboard and navigate to 'General Configuration' to accept the terms of use.")
    while True:
        handle_restart()
        time.sleep(1)

if not load_plant_config().get("plant_brand"):
    logger.error("Plant configuration not found! Please open the web dashboard and navigate to the 'Plant Configuration' page to set up your inverter and battery details.")
    while True:
        handle_restart()
        time.sleep(1) # Keep the app running so the user can access the dashboard to set up the plant configuration
    
if not config_manager.energy_retailer:
    logger.error("Energy Retailer not configured! Please open the web dashboard and navigate to the 'Retailer Configuration' page.")
    while True:
        handle_restart()
        time.sleep(1)

if not config_manager.solcast_forecast_today_entity_id:
    logger.error("Solar Forecast not configured! Please open the web dashboard and navigate to the 'Solar Forecast Configuration' page.")
    while True:
        handle_restart()
        time.sleep(1)

if(config_manager.energy_retailer != "amber" and config_manager.energy_retailer != "flow" and config_manager.energy_retailer != "generic"):
    logger.error("Invalid energy retailer selected. Please select either amber, flow or generic as the energy retailer in the 'Retailer Configuration' page.")
    while True:
        handle_restart()
        time.sleep(1)

# Check to see if an amber site number has been set and print the available ones if not
if(config_manager.energy_retailer == "amber" and config_manager.amber_site_id == ""):
    from External_Interfaces.amber_api import AmberAPI
    amber = AmberAPI(config_manager.amber_api_key, "")
    sites = amber.get_sites()
    if(not sites):
        logger.error("No sites were found, amber may not have transfered your connection yet. This can take approximatly 4 days (https://help.amber.com.au/hc/en-us/articles/34942303478797-Solar-and-Battery-Onboarding-What-to-Expect-When-Enrolling-to-SmartShift). Please try again later.")
        while True:
            handle_restart()
            time.sleep(1)
        
    string_data = ""
    #logger.info(sites)    
    for site in sites:
        available_channels = []
        for channel in site['channels']:
            available_channels.append(channel['type'])
        string_data = string_data + f"Site ID: {site['id']},  NMI: {site['nmi']}, Channels: {available_channels}"
    logger.warning(f"Amber Site ID not selected, please copy the desired SITE ID into the retailer tab in the web dashboard:\n({string_data})")
    while True:
        handle_restart()
        time.sleep(1)

# HA APP Setup Notes:
# Proxmox CPU Type must be set to host not kvm64

# HA MQTT Python Lib: https://pypi.org/project/ha-mqtt-discoverable/
# nano /etc/systemd/system/energy-manager.service
# journalctl -u energy-manager -f
# journalctl -u energy-manager -n 10000 -f
# systemctl status energy-manager
# source venv/bin/activate (from within cd opt/energy-manager)
# nano /opt/energy-manager/run.sh

def send_mobile_notification(title: str, message: str, channel: str | None = None) -> None:
    """Send a notification to the configured Home Assistant notify target if configured."""
    try:
        ha.send_notification(
            title=title,
            message=message,
            target=config_manager.notification_target,
            channel=channel
        )
    except Exception as notification_error:
        logger.error(f"Failed to send mobile notification. This likely means that the notification target is incorrect. Check the notification target and try again. Error sending notification: {notification_error}")

last_error_mobile_notification_timestamp = 0

recent_error_timestamps = []

def PrintError(e: Exception) -> None:
    """Log a runtime error, and notify via Home Assistant if errors are recurring."""
    global last_error_mobile_notification_timestamp, recent_error_timestamps
    logger.error(f"Exception occoured: {e}")
    if(not isinstance(e, MPCEnergyError)):
        traceback.print_exc() # Prints the full traceback to the console for unexpected errors

    now = time.time()
    recent_error_timestamps = [t for t in recent_error_timestamps if now - t <= const.ERROR_NOTIFICATION_WINDOW_S]
    recent_error_timestamps.append(now)
    error_count = len(recent_error_timestamps)
    if error_count < const.ERROR_NOTIFICATION_MIN_COUNT:
        logger.info(f"Error {error_count}/{const.ERROR_NOTIFICATION_MIN_COUNT} within {const.ERROR_NOTIFICATION_WINDOW_S//60} minutes; notifications are only sent for repeated errors.")
        return

    # If Home Assistant API object isn't initialized yet, we can't send HA notifications
    if ha is None:
        return

    try:
        ha.create_persistent_notification(
            title="MPC Energy Error",
            message=f"{error_count} errors occurred in the last {const.ERROR_NOTIFICATION_WINDOW_S//60} minutes. Latest: {e}. Check the MPC Energy Log for details."
        )
        if(config_manager.notification_target_option in ["error_warning", "both"] and config_manager.notification_target != "" and time.time() - last_error_mobile_notification_timestamp > const.ERROR_MOBILE_NOTIFICATION_COOLDOWN_S): # If the user has selected to receive error warnings and it's been more than 60 minutes since the last error notification, send a new one
            last_error_mobile_notification_timestamp = time.time()
            send_mobile_notification(title="MPC Energy Error", message=f"{error_count} errors occurred in the last {const.ERROR_NOTIFICATION_WINDOW_S//60} minutes. Latest: {e}. Check the MPC Energy Log for details.", channel="mpc_energy_error_warnings")
            

    except Exception as notification_error:
        logger.error(f"Failed to create Home Assistant notification for the error. This likely means that the Home Assistant API is down. Check the API and try again. Error creating notification: {notification_error}")

def FailSafe(e: Exception) -> None:
    """Put the plant into a safe state after a critical error and retry after a brief delay."""
    PrintError(e)
    
    # Only attempt safe mode if the Energy Controller and MQTT objects are actually loaded
    if plant is not None and ha_mqtt is not None:
        try:
            if(ha_mqtt.automatic_control_switch.state == True):
                plant.self_consumption()
                logger.warning("Succsessfully put system into safe mode after detecting an error.")        
        except Exception as failsafe_error:
            logger.error(f"Failed to put system into safe mode after detecting an error: {failsafe_error}")   

    logger.warning("Trying again after 30 seconds", extra=NO_BANNER)
    for _ in range(30):
        handle_restart()
        time.sleep(1)    
        

SOLCAST_NOTIFICATION_ID = "mpc_energy_solcast_days"

def wait_in_self_consumption(ha, ready) -> None:
    """Hold the plant in self consumption until ready() returns True, for when startup can't continue yet.

    ready is checked every minute. If it raises, that counts as not ready.

    Only controls the plant while Automatic Control is on. That's checked repeatedly, as its state arrives over MQTT
    shortly after startup, and failures are retried in case the plant is temporarily unavailable.
    """
    safe_plant = None
    in_self_consumption = False
    last_error = None
    next_attempt_timestamp = 0
    next_ready_check_timestamp = time.time() + 60
    while True:
        handle_restart()
        if time.time() >= next_ready_check_timestamp:
            try:
                if ready():
                    return
            except Exception as e:
                logger.debug(f"Couldn't check whether startup can continue: {e}")
            next_ready_check_timestamp = time.time() + 60
        if not ha_mqtt.automatic_control_switch.state:
            in_self_consumption = False # Set it again if Automatic Control is turned back on
        elif not in_self_consumption and time.time() >= next_attempt_timestamp:
            try:
                if safe_plant is None:
                    safe_plant = GetPlant(ha, [])
                safe_plant.self_consumption()
                in_self_consumption = True
                last_error = None
                logger.warning("Put the system into self consumption, as MPC Energy can't start yet.")
            except Exception as e:
                next_attempt_timestamp = time.time() + 30
                if str(e) != last_error: # Don't repeat the same error every 30 seconds
                    last_error = str(e)
                    logger.error(f"Failed to put the system into self consumption, retrying every 30 seconds: {e}")
        time.sleep(1)

def find_solcast_day_problems(ha) -> list[str]:
    """Check the Solcast day 5-7 entities can be read, and return a description of each one that can't.

    An entity entered on the Solar Forecast Configuration page is checked as is. An empty one is worked out from the
    day 4 entity by changing the day number, checked, and only saved to the config (so it shows on the page) once it
    passes. If Home Assistant can't be reached, raise instead.
    """
    day_4 = config_manager.solcast_forecast_day_4_entity_id
    problems = []
    tested_good = {}
    for day in (5, 6, 7):
        key = f"solcast_forecast_day_{day}_entity_id"
        configured = getattr(config_manager, key)
        entity_id = configured or config_manager.derive_solcast_day_entity_id(day)
        if entity_id is None:
            problems.append(f"Day {day}: not set, and couldn't be worked out because the Day 4 entity '{day_4}' doesn't contain 'day_4'")
            continue
        source = "entered on the Solar Forecast Configuration page" if configured else "worked out from the Day 4 entity"
        try:
            state = ha.get_state(entity_id)
        except Exception as e:
            if not ha.check_api_running():
                raise HAAPIError(f"Home Assistant API is not reachable, couldn't check the Solcast Day {day} entity '{entity_id}'.") from e
            problems.append(f"Day {day}: '{entity_id}' ({source}) was not found in Home Assistant")
            continue
        if not isinstance(state, dict) or "detailedForecast" not in (state.get("attributes") or {}):
            problems.append(f"Day {day}: '{entity_id}' ({source}) has no 'detailedForecast' attribute")
            continue
        if not configured:
            tested_good[key] = entity_id

    if tested_good:
        # Save the entities that passed so they show on the Solar Forecast Configuration page
        config_manager.save_local_config(tested_good)
        for key, entity_id in tested_good.items():
            setattr(config_manager, key, entity_id)
        logger.info(f"Found and saved the Solcast forecast entities: {', '.join(tested_good.values())}")

    return problems

def check_solcast_day_entities(ha) -> None:
    """Make sure the Solcast day 5-7 entities can be read, as the 7 day MPC horizon needs all three.

    If they can't, notify and wait in self consumption until they can.
    """
    problems = find_solcast_day_problems(ha)
    if problems:
        report_solcast_day_problems(ha, problems)
        wait_in_self_consumption(ha, ready=lambda: not find_solcast_day_problems(ha))
        logger.info("The Solcast forecast entities can be read now, continuing startup.")

    try:
        ha.call_service("persistent_notification", "dismiss", {"notification_id": SOLCAST_NOTIFICATION_ID})
    except Exception as e:
        logger.debug(f"Couldn't dismiss the Solcast notification. Error: {e}")

def report_solcast_day_problems(ha, problems: list[str]) -> None:
    """Log the Solcast day entities that couldn't be read and how to fix them, and notify in Home Assistant."""
    day_4 = config_manager.solcast_forecast_day_4_entity_id
    logger.error(
        "MPC Energy plans 7 days ahead and needs the Solcast Forecast Day 5, 6 and 7 entities, but couldn't read them:\n  - "
        + "\n  - ".join(problems)
        + "\nTo fix this: in Home Assistant go to Settings > Devices & Services > Solcast PV Forecast, open the entities list, "
        "enable 'Forecast Day 5', 'Forecast Day 6' and 'Forecast Day 7' (they're disabled by default). "
        "On the 'Solar Forecast Configuration' page either enter the Day 5, 6 and 7 entities, or leave them empty to have them "
        f"worked out from your Day 4 entity ('{day_4}'). They're checked again every minute, and MPC Energy starts once they can be read."
    )
    try:
        ha.create_persistent_notification(
            title="MPC Energy: Solcast Forecast Days Missing",
            message=(
                "MPC Energy can't start because it couldn't read these Solcast forecast entities:\n\n- "
                + "\n- ".join(problems)
                + "\n\nUntil this is fixed, your battery won't be optimised. If Automatic Control is on, it's put into self consumption.\n\n"
                "To fix this, go to **Settings > Devices & Services > Solcast PV Forecast** and enable **Forecast Day 5**, "
                "**Forecast Day 6** and **Forecast Day 7**. MPC Energy checks again every minute and starts once it can read them. "
                "If they're already enabled, check the entities on the Solar Forecast Configuration page."
            ),
            notification_id=SOLCAST_NOTIFICATION_ID,
        )
    except Exception as e:
        logger.error(f"Failed to create the Home Assistant notification for the missing Solcast entities: {e}")

def check_entity_units() -> None:
    """Log an error for each configured entity that isn't in the unit its setting expects."""
    options = config_manager.load_config()
    entities = unit_check.plant_entities(load_plant_config()) + unit_check.solar_entities(options) + unit_check.retailer_entities(options)
    for row in loads.optional_loads.load_optional_loads():
        entities += unit_check.load_entities(row)
    unit_check.log_unit_problems(entities)

def start_in_self_consumption(plant) -> None:
    """
    Put the plant in self consumption until the first plan is ready, if Automatic Control is on. Otherwise the inverter would stay in its
    last mode, which could be importing or exporting. Only done once, so it can be called again in case the switch's state arrived late.
    """
    if ha_mqtt.automatic_control_switch.state == True and plant.working_mode is None:
        plant.self_consumption()
        logger.info("Put the system into self consumption until the first plan is ready.")

entity_units_checked = False
while(started == False):
    try:
        from MPC import MPC
        from energy_controller import EnergyController
        from ha_api import HomeAssistantAPI
        import ha_mqtt
        from External_Interfaces.amber_api import AmberAPI
        from PlantControl import Plant
        from plants.plant_manager import GetPlant
        from control_mode_override import ControlModeOverrideManager
        from loads.EV_load import EVLoad
        from decision_explainer.service import DecisionExplainer
        from billing.history import BillingRecorder

        from External_Interfaces.flow_power import FlowPowerInterface

        ha = HomeAssistantAPI(
            base_url=const.HA_API_URL,
            token=const.HA_TOKEN,
        )

        ha.history_store = entity_history.shared_store(can_replace=True)

        check_solcast_day_entities(ha)
        recorder_check.check_recorder_history(ha, required_days=const.LOAD_FORECAST_HISTORY_DAYS)

        if not entity_units_checked: # Only once, as startup is retried after an error
            check_entity_units()
            entity_units_checked = True

        opt_loads = loads.optional_loads.load_optional_load_instances(ha, ha.local_tz, ha_mqtt)

        demand_tariff = None

        demand_price = config_manager.demand_price if config_manager.demand_tariff_enabled else ""
        demand_window_start = config_manager.demand_window_start if config_manager.demand_tariff_enabled else ""
        demand_window_end = config_manager.demand_window_end if config_manager.demand_tariff_enabled else ""

        if(config_manager.energy_retailer == "amber"):
            amber = AmberAPI(
                config_manager.amber_api_key,
                config_manager.amber_site_id,
                local_tz=ha.local_tz,
                demand_price=demand_price,
                errors=True
            )
            demand_tariff = amber.demand_tarrif

        elif(config_manager.energy_retailer == "flow"):
            flow = FlowPowerInterface(
                ha=ha,
                import_price_entity_id=config_manager.flow_import_price_entity_id,
                export_price_entity_id=config_manager.flow_export_price_entity_id,
                price_forecast_entity_id=config_manager.flow_price_forecast_entity_id,
                demand_tarrif_price=demand_price,
                demand_tarrif_window_start=demand_window_start,
                demand_tarrif_window_end=demand_window_end,
            )
            demand_tariff = flow.demand_tarrif
        elif(config_manager.energy_retailer == "generic"):
            from External_Interfaces.generic_tou import GenericTOUInterface
            generic = GenericTOUInterface(
                ha=ha,
                import_windows_json=config_manager.generic_import_windows,
                export_windows_json=config_manager.generic_export_windows,
                demand_tarrif_price=demand_price,
                demand_tarrif_window_start=demand_window_start,
                demand_tarrif_window_end=demand_window_end,
            )
            demand_tariff = generic.demand_tarrif
        
        plant = GetPlant(ha, opt_loads)

        start_in_self_consumption(plant) # Before loading any history, as that can take minutes

        # Older history is read in the background, so it doesn't hold up the first plan
        history_backfill = entity_history.HistoryBackfill(ha.history_store, connect=lambda: HomeAssistantAPI(base_url=const.HA_API_URL, token=const.HA_TOKEN))
        history_backfill.set_entities(plant.history_entities())
        ha.history_backfill = history_backfill
        plant.update_data()
        start_in_self_consumption(plant)

        control_mode_override_manager = ControlModeOverrideManager(ha_mqtt=ha_mqtt, plant=plant)

        mpc = MPC(
            ha=ha,
            plant=plant,
            local_tz=ha.local_tz,
            demand_tarrif=demand_tariff,
            retailer=config_manager.energy_retailer,
            optional_loads=opt_loads,
            override_manager=control_mode_override_manager,
        ) 

        for opt_load in opt_loads:
            opt_load.prepare_forecast()

        decision_explainer = DecisionExplainer(mpc, ha_mqtt, control_mode_override_manager)
        billing_recorder = BillingRecorder(
            ha, plant.plant_daily_import_kwh_entity_id, plant.plant_daily_export_kwh_entity_id,
            tariff=(generic.import_price_at, generic.export_price_at) if config_manager.energy_retailer == "generic" else None,
        )
        history_backfill.start() # Last, so it isn't started again if startup is retried

        started = True
    except Exception as e:
        FailSafe(e)
        

start_time = time.time()
last_amber_update_timestamp = 0
automatic_control = True # var to keep track of whether the auto control switch is on
last_real_price_timestamp = time.time() # var to keep track of when the last real price update was received to trigger safe mode if the price updates stop working
price_data = None

next_amber_update_timestamp = time.time() #time to run the next amber update
partial_update = False #Indicates wheather to do a full amber update or just the current prices (if only estimated prices)

last_control_mode = ""
        
sensor_state_cache = {}

def set_sensor_if_changed(sensor: object, value: object) -> None:
    """Set a sensor state only when a new value differs from the last cached value."""
    cache_key = id(sensor)
    if sensor_state_cache.get(cache_key) != value:
        sensor.set_state(value, force_update=True) # The MQTT library skips unchanged states itself, which would stop them being republished after HA restarts
        sensor_state_cache[cache_key] = value

def set_attributes_if_changed(sensor: object, attributes: dict) -> None:
    """Set a sensor's attributes only when they differ from the last ones sent."""
    cache_key = (id(sensor), "attributes")
    if sensor_state_cache.get(cache_key) != attributes:
        sensor.set_attributes(attributes)
        sensor_state_cache[cache_key] = attributes

def profit_forecast_attributes(daily_profit_forecast: list) -> dict:
    """Profit forecast for days 3 to 7 of the plan (today is day 1), as Profit Tomorrow sensor attributes."""
    attributes = {}
    for day_number, day in enumerate(daily_profit_forecast, start=1):
        if 3 <= day_number <= 7:
            attributes[f"day_{day_number}_date"] = day["date"]
            attributes[f"day_{day_number}_profit"] = day["profit"]
    return attributes

# Update HA MQTT sensors
def update_sensors(price_data: object) -> None:
    """Push the latest runtime estimates to the Home Assistant MQTT sensor set."""
    override_status = control_mode_override_manager.state['active']
    override_mode = control_mode_override_manager.state['mode']
    opperating_mode = (override_mode if override_status else plant.working_mode) or "Initialising"

    set_sensor_if_changed(ha_mqtt.max_feedIn_sensor, round(price_data.feedIn_max_forecast_price))
    set_sensor_if_changed(ha_mqtt.current_feedIn_sensor, round(price_data.feedIn_price))
    set_sensor_if_changed(ha_mqtt.current_general_price_sensor, round(price_data.general_price))
    set_sensor_if_changed(ha_mqtt.kwh_discharged_sensor, round(plant.kwh_till_full, 2))
    set_sensor_if_changed(ha_mqtt.kwh_remaining_sensor, round(plant.stored_available_kwh, 2))
    set_sensor_if_changed(ha_mqtt.kwh_required_overnight_sensor, round(plant.kwh_required_remaining(), 2))    
    set_sensor_if_changed(ha_mqtt.kwh_required_till_sundown_sensor, round(plant.kwh_required_till_sundown(), 2))
    set_sensor_if_changed(ha_mqtt.next_grid_interaction_kwh_sensor, round(mpc.next_grid_interaction_kwh, 2))
    set_sensor_if_changed(ha_mqtt.working_mode_sensor, opperating_mode)

    set_sensor_if_changed(ha_mqtt.import_cost_sensor, round(plant.daily_import_cost, 2))
    set_sensor_if_changed(ha_mqtt.export_profit_sensor, round(plant.daily_export_profit, 2))
    set_sensor_if_changed(ha_mqtt.net_profit_sensor, round(plant.daily_net_profit, 2))
    set_sensor_if_changed(ha_mqtt.profit_remaining_today_sensor, round(mpc.profit_remaining_today, 2))
    set_sensor_if_changed(ha_mqtt.profit_tomorrow_sensor, round(mpc.profit_tomorrow, 2))
    set_attributes_if_changed(ha_mqtt.profit_tomorrow_sensor, profit_forecast_attributes(mpc.daily_profit_forecast))
    set_sensor_if_changed(ha_mqtt.excess_solar_today_sensor, mpc.excess_solar_kwh[0])
    set_sensor_if_changed(ha_mqtt.excess_solar_tomorrow_sensor, mpc.excess_solar_kwh[1])
    set_sensor_if_changed(ha_mqtt.excess_solar_day_after_sensor, mpc.excess_solar_kwh[2])
    

    if(plant.grid_power < 0):
        price = price_data.feedIn_price
        grid_status = "E"
    else:
        price = price_data.general_price
        grid_status = "I"
    
    set_sensor_if_changed(ha_mqtt.system_state_sensor, opperating_mode + f" {round(abs(plant.grid_power),1)}{grid_status}@{price} c/kWh ${round(plant.daily_net_profit,2)} profit")
    set_sensor_if_changed(ha_mqtt.effective_price_sensor, round(mpc.current_effective_price*100)) 
    set_sensor_if_changed(ha_mqtt.avg_daily_load_sensor, round(plant.avg_daily_load,2))

    if(config_manager.energy_retailer == "amber" and amber.rate_limit_remaining is not None):
        set_sensor_if_changed(ha_mqtt.amber_api_calls_remaining_sensor, amber.rate_limit_remaining)

    curtailment_resp = plant.system_curtailing()
    set_sensor_if_changed(ha_mqtt.curtailment_status_sensor, int(curtailment_resp['curtailing']))
    set_sensor_if_changed(ha_mqtt.curtailment_reason_sensor, curtailment_resp['reason'])

last_spike_warning_timestamp = 0
spike_found_timestamp = 0
def check_for_spike(price_data: object) -> None:
    """Warn when a feed-in price spike is expected in the next forecast window."""
    global last_spike_warning_timestamp, spike_found_timestamp
    max_price = -99999
    spike_index = None
    if(time.time() - last_spike_warning_timestamp > const.SPIKE_WARNING_COOLDOWN_S): # If it's been more than 60 minutes since the last spike warning, check for new ones
        for i, feedIn in enumerate(price_data.feedIn_extrapolated_forecast[0:(1*(60//5))]): # Only check for spikes in the next hour
            rounded_price = round(feedIn)
            if(rounded_price > max_price):
                max_price = rounded_price
                spike_index = i
        
        datetime_of_spike = mpc.sim_start + datetime.timedelta(minutes=spike_index*5)
        spike_time_24h = datetime_of_spike.strftime("%H:%M")

        logger.debug(f"Spike Detection: Max feed in price in the next hour: {max_price} c/kWh at index {spike_index}, occouring at: {spike_time_24h}") # Debug log to show the max price found in the forecast and when it occurs to help with troubleshooting the spike detection logic

        if(max_price >= config_manager.spike_price_warning_level): # If the feed in price forecast contains a price above the spike warning level and it's been more than 60 minutes since the last warning, send a new warning
            if(spike_found_timestamp == 0): # If we haven't already recorded the time that the spike was found, do so now to start the 9 minute timer
                spike_found_timestamp = time.time()

            if(time.time() - spike_found_timestamp > const.SPIKE_PERSISTENCE_BEFORE_NOTIFY_S): # If the spike has been present in the forecast for over 9 minutes, notify
                last_spike_warning_timestamp = time.time()

                spike_message = f"Feed in price spike forecasted! Upcoming feed in price is {max_price} c/kWh and will occur at {spike_time_24h}."
                logger.warning(spike_message)
                ha.create_persistent_notification(
                    title="MPC Forecast Feed In Price Spike",
                    message=spike_message,
                    notification_id="mpc_energy_price_spike_warning"
                )
                if(config_manager.notification_target_option in ["price_spike_warning", "both"] and config_manager.notification_target != ""):
                    send_mobile_notification(title="MPC Forecast Feed In Price Spike", message=spike_message, channel="mpc_energy_price_spike_warnings")   
            
        else:
            spike_found_timestamp = 0 # Reset the spike found timestamp if no spikes are currently forecasted
                
def run_controller(price_update: bool = False) -> None:
    """Run the active plant controller and respect any active manual override state."""
    global automatic_control, last_control_mode, price_data
    # If Auto control has been TURNED on, print a msg and reset flag
    selected_controller = ha_mqtt.energy_controller_selector.state

    if price_data is not None:
        plant.feed_in_price = price_data.feedIn_price # Lets the plant decide whether excess solar can be exported in each control mode

    if(ha_mqtt.automatic_control_switch.state == True):
        if(control_mode_override_manager.run(price_data)): # If the user selects manual control, don't allow another controller to run.
            last_control_mode = "Manual Override"
            if(price_update):
                mpc.run_optimisation(price_data) # Run the MPC optimisation each time the price updates to keep the plot updated
            return

    ev_settings_changed = False
    for load in opt_loads:
        if load.settings_changed():
            ev_settings_changed = True

    if ev_settings_changed:
        logger.debug(f"Optional load settings changed. Forcing MPC to update with new settings.")
        mpc.run_optimisation(price_data)
    
    if(last_control_mode == "Manual Override" and ha_mqtt.automatic_control_switch.state == True):
        if(ha_mqtt.automatic_control_switch.state == True):
            logger.warning(f"Manual override finished. Returning control to {selected_controller}.", extra=NO_BANNER)

            if(selected_controller == "MPC"):
                mpc.run(price_data)
            elif(selected_controller == "Safe Mode"):
                plant.self_consumption()
            else:
                logger.warning(f"Unknown controller selected: '{selected_controller}'. Defaulting to safe mode.")
                plant.self_consumption()

            last_control_mode = selected_controller

        else: # If automatic control is off, turn back to safe mode
            logger.warning(f"Manual override finished. Returning control to Safe Mode.", extra=NO_BANNER)
            plant.self_consumption()


    if(ha_mqtt.automatic_control_switch.state == True):
        if(automatic_control == False):
            automatic_control = True
            last_control_mode = "" # Reset flag so the approprate controller takes over
            logger.warning(f"Automatic Control turned on.", extra=NO_BANNER)

        if(selected_controller == "MPC"):
            if(last_control_mode != selected_controller or price_update == True):
                mpc.run(price_data) # Run the MPC Controller if the price updates (every 5 min) or if it was just selected as the new controller

        elif(selected_controller == "Safe Mode"):
            plant.self_consumption()
        else:
            logger.warning(f"Unknown controller selected: '{selected_controller}'. Defaulting to safe mode.")
            plant.self_consumption()

        if(last_control_mode != selected_controller and last_control_mode != "" and automatic_control == True):
            logger.warning(f"Controller changed from {last_control_mode} to {selected_controller}", extra=NO_BANNER)
            
        last_control_mode = selected_controller # Reset the controller tracker
 
        # If auto control is on, run the plant controller to maintain the current control mode
        plant.run()

    else: # Automatic Control Turned off
        if(automatic_control == True):
            automatic_control = False
            logger.warning(f"Automatic Control turned off.", extra=NO_BANNER)

    if(price_update and (selected_controller != "MPC" or automatic_control == False)):
        mpc.run_optimisation(price_data) # Run the MPC optimisation each time the price updates to keep the plot updated if the mpc.ran() function wasn't called


logger.info("Configuration complete. Running")

# Code runs every 10 seconds (to reduce cpu usage)
def main_loop_code() -> None:
    """Refresh plant data, fetch current pricing, and trigger the selected control logic."""
    global automatic_control, next_amber_update_timestamp, partial_update, price_data, last_control_mode, last_real_price_timestamp
    plant.update_data() # Update the plant data once for everything else to use.

    if(time.time() >= next_amber_update_timestamp):
        start_timer()
        mpc.update_forecast_horizon() # Update forecast horizon to get the start and end times of the plan (to feed into the amber API call)
        if(config_manager.energy_retailer == "amber"):
            if(partial_update):
                price_data = amber.get_data(
                    partial_update=True,
                    forecast_hrs=mpc.forecast_hrs,
                    sim_start=mpc.sim_start,
                    sim_end=mpc.sim_end,
                )
            else:
                price_data = amber.get_data(
                    forecast_hrs=mpc.forecast_hrs,
                    sim_start=mpc.sim_start,
                    sim_end=mpc.sim_end,
                )
        
        elif(config_manager.energy_retailer == "flow"):
            price_data = flow.get_data(
                partial_update=True,
                forecast_hrs=mpc.forecast_hrs,
                sim_start=mpc.sim_start,
                sim_end=mpc.sim_end,
            )
        elif(config_manager.energy_retailer == "generic"):
            price_data = generic.get_data(
                partial_update=True,
                forecast_hrs=mpc.forecast_hrs,
                sim_start=mpc.sim_start,
                sim_end=mpc.sim_end,
            )
        
        elapsed_time("Price Data")

        set_sensor_if_changed(ha_mqtt.estimated_price_status_sensor, int(price_data.prices_estimated))

        if(price_data.prices_estimated): # If prices are estimated, don't use them
            seconds_till_next_update = 5
            partial_update = True # Make the next update a partial one
            logger.info(f"Prices are estimated, running partial update without price update. Will update prices in {seconds_till_next_update} seconds.")

            # If it's been more than 10 minutes since we've received a real price update, trigger safe mode. Never control the plant while automatic control is off
            if(time.time() - last_real_price_timestamp > 600 and ha_mqtt.automatic_control_switch.state == True):
                logger.warning("Putting system in safe mode due to lack of real price updates.")
                plant.self_consumption() # Put the system into safe mode
                
        else: # If prices are real, use them
            last_real_price_timestamp = time.time() # Update the last real price timestamp to prevent false triggering of safe mode
            partial_update = False
            real_price_offset = 30 # seconds after the period begins when the real price starts
            now_datetime = datetime.datetime.now()
            seconds_till_next_update = 300 - ((now_datetime.minute * 60 + now_datetime.second) % 300) + real_price_offset

        next_amber_update_timestamp = time.time() + seconds_till_next_update #update the time here before running MPC to ensure more accurate timings
        

        if(not price_data.prices_estimated): #If the prices are real
            run_controller(price_update=True) # Send the price update flag to indicate that new pricing data has been received.

            if(config_manager.energy_retailer == "amber"): # Only check for spikes if the retailer is amber, as alternate retailers don't have spikes in their pricing
                check_for_spike(price_data) # Check for any spikes in the feed in price forecast and send warnings if any are found

            logger.info(f"General: {price_data.general_price} c/kWh  Feed In: {price_data.feedIn_price} c/kWh  Max 12hr Feed In: {price_data.feedIn_max_forecast_price} c/kWh, {round(next_amber_update_timestamp - time.time())} seconds till next update.")    
            logger.info("....")
    
    
    run_controller() # Run the selected controller 
    if(ha_mqtt.automatic_control_switch.state == True):
        for opt_load in opt_loads:
            opt_load.update_control()
            if(opt_load.load_type == "ev" and opt_load.charger is not None):
                try:
                    opt_load.run_override(plant) # Apply any manual charge override before the charger acts on its target
                    opt_load.charger.update() # Update the charger state and keep track of wheather a car is currently plugged in or not to feed into the optional load logic and MPC planning
                except Exception as e:
                    # Rate limit error logging for charger updates to once every 10 minutes to avoid log spam
                    if time.time() - opt_load.charger.last_update_error_time > 600:
                        logger.error(f"Error updating charger state for {opt_load.name}: {e}")
                        logger.error("Rate limiting further charger update error logs to once every 10 minutes to avoid log spam.")
                        opt_load.charger.last_update_error_time = time.time()
                    pass
    
    if(ha.ha_api_went_down()): # If the API went offline, clear the sensor cache to force a publish of all MQTT sensor data
        logger.warning("Detected Home Assistant API recovery. Clearing MQTT sensor cache to republish states.", extra=NO_BANNER)
        sensor_state_cache.clear()
        
    update_sensors(price_data)

last_loop_timestamp = 0
last_alive_time_timestamp = 0
while True:
    try:
        # Check for restart signal from the web dashboard
        handle_restart()

        regular_loop_update_due = time.time() - last_loop_timestamp >= 10
        seconds_till_price_update = next_amber_update_timestamp - time.time()

        # Run main code if a price update is due or if its been more than 10s since the last loop (but not close to the price update so we're free to run asap for the price update)
        if(time.time() >= next_amber_update_timestamp or (regular_loop_update_due and seconds_till_price_update > 20)): 
            last_loop_timestamp = time.time()

            # Check if streamlit is still running and restart if it has crashed
            if streamlit_proc is not None and streamlit_proc.poll() is not None:
                logger.warning(f"Streamlit dashboard process exited with code {streamlit_proc.poll()}. Restarting...")
                streamlit_proc = start_streamlit_dashboard()

            main_loop_code()
        elif(seconds_till_price_update > 30): # Answer any questions from the dashboard and record finished days while there's time to spare
            decision_explainer.run_pending()
            billing_recorder.run_pending()
        
        if(time.time() - int(last_alive_time_timestamp) >= 1):
            last_alive_time_timestamp = time.time()
            ha_mqtt.alive_time_sensor.set_state(round(time.time()-app_start_timestamp))

        time.sleep(0.1) # Sleep a little to reduce CPU usage, we don't need to check the time constantly
        

    except KeyboardInterrupt:
        logger.error("Keyboard Interrupt, Shutting down...")
        streamlit_proc.terminate()
        break
    
    except Exception as e:
        FailSafe(e)
    