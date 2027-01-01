import logging
import colorlog

import json

def load_log_level():
    """Read the log level set in the Web UI. Falls back to the Home Assistant option until the Web UI settings are first saved."""
    # Read directly rather than with config_manager, as it imports this logger
    level = None
    for path in ("/data/options.json", "/data/mpc_config.json"): # Later files take priority, the same as config_manager
        try:
            with open(path) as f:
                level = json.load(f).get("log_level") or level
        except (OSError, ValueError, AttributeError):
            pass # Missing or unreadable. config_manager reports unreadable files
    return str(level or "info")


configured_log_level = load_log_level()


# Create a color formatter
formatter = colorlog.ColoredFormatter(
    "%(log_color)s%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    log_colors={
        'DEBUG':    'cyan',
        'INFO':     'green',
        'WARNING':  'yellow',
        'ERROR':    'red',
        'CRITICAL': 'bold_red',
    }
)
# Create a handler
handler = logging.StreamHandler()
handler.setFormatter(formatter)


LOG_LEVELS = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}

logger_level = LOG_LEVELS.get(configured_log_level.lower(), logging.INFO)

# Set up the logger
logger = colorlog.getLogger()
logger.addHandler(handler)
logger.setLevel(logger_level)


# Configure logging with timestamps without milliseconds
logging.basicConfig(
    level=logger_level,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"  # <- remove milliseconds
)
logger = logging.getLogger(__name__)

# Warnings and errors are also shown on the dashboard (see recent_issues.py). Pass one of these as `extra` to change that.
NO_BANNER = {"banner": False} # Normal events that aren't a problem, so they're only logged
STICKY = {"sticky": True} # Problems logged once that last until a restart, e.g. a wrong setting

# Silence logger spam
logging.getLogger("ha_mqtt_discoverable").setLevel(logging.WARNING)
logging.getLogger("ha_mqtt_discoverable.sensors").setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.WARNING)
logging.getLogger("urllib3.connectionpool").setLevel(logging.WARNING)
logging.getLogger("requests").setLevel(logging.WARNING)