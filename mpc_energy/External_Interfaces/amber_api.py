import requests
import time
import numpy as np
import math
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from typing import List, Optional, Union, Any, Dict
from dataclasses import dataclass
from mpc_logger import logger
from exceptions import (
    AmberAPIConnectionError,
    AmberAPIRequestError,
    AmberAPITimeoutError,
    AmberAPIError,
)


@dataclass
class PriceForecast:
    price: float
    start_time: datetime
    end_time: datetime
    demand_window: bool # True if the current price is in a demand window

@dataclass
class price_data:
    demand_tarrif_price: float
    general_price: float
    feedIn_price: float
    prices_estimated: bool
    general_max_forecast_price: float
    feedIn_max_forecast_price: float
    general_extrapolated_forecast: list[float]
    feedIn_extrapolated_forecast: list[float]
    demand_window_extrapolated_forecast: list[bool]  # True for each 5-min interval that falls in a demand window

def normalise_time(ts: datetime) -> datetime:
    # Amber can return timestamps with small offsets (seconds and
    # occasionally minute drift). Snap to the 5-minute grid used by MPC
    # so dictionary keys line up with ordered_times bins.
    ts = ts.replace(second=0, microsecond=0)
    return ts - timedelta(minutes=ts.minute % 5)  

class AmberAPI:
    def __init__(self, api_key: str, site_id: str, local_tz: Optional[ZoneInfo] = None, demand_price: str = "", errors: bool = True):
        self.api_key = api_key
        self.site_id = site_id
        self.local_tz = local_tz
        self.base = "https://api.amber.com.au/v1"

        self.headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json"
        }
        self.session = requests.Session()
        self.session.headers.update(self.headers)
        self.errors = True
        self.rate_limit_remaining = None
        self.seconds_till_rate_limit_reset = None
        self.data = None

        if(self.site_id != ""): # Only check for a demand tarrif if the site has been entered.
            self.demand_tarrif = self.check_for_demand_tarrif() # True if user is on a demand tarrif. 
            self.demand_tarrif_price = None

            if(self.demand_tarrif):
                logger.info("The selected site is on a demand tarrif. Adjusting MPC accordingly.")
                if(demand_price == ""):
                    logger.error("The Amber API has specified that you are on a demand tarrif but no demand price has been entered into the config. Please enter a demand price ($/kW)")
                    while True:
                        time.sleep(1)
                else:
                    try: 
                        self.demand_tarrif_price = float(demand_price)
                    except:
                        logger.error(f"The demand price enertered in the configuration: '{demand_price}' could not be converted to a float. Please only enter a numeric value.")    
                        while True:
                            time.sleep(1)
                
            else:
                logger.info("No demand tarrif detected continuning normally.")

    def send_request(self, url: str) -> Union[Dict[str, Any], List[Dict[str, Any]]]:
        connect_timeout = 10
        response_timeout = 30

        try:
            r = self.session.get(url, headers=self.headers, timeout=(connect_timeout,response_timeout))
        except requests.exceptions.Timeout:
            raise AmberAPITimeoutError("Amber API timeout. Your internet connection may be down, or the Amber server may be unavailable.") from None

        except requests.exceptions.ConnectionError:
            raise AmberAPIConnectionError("Amber API connection error") from None
           
        except requests.exceptions.RequestException as e:
            raise AmberAPIRequestError(f"Amber API error: {e}") from None
            

        rate_limit_remaining = r.headers.get("RateLimit-Remaining")
        self.seconds_till_rate_limit_reset = r.headers.get("RateLimit-Reset")
        if(rate_limit_remaining != None): # Not every response has it (e.g. AWS rate limiting), so keep the last known value
            self.rate_limit_remaining = int(rate_limit_remaining)
        if(self.seconds_till_rate_limit_reset != None):
            self.seconds_till_rate_limit_reset = int(self.seconds_till_rate_limit_reset)
        else: 
            self.seconds_till_rate_limit_reset = 0

        #print(f"Seconds till reset: {self.seconds_till_rate_limit_reset}")
        #logger.info(f"Amber Site Retreval HTML status Code: {r.status_code}, response: {r.json()}")
        # Check for rate limiting
        if r.status_code == 429:
            if self.seconds_till_rate_limit_reset:
                logger.error(f"Exceeded Amber API request rate limit.")
                logger.error(f"Waiting {self.seconds_till_rate_limit_reset+5} seconds before retrying")
                time.sleep(int(self.seconds_till_rate_limit_reset+5))
            else:
                logger.error(r)
                logger.error(r.headers)
                logger.error(f"Exceeded AmazonAWS Amber API request rate limit. Note this is an issue with the Amber API not MPC Energy, please ignore.")
                logger.error(f"Waiting 1 second before retrying")
                time.sleep(1)
            return self.send_request(url)
        
        elif r.status_code == 404:
            raise AmberAPIError(f"Unable to reach desired API endpoint, please check the Site ID is correct. Site ID: {self.site_id}, Target URL: {url}") from None

        elif r.status_code == 403:
            logger.error("API key provided for Amber API does not have authorisation to access the Amber API. Please check the key is correct or create a new key.")
            while True:
                time.sleep(1)

        
        return r.json()

    def get_sites(self) -> List[Dict[str, Any]]:
        """Return all sites linked to your Amber account."""
        url = f"{self.base}/sites"
        response = self.send_request(url)
        if(response):
            return response
        else:
            raise AmberAPIError("Failed to retrieve sites from API.")
            
    def check_for_demand_tarrif(self) -> bool:
        """Returns True if the site selected has a demand tarrif, else False"""
        url = (f"{self.base}/sites/{self.site_id}/prices/current?next=0&previous={48}&resolution={30}")

        response = self.send_request(url)

        if(response, len(response) >= 2):
            for i in response:
                if 'tariffInformation' in i:
                    tarrif_info = i['tariffInformation']
                    if("demandWindow" in tarrif_info): # Check to see if the demand window key exists in the tarrif information, indicating the user is on a demand tarrif. 
                        return True
                
            return False
        else:
            raise AmberAPIError("Failed to check for demand tarrif.")

    def get_past_prices(self, previous_intervals: int, resolution: int) -> List[List[PriceForecast]]:
        """Return historic prices for a given site."""
        if(resolution != 30 and resolution != 5):
            if(self.errors):
                raise("Resolution must be 5 or 30 minutes not: "+str(resolution))

        url = (f"{self.base}/sites/{self.site_id}/prices/current?next=0&previous={previous_intervals}&resolution={resolution}")

        previous_general_prices = []
        previous_feed_in_price = []
        date_format = "%Y-%m-%dT%H:%M:%SZ"

        response = self.send_request(url)
            
        if(response and len(response) >= 2):
            for i in response:
                start = datetime.strptime(i["startTime"], date_format).replace(tzinfo=timezone.utc).astimezone(self.local_tz)
                end   = datetime.strptime(i["endTime"], date_format).replace(tzinfo=timezone.utc).astimezone(self.local_tz)

                if i["channelType"] == "general":
                    price = i["perKwh"] 
                    demand_window = self.demand_window_present(i)

                    interval = PriceForecast(price=price, start_time=start, end_time=end, demand_window=demand_window)
                    previous_general_prices.append(interval)

                elif i["channelType"] == "feedIn":
                    price = -i["perKwh"] 
                    interval = PriceForecast(price=price, start_time=start, end_time=end, demand_window=False)  
                    previous_feed_in_price.append(interval)

            return [previous_general_prices, previous_feed_in_price]
        
        else:
            raise AmberAPIError("Failed to get past price data.")
    
    def demand_window_present(self, interval: Dict[str, Any]) -> bool:
        demand_window = False
        if(self.demand_tarrif):
            try:
                demand_window = bool(interval['tariffInformation']['demandWindow'])
            except:
                    logger.warning(f"No demand window flag was found in api call but site is marked as having a demand tarrif. Interval Data '{interval}'")
        
        return demand_window
                
    def get_forecast(self, next_intervals: int, resolution: int, advanced_forecast: bool = False) -> List[List[PriceForecast]]:
        """Return 12 hours of prices from now for a given site."""
        if(resolution != 30 and resolution != 5):
            if(self.errors):
                raise("Resolution must be 5 or 30 minutes not: "+str(resolution))

        url = (f"{self.base}/sites/{self.site_id}/prices/current?next={next_intervals}&previous=0&resolution={resolution}")

        general_price_forecast = []
        feed_in_price_forecast = []
        date_format = "%Y-%m-%dT%H:%M:%SZ"

        response = self.send_request(url)

        if(response and len(response) >= 2):
            for i in response:
                start = datetime.strptime(i["startTime"], date_format).replace(tzinfo=timezone.utc).astimezone(self.local_tz)
                end   = datetime.strptime(i["endTime"], date_format).replace(tzinfo=timezone.utc).astimezone(self.local_tz)

                if i["channelType"] == "general":
                    if("advancedPrice" in i and advanced_forecast == True):
                        price = i["advancedPrice"]["predicted"]
                    else:
                        price = i["perKwh"]
                    demand_window = self.demand_window_present(i)

                    interval = PriceForecast(price=price, start_time=start, end_time=end, demand_window=demand_window)   
                    general_price_forecast.append(interval)

                elif i["channelType"] == "feedIn":
                    if("advancedPrice" in i and advanced_forecast == True):
                        price = -i["advancedPrice"]["predicted"]
                    else:
                        price = -i["perKwh"]   
                    interval = PriceForecast(price=price, start_time=start, end_time=end, demand_window=False) 
                    feed_in_price_forecast.append(interval)

            return [general_price_forecast, feed_in_price_forecast]

        else:
            raise AmberAPIError("Failed to get price forecast data")

    def get_forecast_duration_hours(self, forecast_data: List[PriceForecast]) -> float:
        """Return the forecast span in hours from the first interval start to the last interval end."""
        if not forecast_data:
            return 0.0

        start_time = forecast_data[0].start_time
        end_time = forecast_data[-1].end_time

        return (end_time - start_time).total_seconds() / 3600
    
    # Get the 5 min, 30 min and past prices and combine into a 5 minutely 'forecast' that extends past the 12 hr limit
    def get_extrapolated_forecast(self, hours: float, advanced_forecast: bool = False, sim_start: Optional[datetime] = None, sim_end: Optional[datetime] = None) -> List[Any]: 
        if sim_start is not None and sim_end is not None:
            timeline_seconds = max((sim_end - sim_start).total_seconds(), 300)
            N_5min = max(1, int(timeline_seconds // (5 * 60)))
            N_30min = max(1, math.ceil(N_5min / (30 // 5)))
            current_5min_slot = sim_start.replace(second=0, microsecond=0)
        else:
            # Fallback for legacy callers that only provide a duration.
            N_30min = max(1, math.ceil(hours / (30/60))) # Number of 30 min segments requested
            N_5min = max(1, math.ceil(hours / (5/60)))   # Number of 5 min segments requested
            current_time = datetime.now(self.local_tz if self.local_tz is not None else timezone.utc)
            current_5min_slot = current_time.replace(second=0, microsecond=0) - timedelta(minutes=current_time.minute % 5)

        amber_forecast_30min_intervals = N_30min    # Get the max 12hr forecast
        # Fill the rest of the sim with past prices, we should always receive 12 hrs worth of prices so get enough data to cover that.
        # Capped at 60 hrs of history (what a 72 hr horizon used); anything past that repeats the day before (see fill_from_points).
        amber_past_30min_intervals = min(max(N_30min - (60//30)*12, 0), (60//30)*60)
    
        # Get the 5 minutely price forecasts
        [general_price_forecast_5_min_data, feed_in_price_forecast_5_min_data] = self.get_forecast(next_intervals=60//5, resolution=5, advanced_forecast=advanced_forecast)

        # Get the 30 minutely forecast
        [general_price_forecast_30_min_data, feed_in_price_forecast_30_min_data] = self.get_forecast(next_intervals=amber_forecast_30min_intervals, resolution=30, advanced_forecast=advanced_forecast)

        # Getz the past prices to form the 2nd half of the 24hr forecast due to the 12hr limit on forecasts
        [past_general_30_min_data, past_feed_in_30_min_data] = self.get_past_prices(amber_past_30min_intervals, resolution=30)

        duration_5_min_forecast = round(self.get_forecast_duration_hours(general_price_forecast_5_min_data), 2)
        duration_30_min_forecast = round(self.get_forecast_duration_hours(general_price_forecast_30_min_data), 2)
        duration_30_min_past_data = round(self.get_forecast_duration_hours(past_general_30_min_data), 2)

        logger.debug(f"Amber data duration received: 5 Minute Forecast: {duration_5_min_forecast} hrs, 30 Minute Forecast: {duration_30_min_forecast} hrs, 30 Minute Past Data: {duration_30_min_past_data} hrs")
        
        if duration_30_min_forecast < 11.5: # We expect at least 12 hrs of forecast data
            logger.warning(
                f"Amber 30-minute forecast appears shorter than expected ({duration_30_min_forecast} hrs). "
                "Past-price projection will be aligned to the end of the available forecast to avoid gaps."
            )
        # Build a 5-minute forecast keyed by timestamps, then project onto an explicit
        # fixed-length 5-minute timeline so callers always receive exactly N_5min bins.
        general_points = {}
        feed_in_points = {}
        demand_window_points = {}

        def add_intervals(intervals, points, time_offset=timedelta(0), demand_points=None):
            # Add the intervals to the correct time slot in the points dict.
            for interval in intervals:
                start_time = normalise_time(interval.start_time) + time_offset
                end_time = normalise_time(interval.end_time) + time_offset

                interval_minutes = int((end_time - start_time).total_seconds() // 60)
                steps = max(interval_minutes // 5, 0)

                for step in range(steps):
                    t = start_time + timedelta(minutes=step * 5)
                    points[t] = round(interval.price)
                    if demand_points is not None and self.demand_tarrif:
                        demand_points[t] = bool(interval.demand_window)

        # Use shifted past data as future 'forecast'. 

        # Shift so projected past data begins where forecast data ends.
        # Aligning to latest past *end* truncates coverage when a long past
        # window (e.g. 36h) is requested for a longer horizon (e.g. 48h).
        # Whole days keep the time of day lined up. The past window (past hours long, ending now) lands just after the 12 hr forecast.
        past_hours = amber_past_30min_intervals * 30 / 60
        past_projection_offset = timedelta(days=max(1, math.ceil((past_hours + 12) / 24)))

        add_intervals(past_general_30_min_data, general_points, time_offset=past_projection_offset, demand_points=demand_window_points)
        add_intervals(past_feed_in_30_min_data, feed_in_points, time_offset=past_projection_offset)
        
        # Override past data forecast with amber forecast
        add_intervals(general_price_forecast_30_min_data, general_points, demand_points=demand_window_points)
        add_intervals(feed_in_price_forecast_30_min_data, feed_in_points)

        # Overwrite with native 5-minute data where available.
        for interval in general_price_forecast_5_min_data:
            point_time = normalise_time(interval.start_time)
            general_points[point_time] = round(interval.price)
            if(self.demand_tarrif):
                demand_window_points[point_time] = bool(interval.demand_window)
        for interval in feed_in_price_forecast_5_min_data:
            point_time = normalise_time(interval.start_time)
            feed_in_points[point_time] = round(interval.price)

        # Build fixed timeline anchored to the simulation start slot.
        ordered_times = [current_5min_slot + timedelta(minutes=5 * i) for i in range(N_5min)]

        def fill_from_points(points, times, default_value):
            # Normalise data to a fixed length and fill any missing slots with a
            # conservative default value. This ensures we never silently carry
            # forward stale prices across missing forecast gaps.
            
            if len(points) == 0:
                return [default_value for _ in times], len(times)

            missing_count = 0
            filled = []
            real = [] # Whether each filled value came from Amber data (directly or repeated from the day before)
            steps_per_day = 24 * 60 // 5

            for i, t in enumerate(times):
                if t in points:
                    filled.append(points[t])
                    real.append(True)
                elif i >= steps_per_day and real[i - steps_per_day]:
                    # Past this point Amber didn't return enough history to project, so repeat the day before
                    filled.append(filled[i - steps_per_day])
                    real.append(True)
                else:
                    filled.append(default_value)
                    real.append(False)
                    missing_count += 1

            return filled, missing_count
        
        default_general_price = 50
        default_feed_in_price = -10
        
        general_price_extrapolated_forecast, general_missing = fill_from_points(general_points, ordered_times, default_value=default_general_price)
        feed_in_price_extrapolated_forecast, feed_missing = fill_from_points(feed_in_points, ordered_times, default_value=default_feed_in_price)
        demand_window_extrapolated_forecast, demand_missing = fill_from_points(demand_window_points, ordered_times, default_value=True)

        if general_missing or feed_missing or (self.demand_tarrif and demand_missing):
            if(self.demand_tarrif):
                logger.warning(f"Amber extrapolated forecast required gap fill. Requested bins={N_5min}. Missing bin QTYs: (general={general_missing}, feed-in={feed_missing}, demand-window={demand_missing}).")
                logger.warning(f"Missing points were filled with default values (general={default_general_price} c/kWh, feed-in={default_feed_in_price} c/kWh, demand-window=True). This will impact MPC performance.")
            else:
                logger.warning(f"Amber extrapolated forecast required gap fill. Requested bins={N_5min}. Missing bin QTYs: (general={general_missing}, feed-in={feed_missing}).")
                logger.warning(f"Missing points were filled with default values (general={default_general_price} c/kWh, feed-in={default_feed_in_price} c/kWh). This will impact MPC performance.")

        # Return extended forecast with guaranteed length.
        return [general_price_extrapolated_forecast, feed_in_price_extrapolated_forecast, demand_window_extrapolated_forecast, ordered_times]


    def get_current_prices(self) -> List[Any]:
        url = (f"{self.base}/sites/{self.site_id}/prices/current")

        response = self.send_request(url)
        
        if(response and len(response) >= 2):
            for i in response:
                if(i["channelType"] == "general"):
                    general_price = i["perKwh"]
                    estimate = i['estimate']
                elif(i["channelType"] == "feedIn"):
                    feed_in_price = -i["perKwh"]
                    estimate = estimate or i['estimate']

            return [general_price, feed_in_price, estimate]
        else:
            raise AmberAPIError("Failed to get current price data from Amber API")
        
    def get_data(self, partial_update: bool = False, forecast_hrs: Optional[float] = None, sim_start: Optional[datetime] = None, sim_end: Optional[datetime] = None) -> price_data:
        [general_price, feed_in_price, estimate] = self.get_current_prices()
        
        if(self.data == None or partial_update == False):
            [general_price_forecast, feed_in_price_forecast] = self.get_forecast(next_intervals=24, resolution=30)
            # Fresh forecast returns PriceForecast objects -- extract .price
            general_max_price = max((pf.price for pf in general_price_forecast[:24]), default=0)
            feed_in_max_price = max((pf.price for pf in feed_in_price_forecast[:24]), default=0)
        else:
            general_price_forecast = self.data.general_extrapolated_forecast
            feed_in_price_forecast = self.data.feedIn_extrapolated_forecast
            # Extrapolated forecasts are plain numeric lists -- use values directly
            general_max_price = max(general_price_forecast[:24], default=0)
            feed_in_max_price = max(feed_in_price_forecast[:24], default=0)

        if(estimate and self.data != None): # if prices are an estimate, just pass the old not estimated prices through
            general_price = self.data.general_price
            feed_in_price = self.data.feedIn_price

        if((not estimate and forecast_hrs != None) or self.data == None):
            [general_extrapolated_forecast, feedIn_extrapolated_forecast, demand_window_extrapolated_forecast, extrapolated_timestamps] = self.get_extrapolated_forecast(
                hours=forecast_hrs,
                sim_start=sim_start,
                sim_end=sim_end,
            )
        else:
            general_extrapolated_forecast = self.data.general_extrapolated_forecast
            feedIn_extrapolated_forecast = self.data.feedIn_extrapolated_forecast
            demand_window_extrapolated_forecast = self.data.demand_window_extrapolated_forecast

        self.data = price_data(
            demand_tarrif_price=self.demand_tarrif_price,
            general_price=round(general_price),
            feedIn_price=round(feed_in_price),
            prices_estimated=estimate,
            general_max_forecast_price=round(general_max_price),
            feedIn_max_forecast_price=round(feed_in_max_price),
            general_extrapolated_forecast=general_extrapolated_forecast,
            feedIn_extrapolated_forecast=feedIn_extrapolated_forecast,
            demand_window_extrapolated_forecast=demand_window_extrapolated_forecast
            )
        return self.data
