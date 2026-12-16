import json
import os
from typing import Any
import cvxpy as cp
import numpy as np
from mpc_logger import logger
from ha_api import HomeAssistantAPI
import data_helpers
import datetime
import time
from collections import defaultdict

DEFAULT_PATH = "/data/optional_loads.json"
LOAD_CLASSES = {}


def _storage_path() -> str:
    configured_path = os.environ.get("MPC_OPTIONAL_LOADS_PATH", DEFAULT_PATH)
    storage_dir = os.path.dirname(configured_path)
    if storage_dir and os.path.isdir(storage_dir):
        return configured_path

    # Fallback for local/dev runs where /data is not mounted.
    return os.path.join(os.path.dirname(__file__), "optional_loads.json")

def create_load_instance(item: dict[str, Any]) -> "OptionalLoad | None":
    """Factory function to create a specific load instance based on load_type."""
    l_type = str(item.get("load_type", "ev")).strip().lower()
    if l_type == "hot_water":
        from loads.HW_load import HWLoad
        return HWLoad.from_dict(item)
    elif l_type == "ev":    
        from loads.EV_load import EVLoad
        return EVLoad.from_dict(item)
    elif l_type == "timed":
        from loads.timed_load import TimedLoad
        return TimedLoad.from_dict(item)
    else:
        logger.warning(f"Unknown load_type '{l_type}' in item: {item}. Skipping.")
        return None

def load_optional_load_instances(ha: HomeAssistantAPI, local_tz, ha_mqtt) -> list["OptionalLoad"]:
    """Factory function to load and initialize instances ready for use."""
    raw_configs = load_optional_loads()
    instances = []
    for cfg in raw_configs:
        instance = create_load_instance(cfg)
        if instance:
            instance.ha = ha
            instance.local_tz = local_tz
            instance.ha_mqtt = ha_mqtt

            # Initialize chargers for EV loads directly from JSON config
            from loads.EV_load import EVLoad
            if isinstance(instance, EVLoad):
                from loads.EV_chargers.EV_charger import create_charger_instance
                charger = create_charger_instance(cfg, ha)
                if charger:
                    instance.set_charger(charger)
                    
                instance.setup_mqtt()

            instances.append(instance)

    if instances:
        logger.info(f"{len(instances)} Optional Loads Configured.")
    else:
        logger.info("No optional loads configured.")

    return instances

def get_mpc_loads(ha, local_tz, ha_mqtt) -> list["OptionalLoad"]:
    """Alias for main.py compatibility and clean MPC init."""
    return load_optional_load_instances(ha, local_tz, ha_mqtt)

class OptionalLoad:
    """Base contract for optional loads that can interact with the MPC optimizer."""

    # Level delta profile tuning, overridden by subclasses
    level_delta_max_step = None # Ignore level changes larger than this per 5 minutes (sensor glitches). None to keep all.
    level_delta_post_charge_bins = 0 # Also ignore this many 5 minute bins after charging stops, as the level sensor can lag the charger power.
    level_delta_net_gains = False # Offset losses with gains not caused by this load's charging (e.g. an EV charged away from home), rather than ignoring
                                  # the gains. Ignored periods (charging, glitches) count as no change, so the profile averages over every day.

    def __init__(
        self,
        name: str,
        load_type: str,
        reward_cents_per_kwh: float,
        debias_load: bool,
    ) -> None:
        # Configuration parameters
        self.name = name
        self.load_type = load_type
        self.reward_cents_per_kwh = reward_cents_per_kwh
        self.debias_load = debias_load

        # MPC References
        self.ha: HomeAssistantAPI = None
        self.ha_mqtt = None
        self.local_tz = None
        
        # Profile Cache
        self.avg_delta_profile = None
        self.last_profile_update_timestamp = 0
        self.last_profile_days_ago = 0

    @classmethod
    def from_dict(cls, item: dict[str, Any]) -> Any:
        """Base from_dict. Subclasses should implement their own that calls this for base fields."""
        raise NotImplementedError("Subclasses must implement from_dict method")

    def to_dict(self) -> dict[str, Any]:
        """Base to_dict. If called on OptionalLoad, returns base fields. Subclasses should extend this."""
        raise NotImplementedError("Subclasses must implement to_dict method")

    def setup_mqtt(self):
        """Subclasses can implement this to create instance-specific MQTT entities."""
        pass

    def settings_changed(self) -> bool:
        """Subclasses can implement this to detect if settings have changed via MQTT."""
        return False

    # --- MPC Interface Stubs ---
    def get_historical_power(
        self,
        start: datetime.datetime | None = None,
        end: datetime.datetime | None = None,
        hours: float | None = None,
        bin_period: int = 5,
    ) -> list[data_helpers.BinnedStateClass] | None:
        """Fetch and bin historical power data for this optional load."""
        if not self.power_entity_id: return None
        
        if hours is not None and (start is None or end is None):
            start, end = data_helpers.get_time_range_from_hours(hours, self.local_tz)

        history = self.ha.get_history(self.power_entity_id, start_time=start, end_time=end)
        #logger.debug(f"Raw history for opt load '{self.name}' (entity '{self.power_entity_id}') from {start} to {end}: {history}")
        if not history: return None
        
        requested_seconds = max((end - start).total_seconds(), 1.0)
        if len(history) == 1:
            # If there's only one point and it covers the start of our window, it spans the whole duration
            data_span_seconds = requested_seconds if history[0].time <= start + datetime.timedelta(minutes=5) else 0.0
        else:
            data_span_seconds = max((history[-1].time - history[0].time).total_seconds(), 0.0)
        coverage = data_span_seconds / requested_seconds
        
        if coverage < 0.5:
            logger.warning(f"Insufficient history coverage ({round(coverage*100)}%) for optional load {self.name} with power entity '{self.power_entity_id}'. Skipping debias.")
            return None
            
        binned = data_helpers.bin_data(history, bin_period, start, end, interpolation_method="step")
        return binned

    def get_level_delta_avg(
        self,
        days_ago: int = 14,
        hours_update_interval: int = 24,
    ) -> dict[datetime.time, float] | None:
        """Calculate the average per-time-of-day level-change profile while the load is idle."""
        now_ts = time.time()
        if (self.avg_delta_profile is not None and
            self.last_profile_days_ago == days_ago and
            now_ts - self.last_profile_update_timestamp < hours_update_interval * 3600):
            return self.avg_delta_profile

        bin_period = 5
        now = datetime.datetime.now(self.local_tz)
        rounded_now = data_helpers.round_minutes(now, bin_period)
        start = rounded_now - datetime.timedelta(days=days_ago)

        if not self.level_entity_id:
            return None

        # Get history for both level (SOC/Temp) and Power
        h_level = self.ha.get_history(self.level_entity_id, start_time=start, end_time=rounded_now)
        b_level = data_helpers.bin_data(h_level, bin_period, start, rounded_now)
        
        # Optional: Get power history to filter out charging periods
        b_power = []
        if self.power_entity_id:
            h_power = self.ha.get_history(self.power_entity_id, start_time=start, end_time=rounded_now)
            b_power = data_helpers.bin_data(h_power, bin_period, start, rounded_now, interpolation_method="step") # Power holds its value until the next update

        if not b_level or len(b_level) < 2:
            return None

        history_by_tod = defaultdict(list)
        valid_count_by_tod = defaultdict(int) # Bins where the level is known, including ignored ones
        bins_since_charging = None # 5 minute bins since this load was last charging
        rejected_steps = 0
        for i in range(1, len(b_level)):
            l1, l2 = b_level[i-1].avg_state, b_level[i].avg_state
            
            # Only look at deltas where level is known and power is negligible (not charging)
            is_charging = False
            if i < len(b_power) and b_power[i].avg_state is not None:
                is_charging = b_power[i].avg_state > 0.05

            if is_charging:
                bins_since_charging = 0
            elif bins_since_charging is not None:
                bins_since_charging += 1
            recently_charging = bins_since_charging is not None and bins_since_charging <= self.level_delta_post_charge_bins

            if l1 is None or l2 is None or np.isnan(l1) or np.isnan(l2):
                continue
            valid_count_by_tod[b_level[i].time.time()] += 1

            if not recently_charging:
                delta = l2 - l1
                if self.level_delta_max_step is not None and abs(delta) > self.level_delta_max_step:
                    rejected_steps += 1
                    continue
                history_by_tod[b_level[i].time.time()].append(delta)

        if not history_by_tod: return None

        # Calculate raw averages and apply cyclic smoothing
        all_tods = [(datetime.datetime.min + datetime.timedelta(minutes=j*5)).time() for j in range(288)]
        if self.level_delta_net_gains:
            # Average over every day with level data, counting ignored periods as no change
            deltas = np.array([sum(history_by_tod[t]) / valid_count_by_tod[t] if valid_count_by_tod[t] else np.nan for t in all_tods])
        else:
            deltas = np.array([np.mean(history_by_tod[t]) if t in history_by_tod else np.nan for t in all_tods])
        
        if np.isnan(deltas).all():
            deltas = np.zeros(288)
        else:
            valid_idx = np.where(~np.isnan(deltas))[0]
            deltas = np.interp(np.arange(288), valid_idx, deltas[valid_idx], period=288)

        # Apply 30-min cyclic moving average
        window = 6
        kernel = np.ones(window) / window
        smoothed = np.convolve(np.tile(deltas, 3), kernel, mode='same')[288:576]

        if self.level_delta_net_gains:
            # Keep the shape of the losses but scale them so the daily total matches the net change. Clipping the gains
            # alone would keep the losses they offset, e.g. a drive followed by charging away from home.
            net_total = float(np.sum(smoothed))
            losses = np.minimum(smoothed, 0.0)
            loss_total = float(np.sum(losses))
            smoothed = losses * (net_total / loss_total) if net_total < 0 and loss_total < 0 else np.zeros(288)
        else:
            # Constrain to negative only (losses) to ignore gains from sensor noise/balancing
            smoothed = np.minimum(smoothed, 0.0)

        logger.debug(f"Updated level loss profile for optional load '{self.name}' from {days_ago} days of history: {-float(np.sum(smoothed)):.2f} per day. Ignored {rejected_steps} implausible level steps.")

        self.avg_delta_profile = {all_tods[j]: smoothed[j] for j in range(288)}
        self.last_profile_update_timestamp = now_ts
        self.last_profile_days_ago = days_ago
        return self.avg_delta_profile

    def forecast_level_delta(self, time_index) -> np.ndarray:
        """Predicts the rate of level change based on time of day profile."""
        avg_delta = self.get_level_delta_avg()
        if not avg_delta:
            # Default to zero or tiny negative loss if no history
            return np.full(len(time_index), -0.001 if self.load_type == "hot_water" else 0.0)
        global_avg = sum(avg_delta.values()) / len(avg_delta)
        return np.array([avg_delta.get(t.time(), global_avg) for t in time_index])

    def build_cvxpy(self, n, dt, mpc_soc, mpc_soc_min_param):
        """Define CVXPY variables, constraints and rewards."""
        raise NotImplementedError("Must implement build_cvxpy in subclass")

    def disable_load(self, mpc):
        """Sets internal CVXPY parameters to neutral values to effectively remove the load from optimization."""
        raise NotImplementedError("Must implement disable_load in subclass")

    def update_mpc_values(self, n, dt, time_index, load_5min):
        """Update CVXPY parameters based on latest forecasts/state."""
        raise NotImplementedError("Must implement update_mpc_values in subclass")

    def get_results(self, dt):
        """Extract results from the solver."""
        raise NotImplementedError("Must implement get_results in subclass")


def load_optional_loads() -> list[dict[str, Any]]:
    path = _storage_path()
    if not os.path.exists(path):
        return []

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return []

    if not isinstance(data, list):
        return []

    return data


def save_optional_loads(load_configs: list[dict[str, Any]]) -> None:
    cleaned: list[dict[str, Any]] = []
    for item in load_configs:
        if not isinstance(item, dict):
            continue

        if not item.get("name"):
            continue
        
        cleaned.append(item)

    path = _storage_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cleaned, f, indent=2)