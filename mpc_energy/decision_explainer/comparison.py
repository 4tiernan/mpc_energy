# Solves the plan again with a different choice forced, to show what that choice would have cost.
import copy
import math
import warnings
from dataclasses import dataclass
from typing import Any

import cvxpy as cp
import numpy as np

from decision_explainer.plan_record import STEP_HOURS, Block, Flows, PlanRecord

# $/kWh for doing what the alternative avoids. Above any electricity price, so it's only done when it can't be avoided. This is
# used rather than a hard limit so there's always a solution, and isn't included in any reported cost.
FORCE = 30.0
STAY_CLOSE = 2e-6 # Tiny cost for differing from the plan, so equally good solutions don't look like differences
SOLVE_TIME_LIMIT_SECONDS = 20
SAME_SOC_KWH = 0.5
SETTLED_DOLLARS = 0.02
INCONSISTENT_DOLLARS = 0.05


class AlternativeModel:
    """The MPC's own problem without optional loads, plus controls to force a different choice. Never touches the live plan."""

    def __init__(self, mpc: Any, steps: int):
        model = copy.copy(mpc)
        model.optional_loads = [] # Their planned power is in the load forecast instead, so it's the same in both plans
        model.N_5min = steps
        model.build_optimisation_template()
        self.model = model
        self.steps = n = steps

        def parameter() -> cp.Parameter:
            return cp.Parameter(n, nonneg=True)
        self.import_cap, self.charge_cap, self.discharge_cap = parameter(), parameter(), parameter()
        self.import_allowed, self.import_force = parameter(), parameter()
        self.export_allowed, self.export_force = parameter(), parameter()
        self.soc_ceiling, self.soc_force = parameter(), parameter()
        self.curtail_force, self.plan_soc = parameter(), parameter()
        self.soc_low, self.soc_high = parameter(), parameter() # Only used to follow the plan before the block

        import_over, export_over, soc_over, soc_difference = (cp.Variable(n, nonneg=True) for _ in range(4))
        constraints = model.prob.constraints + [
            model.grid_import <= self.import_cap,
            model.p_charge <= self.charge_cap,
            model.p_discharge <= self.discharge_cap,
            import_over >= model.grid_import - self.import_allowed,
            export_over >= model.grid_export - self.export_allowed,
            model.soc[1:] >= self.soc_low,
            model.soc[1:] <= self.soc_high,
            soc_over >= model.soc[1:] - self.soc_ceiling,
            soc_difference >= model.soc[1:] - self.plan_soc,
            soc_difference >= self.plan_soc - model.soc[1:],
        ]
        forced = (
            cp.sum(cp.multiply(self.import_force, import_over)) + cp.sum(cp.multiply(self.export_force, export_over))
            + cp.sum(cp.multiply(self.soc_force, soc_over)) + cp.sum(cp.multiply(self.curtail_force, model.solar_curtail))
        )
        self.problem = cp.Problem(cp.Minimize(model.objective_expression + forced + STAY_CLOSE * cp.sum(soc_difference)), constraints)

    def reset(self, record: PlanRecord, block: Block) -> None:
        """Load a plan's values with nothing forced, other than following the plan until the block starts."""
        for name, value in record.parameters.items():
            getattr(self.model, f"{name}_param").value = value
        n = self.steps
        self.import_cap.value = np.full(n, record.parameters["grid_import_limit"] + 0.001) # Room for rounding in the optional loads' power
        self.model.grid_import_limit_param.value = record.parameters["grid_import_limit"] + 0.001
        self.charge_cap.value = np.full(n, record.parameters["p_max_charge"])
        self.discharge_cap.value = np.full(n, record.parameters["p_max_discharge"])
        for force in (self.import_force, self.export_force, self.soc_force, self.curtail_force, self.import_allowed, self.export_allowed, self.soc_ceiling):
            force.value = np.zeros(n)
        self.plan_soc.value = record.flows.soc[1:]
        self.soc_low.value, self.soc_high.value = np.zeros(n), np.full(n, record.parameters["soc_max"] + 1.0)
        _set(self.soc_low, 0, block.start, np.maximum(record.flows.soc[1:] - 0.01, 0.0))
        _set(self.soc_high, 0, block.start, record.flows.soc[1:] + 0.01)
        _set(self.import_cap, 0, block.start, record.flows.grid_import + 0.001)

    def solve(self) -> Flows:
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message="Solution may be inaccurate")
                self.problem.solve(solver=cp.CLARABEL, time_limit=SOLVE_TIME_LIMIT_SECONDS)
            status = self.problem.status
        except cp.SolverError as e:
            status = f"error ({e})"
        if status != "optimal":
            self.problem.solve(solver=cp.HIGHS, time_limit=SOLVE_TIME_LIMIT_SECONDS)
            status = self.problem.status
        if status != "optimal":
            raise RuntimeError(f"The comparison couldn't be solved: {status}")
        return Flows.from_model(self.model)


def _set(parameter: cp.Parameter, start: int, end: int, value: Any) -> None:
    """Set some steps of a parameter. value is one number, or an array covering the whole plan."""
    new = parameter.value.copy()
    new[start:end] = value[start:end] if isinstance(value, np.ndarray) else value
    parameter.value = new


def _no_extra_import(model: AlternativeModel, record: PlanRecord, start: int, end: int) -> None:
    _set(model.import_cap, start, end, record.flows.grid_import + 0.001)


def _keep_battery(model: AlternativeModel, record: PlanRecord, start: int, end: int) -> None:
    """Don't sell battery power. Solar the house doesn't need can still be sold."""
    _no_extra_import(model, record, start, end)
    _set(model.export_allowed, start, end, np.maximum(record.parameters["solar_forecast"] - record.parameters["load_forecast"], 0.0))
    _set(model.export_force, start, end, FORCE)


def keep_for_tonight(model: AlternativeModel, record: PlanRecord, block: Block) -> None:
    solar = record.next_solar_step(block.end)
    _no_extra_import(model, record, block.start, solar)
    _set(model.import_allowed, block.end, solar, record.optional_load)
    _set(model.import_force, block.end, solar, FORCE)


def sell_nothing(model: AlternativeModel, record: PlanRecord, block: Block) -> None:
    _keep_battery(model, record, block.start, record.next_solar_step(block.end))


def sell_later(model: AlternativeModel, record: PlanRecord, block: Block) -> None:
    _keep_battery(model, record, block.start, block.end)


def house_on_battery(model: AlternativeModel, record: PlanRecord, block: Block) -> None:
    _no_extra_import(model, record, block.start, block.end)
    _set(model.import_allowed, block.start, block.end, record.optional_load)
    _set(model.import_force, block.start, block.end, FORCE)


def no_grid_charge(model: AlternativeModel, record: PlanRecord, block: Block) -> None:
    _no_grid_charge_until(model, record, block.start, block.end)


def no_grid_charge_for_a_day(model: AlternativeModel, record: PlanRecord, block: Block) -> None:
    _no_grid_charge_until(model, record, block.start, max(block.end, block.start + 288))


def _no_grid_charge_until(model: AlternativeModel, record: PlanRecord, start: int, end: int) -> None:
    _set(model.import_allowed, start, end, record.parameters["load_forecast"])
    _set(model.import_force, start, end, FORCE)


def sell_now(model: AlternativeModel, record: PlanRecord, block: Block) -> None:
    """Empty the battery to the grid as quickly as it can from the start of the block."""
    limits = record.parameters
    power = max(min(limits["p_max_discharge"], limits["inverter_p_max"], limits["grid_export_limit"]), 0.1)
    hours = (record.flows.soc[block.start] - limits["soc_min"]) * model.model.discharge_efficiency / power
    end = min(block.start + math.ceil(hours / STEP_HOURS) + 1, block.end)
    _no_extra_import(model, record, block.start, end)
    _set(model.charge_cap, block.start, end, 0.0) # Otherwise it could waste energy by charging and discharging at once
    _set(model.soc_ceiling, end - 1, end, limits["soc_min"])
    _set(model.soc_force, end - 1, end, FORCE)


def charge_from_solar(model: AlternativeModel, record: PlanRecord, block: Block) -> None:
    _no_extra_import(model, record, block.start, block.end)
    _set(model.discharge_cap, block.start, block.end, record.flows.discharge + 0.001) # As in sell_now
    _set(model.export_force, block.start, block.end, FORCE)
    _set(model.curtail_force, block.start, block.end, FORCE)


def use_all_solar(model: AlternativeModel, record: PlanRecord, block: Block) -> None:
    _no_extra_import(model, record, block.start, block.end)
    _set(model.discharge_cap, block.start, block.end, record.flows.discharge + 0.001) # As in sell_now
    _set(model.curtail_force, block.start, block.end, FORCE)


@dataclass
class Totals:
    """Energy (kWh) and money ($, + earned, - spent) of a plan over the comparison, at the real prices."""
    sold_kwh: float
    sold: float
    bought_kwh: float
    bought: float


class Comparison:
    """The plan next to an alternative, from the start of the block until the two are back in the same place."""

    def __init__(self, model: AlternativeModel, record: PlanRecord, block: Block, force: Any):
        model.reset(record, block)
        force(model, record, block)
        self.record, self.block = record, block
        self.plan, self.alternative = record.flows, model.solve()
        mpc = model.model
        self.wear_price = float(mpc.battery_min_export_cost)
        self._maintain_reward, self._full_reward = float(mpc.charge_maintain_reward), float(mpc.full_battery_reward)

        self.demand = {id(flows): -self._demand(flows) for flows in (self.plan, self.alternative)}
        difference = self._step_profit(self.plan) - self._step_profit(self.alternative)
        self.end = self._settled_step(difference)
        self.settled = self.end < len(record)
        # How much better off the plan is ($): at the real prices, at the plan's adjusted prices, and with its battery rewards too
        self.gain = self.result(self.plan) - self.result(self.alternative)
        self.adjusted_gain = self._adjusted_profit(self.plan) - self._adjusted_profit(self.alternative)
        self.decision_gain = self.adjusted_gain + self._rewards(self.plan) - self._rewards(self.alternative)
        if self.decision_gain < -INCONSISTENT_DOLLARS: # The plan is the best there is, so nothing can beat it by its own measure
            raise RuntimeError(f"the alternative came out ${-self.decision_gain:.2f} better than the plan, so the comparison isn't reliable")

    def _demand(self, flows: Flows) -> float:
        peak = float(np.max(flows.grid_import * self.record.parameters["demand_mask"]))
        return peak * self.record.parameters["demand_peak_price"]

    def _step_profit(self, flows: Flows) -> np.ndarray:
        record = self.record
        return (flows.grid_export * record.prices_sell - flows.grid_import * record.prices_buy - flows.discharge * self.wear_price) * STEP_HOURS

    def _adjusted_profit(self, flows: Flows) -> float:
        buy, sell = self.record.parameters["price_buy"], self.record.parameters["price_sell"]
        profit = flows.grid_export * sell - flows.grid_import * buy - flows.discharge * self.wear_price
        return float(np.sum(profit)) * STEP_HOURS + self.demand[id(flows)]

    def _rewards(self, flows: Flows) -> float:
        mask = self.record.parameters["solar_eod_reward_mask"]
        return float(np.sum(flows.soc[:-1]) * self._maintain_reward + np.sum(flows.soc[:-1] * mask) * self._full_reward)

    def _settled_step(self, difference: np.ndarray) -> int:
        """First step after the block when both batteries hold the same and nothing later makes a difference."""
        remaining = np.append(np.cumsum(difference[::-1])[::-1], 0.0)
        same_soc = np.abs(self.plan.soc - self.alternative.soc) < SAME_SOC_KWH
        for step in range(self.block.end, len(self.record)):
            if same_soc[step] and abs(remaining[step]) < SETTLED_DOLLARS:
                return step
        return len(self.record)

    def totals(self, flows: Flows, start: int, end: int) -> Totals:
        steps = slice(start, end)
        exported, imported = flows.grid_export[steps] * STEP_HOURS, flows.grid_import[steps] * STEP_HOURS
        return Totals(
            float(exported.sum()), float(exported @ self.record.prices_sell[steps]),
            float(imported.sum()), -float(imported @ self.record.prices_buy[steps]),
        )

    def wear(self, flows: Flows) -> float:
        return -float(np.sum(flows.discharge[self.block.start:self.end])) * STEP_HOURS * self.wear_price

    def result(self, flows: Flows) -> float:
        totals = self.totals(flows, self.block.start, self.end)
        return totals.sold + totals.bought + self.wear(flows) + self.demand[id(flows)]

    def price_of_difference(self, flow: str, start: int, end: int, plan_more: bool) -> tuple[float, float]:
        """(kWh, average real $/kWh) that one plan buys or sells and the other doesn't. flow is grid_import or grid_export."""
        difference = (getattr(self.plan, flow) - getattr(self.alternative, flow))[start:end] * STEP_HOURS
        difference = np.maximum(difference if plan_more else -difference, 0.0)
        prices = (self.record.prices_buy if flow == "grid_import" else self.record.prices_sell)[start:end]
        kwh = float(difference.sum())
        return kwh, float(difference @ prices) / kwh if kwh > 0.05 else 0.0

    def tipping_price(self, flow: str) -> tuple[float, float] | None:
        """(average price now, price where the alternative becomes as good), in $/kWh, for buying or selling during the block."""
        block = self.block
        plan, alternative = getattr(self.plan, flow), getattr(self.alternative, flow)
        difference = block.kwh(alternative) - block.kwh(plan)
        if abs(difference) < 0.3 or self.decision_gain < 0.01:
            return None
        prices = self.record.prices_buy if flow == "grid_import" else self.record.prices_sell
        changed = np.abs(alternative - plan)[block.start:block.end]
        now = float(changed @ prices[block.start:block.end] / changed.sum())
        change = self.decision_gain / difference
        return now, now - change if flow == "grid_import" else now + change
