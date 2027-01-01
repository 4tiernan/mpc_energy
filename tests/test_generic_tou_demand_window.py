import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

from External_Interfaces.generic_tou import GenericTOUInterface


class DummyHA:
    local_tz = timezone.utc


@pytest.mark.parametrize("price, window, start, expected", [
    ("10", ("16:00", "21:00"), (15, 50), [False, False, True, True]), # Starts at 16:00
    ("10", ("16:00", "21:00"), (20, 50), [True, True, False, False]), # The 20:55 slot is the last one
    ("10", ("22:00", "06:00"), (21, 55), [False, True, True, True]), # Overnight
    ("10", ("22:00", "06:00"), (23, 55), [True, True, True, True]),
    ("10", ("22:00", "06:00"), (5, 55), [True, False, False, False]),
    ("", ("16:00", "21:00"), (17, 0), [False, False, False, False]), # No demand tariff
])
def test_generic_tou_builds_demand_window_for_time_range(price, window, start, expected):
    generic = GenericTOUInterface(
        ha=DummyHA(),
        import_windows_json='[{"start": "00:00", "end": "23:59", "price": 30}]',
        export_windows_json='[{"start": "00:00", "end": "23:59", "price": 5}]',
        demand_tarrif_price=price,
        demand_tarrif_window_start=window[0],
        demand_tarrif_window_end=window[1],
    )

    timeline_start = datetime(2024, 1, 1, *start, tzinfo=timezone.utc)

    assert generic.demand_tarrif is bool(price)
    assert generic._build_demand_window_5min(intervals_5m=4, timeline_start=timeline_start) == expected
