# Learns how much the sun heats a solar hot water tank from each day's solar production forecast (kWh), so cloudy and sunny
# days can be forecast differently. Works in level units (°C of tank temperature).
import datetime
from dataclasses import dataclass

import numpy as np

SLOTS_PER_DAY = 288
SOLAR_SLOTS = slice(6 * 12, 19 * 12) # 6am - 7pm. Gains at other times can't be from the sun.
MIN_DAYS = 3 # Days with both a solar forecast and tank temperatures needed to fit the model
# With little history, or days that were all alike, the slope can't be learned reliably. It's blended with heating in proportion
# to the solar forecast, weighted as this many days that were this far from the average forecast.
PRIOR_DAYS = 2.0
PRIOR_SPREAD = 0.25


@dataclass
class SolarGainModel:
    base_profile: np.ndarray # Level change in each 5 minute slot without the sun (usage and losses)
    gain_shape: np.ndarray # Share of the day's solar gain in each slot, adding up to 1
    slope: float # Level gained per forecast solar kWh
    intercept: float
    average_forecast_kwh: float
    days: int # Days of history it was fitted to

    def daily_gain(self, forecast_kwh: float) -> float:
        """Level gained from the sun over a day with this solar production forecast."""
        return max(self.intercept + self.slope * max(forecast_kwh, 0.0), 0.0)

    def profile(self, forecast_kwh: float) -> np.ndarray:
        """Level change in each 5 minute slot of a day with this solar production forecast."""
        return self.base_profile + self.gain_shape * self.daily_gain(forecast_kwh)


def _smooth(values: np.ndarray, window: int = 6) -> np.ndarray:
    """30 minute cyclic moving average."""
    return np.convolve(np.tile(values, 3), np.ones(window) / window, mode="same")[SLOTS_PER_DAY:2 * SLOTS_PER_DAY]


def fit_solar_gain(daily_deltas: dict[datetime.date, np.ndarray], daily_forecast_kwh: dict[datetime.date, float]) -> SolarGainModel | None:
    """
    daily_deltas: level change in each 5 minute slot of past days, without the heater's share.
    daily_forecast_kwh: the solar production forecast for past days.
    Returns None if there isn't enough history, or the tank never gained heat during the day.
    """
    dates = [date for date in daily_deltas if date in daily_forecast_kwh]
    if len(dates) < MIN_DAYS:
        return None
    forecast = np.array([daily_forecast_kwh[date] for date in dates], dtype=float)
    deltas = np.array([_smooth(np.nan_to_num(daily_deltas[date])) for date in dates])

    # Rises during the day are solar, everything else is usage and losses
    gains = np.zeros_like(deltas)
    gains[:, SOLAR_SLOTS] = np.maximum(deltas[:, SOLAR_SLOTS], 0.0)
    daily_gain = gains.sum(axis=1)
    mean_gain, mean_forecast = float(daily_gain.mean()), float(forecast.mean())
    if mean_gain <= 0 or mean_forecast <= 0:
        return None

    spread = forecast - mean_forecast
    prior_weight = PRIOR_DAYS * (PRIOR_SPREAD * mean_forecast) ** 2
    slope = float((np.sum(spread * (daily_gain - mean_gain)) + prior_weight * mean_gain / mean_forecast) / (np.sum(spread ** 2) + prior_weight))
    slope = max(slope, 0.0) # More sun can't mean less heating

    return SolarGainModel(
        base_profile=(deltas - gains).mean(axis=0),
        gain_shape=gains.sum(axis=0) / gains.sum(),
        slope=slope,
        intercept=mean_gain - slope * mean_forecast,
        average_forecast_kwh=mean_forecast,
        days=len(dates),
    )
