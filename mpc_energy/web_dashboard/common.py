import streamlit as st
import config_manager
import datetime
import re
import time

from recent_issues import load_recent_issues
from unit_check import EntityUnit, find_unit_problems, log_unit_problems

DOCS_URL = "https://4tiernan.github.io/mpc_energy"

def docs_link(path: str, label: str) -> None:
    """Link to a page of the online docs, e.g. docs_link("configuration/#plant", "Plant settings"). Opens in a new tab."""
    st.markdown(f"📖 [{label}]({DOCS_URL}/{path})")

MAX_BANNERS = 3 # Issues shown as banners. The rest go in an expander.

def escape_markdown(text: str) -> str:
    """Show text as is, e.g. without entity IDs turning into italics or prices into equations."""
    return re.sub(r"([\\`*_{}\[\]<>()#$:~|])", r"\\\1", text).replace("\n", "  \n")

@st.cache_data(ttl=60, show_spinner=False)
def _cached_unit_problems(entities: tuple[tuple, ...]) -> list[str]:
    return find_unit_problems([EntityUnit(*entity) for entity in entities])

def show_unit_problems(entities: list[EntityUnit]) -> None:
    """Show a message for each entity in the wrong unit, as it's entered. Cached, as pages rerun on every change."""
    for problem in _cached_unit_problems(tuple((e.label, e.entity_id, e.units) for e in entities)):
        st.error(escape_markdown(problem))

def report_unit_problems(entities: list[EntityUnit]) -> None:
    """Check entities that were just saved, and show and log an error for each one in the wrong unit."""
    for problem in log_unit_problems(entities):
        st.error(escape_markdown(problem))

def render_issue_banners() -> None:
    """Show the controller's recent warnings and errors. Dismissed ones come back if they happen again."""
    dismissed_at = st.session_state.get("issues_dismissed_at", 0.0)
    issues = [issue for issue in load_recent_issues() if issue["last_seen"] > dismissed_at]
    if not issues:
        return

    def banner(issue: dict) -> None:
        last_seen = datetime.datetime.fromtimestamp(issue["last_seen"]).strftime("%H:%M")
        times = f", {issue['count']} times" if issue["count"] > 1 else ""
        show = st.error if issue["level"] == "error" else st.warning
        show(f"{escape_markdown(issue['message'])}  \n:small[{last_seen}{times}]", icon="🚨" if issue["level"] == "error" else "⚠️")

    for issue in issues[:MAX_BANNERS]:
        banner(issue)
    if len(issues) > MAX_BANNERS:
        with st.expander(f"{len(issues) - MAX_BANNERS} more warnings and errors"):
            for issue in issues[MAX_BANNERS:]:
                banner(issue)
    if st.button("Dismiss", help="Hides these until they happen again. The full history is in the app's log in Home Assistant."):
        st.session_state.issues_dismissed_at = max(issue["last_seen"] for issue in issues)
        st.rerun()

def render_sidebar():
    """Renders the standard navigation sidebar for all MPC Energy dashboard pages."""
    st.sidebar.page_link("webserver.py", label="Dashboard", icon="📊")
    st.sidebar.page_link("pages/decision_explainer_page.py", label="Decision Explainer", icon="🤔")
    st.sidebar.page_link("pages/bill_forecast_page.py", label="Bill Forecast", icon="🧾")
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
