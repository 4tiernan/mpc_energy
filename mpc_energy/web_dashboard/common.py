import streamlit as st
import config_manager
import time

DOCS_URL = "https://4tiernan.github.io/mpc_energy"

def docs_link(path: str, label: str) -> None:
    """Link to a page of the online docs, e.g. docs_link("configuration/#plant", "Plant settings"). Opens in a new tab."""
    st.markdown(f"📖 [{label}]({DOCS_URL}/{path})")

def render_sidebar():
    """Renders the standard navigation sidebar for all MPC Energy dashboard pages."""
    st.sidebar.page_link("webserver.py", label="Dashboard", icon="📊")
    st.sidebar.page_link("pages/01_General_Configuration.py", label="General Configuration", icon="⚙️")
    st.sidebar.page_link("pages/plant_config_page.py", label="Plant Configuration", icon="🏭")
    st.sidebar.page_link("pages/02_Retailer_Configuration.py", label="Retailer Configuration", icon="⚡")
    st.sidebar.page_link("pages/03_Solar_Forecast_Configuration.py", label="Solar Forecast", icon="☀️")
    st.sidebar.page_link("pages/optional_loads_page.py", label="Optional Loads", icon="⚙️")
    st.sidebar.page_link("pages/load_energy_page.py", label="Load Energy", icon="📈")
    st.sidebar.page_link("pages/opt_load_energy_page.py", label="Opt Load Energy", icon="🔌")
    
    st.sidebar.link_button("📖 Documentation", f"{DOCS_URL}/", width='stretch')
    
    st.sidebar.divider()
    if st.sidebar.button("🔄 Restart MPC Energy", help="Restarts the main MPC integration. Changes take effect after restart; you can continue configuring other pages before restarting.", width='stretch'):
        config_manager.trigger_restart()
        st.sidebar.success("Restart signal sent...")
        time.sleep(1)
