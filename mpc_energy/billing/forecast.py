# Billing periods, the bill forecast, and when the grid cost the most. Used by the Bill Forecast page.
import calendar
import datetime
from dataclasses import dataclass, field
from typing import Any

import const
from billing.history import SLOT_MINUTES, SLOTS_PER_DAY, DayCosts

FREQUENCY_DAYS = {"weekly": 7, "fortnightly": 14}
FREQUENCY_MONTHS = {"monthly": 1, "every 2 months": 2, "quarterly": 3}
FREQUENCIES = [*FREQUENCY_DAYS, *FREQUENCY_MONTHS]
AMOUNT_MONTHS = {"month": 1, "quarter": 3, "year": 12} # A fee or grant can also be per "bill" or "day"
AMOUNT_PERIODS = ["bill", "day", *AMOUNT_MONTHS]
DAYS_PER_MONTH = 365.25 / 12
PLAN_STEP_MINUTES = 5


@dataclass(frozen=True)
class BillingPeriod:
    start: datetime.date
    end: datetime.date # The last day
    months: float

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def dates(self) -> list[datetime.date]:
        return [self.start + datetime.timedelta(days=i) for i in range(self.days)]


@dataclass
class Bill:
    lines: list[tuple[str, str, float]] = field(default_factory=list) # (name, detail, $). Credits are negative.
    actual_days: int = 0
    estimated_days: int = 0 # Past days that weren't recorded
    forecast_days: int = 0

    @property
    def total(self) -> float:
        return sum(amount for _, _, amount in self.lines)


@dataclass
class GridCosts:
    """What was paid for imports and earned from exports ($)."""
    imports: float = 0.0
    exports: float = 0.0

    def __add__(self, other: "GridCosts") -> "GridCosts":
        return GridCosts(self.imports + other.imports, self.exports + other.exports)


@dataclass
class Plan:
    """Grid costs from the controller's latest plan."""
    today: GridCosts # The whole day: so far, plus the rest of it
    coming: dict[datetime.date, GridCosts]


@dataclass
class CostlyTime:
    date: datetime.date
    start_slot: int
    end_slot: int # Not included
    kwh: float
    cost: float
    saving: float # If the energy was bought at the cheapest time that day instead

    @property
    def price(self) -> float:
        return self.cost / self.kwh


def _add_months(date: datetime.date, months: int) -> datetime.date:
    year, month = divmod(date.year * 12 + date.month - 1 + months, 12)
    return datetime.date(year, month + 1, min(date.day, calendar.monthrange(year, month + 1)[1]))


def billing_period(first_day: datetime.date, frequency: str, date: datetime.date) -> BillingPeriod:
    """The billing period that includes a date, given the first day of any bill."""
    if frequency in FREQUENCY_DAYS:
        length = FREQUENCY_DAYS[frequency]
        start = first_day + datetime.timedelta(days=(date - first_day).days // length * length)
        return BillingPeriod(start, start + datetime.timedelta(days=length - 1), length / DAYS_PER_MONTH)

    length = FREQUENCY_MONTHS[frequency]
    # Always counted from the first day, so bills starting on the 31st go back to it after a shorter month
    count = ((date.year - first_day.year) * 12 + date.month - first_day.month) // length
    if _add_months(first_day, count * length) > date:
        count -= 1
    start, next_start = (_add_months(first_day, n * length) for n in (count, count + 1))
    return BillingPeriod(start, next_start - datetime.timedelta(days=1), length)


def read_plan(output: dict[str, Any] | None, today: datetime.date) -> Plan | None:
    """Costs from the plan sent to the dashboard, or None if it isn't from today."""
    # Only the days that the plan covers in full
    days = {datetime.date.fromisoformat(day["date"]): GridCosts() for day in (output or {}).get("daily_profit_forecast") or []}
    if today not in days or "import_cost_today" not in output: # It was sent by a version before 2.1.0
        return None
    for time, grid_kw, buy, sell in zip(output["time_index"], output["grid_net"], output["prices_buy"], output["prices_sell"]):
        day = days.get(datetime.datetime.fromisoformat(time).date())
        if day is not None:
            kwh = grid_kw * PLAN_STEP_MINUTES / 60
            day.imports += max(kwh, 0) * buy
            day.exports += max(-kwh, 0) * sell
    return Plan(today=GridCosts(output["import_cost_today"], output["export_profit_today"]) + days.pop(today), coming=days)


def money(value: float) -> str:
    return f"-${abs(value):,.2f}" if round(value, 2) < 0 else f"${abs(value):,.2f}"


def _average_day(period: BillingPeriod, today: datetime.date, history: dict[datetime.date, DayCosts], plan: Plan | None) -> GridCosts | None:
    """An average day of this bill. If it doesn't have many recorded days yet, the closest ones before or after it are added."""
    def days_outside(date: datetime.date) -> int:
        return max((period.start - date).days, (date - period.end).days, 0)

    closest = sorted((date for date in history if date < today), key=days_outside)
    own = sum(1 for date in closest if days_outside(date) == 0)
    costs = [_recorded_costs(history[date]) for date in closest[:max(own, const.BILLING_MIN_AVERAGE_DAYS)]] or list(plan.coming.values() if plan else [])
    if not costs:
        return None
    total = sum(costs, GridCosts())
    return GridCosts(total.imports / len(costs), total.exports / len(costs))


def _recorded_costs(day: DayCosts) -> GridCosts:
    return GridCosts(sum(day.import_cost), sum(day.export_credit))


def amount_for_period(item: dict[str, Any], period: BillingPeriod) -> float:
    """A fee or grant's total over a billing period."""
    if item["per"] == "bill":
        return item["amount"]
    if item["per"] == "day":
        return item["amount"] * period.days
    return item["amount"] * period.months / AMOUNT_MONTHS[item["per"]]


def _slot_time(slot: int) -> str:
    return f"{slot * SLOT_MINUTES // 60 % 24:02d}:{slot * SLOT_MINUTES % 60:02d}"


def slot_range(start_slot: int, end_slot: int) -> str:
    return f"{_slot_time(start_slot)} to {_slot_time(end_slot)}"


def _window_slots(start: str, end: str) -> list[int]:
    """Half hours that start inside a demand window. It can cross midnight, and the same start and end is all day."""
    start_min, end_min = (int(value.split(":")[0]) * 60 + int(value.split(":")[1]) for value in (start, end))
    minutes = [slot * SLOT_MINUTES for slot in range(SLOTS_PER_DAY)]
    if start_min < end_min:
        return [i for i, minute in enumerate(minutes) if start_min <= minute < end_min]
    return [i for i, minute in enumerate(minutes) if minute >= start_min or minute < end_min]


def forecast_bill(period: BillingPeriod, today: datetime.date, history: dict[datetime.date, DayCosts], plan: Plan | None,
                  settings: dict[str, Any], demand: dict[str, Any] | None = None) -> Bill | None:
    """
    The whole period's bill: recorded days, then the plan, then the average day for the rest. None if there's nothing to
    base it on. demand is the demand tariff's price ($/kW per month), start and end.
    """
    bill = Bill()
    recorded = [history[date] for date in period.dates() if date < today and date in history]
    missing = sum(1 for date in period.dates() if date < today and date not in history)
    planned, unplanned = [], 0
    for date in period.dates():
        if date == today and plan:
            planned.append(plan.today)
        elif date > today and plan and date in plan.coming:
            planned.append(plan.coming[date])
        elif date >= today:
            unplanned += 1
    bill.actual_days, bill.estimated_days, bill.forecast_days = len(recorded), missing, len(planned) + unplanned

    average = _average_day(period, today, history, plan)
    if average is None and (missing or unplanned):
        return None

    def days(count: int) -> str:
        return f"{count} day{'' if count == 1 else 's'}"

    def add_lines(name: str, import_detail: str, export_detail: str, costs: GridCosts) -> None:
        bill.lines.append((f"{name} imports", import_detail, costs.imports))
        bill.lines.append((f"{name} exports", export_detail, -costs.exports))

    def add_average_lines(name: str, count: int) -> None:
        imports, exports = (f"{days(count)} at your average of {money(value)} a day" for value in (average.imports, average.exports))
        add_lines(name, imports, exports, GridCosts(count * average.imports, count * average.exports))

    if recorded:
        import_kwh, export_kwh = (sum(sum(values) for values in column) for column in ([d.import_kwh for d in recorded], [d.export_kwh for d in recorded]))
        import_detail, export_detail = (f"{kwh:.1f} kWh over {days(len(recorded))}" for kwh in (import_kwh, export_kwh))
        add_lines("Recorded", import_detail, export_detail, sum((_recorded_costs(day) for day in recorded), GridCosts()))
    if missing:
        add_average_lines("Estimated", missing)
    if planned:
        detail = f"{days(len(planned))}{', including today' if period.start <= today <= period.end else ''}"
        add_lines("Planned", detail, detail, sum(planned, GridCosts()))
    if unplanned:
        add_average_lines("Later", unplanned)

    if settings["daily_charge"]:
        bill.lines.append(("Daily charge", f"{days(period.days)} at {settings['daily_charge']:g} c", settings["daily_charge"] / 100 * period.days))
    if demand:
        slots = _window_slots(demand["start"], demand["end"])
        peak_kw = max((day.import_kwh[slot] * 60 / SLOT_MINUTES for day in recorded for slot in slots), default=0.0)
        bill.lines.append(("Demand charge", f"{peak_kw:.2f} kW peak so far at ${demand['price']:g}/kW per month", peak_kw * demand["price"] * period.months))
    for key, sign in (("fees", 1), ("grants", -1)):
        for item in settings[key]:
            bill.lines.append((item["name"], f"${item['amount']:g} per {item['per']}", sign * amount_for_period(item, period)))
    return bill


def costliest_times(days: dict[datetime.date, DayCosts], limit: int = 5) -> list[CostlyTime]:
    """
    The times that cost the most to import, highest first. Each grows from its most expensive half hour to the ones
    beside it, for as long as they cost at least half as much.
    """
    used: set[tuple[datetime.date, int]] = set()
    times = []
    ranked = sorted(((day.import_cost[slot], date, slot) for date, day in days.items() for slot in range(SLOTS_PER_DAY)), reverse=True)
    for peak_cost, date, slot in ranked:
        if peak_cost < 0.01:
            break
        if (date, slot) in used:
            continue
        day = days[date]

        def belongs(i: int) -> bool:
            return 0 <= i < SLOTS_PER_DAY and (date, i) not in used and day.import_cost[i] >= peak_cost / 2

        start, end = slot, slot + 1
        while belongs(start - 1):
            start -= 1
        while belongs(end):
            end += 1
        used.update((date, i) for i in range(start, end))
        kwh, cost = sum(day.import_kwh[start:end]), sum(day.import_cost[start:end])
        if kwh <= 0:
            continue
        cheapest = sum(sorted(day.import_price)[:const.BILLING_CHEAPEST_SLOTS]) / const.BILLING_CHEAPEST_SLOTS
        times.append(CostlyTime(date, start, end, kwh, cost, max(cost - kwh * cheapest, 0.0)))
    return sorted(times, key=lambda t: t.cost, reverse=True)[:limit] # Limited last, as a long time can cost more than a short peak
