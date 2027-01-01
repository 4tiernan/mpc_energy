import importlib
import os
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import cvxpy as cp
import numpy as np
import pytest

APP_DIR = str(Path(__file__).resolve().parents[1] / "mpc_energy")
BATTERY_WEAR = 0.02


@pytest.fixture(scope="module")
def mpc_module():
    """Import MPC.py with its MQTT, Home Assistant and config dependencies stubbed out."""
    class Client:
        on_connect = None

        def username_pw_set(self, *args): pass

        def connect(self, *args): self.on_connect(self, None, None, 0)

        def loop_start(self): pass

    mqtt_client = types.ModuleType("paho.mqtt.client")
    mqtt_client.Client = Client
    mqtt = types.ModuleType("paho.mqtt")
    mqtt.client = mqtt_client
    paho = types.ModuleType("paho")
    paho.mqtt = mqtt
    loads = types.ModuleType("loads")
    loads.optional_loads = MagicMock()
    stubs = {
        "paho": paho, "paho.mqtt": mqtt, "paho.mqtt.client": mqtt_client,
        "loads": loads, "loads.optional_loads": loads.optional_loads,
        "config_manager": MagicMock(battery_discharge_cost=BATTERY_WEAR * 100),
    }
    for name in ("External_Interfaces", "External_Interfaces.amber_api", "ha_api", "energy_controller", "plants", "plants.base_plant", "mpc_logger"):
        stubs[name] = MagicMock()

    with patch.dict(sys.modules, stubs), patch.dict(os.environ, {"SUPERVISOR_TOKEN": "test"}), patch.object(sys, "path", [APP_DIR, *sys.path]):
        sys.modules.pop("MPC", None)
        yield importlib.import_module("MPC")


class FlexibleLoad:
    """Takes up to 40 kWh at up to 7 kW, worth 15 c/kWh."""
    name = "EV"

    def build_cvxpy(self, mpc):
        n = int(mpc.N_5min)
        self.power = cp.Variable(n, nonneg=True)
        constraints = [self.power <= 7, cp.sum(self.power) * mpc.dt_5min <= 40]
        return constraints, -0.15 * cp.sum(self.power) * mpc.dt_5min, self.power


def make_mpc(mpc_module, demand_tarrif=False, loads=()):
    plant = MagicMock(
        rated_capacity=20, backup_buffer_kwh=2, max_pv_power=10, max_charge_power=8, max_discharge_power=8,
        max_inverter_power=10, max_import_power=15, max_export_power=10,
    )
    return mpc_module.MPC(None, plant, ZoneInfo("Australia/Brisbane"), demand_tarrif, "amber", list(loads))


def tou_price(hour_of_day):
    return np.select([(hour_of_day >= 16) & (hour_of_day < 21), (hour_of_day >= 10) & (hour_of_day < 15)], [0.55, 0.08], 0.30)


def solve_plan(mpc, start_hour, soc, solar_peak, feed_in, load=0.8, demand_price=0.0, import_limit=15.0):
    """Solve a plan starting at start_hour and return the output used by the effective price calculations."""
    n = int(mpc.N_5min)
    hours = start_hour + np.arange(n) / 12
    hour_of_day = hours % 24
    solar = np.maximum(0, np.sin((hour_of_day - 6) / 12 * np.pi)) * solar_peak
    mpc.prices_sell = feed_in(hours) * np.ones(n)
    buy = tou_price(hour_of_day)
    mpc.prices_buy = np.where(buy < mpc.prices_sell, mpc.prices_sell + 0.10, buy) # As in update_values

    # Reward a full battery at the end of today's and tomorrow's solar, as in run_optimisation
    solar_eod_reward_mask = np.zeros(n)
    for day in (0, 1):
        surplus = np.flatnonzero((hours // 24 == day) & (hour_of_day >= 14) & (hour_of_day <= 21) & (solar > load + 0.05))
        if len(surplus):
            solar_eod_reward_mask[surplus[-1]] = 1.0

    hours_ahead = np.arange(n) / 12
    params = {
        "soc_init": soc, "solar_forecast": solar, "load_forecast": np.full(n, load),
        "price_buy": mpc.prices_buy * np.minimum(1 + hours_ahead / 100, 1.3),
        "price_sell": mpc.prices_sell * np.maximum(1 - hours_ahead / 100, 0.7) + 0.00001,
        "demand_mask": ((hour_of_day >= 17) & (hour_of_day < 20)).astype(float), "demand_peak_price": demand_price,
        "solar_eod_reward_mask": solar_eod_reward_mask, "grid_import_limit": import_limit, "grid_export_limit": 10.0,
        "p_max_charge": 8.0, "p_max_discharge": 8.0, "inverter_p_max": 10.0, "solar_dc_max": 10.0, "soc_min": 2.0, "soc_max": 20.0,
    }
    for name, value in params.items():
        getattr(mpc, f"{name}_param").value = value
    mpc._solve_problem()
    assert mpc.prob.status == "optimal"
    return {
        "grid_net": np.round(mpc.grid_import.value - mpc.grid_export.value, 2).tolist(),
        "prices_sell": mpc.prices_sell.tolist(), "prices_buy": mpc.prices_buy.tolist(),
        "solar_used": np.round(mpc.solar_used.value, 2).tolist(), "solar_forecast": np.round(solar, 2).tolist(),
    }


@pytest.fixture(scope="module")
def mpc(mpc_module):
    return make_mpc(mpc_module)


def spike(hours):
    return np.where((hours >= 18) & (hours < 19.5), 1.20, 0.04)


@pytest.mark.parametrize("plan, expected", [
    pytest.param(dict(start_hour=12, soc=19.9, solar_peak=9, feed_in=lambda h: 0.0), 0.0, id="curtailing solar"),
    pytest.param(dict(start_hour=11, soc=5, solar_peak=2, feed_in=lambda h: 0.02), 0.08, id="charging from cheap grid"),
    pytest.param(dict(start_hour=12, soc=8, solar_peak=9, feed_in=lambda h: 0.02), 0.02, id="exporting solar"),
    pytest.param(dict(start_hour=20, soc=6, solar_peak=2, feed_in=lambda h: 0.03, load=1.2), 0.30, id="battery runs out overnight"),
    # 3c export, through the round trip losses (3 / 0.95^2), plus 2c wear
    pytest.param(dict(start_hour=20, soc=15, solar_peak=9, feed_in=lambda h: 0.03), 0.053, id="battery refilled by solar tomorrow"),
    # Only the spare energy is worth 4c, the rest comes out of the spike
    pytest.param(dict(start_hour=15, soc=19, solar_peak=3, feed_in=spike), 0.204, id="export spike in 3 hours"),
])
def test_effective_price(mpc, plan, expected):
    output = solve_plan(mpc, **plan)
    load_before = mpc.load_forecast_param.value.copy()

    assert mpc.calculate_effective_price(output) == pytest.approx(expected, abs=0.005)
    np.testing.assert_array_equal(mpc.load_forecast_param.value, load_before)


def test_effective_price_includes_demand_charge(mpc_module):
    mpc = make_mpc(mpc_module, demand_tarrif=True)
    plan = dict(start_hour=17.5, soc=2.0, solar_peak=0, feed_in=lambda h: 0.03, load=1.5)

    assert mpc.calculate_effective_price(solve_plan(mpc, **plan)) == pytest.approx(0.55, abs=0.005)
    # 1 kW more at the peak costs another $1
    assert mpc.calculate_effective_price(solve_plan(mpc, **plan, demand_price=1.0)) == pytest.approx(1.55, abs=0.005)


def test_effective_price_with_optional_load(mpc_module):
    mpc = make_mpc(mpc_module, loads=[FlexibleLoad()])
    output = solve_plan(mpc, start_hour=12, soc=19.9, solar_peak=9, feed_in=lambda h: 0.03)

    assert list(mpc.optional_load_power) == ["EV"]
    assert mpc.calculate_effective_price(output) == pytest.approx(0.03, abs=0.005)


def test_effective_price_falls_back_when_extra_load_is_infeasible(mpc):
    # Empty battery and no solar, so 1.5 kW + 1 kW can't be supplied through a 2 kW import limit
    output = solve_plan(mpc, start_hour=20, soc=2.0, solar_peak=0, feed_in=lambda h: 0.03, load=1.5, import_limit=2.0)
    load_before = mpc.load_forecast_param.value.copy()

    assert mpc.calculate_effective_price(output) == mpc.estimate_effective_price(output)
    np.testing.assert_array_equal(mpc.load_forecast_param.value, load_before)


@pytest.mark.parametrize("grid_net, kwh", [
    ([0.0] * 3 + [6.0] * 12 + [-6.0] * 12, 6.0),
    ([0.0] * 3 + [-6.0] * 12 + [6.0] * 12, -6.0),
    ([1.0, 0.0] + [-6.0] * 6, -3.0), # Less than 0.5 kWh is ignored
    ([-5.0, 0.0], 0.0),
])
def test_next_grid_interaction_is_positive_for_import_and_negative_for_export(mpc_module, grid_net, kwh):
    assert make_mpc(mpc_module).calculate_next_grid_interaction_kwh(grid_net) == pytest.approx(kwh)
