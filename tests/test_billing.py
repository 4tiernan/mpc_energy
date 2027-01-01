import datetime
import json
import os
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

os.environ.setdefault("SUPERVISOR_TOKEN", "test")

from billing.forecast import GridCosts, Plan, amount_for_period, billing_period, costliest_times, forecast_bill, read_plan
from billing.history import BillingRecorder, DayCosts, build_day, load_billing_history
from External_Interfaces.generic_tou import GenericTOUInterface
from ha_api import History

TZ = ZoneInfo("Australia/Brisbane")
D = datetime.date
NO_EXTRAS = {"daily_charge": 0, "fees": [], "grants": []}


def readings(date, *values):
    """(hour, state) pairs as Home Assistant history."""
    midnight = datetime.datetime.combine(date, datetime.time.min, tzinfo=TZ)
    return [History(state=state, time=midnight + datetime.timedelta(hours=hour)) for hour, state in values]


def day(imports=None, price=0.30, export=0.0):
    """A day importing {slot: (kWh, $/kWh)}, and exporting `export` $ at midday."""
    kwh, cost, prices, credit = [0.0] * 48, [0.0] * 48, [price] * 48, [0.0] * 48
    for slot, (energy, slot_price) in (imports or {}).items():
        kwh[slot], cost[slot], prices[slot] = energy, energy * slot_price, slot_price
    credit[24] = export
    return DayCosts(kwh, cost, [0.0] * 48, credit, prices)


@pytest.mark.parametrize("first, frequency, date, start, end", [
    (D(2026, 1, 15), "monthly", D(2026, 3, 14), D(2026, 2, 15), D(2026, 3, 14)),
    (D(2026, 1, 15), "monthly", D(2026, 3, 15), D(2026, 3, 15), D(2026, 4, 14)),
    (D(2026, 1, 31), "monthly", D(2026, 2, 28), D(2026, 2, 28), D(2026, 3, 30)),
    (D(2026, 1, 31), "monthly", D(2026, 3, 31), D(2026, 3, 31), D(2026, 4, 29)),
    (D(2026, 6, 10), "quarterly", D(2026, 1, 1), D(2025, 12, 10), D(2026, 3, 9)), # First day after the date
    (D(2026, 1, 1), "fortnightly", D(2025, 12, 31), D(2025, 12, 18), D(2025, 12, 31)),
])
def test_billing_period(first, frequency, date, start, end):
    period = billing_period(first, frequency, date)
    assert (period.start, period.end) == (start, end)


def test_periods_have_no_gaps():
    for frequency in ("weekly", "fortnightly", "monthly", "every 2 months", "quarterly"):
        period = billing_period(D(2025, 8, 31), frequency, D(2024, 1, 1))
        for _ in range(12):
            following = billing_period(D(2025, 8, 31), frequency, period.end + datetime.timedelta(days=1))
            assert following.start == period.end + datetime.timedelta(days=1)
            period = following


def test_fees_are_shared_out_over_the_period():
    monthly = billing_period(D(2026, 4, 1), "monthly", D(2026, 4, 1))
    amounts = {per: amount_for_period({"amount": 12.0, "per": per}, monthly) for per in ("bill", "day", "month", "quarter", "year")}
    assert amounts == {"bill": 12, "day": 360, "month": 12, "quarter": 4, "year": 1}


def test_day_costs_use_the_price_at_the_time():
    date = D(2026, 1, 5)
    costs = build_day(
        date, TZ,
        readings(date, (0, 18.0), (0.1, 0.0), (17.25, 2.0), (17.3, None), (17.4, 0.0), (17.5, 2.0), (18.25, 5.0), (24, 0.0)), # Yesterday's total, then a dropout
        readings(date, (0, 0.0), (12.25, 4.0)),
        readings(date, (0, 20), (18, 50)),
        readings(date, (0, 5)),
    )
    assert costs.import_kwh[34] == 2 and costs.import_cost[34] == pytest.approx(0.40)
    assert costs.import_kwh[36] == 3 and costs.import_cost[36] == pytest.approx(1.50)
    assert sum(costs.import_kwh) == 5
    assert costs.net_cost == pytest.approx(1.90 - 0.20)
    assert costs.import_price[35:37] == [0.20, 0.50]


def test_impossible_reading_is_ignored():
    date = D(2026, 1, 5)
    flat = readings(date, (0, 10))
    costs = build_day(date, TZ, readings(date, (0, 0.0), (5, 1.0), (5.1, 6553.5), (5.2, 1.5)), readings(date, (0, 0)), flat, flat)
    assert sum(costs.import_kwh) == 1.5


@pytest.mark.parametrize("reset_hour", [0.01, 1.01, 6, 11])
@pytest.mark.parametrize("yesterday", [0.3, 3, 25])
def test_counter_can_reset_at_any_time(reset_hour, yesterday):
    date = D(2026, 1, 5)
    sent = [(12 + i / 60, i / 30) for i in range(301)] # 10 kWh from midday
    export = readings(date, (0, yesterday), (reset_hour, 0.0), *sent)
    flat = readings(date, (0, 10))
    assert sum(build_day(date, TZ, readings(date, (0, 0)), export, flat, flat).export_kwh) == pytest.approx(10)


@pytest.mark.parametrize("dropout", [[(15, 0.0)], [(15, 0.0), (15.02, 0.0)], [(15, 0.0), (15.1, 5.0), (15.2, 0.0)], [(15, 4.99)]])
def test_dropout_is_not_a_reset(dropout):
    date = D(2026, 1, 5)
    flat = readings(date, (0, 10))
    export = readings(date, (0, 0.0), (12, 2.0), (14, 5.0), *dropout, (15.3, 5.0), (16, 6.0))
    assert sum(build_day(date, TZ, readings(date, (0, 0)), export, flat, flat).export_kwh) == pytest.approx(6)


def test_partly_covered_day_is_not_recorded():
    date = D(2026, 1, 5)
    full = readings(date, (0, 1))
    assert build_day(date, TZ, full, full, readings(date, (9, 20)), full) is None


def test_bill_adds_up():
    period = billing_period(D(2026, 1, 1), "monthly", D(2026, 1, 5))
    history = {D(2026, 1, d): day({36: (10, 0.5)}, export=1.0) for d in (1, 2, 3)} # $4 a day, and the 4th is missing
    plan = Plan(today=GridCosts(2.5, 0.5), coming={D(2026, 1, 6): GridCosts(0, 1), D(2026, 1, 7): GridCosts(4, 1)})
    settings = {"daily_charge": 100, "fees": [{"name": "Subscription", "amount": 25, "per": "month"}], "grants": [{"name": "Rebate", "amount": 75, "per": "quarter"}]}
    bill = forecast_bill(period, D(2026, 1, 5), history, plan, settings, {"price": 2.0, "start": "16:00", "end": "21:00"})
    assert {name: pytest.approx(amount) for name, _, amount in bill.lines} == {
        "Recorded imports": 15, "Recorded exports": -3, "Estimated imports": 5, "Estimated exports": -1, "Planned imports": 6.5, "Planned exports": -2.5,
        "Later imports": 24 * 5, "Later exports": -24,
        "Daily charge": 31, "Demand charge": 40, "Subscription": 25, "Rebate": -25,
    }
    assert (bill.actual_days, bill.estimated_days, bill.forecast_days) == (3, 1, 27)


def test_finished_bill_only_uses_its_own_days():
    period = billing_period(D(2026, 1, 1), "weekly", D(2026, 1, 1))
    history = {D(2026, 1, d): day({0: (1, 1.0)}) for d in range(1, 15)}
    bill = forecast_bill(period, D(2026, 1, 15), history, Plan(GridCosts(50), {}), NO_EXTRAS)
    assert bill.total == pytest.approx(7) and bill.forecast_days == 0


@pytest.mark.parametrize("own_days, average", [(7, 1.0), (3, (3 * 1 + 4 * 9) / 7)]) # The 4 closest days are added to make 7
def test_missing_days_use_the_bills_own_average(own_days, average):
    period = billing_period(D(2026, 1, 1), "monthly", D(2026, 1, 1))
    history = {D(2026, 1, 31) - datetime.timedelta(days=n): day({0: (1, 1.0)}) for n in range(own_days)}
    history |= {D(2026, 2, 1) + datetime.timedelta(days=n): day({0: (1, 9.0)}) for n in range(20)}
    bill = forecast_bill(period, D(2026, 3, 1), history, None, NO_EXTRAS)
    assert dict((name, amount) for name, _, amount in bill.lines)["Estimated imports"] == pytest.approx((31 - own_days) * average)


def test_negative_average_is_written_as_money():
    period = billing_period(D(2026, 1, 1), "weekly", D(2026, 1, 1))
    bill = forecast_bill(period, D(2026, 1, 8), {D(2026, 1, 1): day({0: (10, -0.433)})}, None, NO_EXTRAS) # Paid to import
    assert "average of -$4.33 a day" in bill.lines[2][1]


def test_no_bill_without_any_data():
    period = billing_period(D(2026, 1, 1), "monthly", D(2026, 1, 5))
    assert forecast_bill(period, D(2026, 1, 5), {}, None, NO_EXTRAS) is None


def test_plan_from_yesterday_is_ignored():
    output = {
        "import_cost_today": 1.0, "export_profit_today": 3.0, "daily_profit_forecast": [{"date": "2026-01-05"}, {"date": "2026-01-06"}],
        "time_index": ["2026-01-05T23:55:00+10:00", "2026-01-06T00:00:00+10:00", "2026-01-06T00:05:00+10:00", "2026-01-07T00:00:00+10:00"],
        "grid_net": [12, 12, -24, 12], "prices_buy": [0.5] * 4, "prices_sell": [0.25] * 4, # The 7th isn't covered in full
    }
    assert read_plan(output, D(2026, 1, 5)) == Plan(today=GridCosts(1.5, 3.0), coming={D(2026, 1, 6): GridCosts(0.5, 0.5)})
    assert read_plan(output, D(2026, 1, 7)) is None
    assert read_plan({"daily_profit_forecast": [{"date": "2026-01-05"}]}, D(2026, 1, 5)) is None # Sent by an older version
    assert read_plan(None, D(2026, 1, 6)) is None


def test_costliest_times():
    days = {
        D(2026, 1, 1): day({4: (20, 0.10), 35: (2, 0.50), 36: (4, 0.50), 37: (3, 0.50), 38: (0.5, 0.50)}, price=0.10), # Battery charged overnight
        D(2026, 1, 2): day({47: (2, 0.40)}),
    }
    evening, overnight, late, leftover = costliest_times(days)
    assert (evening.date, evening.start_slot, evening.end_slot, evening.kwh) == (D(2026, 1, 1), 35, 38, 9)
    assert evening.cost == pytest.approx(4.5) and evening.saving == pytest.approx(3.6)
    assert overnight.cost == pytest.approx(2.0) and overnight.saving == pytest.approx(0)
    assert (late.start_slot, late.end_slot) == (47, 48)
    assert leftover.cost == pytest.approx(0.25)
    long = day({slot: (1, 0.30) for slot in range(10, 30)})
    assert costliest_times({**days, D(2026, 1, 3): long}, limit=1)[0].cost == pytest.approx(6.0) # Even though each half hour is cheaper
    assert costliest_times({D(2026, 1, 1): day({3: (5, -0.10)})}) == [] # Paid to import


@pytest.fixture
def recorder(tmp_path):
    ha = MagicMock(local_tz=TZ)
    ha.get_history.side_effect = lambda entity_id, start_time, end_time, type=float, warn_if_empty=True: readings(start_time.date(), (0, 0.0), (12, 2.0))
    return BillingRecorder(ha, "sensor.import", "sensor.export", path=str(tmp_path / "billing.json"))


def test_recorder_saves_each_finished_day_once(recorder):
    for _ in range(105):
        recorder.run_pending()
    assert len(recorder.days) == 100 and recorder.ha.get_history.call_count == 500
    days, tz = load_billing_history(recorder.path)
    assert days == recorder.days and tz == TZ
    assert BillingRecorder(recorder.ha, "sensor.import", "sensor.export", path=recorder.path).days == days


def test_day_is_recorded_shortly_after_midnight(recorder):
    recorder.days = {D(2026, 1, 1) + datetime.timedelta(days=n): day() for n in range(-120, 4)} # Up to the 4th
    assert recorder.next_day(datetime.datetime(2026, 1, 6, 0, 5, tzinfo=TZ)) is None
    assert recorder.next_day(datetime.datetime(2026, 1, 6, 0, 11, tzinfo=TZ)) == D(2026, 1, 5)


def test_recorder_failure_never_raises_and_moves_on(recorder):
    working = recorder.ha.get_history.side_effect
    recorder.ha.get_history.side_effect = RuntimeError("down")
    recorder.run_pending()
    recorder.run_pending() # Still waiting, so it doesn't ask again
    assert recorder.ha.get_history.call_count == 1 and not recorder.days
    failed = next(iter(recorder.retry_at))
    recorder.ha.get_history.side_effect = working
    recorder.paused_until = 0
    recorder.run_pending()
    assert list(recorder.days) == [failed + datetime.timedelta(days=1)]


GENERIC = GenericTOUInterface(None, json.dumps([{"start": "00:00", "end": "23:59", "price": "24.02"}]),
                              json.dumps([{"start": "17:00", "end": "20:59", "price": "27"}, {"start": "21:00", "end": "16:59", "price": "2.4"}]))
TARIFF = (GENERIC.import_price_at, GENERIC.export_price_at)


def stopped_recorder(tmp_path, tariff, feed_in, running=((0, "a"), (9, "b"))):
    """Exports 1 kWh at 11 am and 2 kWh at 6:59:30 pm, while MPC Energy has been stopped since 9 am by default."""
    histories = {
        "sensor.import": [(0, 0.0)], "sensor.export": [(0, 0.0), (11, 1.0), (18 + 59.5 / 60, 3.0)],
        "sensor.mpc_energy_manager_device_general_price": [(0, 24)], "sensor.mpc_energy_manager_device_feed_in_price": feed_in,
        "sensor.mpc_energy_manager_device_system_state": running,
    }
    ha = MagicMock(local_tz=TZ)
    ha.get_history.side_effect = lambda entity_id, start_time, end_time, type=float, warn_if_empty=True: readings(start_time.date(), *histories[entity_id])
    recorder = BillingRecorder(ha, "sensor.import", "sensor.export", tariff=tariff, path=str(tmp_path / "billing.json"))
    recorder.run_pending()
    return recorder


def test_fixed_prices_are_used_even_if_it_was_stopped(tmp_path):
    day, = stopped_recorder(tmp_path, TARIFF, [(0, 2)]).days.values()
    assert sum(day.export_credit) == pytest.approx(1 * 0.024 + 2 * 0.27)
    assert day.import_price[0] == 0.2402 # Not rounded to a cent


def test_day_from_before_a_price_change_uses_its_recorded_prices(tmp_path):
    day, = stopped_recorder(tmp_path, TARIFF, [(0, 2), (17, 45)], running=[(0, "a"), (11, "b"), (18.9, "c")]).days.values()
    assert sum(day.export_credit) == pytest.approx(1 * 0.02 + 2 * 0.45)


def test_day_it_was_stopped_is_not_recorded_without_fixed_prices(tmp_path):
    recorder = stopped_recorder(tmp_path, None, [(0, 45)])
    assert not recorder.days and len(recorder.skipped) == 1 and not recorder.retry_at
    assert stopped_recorder(tmp_path, None, [(0, 45)], running=[]).days # Can't tell, as it isn't in Home Assistant's history


def test_days_from_the_old_version_are_recorded_again(recorder):
    today = datetime.datetime.now(TZ).date()
    old, lost = today - datetime.timedelta(days=2), today - datetime.timedelta(days=150)
    recorder.days = {old: day(export=99.0), lost: day(export=5.0)}
    recorder.outdated = set(recorder.days)
    recorder._save()
    working = recorder.ha.get_history.side_effect
    recorder.ha.get_history.side_effect = lambda entity_id, start_time, **kwargs: [] if start_time.date() == lost else working(entity_id, start_time, **kwargs)
    updated = BillingRecorder(recorder.ha, "sensor.import", "sensor.export", path=recorder.path)
    assert updated.outdated == {old, lost}
    for _ in range(105):
        updated.run_pending()
    assert updated.days[old] != day(export=99.0) and updated.days[lost] == day(export=5.0) # Home Assistant no longer has it, so it's kept
    assert not BillingRecorder(recorder.ha, "sensor.import", "sensor.export", path=recorder.path).outdated


def test_unreadable_history_is_kept(tmp_path):
    path = tmp_path / "billing.json"
    path.write_text("{broken")
    assert BillingRecorder(MagicMock(local_tz=TZ), "a", "b", path=str(path)).days == {}
    assert (tmp_path / "billing.json.bad").read_text() == "{broken"
