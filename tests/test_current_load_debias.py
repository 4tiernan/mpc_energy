import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_effective_price import FlexibleLoad, make_mpc, mpc_module  # noqa: F401


class DebiasedLoad(FlexibleLoad):
    name = "Workshop"
    debias_load = True

    def __init__(self, history):
        self.history = history

    def get_historical_power(self, hours):
        return None if self.history is None else [SimpleNamespace(avg_state=kw) for kw in self.history]


@pytest.mark.parametrize("history, expected, warns", [
    ([4.66, 0.0, 0.0, 0.0], 2.14, False), # Turned off 10 minutes ago, so it's no longer in the house load
    ([0.0, 0.0, 1.0, 1.0], 1.14, False),
    ([0.0, 0.0, 1.0, 1.8], 1.14, False), # Turned on part way through the last full bin, whose average is what's in the house load
    ([4.66, 4.66, 4.66, 4.66], 0.0, True), # e.g. a sensor in W read as kW
    ([2.2, 2.2, 2.2, 2.2], 0.0, False), # Normal difference between sensors
    (None, 2.14, False),
])
def test_optional_load_is_taken_out_of_the_current_load(mpc_module, monkeypatch, history, expected, warns):  # noqa: F811
    mpc = make_mpc(mpc_module, loads=[DebiasedLoad(history)])
    n = int(mpc.N_5min)
    mpc.plant.battery_soc_percent = 50
    mpc.plant.historical_data.return_value = {"load_power": [2.1, 2.07, 2.14, 2.14], "solar_power": [0.0] * 4}
    mpc.plant.forecast_load_power.return_value = [SimpleNamespace(avg_state=1.0)] * n
    mpc.plant.forecast_solar_power.return_value = [0.0] * n
    prices = MagicMock(general_extrapolated_forecast=[30] * n, feedIn_extrapolated_forecast=[5] * n, demand_window_extrapolated_forecast=np.zeros(n), demand_tarrif_price=0)
    logger = MagicMock()
    monkeypatch.setattr(mpc_module, "logger", logger)

    mpc.update_values(prices, None)

    assert mpc.load_5min[0] == pytest.approx(expected)
    warnings = [call.args[0] for call in logger.warning.call_args_list]
    assert len(warnings) == warns
    assert all("'Workshop' 4.66 kW" in warning for warning in warnings)
