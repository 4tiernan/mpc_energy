import numpy as np
import cvxpy as cp
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Any, List, Dict, Tuple, Optional
import time
from energy_controller import ControlMode
import logging
from mpc_logger import logger
import warnings
from External_Interfaces.amber_api import price_data
from ha_api import HomeAssistantAPI

import copy
import json
from plants.base_plant import BasePlant
from exceptions import MPCEnergyError, MQTTAuthenticationError, MQTTConnectionError
import paho.mqtt.client as mqtt
import const
import config_manager
import loads.optional_loads
import data_helpers

mqtt_conn_result = None
def on_connect(client, userdata, flags, rc, properties=None):
    global mqtt_conn_result
    mqtt_conn_result = rc

mqtt_client = mqtt.Client()
mqtt_client.on_connect = on_connect
mqtt_client.username_pw_set(config_manager.MQTT_USER, config_manager.MQTT_PASS) 

try:
    mqtt_client.connect(const.MQTT_HOST, const.MQTT_PORT)
    mqtt_client.loop_start()
    
    # Wait for the CONNACK response from the broker to verify credentials
    wait_start = time.time()
    while mqtt_conn_result is None and time.time() - wait_start < 5:
        time.sleep(0.1)
        
    if mqtt_conn_result is not None and mqtt_conn_result != 0:
        if mqtt_conn_result == 4:
            raise MQTTAuthenticationError("MQTT Authentication Error: Connection refused (bad username or password). Please check your MQTT credentials in the add-on configuration.")
        elif mqtt_conn_result == 5:
            raise MQTTAuthenticationError("MQTT Authentication Error: Connection refused (not authorized).")
        else:
            raise MQTTConnectionError(f"MQTT Connection Error: Broker refused connection with return code {mqtt_conn_result}.")
            
except Exception as e:
    if isinstance(e, MPCEnergyError):
        raise e
    # Catch connection errors (like DNS failure) and provide a helpful message
    raise MPCEnergyError(f"Failed to connect to the MQTT broker at '{const.MQTT_HOST}:{const.MQTT_PORT}'. "
                         f"Please ensure the Mosquitto broker is running and the hostname is correct. Error: {e}") from e

class MPC:
    def __init__(self, ha: HomeAssistantAPI, plant: BasePlant, local_tz: ZoneInfo, demand_tarrif: bool, retailer: str, optional_loads: List[loads.optional_loads.OptionalLoad], override_manager=None):
        self.plant = plant
        self.ha = ha
        self.local_tz = local_tz
        self.retailer = retailer
        self.optional_loads = optional_loads
        self.override_manager = override_manager
        self.plan_listener = None # Called with each new plan, while it's still held in the CVXPY variables

        self.power_threshold = const.POWER_THRESHOLD_KW # Tolerance when comparing power values (see const.py)

        self.update_limits()    # Update fixed limits (some are required for config)

        # ---------- Config ----------
        self.forecast_hrs = const.MPC_HORIZON_HOURS
        self.steps_per_price = 30 // 5  # = 6
        self.steps_per_hr = 60 // 5

        #self.N_5min = self.forecast_hrs * (60 // 5)

        self.load_inflation_percentage = const.LOAD_INFLATION_PERCENTAGE
        self.load_correction_ramp_hours = const.LOAD_CORRECTION_RAMP_HOURS
        self.load_correction_ratio_min = const.LOAD_CORRECTION_RATIO_MIN
        self.load_correction_ratio_max = const.LOAD_CORRECTION_RATIO_MAX
        self.load_correction_deadband_kw = const.LOAD_CORRECTION_DEADBAND_KW
        
        
        self.dt_5min = 5/60      # 5 minutes in hours

        # Reward and penalty settings
        self.discharge_efficiency = const.DISCHARGE_EFFICIENCY
        self.grid_import_penalty_cost = const.GRID_IMPORT_PENALTY_COST
        self.full_battery_reward = const.FULL_BATTERY_REWARD
        self.charge_maintain_reward = 0.01 / (self.forecast_hrs*self.steps_per_hr*self.battery_capacity) # $/kWh / interval reward for maintaining higher SOC throughout the day, currently equates to 1c total over the whole day
        self.demand_tarrif = demand_tarrif # True if the selected site has a demand tarrif applied
        self.current_effective_price = 0 # Set to zero until we run an optimisation and determine the current effective price based on the MPC plan and current conditions

        # User configured values
        self.battery_min_export_cost = config_manager.battery_discharge_cost/100  # $/kWh (Export will only occour ABOVE this value)
        logger.debug(f"Battery discharge cost set to: {self.battery_min_export_cost} $/kWh")
        if(self.battery_min_export_cost < 0 or self.battery_min_export_cost > 1):
            logger.warning(f"Battery discharge cost of {self.battery_min_export_cost} $/kWh seems very high or low, please ensure this value is correct to avoid unexpected behaviour.")

        # Forecast uncertainty tuning. These intentionally bias decisions toward near-term certainty.
        # Set to 0 to disable.
        self.buy_price_uncertainty_premium_per_hour = 1      # +%/hr applied to future buy prices
        self.sell_price_uncertainty_discount_per_hour = 1    # -%/hr applied to future sell prices
        self.max_price_uncertainty_adjustment = 30           # Cap the absolute buy/sell adjustment (+/-30%)

        if(self.retailer == "flow"):
            self.buy_price_uncertainty_premium_per_hour = -0.01      # +%/hr applied to future buy prices (testing a negative number to encourge buying as late as possible to rely less on load forecast)
            self.sell_price_uncertainty_discount_per_hour = 0.5 # Flow sell prices are known with certainty
            self.max_price_uncertainty_adjustment = 20           # Cap the absolute buy/sell adjustment (+/-30%)
            #self.charge_maintain_reward = 0 # Remove the charge maintain reward to prioritise immediate arbitrage with known prices, as there is no uncertainty discount on the sell price to encourage near-term sales.
        if(self.retailer == "generic"):
            self.buy_price_uncertainty_premium_per_hour = -0.01      # +%/hr applied to future buy prices (testing a negative number to encourge buying as late as possible to rely less on load forecast)
            self.sell_price_uncertainty_discount_per_hour = 0 # Flow sell prices are known with certainty
            self.max_price_uncertainty_adjustment = 1           # Cap the absolute buy/sell adjustment (+/-30%)
            logger.debug(f"{self.retailer} retailer detected: Disabling sell price uncertainty discount and charge maintain reward to prioritise immediate arbitrage with known prices.")

        logger.debug(f"Forecast uncertainty: Buy premium: {self.buy_price_uncertainty_premium_per_hour} %/hr, Sell discount: {self.sell_price_uncertainty_discount_per_hour} %/hr, Max adjustment: {self.max_price_uncertainty_adjustment} %")
        
        if(self.buy_price_uncertainty_premium_per_hour < -10 or self.buy_price_uncertainty_premium_per_hour > 100):
            logger.warning(f"Buy price uncertainty premium of {self.buy_price_uncertainty_premium_per_hour} %/hr seems very high or low, please ensure this value is correct to avoid unexpected behaviour.")
        if(self.sell_price_uncertainty_discount_per_hour < -10 or self.sell_price_uncertainty_discount_per_hour > 100):
            logger.warning(f"Sell price uncertainty discount of {self.sell_price_uncertainty_discount_per_hour} %/hr seems very high or low, please ensure this value is correct to avoid unexpected behaviour.")
        if(self.max_price_uncertainty_adjustment < -10 or self.max_price_uncertainty_adjustment > 100):
            logger.warning(f"Max price uncertainty adjustment of {self.max_price_uncertainty_adjustment} % seems very high or low, please ensure this value is correct to avoid unexpected behaviour.")

        # Profit Variables
        self.profit_remaining_today = 0
        self.profit_tomorrow = 0
        self.daily_profit_forecast = [] # [{"date": ISO date, "profit": $}] for each day of the plan, today first
        self.next_grid_interaction_kwh = 0.0
        self.excess_solar_kwh = [0.0, 0.0, 0.0] # Planned excess solar for today, tomorrow and the day after

        self.update_forecast_horizon()

        # Build the CVXPY optimisation template once and reuse it on each run.
        # This avoids repeated canonicalization overhead at every control interval.
        self.build_optimisation_template()

    def update_forecast_horizon(self) -> None:
        """Set the MPC horizon to run const.MPC_HORIZON_HOURS from the current 5 minute slot."""
        
        now = datetime.now(self.local_tz).replace(second=0, microsecond=0)

        sim_start = data_helpers.round_minutes(value=now, nearest_minute=5) # Round the sim start time to the nearest 5 minutes to ensure the time steps align with the forecast data
        #morning_cutoff = sim_start.replace(hour=6, minute=0)
        #horizon_end = morning_cutoff + timedelta(days=3)  # 3 mornings from now
        horizon_end = sim_start + timedelta(hours=const.MPC_HORIZON_HOURS)

        horizon_seconds = max((horizon_end - sim_start).total_seconds(), 300)
        self.sim_start = sim_start
        self.sim_end = horizon_end
        self.N_5min = max(1, int(horizon_seconds // (5 * 60)))
        self.forecast_hrs = self.N_5min * self.dt_5min

        # logger.debug(
        #     f"MPC forecast horizon set to {round(self.forecast_hrs, 2)} hrs "
        #     f"({self.N_5min}x5min) segments from {self.sim_start.strftime('%Y-%m-%d %H:%M %Z')} "
        #     f"to {self.sim_end.strftime('%Y-%m-%d %H:%M %Z')}"
        # )
             
    def update_limits(self) -> None:
        # Battery Settings
        self.battery_capacity = self.plant.rated_capacity  # kWh
        self.soc_min = self.plant.backup_buffer_kwh
        self.soc_max = self.battery_capacity
        
        self.solar_dc_max = self.plant.max_pv_power             # kW (DC limit for MPPTs)
        self.p_max_charge = self.plant.max_charge_power         # kW (Battery max charge rate)
        self.p_max_discharge = self.plant.max_discharge_power   # kW (Battery max discharge rate)
        self.inverter_p_max = self.plant.max_inverter_power     # kW (Inverter power limit)
        self.grid_import_limit = self.plant.max_import_power    # kW (Grid import limit)
        self.grid_export_limit = self.plant.max_export_power    # kW (Grid export limit)      

    # Update any values or forecasts required to run the sim
    def update_values(self, price_data: price_data, time_index: List[datetime], inject_real_values: bool = True) -> None:
        self.update_limits() # Update the limits in case the user has changed any config values that affect the limits since the last update
        
        current_soc = (self.plant.battery_soc_percent / 100)*self.soc_max
        self.soc_init = min(max(current_soc, self.soc_min), self.soc_max) #constrain the soc to within limits to stop solver from doing weird stuff

        # ---------- Historical Data ---------- 
        #self.historical_data = self.plant.historical_data(hours=6) # Get the last 6 hours of historical data (Primarily used for displaying historical data on plot)
        self.historical_data = self.plant.historical_data(hours=0.25)
        self.daily_profit = self.plant.daily_net_profit

        # ---------- Forecasts ----------
        # Load Forecast - already debiased from optional loads
        load_power_states = self.plant.forecast_load_power(
            forecast_hours_from_now=self.forecast_hrs,
            forecast_start_time=self.sim_start,
            forecast_end_time=self.sim_end
        )
        
        self.load_5min = [powerstate.avg_state*(1+self.load_inflation_percentage/100.0) for powerstate in load_power_states]
        
        # Solar Forecast
        self.solar_5min = self.plant.forecast_solar_power(
            forecast_hours_from_now=self.forecast_hrs,
            forecast_start_time=self.sim_start,
            forecast_end_time=self.sim_end,
        )

        # Inject the current real load and solar values into the sim
        if(inject_real_values):
            # Inject the avg of the last 5 minutes of solar and load power
            self.solar_5min[0] = (self.solar_5min[0] + (self.historical_data["solar_power"][-1] if self.historical_data["solar_power"] else self.solar_5min[0])) / 2 # Avgerage the last 5 minutes of solar with the forecast to make a more realistic value for the current timestep
            self.load_5min[0] = self.historical_data["load_power"][-1]
            debiased_kw = {} # Power taken out of the current load, by optional load name
            for load in self.optional_loads:
                try:  
                    if(load.debias_load):
                        opt_load_history = load.get_historical_power(hours=0.25)
                        # The last bin has only just started, so it has no readings yet and the house load above holds the last full bin's average. Use the same bin here.
                        recent = opt_load_history[-2:][0] if opt_load_history else None
                        opt_load_recent_avg = recent.avg_state if recent is not None and recent.avg_state is not None else 0.0
                        self.load_5min[0] = self.load_5min[0] - opt_load_recent_avg
                        debiased_kw[load.name] = opt_load_recent_avg
                except Exception as e:
                    logger.warning(f"Failed to debias optional load '{load.name}' from the load forecast. Error: {e}")
            
            if self.load_5min[0] < -const.NEGATIVE_LOAD_WARNING_KW:
                removed = ", ".join(f"'{name}' {kw:.2f} kW" for name, kw in debiased_kw.items() if kw > 0)
                logger.warning(
                    f"The current house load is {self.load_5min[0]:.2f} kW after taking out optional loads ({removed or 'none'}), so 0 kW is used instead. "
                    "If this keeps happening, check the power entity unit of those loads, and that Debias Load is only on if the house load includes them."
                )
            self.load_5min[0] = max(self.load_5min[0], 0.0)

            # Apply near-term correction to load forecast based on current actual-vs-forecast mismatch.
            # This scales early intervals by the current ratio and linearly ramps back to 100% forecast.
            #self.load_5min = self.apply_load_mismatch_ramp(self.load_5min)
        
        if(max(self.load_5min) > self.grid_import_limit or min(self.load_5min) < 0):
            logger.warning(f"Some load values fall outside of limits, Max Load: {max(self.load_5min)}, Min Load: {min(self.load_5min)}. Clipping to ensure solver feasability, please report this if it occours frequently.")

        self.load_5min = [min(max(load, 0.0), self.grid_import_limit)  for load in self.load_5min] # Don't allow negative load or solar or load greater than import limit
        self.solar_5min = [max(solar, 0.0) for solar in self.solar_5min]
        
        # Amber Forecast (forecast hrs is set in main.py in the get_data call)
        self.demand_tarrif_price = price_data.demand_tarrif_price if price_data.demand_tarrif_price is not None else 0.0
        general_price_forecast = price_data.general_extrapolated_forecast[:int(self.N_5min)]
        feed_in_price_forecast = price_data.feedIn_extrapolated_forecast[:int(self.N_5min)]
        self.demand_window_forecast = np.array(price_data.demand_window_extrapolated_forecast[:int(self.N_5min)], dtype=float)

        # Convert to $/kWh
        self.prices_buy = np.array(general_price_forecast) / 100      # buy price in $ from cents
        self.prices_sell  = np.array(feed_in_price_forecast) / 100      # sell price in $ from cents

        buy_prices_adjusted = 0
        for i in range(len(self.prices_buy)):
            if self.prices_buy[i] < self.prices_sell[i]:
                if(buy_prices_adjusted == 0): # Only log the first time this happens to avoid spamming the logs
                    logger.warning(f"Buy price is below sell price at index {i}, time: {(self.sim_start + timedelta(minutes=5*i)).isoformat()}. Buy price: {self.prices_buy[i]:.4f} $/kWh, Sell price: {self.prices_sell[i]:.4f} $/kWh. This may indicate an issue with the price forecast data. Increasing buy price to be 10c above sell price.")
                    buy_prices_adjusted = 1
                elif(buy_prices_adjusted == 1):
                    logger.warning("More prices found where buy price is below sell price, adjusting without logging to avoid spamming the logs.")
                    buy_prices_adjusted = 2
                
                self.prices_buy[i] = self.prices_sell[i] + 0.10 # Add a small premium to ensure buy price is above sell price to avoid weird solver behaviour.

        # Build uncertainty-adjusted prices so near-term intervals are valued more than
        # far-future forecast intervals (which are less reliable).
        hours_from_now = np.arange(int(self.N_5min)) * self.dt_5min
        max_uncertainty_adjustment = abs(self.max_price_uncertainty_adjustment)
        buy_price_uncertainty_factor = 1 + (hours_from_now * (self.buy_price_uncertainty_premium_per_hour/100))
        if(self.buy_price_uncertainty_premium_per_hour >= 0):
            buy_price_uncertainty_factor = np.minimum(
                buy_price_uncertainty_factor,
                1 + (max_uncertainty_adjustment/100),
            )
        else:
            buy_price_uncertainty_factor = np.maximum(
                buy_price_uncertainty_factor,
                1 - (max_uncertainty_adjustment/100),
            )

        sell_price_uncertainty_factor = 1 - (hours_from_now * (self.sell_price_uncertainty_discount_per_hour/100))
        if(self.sell_price_uncertainty_discount_per_hour >= 0):
            sell_price_uncertainty_factor = np.maximum(
                sell_price_uncertainty_factor,
                1 - (max_uncertainty_adjustment/100),
            )
        else:
            sell_price_uncertainty_factor = np.minimum(
                sell_price_uncertainty_factor,
                1 + (max_uncertainty_adjustment/100),
            )

        self.effective_prices_buy = np.multiply(self.prices_buy, buy_price_uncertainty_factor)
        self.effective_prices_sell = np.multiply(self.prices_sell, sell_price_uncertainty_factor)

        self.effective_prices_sell = self.effective_prices_sell + 0.00001 # Increase prices slightly to allow for export at slight benefit

        #self.prices_buy[0:5] = 0.03 #Testing
        #self.prices_sell[0:5] = 0.01
        #self.soc_init = 0.95*self.soc_max

    def apply_load_mismatch_ramp(self, load_forecast: List[float]) -> List[float]:
        """
        Scale forecast by current actual-vs-forecast ratio, then ramp back to 100% forecast over
        load_correction_ramp_hours.
        """
        if(load_forecast is None or len(load_forecast) == 0):
            return load_forecast

        # If we don't have at least one future point to blend against, just return as-is.
        if(len(load_forecast) == 1):
            return load_forecast

        actual_now = load_forecast[0]  # index 0 is already replaced with current measured load
        forecast_now = load_forecast[1]  # next interval is used as baseline for "forecasted now"
        if(forecast_now <= 0):
            return load_forecast

        if(abs(actual_now - forecast_now) < self.load_correction_deadband_kw):
            return load_forecast

        ratio = actual_now / forecast_now
        ratio = min(max(ratio, self.load_correction_ratio_min), self.load_correction_ratio_max)

        ramp_steps = max(1, int(round(self.load_correction_ramp_hours * self.steps_per_hr)))
        adjusted_forecast = list(load_forecast)

        for i in range(1, len(adjusted_forecast)):
            w = min(i / ramp_steps, 1.0)  # 0 -> ratio, 1 -> no correction
            factor = ratio * (1 - w) + w
            adjusted_forecast[i] = adjusted_forecast[i] * factor

        return adjusted_forecast
   
    def build_optimisation_template(self) -> None:
        n = int(self.N_5min)

        # Variables
        self.p_charge = cp.Variable(n, nonneg=True)
        self.p_discharge = cp.Variable(n, nonneg=True)
        self.soc = cp.Variable(n + 1)
        self.solar_used = cp.Variable(n, nonneg=True)
        self.solar_curtail = cp.Variable(n, nonneg=True)
        self.grid_import = cp.Variable(n, nonneg=True)
        self.grid_export = cp.Variable(n, nonneg=True)
        self.peak_demand = cp.Variable(nonneg=True)
        self.inverter_power = cp.Variable(n)

        # Parameters (updated every run)
        self.soc_init_param = cp.Parameter(nonneg=True, name="soc_init")
        self.solar_forecast_param = cp.Parameter(n, nonneg=True, name="solar_forecast")
        self.load_forecast_param = cp.Parameter(n, nonneg=True, name="load_forecast")
        self.price_buy_param = cp.Parameter(n, name="price_buy")
        self.price_sell_param = cp.Parameter(n, name="price_sell")
        self.demand_mask_param = cp.Parameter(n, nonneg=True, name="demand_mask")
        self.solar_eod_reward_mask_param = cp.Parameter(n, nonneg=True, name="solar_eod_reward_mask")        

        self.grid_import_limit_param = cp.Parameter(nonneg=True, name="grid_import_limit")
        self.grid_export_limit_param = cp.Parameter(nonneg=True, name="grid_export_limit")
        self.p_max_charge_param = cp.Parameter(nonneg=True, name="p_max_charge")
        self.p_max_discharge_param = cp.Parameter(nonneg=True, name="p_max_discharge")
        self.inverter_p_max_param = cp.Parameter(nonneg=True, name="inverter_p_max")
        self.solar_dc_max_param = cp.Parameter(nonneg=True, name="solar_dc_max")
        self.soc_min_param = cp.Parameter(nonneg=True, name="soc_min")
        self.soc_max_param = cp.Parameter(nonneg=True, name="soc_max")
        self.demand_peak_price_param = cp.Parameter(nonneg=True, name="demand_peak_price")

        # Vectorized constraints
        constraints = [
            self.soc[0] == self.soc_init_param,
            self.soc[1:] == self.soc[:-1] + self.dt_5min * self.discharge_efficiency * self.p_charge - self.dt_5min / self.discharge_efficiency * self.p_discharge,
            self.soc[1:] >= self.soc_min_param,
            self.soc[1:] <= self.soc_max_param,
            self.p_charge <= self.p_max_charge_param,
            self.p_discharge <= self.p_max_discharge_param,
            self.solar_used <= self.solar_forecast_param,
            self.solar_used <= self.solar_dc_max_param,
            self.solar_used + self.solar_curtail == self.solar_forecast_param,
            self.solar_used + self.p_discharge == self.p_charge + self.inverter_power,
            self.grid_import <= self.grid_import_limit_param,
            self.grid_export <= self.grid_export_limit_param,
            self.inverter_power <= self.inverter_p_max_param,
            self.inverter_power >= -self.inverter_p_max_param,
            self.peak_demand >= cp.multiply(self.demand_mask_param, self.grid_import)
        ]
        

        objective_list = [
            cp.multiply(self.grid_import, self.price_buy_param) * self.dt_5min
            - cp.multiply(self.grid_export, self.price_sell_param) * self.dt_5min
            + cp.multiply(self.grid_import, self.grid_import_penalty_cost) * self.dt_5min
            + cp.multiply(self.battery_min_export_cost, self.p_discharge) * self.dt_5min
            - cp.multiply(self.charge_maintain_reward, self.soc[0:-1])
            - cp.multiply(self.full_battery_reward, cp.multiply(self.solar_eod_reward_mask_param, self.soc[0:-1]))
        ]

        total_load = self.load_forecast_param
        self.optional_load_power = {} # Planned power variable of each optional load, by name
        mpc_instace = self
        for load in self.optional_loads:
            try:
                l_constraints, l_objective_term, l_p_var = load.build_cvxpy(mpc_instace)
                constraints += l_constraints
                objective_list.append(l_objective_term)
                total_load += l_p_var
                self.optional_load_power[load.name] = l_p_var
            except Exception as e:
                logger.warning(f"Failed to build CVXPY expressions for optional load '{load.name}'. Error: {e}")


        # Add the main power balance constraint after considering all the optional loads. 
        constraints += [
            self.grid_import + self.inverter_power == total_load + self.grid_export,
        ]


        self.objective_expression = (
            sum(cp.sum(item) for item in objective_list)
            + self.peak_demand * self.demand_peak_price_param # not summed as it's a single peak charge
        )

        self.prob = cp.Problem(cp.Minimize(self.objective_expression), constraints)

        self._build_on_off_problem()

    def _build_on_off_problem(self) -> None:
        """
        Build a shorter copy of the problem to choose when to run the loads that can only be on or off (e.g. a hot water element).
        On/off decisions take much longer to solve than the rest of the plan, so it only covers the first const.ON_OFF_PLAN_HOURS
        and has to end with as much stored energy as the full plan has by then.
        """
        self.on_off_problem = None
        loads = [load for load in self.optional_loads if load.name in self.optional_load_power and getattr(load, "plans_on_off", False)]
        if not loads:
            return
        try:
            short = copy.copy(self)
            short.N_5min = min(int(const.ON_OFF_PLAN_HOURS * self.steps_per_hr), int(self.N_5min))
            short.optional_loads = [copy.copy(load) for load in loads]
            for load in short.optional_loads:
                load.plans_on_off = False # The copies are built like any other load, then made on/off below
            short.build_optimisation_template()

            constraints, cost = [], 0
            for load in short.optional_loads:
                load_constraints, load_cost = load.build_on_off(short)
                constraints += load_constraints
                cost += load_cost

            # Any shortfall in the stored energy at the end costs far more than electricity
            short.end_levels = [(short.soc, self.soc)] + [(getattr(copied, load.level_variable), getattr(load, load.level_variable)) for copied, load in zip(short.optional_loads, loads)]
            short.end_level_param = cp.Parameter(len(short.end_levels), name="end_level")
            short.later_peak_param = cp.Parameter(nonneg=True, name="later_peak") # Peak demand the full plan has after this problem ends
            end_short = cp.Variable(len(short.end_levels), nonneg=True)
            constraints += [level[-1] + end_short[i] >= short.end_level_param[i] for i, (level, _) in enumerate(short.end_levels)]
            constraints += [short.peak_demand >= short.later_peak_param]
            short.prob = cp.Problem(cp.Minimize(short.objective_expression + cost + 5.0 * cp.sum(end_short)), short.prob.constraints + constraints)
            short.on_off_pairs = list(zip(short.optional_loads, loads))
            self.on_off_problem = short
        except Exception as e:
            logger.warning(f"Failed to build the on/off planning for {', '.join(load.name for load in loads)}, using their average power instead. Error: {e}")

    def _update_on_off_problem(self, short) -> None:
        """Copy the full plan's values into the shorter on/off problem."""
        steps = int(short.N_5min)
        def copy_parameters(source, target):
            for name, parameter in vars(target).items():
                original = getattr(source, name, None)
                if isinstance(parameter, cp.Parameter) and isinstance(original, cp.Parameter):
                    parameter.value = original.value if parameter.ndim == 0 else original.value[:parameter.size]

        copy_parameters(self, short)
        for copied, load in short.on_off_pairs:
            copy_parameters(load, copied)
        # Other optional loads (e.g. an EV) keep their planned power here. They can still move when the full plan is solved again.
        on_off_names = [load.name for _, load in short.on_off_pairs]
        other_power = sum((power.value for name, power in self.optional_load_power.items() if name not in on_off_names), np.zeros(int(self.N_5min)))
        short.load_forecast_param.value = np.maximum(self.load_forecast_param.value + other_power, 0.0)[:steps]
        short.end_level_param.value = np.array([level.value[steps] for _, level in short.end_levels])
        later_import = (self.grid_import.value * self.demand_mask_param.value)[steps:]
        short.later_peak_param.value = max(float(np.max(later_import, initial=0.0)), 0.0)

    def _solve_problem(self, verbose: bool = False) -> None:
        """Solve with the current parameter values. CLARABEL is faster than ECOS on this problem and handles the EV's target
        penalties accurately. Anything it can't solve accurately is retried with HiGHS, to avoid using an unstable plan."""
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message="Solution may be inaccurate") # Handled below
                self.prob.solve(solver=cp.CLARABEL, verbose=verbose)
            problem = self.prob.status
        except cp.SolverError as e:
            problem = f"an error ({e})"

        if problem not in ("optimal", "infeasible", "unbounded"):
            logger.warning(f"CLARABEL returned {problem}; retrying with HiGHS.")
            self.prob.solve(solver=cp.HIGHS, verbose=verbose)

    def _plan_on_off_loads(self) -> None:
        """
        Choose when to run the loads that can only be on or off, then plan everything else around those runs. Call this after the plan
        has been solved, which is kept if a schedule can't be found.
        """
        short = self.on_off_problem
        if short is None or not all(load.plan_valid for _, load in short.on_off_pairs):
            return
        start = time.time()
        try:
            self._update_on_off_problem(short)
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message="Solution may be inaccurate") # The best schedule found by the time limit is usable
                # Within 1c of the best. Not relative, as large penalties (e.g. a very cold tank) would make it far too loose.
                short.prob.solve(solver=cp.HIGHS, time_limit=const.ON_OFF_TIME_LIMIT_SECONDS, mip_abs_gap=0.01, mip_rel_gap=0.0)
            if short.prob.status not in ("optimal", "optimal_inaccurate", "user_limit"):
                raise RuntimeError(f"solver status: {short.prob.status}")
            for copied, load in short.on_off_pairs:
                load.fix_schedule(copied.on_off_schedule())
            solve_time = time.time() - start
            self._solve_problem()
            if self.prob.status != "optimal":
                raise RuntimeError(f"solver status with the schedule: {self.prob.status}")
            logger.debug(f"Planned on/off loads in {solve_time:.2f} seconds ({short.prob.status}), and everything else around them in {time.time() - start - solve_time:.2f} seconds.")
        except Exception as e:
            logger.warning(f"Couldn't plan on/off runs for {', '.join(load.name for _, load in short.on_off_pairs)}, using their average power instead. Error: {e}")
            for _, load in short.on_off_pairs:
                load.release_schedule()
            self._solve_problem()

    def run_optimisation(self, price_data: price_data, is_fallback: bool = False) -> List[Any]:
        start_optimisation = time.time()

        now = datetime.now(self.local_tz).replace(second=0, microsecond=0)
        minute = (now.minute // 5) * 5
        now = now.replace(minute=minute)
        time_index = [now + timedelta(minutes=5 * i) for i in range(int(self.N_5min))]

        self.update_values(price_data, time_index)
        load_notices = {} # Why a load is left out of or limited in this plan, by name, for the dashboard
        for load in self.optional_loads:
            try:
                load.update_mpc_values(self, time_index)
                notice = load.plan_notice()
                if notice:
                    load_notices[load.name] = notice
            except Exception as e:
                load_notices[load.name] = {"label": "Unavailable", "message": f"{load.name} is unavailable, so it's left out of the plan. {e}"}
                logger.warning(f"Failed to update optional load '{load.name}'s values for MPC. Error: {e}. Disabling this load for current MPC run.")
                load.disable_load(self)

        #logger.error("Messing with prices!!")
        #self.prices_sell[180:] = 0.02 # Allow testing of various pricings
        #self.prices_buy[180:] = 0.05 

        #self.prices_sell[10:65] = 0.0 # Allow testing of various pricings
        #self.prices_buy[10:65] = 0.04
        
        #self.soc_init = self.soc_min
        #self.prices_sell[100:120] = 10 # Allow testing of various pricings
        #self.prices_buy[100:120] = 11

        # Find end of TODAY's solar window (ignore tomorrow's solar)
        # Solar day = first time solar drops to ~0 after having been >0
        today_solar_end_index = None
        tomorrow_solar_end_index = None

        def SolarEODIndexValid(idx):  # Returns true if the solar eod falls between 2pm - 9pm
            t = time_index[idx].time()
            return (14, 0) <= (t.hour, t.minute) <= (21, 0)

        today_date = now.date()
        tomorrow_date = (now + timedelta(days=1)).date()
        # Run backwards from the end of the list to find the last index where solar is significent today.
        for idx in range(int(self.N_5min)-1, -1, -1): 
            if self.solar_5min[idx] > self.load_5min[idx]+ self.power_threshold:      
                if(today_solar_end_index == None and time_index[idx].date() == today_date and SolarEODIndexValid(idx)):
                    today_solar_end_index = idx
                    logger.debug(f"Solar Day today ends at index: {today_solar_end_index}, time: {time_index[today_solar_end_index]}")

                elif(tomorrow_solar_end_index == None and time_index[idx].date() == tomorrow_date and SolarEODIndexValid(idx)):
                    tomorrow_solar_end_index = idx
                    logger.debug(f"Solar Day tomorrow ends at index: {tomorrow_solar_end_index}, time: {time_index[tomorrow_solar_end_index]}")

        # Set parameter values for this optimisation run.
        self.soc_init_param.value = float(self.soc_init)
        solar_forecast_arr = np.array(self.solar_5min, dtype=float)
        load_forecast_arr = np.array(self.load_5min, dtype=float)
        price_buy_arr = np.array(self.effective_prices_buy, dtype=float)
        price_sell_arr = np.array(self.effective_prices_sell, dtype=float)
        if not (len(solar_forecast_arr) == len(load_forecast_arr) == len(price_buy_arr) == len(price_sell_arr) == int(self.N_5min)):
            raise RuntimeError(
                f"Forecast lengths must all equal N_5min ({int(self.N_5min)}), got "
                f"solar={len(solar_forecast_arr)}, load={len(load_forecast_arr)}, "
                f"buy={len(price_buy_arr)}, sell={len(price_sell_arr)}"
            )

        self.solar_forecast_param.value = solar_forecast_arr
        self.load_forecast_param.value = load_forecast_arr
        self.price_buy_param.value = price_buy_arr
        self.price_sell_param.value = price_sell_arr
        self.grid_import_limit_param.value = float(self.grid_import_limit)
        self.grid_export_limit_param.value = float(self.grid_export_limit)
        self.p_max_charge_param.value = float(self.p_max_charge)
        self.p_max_discharge_param.value = float(self.p_max_discharge)
        self.inverter_p_max_param.value = float(self.inverter_p_max)
        self.solar_dc_max_param.value = float(self.solar_dc_max)
        self.soc_min_param.value = float(self.soc_min)
        self.soc_max_param.value = float(self.soc_max)      

        demand_mask = np.array((self.demand_window_forecast > 0).astype(float), dtype=float)
        if len(demand_mask) != int(self.N_5min):
            raise RuntimeError(f"Demand mask length ({len(demand_mask)}) must equal N_5min ({int(self.N_5min)})")
        self.demand_mask_param.value = demand_mask
        self.demand_peak_price_param.value = float(self.demand_tarrif_price) if self.demand_tarrif else 0.0

        solar_eod_reward_mask = np.zeros(int(self.N_5min), dtype=float)

        if today_solar_end_index is not None and today_solar_end_index > 0:
            solar_eod_reward_mask[today_solar_end_index] = 1.0 # Encorage the battery to be full by the end of the solar day today

        if tomorrow_solar_end_index is not None and tomorrow_solar_end_index > 0:
            solar_eod_reward_mask[tomorrow_solar_end_index] = 1.0 # Encorage the battery to be full by the end of the solar day tomorrow

        self.solar_eod_reward_mask_param.value = solar_eod_reward_mask # Put the mask into the assigned parameter

        # ---------- Solve ----------
        self._solve_problem()
        if self.prob.status in ("optimal", "optimal_inaccurate"):
            self._plan_on_off_loads()

        # Don't continue if the solver failed
        if self.prob.status not in ("optimal", "optimal_inaccurate"):
            # Log parameter state to help debug infeasibility
            logger.error(f"MPC solve failed with status: {self.prob.status}. Dumping parameters...")
            logger.error(f"  soc_init: {self.soc_init_param.value:.4f}")
            logger.error(f"  soc_min: {self.soc_min_param.value:.4f}")
            logger.error(f"  soc_max: {self.soc_max_param.value:.4f}")
            logger.error(f"  grid_import_limit: {self.grid_import_limit_param.value}")
            logger.error(f"  p_max_charge: {self.p_max_charge_param.value}")
            logger.error(f"  p_max_discharge: {self.p_max_discharge_param.value}")
            
            for load in self.optional_loads:
                if hasattr(load, 'soc_init_param') and load.soc_init_param.value is not None:
                    logger.error(f"  Optional Load '{load.name}':")
                    logger.error(f"    soc_init: {load.soc_init_param.value:.4f}")
                    if hasattr(load, 'soc_min_required_param') and load.soc_min_required_param.value is not None:
                        logger.error(f"    soc_min_req[0]: {load.soc_min_required_param.value[0]:.4f}")
                    if hasattr(load, 'p_max_param') and load.p_max_param.value is not None:
                        logger.error(f"    p_max_param[0]: {load.p_max_param.value[0]:.4f}")
            
            logger.error("Solver failed, dumping first 10 values of key parameters for debugging:")
            for i in range(min(10, int(self.N_5min))):
                logger.error(
                    f"  Index {i}: solar={self.solar_forecast_param.value[i]:.2f}, "
                    f"load={self.load_forecast_param.value[i]:.2f}, "
                    f"price_buy={self.price_buy_param.value[i]:.4f}, "
                    f"price_sell={self.price_sell_param.value[i]:.4f}, "
                    f"demand_mask={self.demand_mask_param.value[i]}, "
                    f"solar_eod_reward_mask={self.solar_eod_reward_mask_param.value[i]}"
                )
            
            # Fall back to model without optional loads as they are more likely to cause infeasibility.
            if self.optional_loads and not is_fallback:
                logger.warning(f"MPC solve failed with status {self.prob.status}. Retrying without optional loads as a fallback.")
                original_loads = self.optional_loads
                self.optional_loads = []
                # Rebuild the problem template without optional load variables and constraints
                self.build_optimisation_template()
                try:
                    return self.run_optimisation(price_data, is_fallback=True)
                finally:
                    # Restore optional loads and rebuild template for the next scheduled interval
                    self.optional_loads = original_loads
                    self.build_optimisation_template()

            
            logger.info("Running Solver again in verbose mode to get more details on the failure...")
            self._solve_problem(verbose=True)
            
            raise RuntimeError(f"MPC solve failed: {self.prob.status}")
        
        else: # Sim successfull 
            # ---------- Results ----------
            battery_power = (self.p_discharge.value - self.p_charge.value).tolist()

            grid_import = self.grid_import.value.tolist()
            grid_export = self.grid_export.value.tolist()
            simultaneous = [i for i in range(len(grid_import)) if grid_import[i] > self.power_threshold and grid_export[i] > self.power_threshold]
            if simultaneous: # One error for the whole plan, not one for each timestep
                i = max(simultaneous, key=lambda idx: min(grid_import[idx], grid_export[idx]))
                logger.error(f"Simultaneous import and export detected in {len(simultaneous)} timesteps from {time_index[simultaneous[0]].isoformat()} to {time_index[simultaneous[-1]].isoformat()}, worst at {time_index[i].isoformat()} (import: {grid_import[i]:.2f} kW, export: {grid_export[i]:.2f} kW). This may indicate a problem with the solver or model formulation or buy price is below sell price.")

            grid_net = (self.grid_import.value - self.grid_export.value).tolist()
            self.next_grid_interaction_kwh = self.calculate_next_grid_interaction_kwh(grid_net)
            #hours = np.arange(int(self.N_5min)) * self.dt_5min

            grid_kwh_import_per_interval = self.grid_import.value / self.steps_per_hr 
            grid_kwh_export_per_interval = self.grid_export.value / self.steps_per_hr 

            # Per-interval profit ($)
            interval_profit = (
                grid_kwh_export_per_interval * self.prices_sell
                - grid_kwh_import_per_interval * self.prices_buy
            )

            today = now.date()

            # Profit per day for every day the horizon fully covers (today counts from now)
            daily_profit = {}
            for t, ts in enumerate(time_index):
                daily_profit[ts.date()] = daily_profit.get(ts.date(), 0.0) + float(interval_profit[t])
            horizon_end_date = (time_index[-1] + timedelta(minutes=5)).date() if len(time_index) else today
            daily_profit_forecast = [
                {"date": day.isoformat(), "profit": round(profit, 2)}
                for day, profit in sorted(daily_profit.items())
                if day == today or day < horizon_end_date # Leave out the last day if the horizon only covers part of it
            ]

            self.daily_profit_forecast = daily_profit_forecast
            forecast_profit_today = daily_profit.get(today, 0.0)
            forecast_profit_tomorrow = daily_profit.get(today + timedelta(days=1), 0.0)

            try:
                self.excess_solar_kwh = self.calculate_excess_solar_kwh(time_index, now)
            except Exception as e:
                logger.warning(f"Couldn't work out the excess solar kWh. Error: {e}")

            # Round all the mpc data to 2 dp
            battery_power = [round(x, 2) for x in battery_power]
            battery_soc = [round(x, 2) for x in self.soc.value.tolist()]
            grid_net = [round(x, 2) for x in grid_net]
            inverter_power = [round(x, 2) for x in self.inverter_power.value.tolist()]
            solar_forecast_power = [round(x, 2) for x in self.solar_5min]
            solar_used_power = [round(x, 2) for x in self.solar_used.value.tolist()]

            load_power = [round(load, 2) for load in self.load_5min]
            
            optional_loads_results = {}
            for load in self.optional_loads:
                try:
                    res = load.get_results(self.dt_5min)
                    if "raw_power" in res:
                        # Aggregating power for the total site load forecast, using the raw load power that hasn't been clipped
                        load_power = [round(lp + p, 2) for lp, p in zip(load_power, res["raw_power"])]
                    else:
                        logger.error(f"Optional load '{load.name}' did not return 'raw_power' in results, cannot include in total load forecast. Results returned: {res}")
                    optional_loads_results[load.name] = res
                except Exception as e:
                    logger.warning(f"Failed to get results from optional load '{load.name}'. Error: {e}")

            self.profit_remaining_today = round(float(forecast_profit_today), 2)
            self.profit_tomorrow = round(float(forecast_profit_tomorrow), 2)

            # store it in shared dict
            output = {
                "historical_data_length": 0,
                "time_index": [time_idx.isoformat() for time_idx in time_index],
                "battery_power": battery_power,
                "soc": battery_soc,
                "grid_net": grid_net,
                "demand_tarrif": self.demand_tarrif,
                "prices_buy": self.prices_buy.tolist(),
                "prices_sell": self.prices_sell.tolist(),
                "effective_prices_buy": self.effective_prices_buy.tolist(),
                "effective_prices_sell": self.effective_prices_sell.tolist(),
                "profit_already_today": float(self.daily_profit),
                "import_cost_today": float(self.plant.daily_import_cost),
                "export_profit_today": float(self.plant.daily_export_profit),
                "profit_remaining_today": self.profit_remaining_today,
                "profit_tomorrow": self.profit_tomorrow,
                "daily_profit_forecast": daily_profit_forecast,
                "inverter_power": inverter_power,
                "solar_forecast": solar_forecast_power,
                "solar_used": solar_used_power,
                "load_power": load_power,
                "soc_min": self.soc_min,
                "soc_max": self.soc_max,
                "optional_loads": optional_loads_results,
                "optional_load_notices": load_notices,
            }
            output = self.convert_to_python(output) # Ensure all arrays and data is in the plain python format, ie no numpy
            output.update(self.get_runtime_status())
            plan_modes = self.determine_plan_modes(output) # Determine the control mode for each time period
            output.update({"plan_modes": plan_modes}) # Add the control modes to the output to be plotted

            if(self.demand_tarrif):
                output.update({
                    "demand_window_forecast": self.demand_window_forecast.tolist(),
                    "peak_demand": float(self.peak_demand.value),
                })

            # Add the historical data to the mpc plan
            plotted_output={}
            '''
            plotted_output = {
                "historical_data_length": len(self.historical_data["time_index"]),
                "time_index": self.historical_data["time_index"] + output["time_index"], 
                "battery_power": self.historical_data["battery_power"] + output["battery_power"],
                "soc": self.historical_data["soc"] + output["soc"],
                "grid_net": self.historical_data["grid_power"] + output["grid_net"],
                "prices_buy": self.historical_data["prices_buy"] + output["prices_buy"],
                "prices_sell": self.historical_data["prices_sell"] + output["prices_sell"],
                "profit_today": float(profit_today),
                "profit_tomorrow": float(profit_tomorrow),
                "inverter_power": self.historical_data["inverter_power"] + output["inverter_power"],
                "solar_forecast": self.historical_data["solar_power"] + output["solar_forecast"],
                "solar_used": self.historical_data["solar_power"] + output["solar_used"],
                "load_power": self.historical_data["load_power"] + output["load_power"],
                "soc_min": self.soc_min,
                "soc_max": self.soc_max,
                "plan_modes": self.historical_data["plan_modes"] + output["plan_modes"],
            }            
            mqtt_client.publish("home/mpc/output", json.dumps(plotted_output), retain=True)'''

            mqtt_client.publish("home/mpc/output", json.dumps(output), retain=True)
        
            logger.info(f"Solver took {round(time.time()-start_optimisation,2)} seconds to get data, build and solve. The selected mode is: {output['plan_modes'][0]}")

            if self.plan_listener is not None:
                self.plan_listener(output)

            # Must be last, as it solves again and overwrites the plan held in the CVXPY variables.
            self.current_effective_price = self.calculate_effective_price(output)

            return [output, plotted_output]

    def get_runtime_status(self) -> Dict[str, Any]:
        if self.override_manager is None:
            current_mode = getattr(self.plant, "working_mode", None) or "Initialising"
            return {
                "operating_mode": current_mode,
                "manual_override": False,
                "override_mode": None,
                "override_remaining_seconds": 0,
            }

        state = getattr(self.override_manager, "state", {}) or {}
        active = bool(state.get("active"))
        expiry = state.get("expiry_timestamp") or 0
        remaining = max(0.0, expiry - time.time()) if active and expiry else 0.0

        if active:
            current_mode = state.get("mode") or getattr(self.plant, "working_mode", None) or "Initialising"
        else:
            current_mode = getattr(self.plant, "working_mode", None) or "Initialising"

        return {
            "operating_mode": current_mode,
            "manual_override": active,
            "override_mode": state.get("mode") if active else None,
            "override_remaining_seconds": round(remaining, 1),
        }

    def convert_to_python(self, obj: Any) -> Any: # Convert all np objects to python objects
        if isinstance(obj, np.ndarray):
            return obj.tolist()
        if isinstance(obj, dict):
            return {k: self.convert_to_python(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self.convert_to_python(v) for v in obj]
        return obj
    
    def determine_control_mode(self, data: Dict[str, Any], increment: int = 0, control_active: bool = True, power_threshold: Optional[float] = None) -> str:
        if power_threshold is None:
            power_threshold = self.power_threshold
        def approx_equal(a: float, b: float) -> bool:
            return data_helpers.approx_equal(a, b, threshold=power_threshold)

        inverter_power = data["inverter_power"][increment]
        used_solar_power = data["solar_used"][increment]
        solar_available = data["solar_forecast"][increment]
        load_power = data["load_power"][increment]
        grid_net = data["grid_net"][increment] # if grid_net is positive we are importing power 
        battery_power = data["battery_power"][increment] # If battery_power is positive we are discharging, if negative we are charging

        if((approx_equal(inverter_power, used_solar_power) and used_solar_power >= load_power + power_threshold and grid_net <= -power_threshold) or (approx_equal(inverter_power, self.plant.max_inverter_power) and used_solar_power > self.plant.max_inverter_power)):
            if(control_active):
                self.plant.export_all_solar() # Export if all solar is being exported or > max inverter and charging bat with excess
            return self.plant.ControlMode.EXPORT_ALL_SOLAR
        
        # Only allow solar to load if the battery isn't full. 
        elif(approx_equal(inverter_power, load_power) and approx_equal(load_power, used_solar_power) and used_solar_power + power_threshold <= solar_available and data["soc"][increment] < self.soc_max - 2):
            if(control_active):
                self.plant.solar_to_load() # If battery is not charging and solar is being curtailed, send solar straight to load
            return self.plant.ControlMode.SOLAR_TO_LOAD
        
        elif(approx_equal(inverter_power, load_power) and approx_equal(used_solar_power+battery_power, load_power)):
            export_price = data["prices_sell"][increment]

            # If export price is non negative and the battery is within 2kWh of full, allow grid export by selecting Export Excess Solar.
            if(export_price >= 0 and data["soc"][increment] > self.soc_max - 2):
                if(control_active): self.plant.export_excess_solar()
                return self.plant.ControlMode.EXPORT_EXCESS_SOLAR
            else:
                if(control_active): self.plant.self_consumption()
                return self.plant.ControlMode.SELF_CONSUMPTION                
        
        elif(inverter_power >= used_solar_power + power_threshold and inverter_power >= load_power + power_threshold):
            if(control_active):
                export_limit = abs(grid_net)
                if(approx_equal(inverter_power, self.inverter_p_max)): # If Inverter is at 100% in the plan make sure it is in reality
                    export_limit = self.grid_export_limit
                
                self.plant.dispatch(grid_export_limit = export_limit)
            return self.plant.ControlMode.DISPATCH
        
        elif(grid_net <= -power_threshold and used_solar_power >= inverter_power + power_threshold):
            if(control_active):
                self.plant.export_excess_solar(battery_charge_limit = abs(battery_power))
            return self.plant.ControlMode.EXPORT_EXCESS_SOLAR
        
        elif(grid_net >= power_threshold and approx_equal(grid_net + solar_available, load_power)): # Check we are importing and just enough to cover the current load
            if(control_active):
                self.plant.partial_grid_import() # If the plan calls for grid import but the inverter isn't charging, use partial grid import mode to allow the inverter to charge the battery with solar if possible to reduce grid import
            
            return self.plant.ControlMode.PARTIAL_GRID_IMPORT


        elif(grid_net >= power_threshold): # if grid_net is positive we are importing power
            if(control_active):
                if(approx_equal(-inverter_power, self.inverter_p_max)): # If the plan calls for max charging, set the battery charge limit to the max.
                    self.plant.import_power(battery_charge_limit = self.p_max_charge, grid_import_limit = self.grid_import_limit)
                else:   
                    self.plant.import_power(battery_charge_limit = None, grid_import_limit = abs(grid_net)) # Battery power (- = Charge, + = Discharge)
            return self.plant.ControlMode.GRID_IMPORT
        
        else:
            if(control_active):
                self.plant.self_consumption()
                error_msg = f"Unable to determine control mode from MPC plan at increment {increment}, time: {data['time_index'][increment]}. Defaulting to self consumption mode. Plan values: inverter_power: {inverter_power}, used_solar_power: {used_solar_power}, solar_available: {solar_available}, load_power: {load_power}, grid_net: {grid_net}, battery_power: {battery_power}, self.plant.max_inverter_power: {self.plant.max_inverter_power}"
                raise Exception(error_msg) from None
            return "Unable to determine"
        
    def determine_plan_modes(self, output: Dict[str, Any]) -> List[str]: # Determine the control modes for the whole plan
        plan_modes = []
        for i in range(len(output["inverter_power"])):
            mode = self.determine_control_mode(output, increment=i, control_active=False)
            plan_modes.append(mode)
        return plan_modes
    
    def calculate_excess_solar_kwh(self, time_index, now) -> List[float]:
        """Planned excess solar (kWh) for today (remaining), tomorrow and the day after.

        Excess solar is solar the plan doesn't use on site: what it curtails plus what it exports, leaving out
        any export that comes from the home battery. Days the horizon doesn't fully cover only count what's in it.
        """
        export = np.asarray(self.grid_export.value, dtype=float)
        curtail = np.asarray(self.solar_curtail.value, dtype=float)
        discharge = np.asarray(self.p_discharge.value, dtype=float)
        solar = np.asarray(self.solar_5min, dtype=float)[:len(export)]

        excess_kw = np.minimum(curtail + np.maximum(export - discharge, 0.0), solar)
        excess_kw[excess_kw < self.power_threshold] = 0.0

        today = now.date()
        excess_kwh = [0.0, 0.0, 0.0]
        for t, ts in enumerate(time_index[:len(excess_kw)]):
            day = (ts.date() - today).days
            if 0 <= day < len(excess_kwh):
                excess_kwh[day] += float(excess_kw[t]) * self.dt_5min
        return [round(kwh, 1) for kwh in excess_kwh]

    def calculate_next_grid_interaction_kwh(self, grid_net: List[float]) -> float:
        """Return the upcoming contiguous interaction energy in kWh (+ import, - export), ignoring blips < 0.5 kWh."""
        interaction = self._get_next_significant_interaction(grid_net)
        if interaction:
            energy_kwh = round(float(interaction["energy_kwh"]), 2)
            return energy_kwh if interaction["is_import"] else -energy_kwh
        return 0.0

    def _get_next_significant_interaction(self, grid_net: List[float]) -> Optional[Dict[str, Any]]:
        """Helper to find the first contiguous grid interaction >= 0.5 kWh."""
        idx = 0
        n = len(grid_net)
        while idx < n:
            # Find the start of an interaction
            if abs(grid_net[idx]) <= self.power_threshold:
                idx += 1
                continue
            
            start_index = idx
            is_import = grid_net[idx] > 0
            interaction_kwh = 0.0
            
            # Consume the contiguous interaction
            while idx < n:
                power = grid_net[idx]
                if abs(power) <= self.power_threshold or (power > 0) != is_import:
                    break
                interaction_kwh += abs(power) * self.dt_5min
                idx += 1
            
            # If this interaction is significant enough, return its details
            if interaction_kwh >= 0.5:
                return {
                    "start_idx": start_index,
                    "energy_kwh": interaction_kwh,
                    "is_import": is_import
                }
                
        return None

    def run(self, price_data):
        [output, plotted_output] = self.run_optimisation(price_data)
        control_mode = self.determine_control_mode(output)
        logger.debug(f"Determined control mode: {control_mode} based on MPC plan, with load: {output['load_power'][0]} kW, solar forecast: {output['solar_forecast'][0]} kW, solar used: {output['solar_used'][0]} kW, inverter power: {output['inverter_power'][0]} kW, grid net: {output['grid_net'][0]} kW, battery power: {output['battery_power'][0]} kW.")
        return output, control_mode

    def _plan_costs(self) -> Dict[str, Any]:
        """Costs ($) over the whole horizon of the plan currently held in the CVXPY variables, using the real (not uncertainty adjusted) prices."""
        grid_import = np.asarray(self.grid_import.value, dtype=float)
        grid_export = np.asarray(self.grid_export.value, dtype=float)
        demand_price = float(self.demand_peak_price_param.value) # 0 without a demand tariff
        peak_import_kw = float(np.max(grid_import * self.demand_mask_param.value))
        return {
            "grid": float(np.sum(grid_import * self.prices_buy - grid_export * self.prices_sell)) * self.dt_5min, # Negative of the profit
            "battery_wear": float(np.sum(self.p_discharge.value)) * self.dt_5min * self.battery_min_export_cost,
            "demand": peak_import_kw * demand_price,
            "optional_load_kwh": {name: float(np.sum(power.value)) * self.dt_5min for name, power in self.optional_load_power.items()},
        }

    def calculate_effective_price(self, output) -> float:
        """
        Effective price of using electricity right now in $/kWh. Solves the plan again with a small extra load and returns the
        profit lost over the whole horizon, plus the extra battery wear and demand charge, per extra kWh.

        Call this after everything needed from the plan has been read, as the second solve overwrites the CVXPY variables.
        """
        start = time.time()
        base_load = self.load_forecast_param.value
        steps = min(int(round(const.EFFECTIVE_PRICE_EXTRA_LOAD_HOURS * self.steps_per_hr)), len(base_load))
        extra_kwh = const.EFFECTIVE_PRICE_EXTRA_LOAD_KW * steps * self.dt_5min
        try:
            base = self._plan_costs()
            extra_load = np.array(base_load, dtype=float)
            extra_load[:steps] += const.EFFECTIVE_PRICE_EXTRA_LOAD_KW
            self.load_forecast_param.value = extra_load
            self._solve_problem()
            if self.prob.status not in ("optimal", "optimal_inaccurate"):
                raise RuntimeError(f"solver status: {self.prob.status}")
            extra = self._plan_costs()
        except Exception as e: # E.g. infeasible as the extra load would exceed the grid import limit
            logger.warning(f"Couldn't solve the plan with extra load for the effective price, estimating it from the next grid interaction instead. Error: {e}")
            return self.estimate_effective_price(output)
        finally:
            self.load_forecast_param.value = base_load

        parts = {key: (extra[key] - base[key]) / extra_kwh for key in ("grid", "battery_wear", "demand")}
        effective_price = sum(parts.values())
        logger.debug(f"Effective price: {effective_price:.4f} $/kWh (lost profit={parts['grid']:.4f}, battery wear={parts['battery_wear']:.4f}, demand charge={parts['demand']:.4f}), took {time.time()-start:.2f} seconds.")

        # Energy taken from an optional load isn't a cost in the profit, so the effective price is lower than it would otherwise be.
        for name, base_kwh in base["optional_load_kwh"].items():
            lost_kwh = base_kwh - extra["optional_load_kwh"][name]
            if lost_kwh > 0.1:
                logger.debug(f"Effective price doesn't include {lost_kwh:.2f} kWh the extra load would take from optional load '{name}'.")

        return effective_price

    def estimate_effective_price(self, output):
        """Fallback estimate of the effective price in $/kWh from the next grid interaction in the plan, for when the plan can't be solved with extra load."""
        grid_net_list = output["grid_net"] # if grid_net is positive we are importing power 
        feedIn_price_list = output["prices_sell"]
        general_price_list = output["prices_buy"]
        solar_used_list = output["solar_used"]
        solar_forecast_list = output["solar_forecast"]

        if grid_net_list[0] > self.power_threshold: # If we are importing power, use the current grid price as the effective price
            effective_price = general_price_list[0]
            logger.debug(f"Effective price calculated from current import price: {effective_price:.4f} $/kWh (grid_net={grid_net_list[0]:.4f} kW, prices_buy[0]={general_price_list[0]:.4f}).")
            return effective_price
        elif grid_net_list[0] < -self.power_threshold: # If we are exporting power, use the current feed in price as the effective price
            effective_price = feedIn_price_list[0]
            logger.debug(f"Effective price calculated from current feed-in price: {effective_price:.4f} $/kWh (grid_net={grid_net_list[0]:.4f} kW, prices_sell[0]={feedIn_price_list[0]:.4f}).")
            return effective_price

        # Find the next significant grid interaction (>= 0.5 kWh) to set the price
        interaction = self._get_next_significant_interaction(grid_net_list)
        
        if interaction:
            i = interaction["start_idx"]
            if interaction["is_import"]:
                effective_price = general_price_list[i]
                logger.debug(f"Effective price calculated from next significant import: {effective_price:.4f} $/kWh (index={i}, prices_buy[{i}]={general_price_list[i]:.4f}, grid_net[0]={grid_net_list[0]:.4f} kW).")
            else:
                # If the current feed in price is higher than the future feed in price, 
                # use the current feed in price as the effective price.
                effective_price = max(feedIn_price_list[0], feedIn_price_list[i])
                logger.debug(f"Effective price calculated from next significant export: {effective_price:.4f} $/kWh (index={i}, current prices_sell[0]={feedIn_price_list[0]:.4f}, future prices_sell[{i}]={feedIn_price_list[i]:.4f}, grid_net[0]={grid_net_list[0]:.4f} kW).")
        else:
            # If no significant grid interaction is found, check for solar curtailment
            effective_price = general_price_list[0] # Default to current grid price
            calculation_reason = "no significant grid interaction; current import price used"
            for i in range(len(grid_net_list)):
                if solar_used_list[i] < solar_forecast_list[i] - self.power_threshold:
                    effective_price = 0
                    calculation_reason = f"solar curtailment detected at index {i}; set to zero"
                    break
            logger.debug(f"Effective price calculated from fallback: {effective_price:.4f} $/kWh ({calculation_reason}, prices_buy[0]={general_price_list[0]:.4f}).")
        
        # If solar is negligible and we are using the battery, constrain the effective price to be at least the battery minimum export cost to avoid using the battery when it's not profitable to do so. 
        if solar_used_list[0] < self.power_threshold and effective_price < self.battery_min_export_cost: 
            previous_effective_price = effective_price
            effective_price = self.battery_min_export_cost
            logger.debug(f"Effective price raised to battery discharge cost: {effective_price:.4f} $/kWh (previous={previous_effective_price:.4f}, battery_min_export_cost={self.battery_min_export_cost:.4f}).")

        return effective_price # Return the determined effective price
    
    
