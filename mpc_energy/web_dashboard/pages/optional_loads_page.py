import streamlit as st

import loads.optional_loads as optional_loads
import loads.EV_chargers.EV_charger as ev_charger
from loads.HW_load import HOT_WATER_TYPES, DEFAULT_HOT_WATER_TYPE, DEFAULT_HEAT_PUMP_COP
from loads.load_validation import validate_load
from loads.sanitisation import MIN_SANITISE_TEMP
from web_dashboard.common import docs_link, render_sidebar, report_unit_problems, show_unit_problems
import config_manager
import unit_check

st.set_page_config(page_title="Optional Loads", layout="wide", initial_sidebar_state="collapsed")
render_sidebar()

st.title("⚙️ Optional Loads Configuration")
st.caption("Manage EV chargers and Hot Water systems for MPC optimization.")
docs_link("optional-loads/", "Optional loads documentation")

# Wizard helper: If in the initial setup flow, allow finishing without adding loads
if config_manager.get_next_setup_step() == "pages/optional_loads_page.py":
    st.info("💡 **Not adding any optional loads?** If you don't have any devices to configure right now, click the button below to complete the setup wizard.")
    if st.button("🏁 Finish Setup & Restart Now", help="This will finalize your configuration and start the MPC."):
        optional_loads.save_optional_loads([])
        config_manager.trigger_restart()
        st.info("Restarting integration...")

if "optional_load_rows" not in st.session_state:
    st.session_state.optional_load_rows = optional_loads.load_optional_loads()

rows = st.session_state.optional_load_rows

# To prevent st.tabs from jumping back to index 0 when a name is edited, 
# we must keep the tab labels stable until a save occurs.
def refresh_tab_titles():
    def get_icon(r):
        l_type = r.get("load_type")
        if l_type == "ev": return "🚗"
        if l_type == "hot_water": return "🛁"
        if l_type == "timed": return "⏱️"
        return "❓"

    st.session_state.stable_tab_titles = ["📋 Overview"] + [
        f"{get_icon(r)} {r.get('name', 'New Load')}" 
        for r in st.session_state.optional_load_rows
    ]

if "stable_tab_titles" not in st.session_state or len(st.session_state.stable_tab_titles) != len(rows) + 1:
    refresh_tab_titles()

tabs = st.tabs(st.session_state.stable_tab_titles)

with tabs[0]:
    st.subheader("Optional Loads Overview")
    if not rows:
        st.info("No optional loads configured. Use the 'Add' button below to get started.")
    else:
        summary_data = []
        for r in rows:
            summary_data.append({
                "Name": r.get("name"),
                "Type": r.get("load_type", "").upper(),
            })
        st.table(summary_data)

    col_act1, col_act2 = st.columns(2)
    if col_act1.button("➕ Add New Load", width='stretch'):
        st.session_state.optional_load_rows.append({"name": f"New Load {len(rows)+1}", "load_type": "ev", "debias_load": True})
        refresh_tab_titles()
        st.rerun()
    
    if col_act2.button("🗑️ Delete All Loads", type="secondary", width='stretch'):
        st.session_state.optional_load_rows = []
        optional_loads.save_optional_loads([])
        refresh_tab_titles()
        st.rerun()

LOAD_DOCS = {"ev": ("ev", "EV"), "hot_water": ("hot-water", "Hot water"), "timed": ("timed", "Timed load")} # Docs heading and name for each load type

DEBIAS_HELP = (
    "Turn on if this device's power consumption is included in your whole house power consumption, e.g. the house power goes up by the device's power when it turns on. "
    "Turn off if it isn't, which is usually only the case for EV chargers. Needs a power entity."
)
REWARD_HELP = "What running this load is worth to you. The load also runs whenever electricity costs less than this. 0 means it only runs as much as it needs to."

def power_unit_input(column, row, idx, config_key="power_unit", key="power_unit"):
    """Unit of the load's power entity."""
    units = list(unit_check.POWER_UNITS)
    unit = row.get(config_key)
    return column.selectbox("Unit", options=units, index=units.index(unit) if unit in units else 0, key=f"{key}_{idx}", help="Unit of the power entity, shown with its value in Home Assistant.")

def ev_limit_inputs(row, idx, charger_label="Charger Max Current (A) *"):
    """Separate charger and car limits. The EV charges at the lower of the two."""
    c_l1, c_l2 = st.columns(2)
    row["charger_max_current"] = c_l1.text_input(
        charger_label, value=str(row.get("charger_max_current", "32.0")), key=f"ev_charger_max_a_{idx}",
        help="The most the charger can supply per phase. Don't set it higher than its circuit allows. A guest EV can use all of it.",
    )
    row["car_max_current"] = c_l2.text_input(
        "Car Max Current (A) *", value=str(row.get("car_max_current", "32.0")), key=f"ev_car_max_a_{idx}",
        help="The most your car's onboard AC charger can draw per phase, often 16 A for three phase cars and 32 A for single phase. Not used for a guest EV.",
    )
    row["charger_three_phase"] = c_l1.checkbox("Charger is Three Phase", value=bool(row.get("charger_three_phase", False)), key=f"ev_charger_3ph_{idx}")
    row["car_three_phase"] = c_l2.checkbox("Car is Three Phase", value=bool(row.get("car_three_phase", False)), key=f"ev_car_3ph_{idx}")
    st.caption("Your car charges at the lower of the two currents, and on three phases only if both support it.")

for idx, row in enumerate(rows):
    with tabs[idx + 1]:
        # Use a subheader inside the tab to show the updated name immediately
        st.subheader(f"Configuration: {row.get('name', 'New Load')}")
        col_t1, col_t2, col_t3 = st.columns([2, 2, 0.4])
        row["load_type"] = col_t1.selectbox(
            "Load Type",
            options=["ev", "hot_water", "timed"],
            index=["ev", "hot_water", "timed"].index(row.get("load_type", "ev") if row.get("load_type") != "generic" else "ev"),
            key=f"optional_load_type_{idx}",
            format_func=lambda x: "EV" if x == "ev" else x.replace("_", " ").title()
        )
        row["name"] = col_t2.text_input("Load Name *", value=row.get("name", ""), key=f"name_input_{idx}")
        col_t3.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
        if col_t3.button("🗑️", key=f"del_{idx}", help="Delete this load", width='stretch'):
            st.session_state.optional_load_rows.pop(idx)
            refresh_tab_titles()
            st.rerun()

        docs_link(f"optional-loads/#{LOAD_DOCS[row['load_type']][0]}", f"{LOAD_DOCS[row['load_type']][1]} settings documentation")

        if row["load_type"] == "ev":
            c1, c2, c3 = st.columns(3)
            row["level_entity_id"] = c1.text_input("Battery SOC Entity ID (%) *", value=row.get("level_entity_id", ""), key=f"ev_soc_{idx}")
            row["capacity_kwh"] = c2.text_input("Battery Capacity (kWh) *", value=str(row.get("capacity_kwh", "0.0")), key=f"ev_cap_{idx}")
            row["charger_model"] = c3.selectbox(
                "Charger Model",
                options=ev_charger.charger_models,
                index=ev_charger.charger_models.index(row.get("charger_model", "Tesla API")) if row.get("charger_model") in ev_charger.charger_models else 0,
                key=f"ev_charger_model_{idx}"
            )
            c4, c5, c6 = st.columns(3)
            row["min_level_limit"] = c4.text_input("Min Battery SOC (%)", value=str(row.get("min_level_limit", "0.0")), key=f"ev_minlim_{idx}")
            row["optimal_daily_min_soc"] = c5.text_input("Optimal Daily Min SOC (%)", value=str(row.get("optimal_daily_min_soc", "0.0")), key=f"ev_optminlim_{idx}")
            row["max_level_limit"] = c6.text_input("Max Battery SOC (%) *", value=str(row.get("max_level_limit", "100.0")), key=f"ev_maxlim_{idx}")
            row["reward_cents_per_kwh"] = st.text_input("Charge Reward (c/kWh)", value=str(row.get("reward_cents_per_kwh", "0.0")), key=f"ev_rew_{idx}", help=REWARD_HELP)

            c_pf1, c_pf2 = st.columns(2)
            c_pf1.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
            row["plug_forecast_enabled"] = c_pf1.checkbox(
                "Plugged In Forecasting",
                value=bool(row.get("plug_forecast_enabled", False)),
                key=f"ev_plug_fc_{idx}",
                help=(
                    "Predicts when the EV will be plugged in from its plugged in history, averaged for each day of the week. "
                    "The EV still charges whenever it's actually plugged in; the forecast is used to plan ahead, so the EV is charged "
                    "enough before it's expected to leave to stay above the Min Battery SOC while it's away, while still charging at the best times. "
                    "When off, the plan assumes the EV stays plugged in (or unplugged) as it is now. "
                    "Uses the plugged in entity's Home Assistant history, which is kept for 10 days by default "
                    "(MPC Energy saves the history, so more weeks build up over time). Needs at least 7 days of history."
                ),
            )
            week_options = [2, 4, 6, 8]
            current_weeks = int(row.get("plug_forecast_weeks", 4) or 4)
            row["plug_forecast_weeks"] = c_pf2.selectbox(
                "Forecast History (weeks)",
                options=week_options,
                index=week_options.index(current_weeks) if current_weeks in week_options else 1,
                key=f"ev_plug_fc_weeks_{idx}",
                disabled=not row["plug_forecast_enabled"],
                help="How many weeks of plugged in history to average when predicting when the EV will be plugged in.",
            )
            if row["plug_forecast_enabled"] and row.get("charger_model") == "Generic Binary" and not row.get("plugged_in_entity_id"):
                st.warning("Plugged In Forecasting needs an EV Plugged In Entity ID (set below).")

            if row["charger_model"] == "Tesla API":
                st.write("---")
                st.caption("Tesla API Specific Configuration")
                c_t1, c_t2 = st.columns(2)
                row["nominal_ac_voltage"] = c_t1.text_input("Nominal AC Voltage (V) *", value=str(row.get("nominal_ac_voltage", "230.0")), key=f"ev_t_volt_{idx}")
                row["min_charge_current"] = c_t2.text_input("Min Charge Current (A)", value=str(row.get("min_charge_current", "6.0")), key=f"ev_t_min_a_{idx}")
                ev_limit_inputs(row, idx)
                c_t4, c_t5 = st.columns(2)
                row["charge_current_entity_id"] = c_t4.text_input("Charge Current Entity ID *", value=row.get("charge_current_entity_id", ""), key=f"ev_t_cur_ent_{idx}")
                row["charge_enable_entity_id"] = c_t5.text_input("Charge Enable Entity ID *", value=row.get("charge_enable_entity_id", ""), key=f"ev_t_en_ent_{idx}")
                c_t6, c_unit, c_t7 = st.columns([1, 0.3, 1.3])
                row["power_unit"] = power_unit_input(c_unit, row, idx)
                row["power_entity_id"] = c_t6.text_input("Charger Power Entity ID", value=row.get("power_entity_id", ""), key=f"ev_pent_{idx}")
                row["plugged_in_entity_id"] = c_t7.text_input("EV Plugged In Entity ID *", value=row.get("plugged_in_entity_id", ""), key=f"ev_avail_{idx}")
                c_t8, c_t9 = st.columns(2)
                row["three_phase_available_entity_id"] = c_t8.text_input("Three Phase Available Entity ID", value=row.get("three_phase_available_entity_id", ""), key=f"ev_t_3ph_ent_{idx}", help="Reports whether the car is connected to three phases. When set, it's used instead of the Three Phase checkboxes.")
                row["debias_load"] = c_t9.checkbox("Debias Load", value=row.get("debias_load", True), key=f"ev_debias_{idx}", help=DEBIAS_HELP)

            elif row["charger_model"] == "SigEnergy AC Charger":
                st.write("---")
                st.caption("SigEnergy AC Charger Specific Configuration")
                c_t1, c_t2 = st.columns(2)
                row["nominal_ac_voltage"] = c_t1.text_input("Nominal AC Voltage (V) *", value=str(row.get("nominal_ac_voltage", "230.0")), key=f"ev_t_volt_{idx}")
                row["min_charge_current"] = c_t2.text_input("Min Charge Current (A)", value=str(row.get("min_charge_current", "6.0")), key=f"ev_t_min_a_{idx}")
                ev_limit_inputs(row, idx)
                c_t4, c_t5 = st.columns(2)
                row["charge_current_entity_id"] = c_t4.text_input("Charge Current Entity ID *", value=row.get("charge_current_entity_id", ""), key=f"ev_t_cur_ent_{idx}")
                row["charge_enable_entity_id"] = c_t5.text_input("Charge Enable Switch Entity ID (Fallback)", value=row.get("charge_enable_entity_id", ""), key=f"ev_t_en_ent_{idx}", help="Used for older versions of the Sigenergy integration that control the charger run state via a switch entity.")
                c_btn1, c_btn2 = st.columns(2)
                row["charge_start_entity_id"] = c_btn1.text_input("Charge Start Button Entity ID", value=row.get("charge_start_entity_id", ""), key=f"ev_t_start_ent_{idx}", help="Used for newer versions of the Sigenergy integration that start charging via a button entity.")
                row["charge_stop_entity_id"] = c_btn2.text_input("Charge Stop Button Entity ID", value=row.get("charge_stop_entity_id", ""), key=f"ev_t_stop_ent_{idx}", help="Used for newer versions of the Sigenergy integration that stop charging via a button entity.")
                c_t6, c_unit, c_t7 = st.columns([1, 0.3, 1.3])
                row["power_unit"] = power_unit_input(c_unit, row, idx)
                row["power_entity_id"] = c_t6.text_input("Charger Power Entity ID", value=row.get("power_entity_id", ""), key=f"ev_pent_{idx}", help="Needed for Debias Load, and to detect single phase guest EVs on a three phase charger.")
                row["plugged_in_entity_id"] = c_t7.text_input("Charger State Entity ID *", value=row.get("plugged_in_entity_id", ""), key=f"ev_avail_{idx}")
                if row["charger_three_phase"] and not row["power_entity_id"]:
                    st.warning("Without a Charger Power Entity ID, single phase guest EVs can't be detected, so they're planned as three phase.")
                row["debias_load"] = st.checkbox("Debias Load", value=row.get("debias_load", False), key=f"ev_debias_{idx}", help=DEBIAS_HELP)

            elif row["charger_model"] == "Generic Binary":
                st.write("---")
                st.caption("Generic Binary Charger Specific Configuration")
                row["nominal_ac_voltage"] = st.text_input("Nominal AC Voltage (V) *", value=str(row.get("nominal_ac_voltage", "230.0")), key=f"ev_b_volt_{idx}")
                ev_limit_inputs(row, idx, charger_label="Charger Rated Current (A) *")
                c_t3, c_t4, c_unit = st.columns([1.3, 1, 0.3])
                row["power_unit"] = power_unit_input(c_unit, row, idx)
                row["charge_enable_entity_id"] = c_t3.text_input("Switch Entity ID *", value=row.get("charge_enable_entity_id", ""), key=f"ev_b_sw_ent_{idx}")
                row["power_entity_id"] = c_t4.text_input("Charger Power Entity ID [Optional]", value=row.get("power_entity_id", ""), key=f"ev_pent_{idx}")
                c_t5, c_t6 = st.columns(2)
                row["plugged_in_entity_id"] = c_t5.text_input("EV Plugged In Entity ID [Optional]", value=row.get("plugged_in_entity_id", ""), key=f"ev_avail_{idx}")
                row["debias_load"] = c_t6.checkbox("Debias Load", value=row.get("debias_load", True), key=f"ev_debias_{idx}", help=DEBIAS_HELP)

        elif row["load_type"] == "hot_water":
            hw_types = list(HOT_WATER_TYPES)
            c_hw1, c_hw2 = st.columns(2)
            row["hot_water_type"] = c_hw1.selectbox(
                "Hot Water System Type",
                options=hw_types,
                index=hw_types.index(row["hot_water_type"]) if row.get("hot_water_type") in hw_types else hw_types.index(DEFAULT_HOT_WATER_TYPE),
                key=f"hw_type_{idx}",
                format_func=HOT_WATER_TYPES.get,
                help=(
                    "Changes how the tank temperature is forecast. Conventional electric and heat pump tanks only cool down unless they're heating. "
                    "Solar tanks also heat up on their own, based on the solar production forecast. Heat pumps add more heat than the electricity they use."
                ),
            )
            if row["hot_water_type"] == "heat_pump":
                row["heat_pump_cop"] = c_hw2.number_input(
                    "Heat Pump COP", min_value=1.0, max_value=8.0, step=0.1,
                    value=min(max(float(row.get("heat_pump_cop") or DEFAULT_HEAT_PUMP_COP), 1.0), 8.0), key=f"hw_cop_{idx}",
                    help="Heat added to the tank for each kWh of electricity used, usually 3 to 4.5. Check the heat pump's datasheet.",
                )
            if row["hot_water_type"] == "solar":
                st.info(
                    "☀️ **How solar heating is forecast:** MPC Energy compares past days' solar production forecasts (total kWh for the day, from Solcast) "
                    "with how much the sun heated the tank on those days. It then uses each coming day's solar forecast to predict how much the tank will heat up, "
                    "so less heating is expected on cloudy days. It learns from up to 28 days of Home Assistant history, and uses the average day until it has at least 3 full days."
                )
            c1, c2 = st.columns(2)
            row["temp_min"] = c1.text_input("Min Tank Temp (C) *", value=str(row.get("temp_min", "0.0")), key=f"hw_tmin_{idx}")
            row["temp_max"] = c2.text_input("Max Tank Temp (C) *", value=str(row.get("temp_max", "0.0")), key=f"hw_tmax_{idx}")
            c3, c4 = st.columns(2)
            row["level_entity_id"] = c3.text_input("Tank Temperature Entity ID (C) *", value=row.get("level_entity_id", ""), key=f"hw_lvl_{idx}")
            row["volume_l"] = c4.text_input("Tank Volume (L) *", value=str(row.get("volume_l", "0.0")), key=f"hw_vol_{idx}", help="The physical water storage capacity of your hot water tank.")
            c5, c6, c7 = st.columns([1, 1, 0.4])
            row["max_charge_power_kw"] = c5.text_input("Rated Power (kW) *", value=str(row.get("max_charge_power_kw", "0.0")), key=f"hw_hp_{idx}", help="Electricity used while heating, always in kW. For a heat pump this is the electrical input, not the heat output. For solar it's the booster element.")
            row["power_entity_id"] = c6.text_input("Heater Power Entity ID", value=row.get("power_entity_id", ""), key=f"hw_hpent_{idx}")
            row["hw_power_unit_scale"] = power_unit_input(c7, row, idx, config_key="hw_power_unit_scale", key="hw_unit")
            c_ctl1, c_ctl2 = st.columns(2)
            c_ctl1.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
            def sanitise_when_controlled(idx=idx):
                """Turn on Weekly Sanitisation when control is turned on. It can still be turned off afterwards."""
                if st.session_state[f"hw_auto_{idx}"]:
                    st.session_state[f"hw_san_{idx}"] = True

            row["auto_control"] = c_ctl1.toggle(
                "Hot Water Automatic Control", value=bool(row.get("auto_control", False)), key=f"hw_auto_{idx}", on_change=sanitise_when_controlled,
                help=(
                    "On: MPC Energy turns the heater on and off to follow the plan, while the main Automatic Control switch is also on. "
                    "Off: the heater is still forecast and planned, but MPC Energy never touches its switch."
                ),
            )
            row["switch_entity_id"] = c_ctl2.text_input(
                "Heater Switch Entity ID" + (" *" if row["auto_control"] else ""), value=row.get("switch_entity_id", ""), key=f"hw_sw_{idx}",
                help=(
                    "The switch that turns the heater on and off. The plan's energy is delivered by running the heater at its Rated Power for less time, "
                    "e.g. 1 kW planned for an hour becomes about 15 minutes of a 3.6 kW element. Only used while Hot Water Automatic Control is on."
                ),
            )
            c_san1, c_san2 = st.columns(2)
            c_san1.markdown("<div style='height: 28px;'></div>", unsafe_allow_html=True)
            row["sanitise_enabled"] = c_san1.checkbox(
                "Weekly Sanitisation", key=f"hw_san_{idx}",
                # Set by sanitise_when_controlled once the checkbox exists, so only give a starting value the first time
                **({} if f"hw_san_{idx}" in st.session_state else {"value": bool(row.get("sanitise_enabled", row["auto_control"]))}),
                help="Heats the tank to a high enough temperature to control legionella at least once a week. Turned on automatically when Hot Water Automatic Control is turned on.",
            )
            if row["sanitise_enabled"]:
                row["sanitise_temp"] = c_san2.number_input(
                    "Min Weekly Sanitisation Temp (C) *", min_value=MIN_SANITISE_TEMP, max_value=90.0, step=1.0,
                    value=min(max(float(row.get("sanitise_temp") or MIN_SANITISE_TEMP), MIN_SANITISE_TEMP), 90.0), key=f"hw_santemp_{idx}",
                    help=f"Can't be less than {MIN_SANITISE_TEMP:.0f}°C. The tank's own thermostat must be set higher than this.",
                )
                st.info(
                    f"🦠 MPC Energy will aim to heat the tank to at least {row['sanitise_temp']:.0f}°C at least once per week to sanitise it, at the cheapest or sunniest time. "
                    "If the tank already gets that hot on its own, no extra heating is added."
                    + ("" if row["auto_control"] else " **While Hot Water Automatic Control is off this is only planned, as MPC Energy won't turn the heater on.**")
                )
            if row["auto_control"]:
                st.warning(
                    "MPC Energy will turn this heater on and off. The switch or contactor must be rated for the heater, and the tank's own thermostat and safety "
                    "devices must stay in place. If you turn this off later, the switch stays as it was last left, so check it's on if the tank should heat by itself."
                    + ("" if row["sanitise_enabled"] else " Turn on Weekly Sanitisation, or make sure the tank still regularly gets hot enough to control legionella (usually 60°C).")
                )
            if row["hot_water_type"] == "solar" and not row["power_entity_id"]:
                st.warning("Without a Heater Power Entity ID, heat from the electric booster can't be told apart from solar heat, so the forecast will overestimate solar.")
            row["reward_cents_per_kwh"] = st.text_input("Charge Reward (c/kWh)", value=str(row.get("reward_cents_per_kwh", "0.0")), key=f"hw_rew_{idx}", help=REWARD_HELP)
            row["debias_load"] = st.checkbox("Debias Load", value=bool(row.get("debias_load", False)), key=f"hw_debias_{idx}", help=DEBIAS_HELP)

        elif row["load_type"] == "timed":
            c1, c2, c3 = st.columns(3)
            row["power_kw"] = c1.text_input("Device Power (kW) *", value=str(row.get("power_kw", "0.0")), key=f"t_pwr_{idx}", help="Rated power draw when the device is running (kW).")
            row["run_duration_hours"] = c2.text_input("Required Runtime (hrs) *", value=str(row.get("run_duration_hours", "0.0")), key=f"t_dur_{idx}", help="Total runtime required to complete a single run (hours).")
            # Show cycle period as days in the UI but store as hours (days * 24)
            try:
                existing_cycle_hours = float(row.get("cycle_hours", 0.0) or 0.0)
            except Exception:
                existing_cycle_hours = 0.0
            existing_cycle_days = existing_cycle_hours / 24.0
            cycle_days = c3.number_input("Cycle Period (days) *", min_value=0.0, step=1.0, value=existing_cycle_days, key=f"t_cyc_{idx}", help="The cycle period in days. This is converted to hours (days × 24) when saved.")
            row["cycle_hours"] = float(cycle_days) * 24.0
            
            c4, c5, c_unit = st.columns([1.3, 1, 0.3])
            row["power_unit"] = power_unit_input(c_unit, row, idx)
            row["switch_entity_id"] = c4.text_input("Switch Entity ID", value=row.get("switch_entity_id", ""), key=f"t_sw_{idx}", help="Turned on and off to follow the plan while Automatic Control is on. Its history is also used to work out how long the device has already run.")
            row["power_entity_id"] = c5.text_input("Power Entity ID (Optional)", value=row.get("power_entity_id", ""), key=f"t_pent_{idx}", help="Used for Debias Load, and to work out how long the device has run if there's no switch.")
            
            row["reward_cents_per_kwh"] = st.text_input("Run Reward (c/kWh)", value=str(row.get("reward_cents_per_kwh", "0.0")), key=f"t_rew_{idx}", help=REWARD_HELP)
            row["debias_load"] = st.checkbox("Debias Load", value=row.get("debias_load", False), key=f"t_deb_{idx}", help=DEBIAS_HELP)

        show_unit_problems(unit_check.load_entities(row))
        problems = validate_load(row)
        if problems:
            st.warning("**Needed before this load can be saved:**\n" + "\n".join(f"- {p}" for p in problems))

st.divider()
st.caption("Fields marked * are required.")
if st.button("💾 Save All Optional Loads", type="primary", width='stretch'):
    # Validation: Ensure names are unique and not empty
    names = [r["name"].strip() for r in rows]
    invalid_loads = {r["name"].strip(): problems for r in rows if (problems := validate_load(r))}
    if any(not n for n in names):
        st.error("Please ensure all optional loads have a name.")
    elif len(names) != len(set(names)):
        st.error("Duplicate names detected. Each optional load must have a unique name.")
    elif invalid_loads:
        st.error("**Not saved.** Please fix these first:\n" + "\n".join(f"- **{name}**: {' '.join(problems)}" for name, problems in invalid_loads.items()))
    else:
        optional_loads.save_optional_loads(rows)
        refresh_tab_titles()
        st.success("Optional loads saved. Changes will take effect after restarting the MPC; you can continue configuring other pages and restart when ready. These are stored under /data so they persist across add-on updates.")
        for row in rows:
            report_unit_problems(unit_check.load_entities(row))
        st.session_state["opt_loads_saved"] = True

if st.session_state.get("opt_loads_saved"):
    next_step = config_manager.get_next_setup_step()
    if not next_step:
        st.write("Setup complete! Once the add-on is restarted and values are valid, the MPC will begin optimizing your energy usage.")
        col_final1, col_final2 = st.columns(2)
        if col_final1.button("🔄 Restart Now", help="Restart the integration to apply changes. You may also restart later when finished configuring other pages."):
            config_manager.trigger_restart()
            st.info("Restarting...")
        if col_final2.button("Go to Dashboard", type="secondary"):
            st.session_state["opt_loads_saved"] = False
            st.switch_page("webserver.py")
    else:
        if st.button(f"Proceed to {config_manager.get_page_title(next_step)}"):
            st.session_state["opt_loads_saved"] = False
            st.switch_page(next_step)