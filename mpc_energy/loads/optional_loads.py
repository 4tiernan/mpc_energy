import json
import os
from typing import Any
import cvxpy as cp
import numpy as np
from mpc_logger import logger
from ha_api import HomeAssistantAPI
import data_helpers
import entity_history
from unit_check import power_scale_factor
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
    level_delta_by_weekday = False # Also build a profile for each day of the week, for loads used on a weekly pattern (e.g. an EV)
    level_delta_keep_gains = False # Keep gains in the profile, for loads that gain level on their own at certain times of day (e.g. solar hot water)
    LEVEL_DELTA_WEEKDAY_PRIOR_DAYS = 1.0 # Days of the all-days average blended into each day of the week, so one unusual week doesn't dominate

    def __init__(
        self,
        name: str,
        load_type: str,
        reward_cents_per_kwh: float,
        debias_load: bool,
        power_unit: str = "kW",
    ) -> None:
        # Configuration parameters
        self.name = name
        self.load_type = load_type
        self.reward_cents_per_kwh = reward_cents_per_kwh
        self.debias_load = debias_load
        self.power_unit = power_unit # Unit of the power entity
        self.power_scale_factor = power_scale_factor(power_unit) # Converts the power entity to kW

        # MPC References
        self.ha: HomeAssistantAPI = None
        self.ha_mqtt = None
        self.local_tz = None
        
        # Profile Cache
        self.avg_delta_profile = None
        self.weekday_delta_profile = None # [weekday, 5 minute slot] level change, when level_delta_by_weekday is set
        self.daily_level_loss = {} # date -> level lost that day, for each full day in the profile's history
        self.daily_charged_kwh = {} # date -> energy charged that day (kWh), for the same days, when there's a power entity
        self.last_profile_update_timestamp = 0
        self.last_profile_days_ago = 0
        self.last_profile_backfill_version = 0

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
    ) -> list[data_helpers.BinnedStateClass] | None:
        """Fetch and bin historical power data for this optional load, in kW."""
        if not self.power_entity_id: return None
        
        if hours is not None and (start is None or end is None):
            start, end = data_helpers.get_time_range_from_hours(hours, self.local_tz)

        history = entity_history.get_binned_history(
            self.ha, self.power_entity_id, start, end, interpolation_method="step", unavailable_as_zero=True, gaps_as_none=True)
        if history.first_reading_time is None: return None
        
        requested_seconds = max((end - start).total_seconds(), 1.0)
        # A reading holds until the next one, so the data covers everything from the first reading to the end of the window
        data_span_seconds = max((end - history.first_reading_time).total_seconds(), 0.0)
        coverage = data_span_seconds / requested_seconds
        
        if coverage < 0.5:
            logger.warning(f"Insufficient history coverage ({round(coverage*100)}%) for optional load {self.name} with power entity '{self.power_entity_id}'. Skipping debias.")
            return None
            
        binned = history.bins
        for b in binned: # Scaled after binning, which rounds to 2 decimal places
            if b.avg_state is not None:
                b.avg_state *= self.power_scale_factor
        return binned

    def get_power_kw(self) -> float:
        """The power entity's current power, in kW."""
        return self.ha.get_numeric_state(self.power_entity_id) * self.power_scale_factor

    def get_level_delta_avg(
        self,
        days_ago: int = 14,
        hours_update_interval: int = 24,
        progress=None,
    ) -> dict[datetime.time, float] | None:
        """
        Calculate the average per-time-of-day level-change profile while the load is idle.
        progress: optional callback(fraction done, step description), e.g. for a dashboard progress bar.
        """
        def report(fraction: float, text: str) -> None:
            if progress is not None:
                progress(fraction, text)

        now_ts = time.time()
        backfill_version = entity_history.backfill_version(self.ha)
        if (self.avg_delta_profile is not None and
            self.last_profile_days_ago == days_ago and
            self.last_profile_backfill_version == backfill_version and
            now_ts - self.last_profile_update_timestamp < hours_update_interval * 3600):
            return self.avg_delta_profile

        bin_period = 5
        now = datetime.datetime.now(self.local_tz)
        rounded_now = data_helpers.round_minutes(now, bin_period)
        start = rounded_now - datetime.timedelta(days=days_ago)

        if not self.level_entity_id:
            return None

        # While older history is still being read in the background, use what's there so far
        start = entity_history.ready_from(self.ha, list(self.history_entities()), start, rounded_now)
        if rounded_now - start < datetime.timedelta(days=min(days_ago, 1)):
            start = rounded_now - datetime.timedelta(days=min(days_ago, 1))

        # Get history for both level (SOC/Temp) and Power
        report(0.0, f"Fetching {days_ago} days of level history for '{self.level_entity_id}'...")
        level_history = entity_history.get_binned_history(self.ha, self.level_entity_id, start, rounded_now, gaps_as_none=True)
        # Binning back-fills before the first reading, e.g. when Home Assistant keeps less history than requested. Those
        # bins aren't real data, so they're skipped below.
        first_level_time = level_history.first_valid_time
        b_level = level_history.bins
        
        # Optional: Get power history to filter out charging periods
        b_power = []
        first_power_time = None
        if self.power_entity_id:
            report(0.4, f"Fetching {days_ago} days of power history for '{self.power_entity_id}'...")
            power_history = entity_history.get_binned_history(
                self.ha, self.power_entity_id, start, rounded_now, interpolation_method="step", unavailable_as_zero=True, gaps_as_none=True) # Power holds its value until the next update
            first_power_time = power_history.first_reading_time
            b_power = power_history.bins

        report(0.8, "Building the profile...")
        if not b_level or len(b_level) < 2:
            return None

        power_scale = self.power_scale_factor
        power_kw = np.nan_to_num(np.array([b.avg_state for b in b_power], dtype=float)) * power_scale
        charging_threshold = self._charging_threshold_kw(power_kw)
        # Level gained per kWh charged. When known, charging periods are kept and the charger's share of the change is taken out.
        gain_per_kwh = self._level_gain_per_kwh(power_kw) if first_power_time is not None else None
        net_gains = self.level_delta_net_gains or gain_per_kwh is not None

        # Energy charged each date, from the power history (for the dashboard)
        daily_charged = defaultdict(float)
        for b in b_power:
            if first_power_time is not None and b.time >= first_power_time and b.avg_state is not None and not np.isnan(b.avg_state):
                daily_charged[b.time.date()] += max(b.avg_state, 0.0) * power_scale * bin_period / 60

        # Sum the level changes for each day of the week and 5 minute slot of the day
        delta_sum = np.zeros((7, 288))
        delta_count = np.zeros((7, 288)) # Level changes included
        valid_count = np.zeros((7, 288)) # Bins where the level is known, including ignored ones
        daily = defaultdict(lambda: {"net": 0.0, "losses": 0.0, "valid_bins": 0}) # Included level changes for each date
        daily_deltas = defaultdict(lambda: np.zeros(288)) # Included level change in each 5 minute slot, for each date
        bins_since_charging = None # 5 minute bins since this load was last charging
        rejected_steps = 0
        for i in range(1, len(b_level)):
            l1, l2 = b_level[i-1].avg_state, b_level[i].avg_state
            
            # Only look at deltas where level is known and power is negligible (not charging)
            is_charging = False
            if i < len(b_power) and b_power[i].avg_state is not None:
                is_charging = power_kw[i] > charging_threshold

            if is_charging:
                bins_since_charging = 0
            elif bins_since_charging is not None:
                bins_since_charging += 1
            recently_charging = bins_since_charging is not None and bins_since_charging <= self.level_delta_post_charge_bins

            if l1 is None or l2 is None or np.isnan(l1) or np.isnan(l2):
                continue
            bin_time = b_level[i].time
            if first_level_time is not None and bin_time < first_level_time:
                continue
            if gain_per_kwh is not None and bin_time < first_power_time:
                continue
            weekday, slot = bin_time.weekday(), (bin_time.hour * 60 + bin_time.minute) // bin_period
            valid_count[weekday, slot] += 1
            day = daily[bin_time.date()]
            day["valid_bins"] += 1

            if gain_per_kwh is not None or not recently_charging:
                delta = l2 - l1
                if gain_per_kwh is not None:
                    # The change is between the averages of two bins, so it's caused by the power across both of them
                    delta -= (power_kw[i-1] + power_kw[i]) / 2 * bin_period / 60 * gain_per_kwh
                if self.level_delta_max_step is not None and abs(delta) > self.level_delta_max_step:
                    rejected_steps += 1
                    continue
                delta_sum[weekday, slot] += delta
                delta_count[weekday, slot] += 1
                daily_deltas[bin_time.date()][slot] += delta
                day["net"] += delta
                day["losses"] += min(delta, 0.0)

        if not delta_count.any(): return None

        # Average for each slot of the day over all days. Net gains mode averages over every day with level data,
        # counting ignored periods as no change, otherwise only over the included changes.
        divisor = valid_count if net_gains else delta_count
        day_sum, day_divisor = delta_sum.sum(axis=0), divisor.sum(axis=0)
        all_days = np.divide(day_sum, day_divisor, out=np.full(288, np.nan), where=day_divisor > 0)
        smoothed = self._finish_level_delta_profile(all_days, net_gains)
        all_tods = [(datetime.datetime.min + datetime.timedelta(minutes=j*5)).time() for j in range(288)]

        self.weekday_delta_profile = None
        if self.level_delta_by_weekday:
            # Each day of the week, blended with the all-days average to steady days with little history
            prior = self.LEVEL_DELTA_WEEKDAY_PRIOR_DAYS
            all_days_filled = np.nan_to_num(all_days)
            weekday_deltas = np.where(
                (divisor + prior) > 0,
                (delta_sum + prior * all_days_filled) / np.maximum(divisor + prior, 1e-9),
                np.nan,
            )
            weekday_deltas[np.broadcast_to(np.isnan(all_days), weekday_deltas.shape) & (divisor == 0)] = np.nan
            self.weekday_delta_profile = self._finish_level_delta_profile(weekday_deltas.reshape(-1), net_gains).reshape(7, 288)
            daily_totals = ", ".join(f"{day} {-total:.1f}" for day, total in zip(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], self.weekday_delta_profile.sum(axis=1)))
            logger.debug(f"Level loss by day of the week for optional load '{self.name}': {daily_totals}")

        logger.debug(f"Updated level loss profile for optional load '{self.name}' from {days_ago} days of history: {-float(np.sum(smoothed)):.2f} per day. Ignored {rejected_steps} implausible level steps.")

        # Level lost each full day (a positive number, in level units), counted the same way as the profile:
        # net of gains in net gains mode, otherwise only the drops. Negative for a net gain, if gains are kept.
        today = now.date()
        self.daily_level_loss = {
            date: -day["net"] if self.level_delta_keep_gains else max(-day["net"], 0.0) if net_gains else -day["losses"]
            for date, day in sorted(daily.items())
            if date != today and day["valid_bins"] >= 0.8 * 288
        }
        self.daily_charged_kwh = {date: daily_charged[date] for date in self.daily_level_loss if date in daily_charged} if self.power_entity_id else {}
        self._learn_from_daily_deltas({date: daily_deltas[date] for date in self.daily_level_loss}, start, rounded_now)
        report(1.0, "Done")

        self.avg_delta_profile = {all_tods[j]: smoothed[j] for j in range(288)}
        self.last_profile_update_timestamp = now_ts
        self.last_profile_days_ago = days_ago
        self.last_profile_backfill_version = backfill_version
        return self.avg_delta_profile

    def _learn_from_daily_deltas(self, daily_deltas: dict[datetime.date, np.ndarray], start: datetime.datetime, end: datetime.datetime) -> None:
        """Called when the profile is updated, with the level change in each 5 minute slot of each full day. For subclasses to learn more from."""
        pass

    def _charging_threshold_kw(self, power_kw: np.ndarray) -> float:
        """Power above which the load counts as charging, rather than idle."""
        return 0.05

    def _level_gain_per_kwh(self, power_kw: np.ndarray) -> float | None:
        """
        Level gained per kWh charged, for loads where it's known well enough to take charging out of the level changes.
        None to ignore charging periods instead.
        """
        return None

    def _finish_level_delta_profile(self, deltas: np.ndarray, net_gains: bool) -> np.ndarray:
        """
        Fill gaps, smooth and constrain a level change profile of whole days (288 slots per day). The profile is treated
        as cyclic, so a weekly profile wraps from Sunday to Monday.
        """
        length = len(deltas)
        if np.isnan(deltas).all():
            deltas = np.zeros(length)
        else:
            valid_idx = np.where(~np.isnan(deltas))[0]
            deltas = np.interp(np.arange(length), valid_idx, deltas[valid_idx], period=length)

        # Apply 30-min cyclic moving average
        window = 6
        kernel = np.ones(window) / window
        smoothed = np.convolve(np.tile(deltas, 3), kernel, mode='same')[length:2 * length]

        if self.level_delta_keep_gains:
            return smoothed

        days = smoothed.reshape(-1, 288)
        if net_gains:
            # Keep the shape of the losses but scale them so each day's total matches the net change. Clipping the gains
            # alone would keep the losses they offset, e.g. a drive followed by charging away from home.
            for day in days:
                net_total = float(np.sum(day))
                losses = np.minimum(day, 0.0)
                loss_total = float(np.sum(losses))
                day[:] = losses * (net_total / loss_total) if net_total < 0 and loss_total < 0 else 0.0
        else:
            # Constrain to negative only (losses) to ignore gains from sensor noise/balancing
            days[:] = np.minimum(days, 0.0)
        return days.reshape(-1)

    def level_delta_history_days(self) -> int:
        """Days of history used to build the level change profile."""
        return 14

    def history_entities(self) -> dict[str, int]:
        """Entities the forecast is built from, and the days of history it uses. They're kept in MPC Energy's own database."""
        if not getattr(self, "level_entity_id", ""):
            return {}
        days = self.level_delta_history_days()
        return {entity_id: days for entity_id in (self.level_entity_id, self.power_entity_id) if entity_id}

    def forecast_level_delta(self, time_index) -> np.ndarray:
        """Predicts the rate of level change based on time of day profile."""
        avg_delta = self.get_level_delta_avg(days_ago=self.level_delta_history_days())
        if avg_delta and self.weekday_delta_profile is not None:
            return np.array([self.weekday_delta_profile[t.weekday(), (t.hour * 60 + t.minute) // 5] for t in time_index])
        if not avg_delta:
            # Default to zero or tiny negative loss if no history
            return np.full(len(time_index), -0.001 if self.load_type == "hot_water" else 0.0)
        global_avg = sum(avg_delta.values()) / len(avg_delta)
        return np.array([avg_delta.get(t.time(), global_avg) for t in time_index])

    def prepare_forecast(self) -> None:
        """Called once during startup, for subclasses to build slow forecasts before the first plan. Must not raise."""
        pass

    def update_control(self) -> None:
        """Called every main loop while automatic control is on, for subclasses that control a device between plans."""
        pass

    def plan_notice(self) -> dict[str, str] | None:
        """
        Why this load is left out of (or limited in) the current plan, for the dashboard. None when it's planned normally.
        Returns a short "label" for the plot legend and a "message". Called after update_mpc_values.
        """
        return None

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


def split_ev_limits(item: dict[str, Any]) -> dict[str, Any]:
    """
    Convert an EV saved with one combined limit (max_charge_current, three_phase_available) to separate charger and car
    limits. Both get the old value, so the EV charges as it did before.
    """
    if not isinstance(item, dict) or item.get("load_type", "ev") != "ev":
        return item

    item = dict(item)
    max_current = item.pop("max_charge_current", None)
    if max_current is not None:
        item.setdefault("charger_max_current", max_current)
        item.setdefault("car_max_current", max_current)

    three_phase = bool(item.pop("three_phase_available", False))
    if item.get("charger_model") == "Tesla API":
        three_phase = bool(item.get("three_phase_available_entity_id")) # Was the only way to set three phase
    elif item.get("charger_model") == "Generic Binary":
        three_phase = False # Was always single phase
    item.setdefault("charger_three_phase", three_phase)
    item.setdefault("car_three_phase", three_phase)
    return item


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

    return [split_ev_limits(item) for item in data]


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