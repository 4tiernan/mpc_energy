# Reads how many days of history the Home Assistant recorder keeps (purge_keep_days) from the Home Assistant config,
# so MPC Energy can warn when it's less than the long forecasts (load, EV drain, EV plugged in) learn from.
import os

import yaml

from mpc_logger import logger

HA_CONFIG_DIR = "/homeassistant" # Mapped read only by the add-on's `homeassistant_config` map
HA_DEFAULT_PURGE_KEEP_DAYS = 10 # Home Assistant's default when purge_keep_days isn't set
NOTIFICATION_ID = "mpc_energy_recorder_history"


class _HAConfigLoader(yaml.SafeLoader):
    """YAML loader that understands Home Assistant's include tags, and ignores secrets and other tags."""


def _include(loader: _HAConfigLoader, node):
    path = os.path.join(os.path.dirname(loader.name), loader.construct_scalar(node))
    return _load_yaml(path)


def _include_dir_named(loader: _HAConfigLoader, node):
    directory = os.path.join(os.path.dirname(loader.name), loader.construct_scalar(node))
    result = {}
    for root, _, files in os.walk(directory):
        for file in sorted(files):
            if file.endswith((".yaml", ".yml")):
                result[os.path.splitext(file)[0]] = _load_yaml(os.path.join(root, file))
    return result


def _include_dir_merge_named(loader: _HAConfigLoader, node):
    merged = {}
    for content in _include_dir_named(loader, node).values():
        if isinstance(content, dict):
            merged.update(content)
    return merged


def _ignore(loader: _HAConfigLoader, tag_suffix, node):
    return None # !secret, !env_var, !input and anything else


_HAConfigLoader.add_constructor("!include", _include)
_HAConfigLoader.add_constructor("!include_dir_named", _include_dir_named)
_HAConfigLoader.add_constructor("!include_dir_merge_named", _include_dir_merge_named)
_HAConfigLoader.add_multi_constructor("!", _ignore)


def _load_yaml(path: str):
    with open(path, encoding="utf-8") as f:
        loader = _HAConfigLoader(f)
        loader.name = path
        try:
            return loader.get_single_data()
        finally:
            loader.dispose()


def get_purge_keep_days(config_dir: str = HA_CONFIG_DIR) -> int | None:
    """
    The recorder's purge_keep_days from configuration.yaml (including !include files and packages), Home Assistant's
    default of 10 if it isn't set, or None if the config can't be read.
    """
    path = os.path.join(config_dir, "configuration.yaml")
    if not os.path.exists(path):
        logger.debug(f"Home Assistant configuration not found at '{path}', can't check the recorder's purge_keep_days.")
        return None
    try:
        config = _load_yaml(path)
    except Exception as e:
        logger.debug(f"Couldn't read the Home Assistant configuration to check the recorder's purge_keep_days. Error: {e}")
        return None
    if not isinstance(config, dict):
        return None

    recorder_configs = [config.get("recorder")]
    packages = (config.get("homeassistant") or {}).get("packages") if isinstance(config.get("homeassistant"), dict) else None
    if isinstance(packages, dict):
        recorder_configs += [package.get("recorder") for package in packages.values() if isinstance(package, dict)]

    for recorder in recorder_configs:
        if isinstance(recorder, dict) and recorder.get("purge_keep_days") is not None:
            try:
                return int(recorder["purge_keep_days"])
            except (TypeError, ValueError):
                logger.debug(f"Unexpected recorder purge_keep_days value: {recorder['purge_keep_days']}")
                return None
    return HA_DEFAULT_PURGE_KEEP_DAYS


def check_recorder_history(ha, required_days: int) -> None:
    """Notify in Home Assistant if the recorder keeps less history than the forecasts use. Never raises."""
    try:
        keep_days = get_purge_keep_days()
        logger.debug(f"Home Assistant recorder purge_keep_days detected: {keep_days if keep_days is not None else 'unknown (configuration not readable)'} (forecasts use up to {required_days} days).")
        if keep_days is None or keep_days >= required_days:
            if keep_days is not None:
                ha.call_service("persistent_notification", "dismiss", {"notification_id": NOTIFICATION_ID})
            return

        message = (
            f"Home Assistant only keeps {keep_days} days of history (the recorder's `purge_keep_days`), but MPC Energy's "
            f"load and EV forecasts learn each day of the week from up to {required_days} days. MPC Energy saves its own copy, so its history "
            f"still builds up over time. Keeping more in Home Assistant is a backup, for if MPC Energy is reinstalled or off for a long time.\n\n"
            f"To keep more, add the following to your `configuration.yaml` and restart Home Assistant:\n"
            f"```yaml\nrecorder:\n  purge_keep_days: {required_days}\n```\n"
            f"This uses more disk space for the Home Assistant database."
        )
        logger.warning(f"Home Assistant's recorder only keeps {keep_days} days of history; MPC Energy's forecasts use up to {required_days}. MPC Energy saves its own copy, so this fills up over time. Set the recorder's purge_keep_days to {required_days} or more to have a backup.")
        ha.create_persistent_notification(title="MPC Energy: Increase Home Assistant History", message=message, notification_id=NOTIFICATION_ID)
    except Exception as e:
        logger.debug(f"Couldn't check the recorder's purge_keep_days. Error: {e}")
