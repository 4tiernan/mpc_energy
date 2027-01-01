# The questions users can ask about a block of the plan, and the answers. Every number comes from the plan or the comparison.
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Optional

import numpy as np

import const
from decision_explainer import comparison
from decision_explainer.comparison import Comparison
from decision_explainer.plan_record import STEP_HOURS, Block, PlanRecord

NOTICEABLE_KWH = 0.3
CLOSE_CALL = 0.05 # $


# ---------- Formatting ----------
def money(value: float) -> str:
    return f"${abs(value):.2f}"


def signed(value: float) -> str:
    return money(0) if abs(value) < 0.005 else f"{'+' if value > 0 else '−'}{money(value)}"


def cents(dollars: float) -> str:
    return f"{round(dollars * 100) + 0}c".replace("-", "−")


def energy(value: float) -> str:
    return f"{value:.1f} kWh"


def clock(time: datetime, today: Any) -> str:
    """E.g. 9:00 pm, 7:00 am tomorrow or 7:00 am Sat."""
    text = f"{(time.hour - 1) % 12 + 1}:{time.minute:02d} {'am' if time.hour < 12 else 'pm'}"
    days = (time.date() - today).days
    if days == 0:
        return text
    return f"{text} {({1: 'tomorrow', -1: 'yesterday'}).get(days) or time.strftime('%a')}"


def period(start: datetime, end: datetime, today: Any) -> str:
    first = clock(start, start.date() if start.date() == end.date() else today)
    return f"{first} – {clock(end, today)}"


def span(record: PlanRecord, block: Block, today: Any) -> str:
    """A block's times in a sentence, e.g. from 5:00 pm to 9:00 pm."""
    return "from " + period(record.time(block.start), record.time(block.end), today).replace(" – ", " to ")


# ---------- Questions ----------
@dataclass(frozen=True)
class Alternative:
    label: str      # Shown in the dropdown and as the table's column
    phrase: str     # Fits "... would leave you $1 worse off"
    force: Callable


@dataclass(frozen=True)
class Question:
    label: str
    past_label: str
    alternatives: dict[str, Alternative]
    summary: Callable[[Comparison, Alternative, Any], list[str]]
    same: str       # Why the alternative came out the same as the plan
    flow: str       # The price that would change the decision: grid_import or grid_export


def _sell_summary(c: Comparison, alternative: Alternative, today: Any) -> list[str]:
    block, record = c.block, c.record
    sold_kwh, sold_price = c.price_of_difference("grid_export", block.start, block.end, True)
    bought_kwh, bought_price = c.price_of_difference("grid_import", block.end, c.end, True)
    later_kwh, later_price = c.price_of_difference("grid_export", block.end, c.end, False)
    lines = [f"The plan sells {energy(sold_kwh)} more than the alternative {span(c.record, c.block, today)}, for about {cents(sold_price)}/kWh."]
    if bought_kwh > NOTICEABLE_KWH:
        lines.append(
            f"It buys {energy(bought_kwh)} more afterwards, for about {cents(bought_price)}/kWh."
            + (f" Each kWh sold and then bought back makes about {cents(sold_price - bought_price)}." if sold_price > bought_price else "")
        )
    if later_kwh > NOTICEABLE_KWH:
        lines.append(f"With the alternative, you'd sell {energy(later_kwh)} more later instead, but only for about {cents(later_price)}/kWh."
                     if later_price < sold_price else f"With the alternative, you'd sell {energy(later_kwh)} more later, for about {cents(later_price)}/kWh.")
    solar = min(record.next_solar_step(block.end), c.end)
    still_bought = Block(block.end, solar, "").kwh(np.maximum(c.alternative.grid_import - record.optional_load, 0.0))
    if bought_kwh > NOTICEABLE_KWH and still_bought > NOTICEABLE_KWH:
        lines.append(f"Even with the alternative, the battery couldn't last until solar takes over. You'd still buy {energy(still_bought)} for the house.")
    refilled = _solar_charge(record, c.plan, block.end, c.end) - _solar_charge(record, c.alternative, block.end, c.end)
    if refilled > NOTICEABLE_KWH:
        lines.append(f"The emptier battery then has room for {energy(refilled)} more solar.")
    return lines


def _solar_charge(record: PlanRecord, flows: Any, start: int, end: int) -> float:
    from_grid = np.maximum(flows.grid_import - record.parameters["load_forecast"], 0.0)
    return float(np.sum(np.maximum(flows.charge - from_grid, 0.0)[start:end])) * STEP_HOURS


def _wear_line(c: Comparison) -> str:
    return f"Every kWh taken from the battery also costs {cents(c.wear_price)} in battery wear, which is your Battery Discharge Cost setting."


def _house_summary(c: Comparison, alternative: Alternative, today: Any) -> list[str]:
    block = c.block
    kwh, price = c.price_of_difference("grid_import", block.start, block.end, True)
    lines = [f"The plan buys {energy(kwh)} for the house, for about {cents(price)}/kWh, and saves that energy in the battery.", _wear_line(c)]
    return lines + _saved_energy_lines(c)


def _saved_energy_lines(c: Comparison) -> list[str]:
    """What the plan does later with energy that the alternative would have used."""
    lines = []
    avoided_kwh, avoided_price = c.price_of_difference("grid_import", c.block.end, c.end, False)
    sold_kwh, sold_price = c.price_of_difference("grid_export", c.block.end, c.end, True)
    if avoided_kwh > NOTICEABLE_KWH:
        lines.append(f"Keeping it for later avoids buying {energy(avoided_kwh)} for about {cents(avoided_price)}/kWh.")
    if sold_kwh > NOTICEABLE_KWH:
        lines.append(f"Keeping it for later lets you sell {energy(sold_kwh)} more for about {cents(sold_price)}/kWh.")
    return lines


def _charge_summary(c: Comparison, alternative: Alternative, today: Any) -> list[str]:
    kwh, price = c.price_of_difference("grid_import", c.block.start, c.block.end, True)
    lines = [f"The plan buys {energy(kwh)} more {span(c.record, c.block, today)}, for about {cents(price)}/kWh."] + _saved_energy_lines(c)
    lines.append("About 10% of the energy is lost by charging and discharging the battery, and using it adds battery wear. Both are included.")
    return lines


def _hold_summary(c: Comparison, alternative: Alternative, today: Any) -> list[str]:
    kwh, price = c.price_of_difference("grid_export", c.block.start, c.block.end, False)
    needed_kwh, needed_price = c.price_of_difference("grid_import", c.block.start, c.block.end, False)
    needed = [f"The house would then need {energy(needed_kwh)} from the grid before the end of that time, for about {cents(needed_price)}/kWh."] if needed_kwh > NOTICEABLE_KWH else []
    return [f"You could sell {energy(kwh)} more {span(c.record, c.block, today)}, for about {cents(price)}/kWh.", _wear_line(c)] + needed + _saved_energy_lines(c)


def _solar_summary(c: Comparison, alternative: Alternative, today: Any) -> list[str]:
    block = c.block
    extra = float(c.alternative.soc[block.end] - c.plan.soc[block.end])
    sold_kwh, sold_price = c.price_of_difference("grid_export", block.start, block.end, True)
    lines = [f"Charging would put about {energy(extra)} more in the battery by {clock(c.record.time(block.end), today)}."]
    if sold_kwh > NOTICEABLE_KWH:
        lines.append(f"Instead, the plan sells {energy(sold_kwh)} more solar in that time, for about {cents(sold_price)}/kWh.")
    refilled = _solar_charge(c.record, c.plan, block.end, c.end) - _solar_charge(c.record, c.alternative, block.end, c.end)
    if refilled > NOTICEABLE_KWH:
        lines.append(f"The battery is charged from later solar instead: {energy(refilled)} more of it after {clock(c.record.time(block.end), today)}.")
        sold_later, later_price = c.price_of_difference("grid_export", block.end, c.end, False)
        if sold_later > NOTICEABLE_KWH:
            lines.append(f"If the battery was already full by then, that solar would be sold for about {cents(later_price)}/kWh.")
    return lines


def _curtail_summary(c: Comparison, alternative: Alternative, today: Any) -> list[str]:
    block = c.block
    wasted = (float(np.sum((c.plan.curtail - c.alternative.curtail)[block.start:block.end]))) * STEP_HOURS
    kwh, price = c.price_of_difference("grid_export", block.start, block.end, False)
    lines = [f"The plan leaves {energy(wasted)} of solar unused that could have been used or exported."]
    if kwh > NOTICEABLE_KWH:
        lines.append(
            f"The feed-in price is about {cents(price)}/kWh, so you'd pay to export it." if price < 0
            else f"The feed-in price is about {cents(price)}/kWh, so exporting it earns very little."
        )
    return lines


QUESTIONS: dict[str, Question] = {
    "sell_tonight": Question(
        "Why is it selling my battery when I'll need power later?", "Why did it sell my battery when I needed power later?",
        {"keep_tonight": Alternative("Keep it for the house tonight", "saving the battery for your house", comparison.keep_for_tonight),
         "sell_nothing": Alternative("Don't sell any battery power", "not selling any battery power", comparison.sell_nothing)},
        _sell_summary, "The battery can't hold any more for later than the plan already keeps.", "grid_export"),
    "sell_wait": Question(
        "Why isn't it waiting for a better price to sell?", "Why didn't it wait for a better price to sell?",
        {"sell_later": Alternative("Wait and sell later", "waiting to sell later", comparison.sell_later)},
        _sell_summary, "Waiting makes no difference to the plan.", "grid_export"),
    "house_on_grid": Question(
        "Why is my house running on the grid?", "Why was my house running on the grid?",
        {"battery": Alternative("Run the house from the battery", "running the house from the battery instead", comparison.house_on_battery)},
        _house_summary, "The battery can't supply any more of the house than it already does.", "grid_import"),
    "grid_charge": Question(
        "Why is it charging the battery from the grid?", "Why did it charge the battery from the grid?",
        {"no_charge_day": Alternative("Don't charge from the grid for a day", "not charging from the grid for a day", comparison.no_grid_charge_for_a_day),
         "no_charge": Alternative("Wait and charge later", "waiting to charge from the grid later", comparison.no_grid_charge)},
        _charge_summary, "Not charging makes no difference to the plan.", "grid_import"),
    "hold": Question(
        "Why isn't it selling my battery?", "Why didn't it sell my battery?",
        {"sell_now": Alternative("Sell the battery straight away", "selling the battery straight away", comparison.sell_now)},
        _hold_summary, "The battery can't sell any more than it already does, because of its power, inverter or export limits.", "grid_export"),
    "solar_not_charging": Question(
        "Why isn't solar charging my battery?", "Why didn't solar charge my battery?",
        {"charge_now": Alternative("Charge from solar", "charging from solar", comparison.charge_from_solar)},
        _solar_summary, "The battery is already charging as fast as it can, so the rest can't be stored.", "grid_export"),
    "curtail": Question(
        "Why is some of my solar being wasted?", "Why was some of my solar wasted?",
        {"use_all": Alternative("Use or export all solar", "using or exporting all of it", comparison.use_all_solar)},
        _curtail_summary, "There's nowhere for it to go: the battery, house, inverter and export limits are all reached.", "grid_export"),
    "overview": Question("What is it doing?", "What was it doing?", {}, None, "", ""),
}


def questions_for(record: PlanRecord, block: Block) -> dict[str, list[str]]:
    """The questions that make sense for a block, with their alternatives."""
    flows, limits = record.flows, record.parameters
    stored = flows.soc[block.start] - limits["soc_min"]
    selling = block.kwh(flows.battery_export) > NOTICEABLE_KWH
    charging = block.kwh(record.grid_charge) > NOTICEABLE_KWH
    can_export = limits["grid_export_limit"] > 0.1
    questions: dict[str, list[str]] = {}
    if selling:
        tonight = Block(block.end, record.next_solar_step(block.end), "")
        options = ["keep_tonight"] if tonight.kwh(record.house_on_grid) > NOTICEABLE_KWH else []
        questions["sell_tonight"] = options + ["sell_nothing"]
        questions["sell_wait"] = ["sell_later"]
    if block.kwh(record.house_on_grid) > NOTICEABLE_KWH and not charging:
        questions["house_on_grid"] = ["battery"]
    if charging:
        questions["grid_charge"] = ["no_charge_day", "no_charge"]
    if block.kwh(flows.curtail) > NOTICEABLE_KWH:
        questions["curtail"] = ["use_all"]
    if block.kwh(flows.solar_export + flows.curtail) > NOTICEABLE_KWH and limits["soc_max"] - flows.soc[block.end] > 1.0 and not selling:
        questions["solar_not_charging"] = ["charge_now"]
    if can_export and not selling and not charging and stored > 1.0:
        questions["hold"] = ["sell_now"]
    return questions or {"overview": []}


def battery_empty(record: PlanRecord, block: Block) -> bool:
    soc_min, soc_max = record.parameters["soc_min"], record.parameters["soc_max"]
    return record.flows.soc[block.start] - soc_min < max(0.5, 0.05 * (soc_max - soc_min))


# ---------- Answers ----------
def _headline(c: Comparison, alternative: Alternative) -> str:
    if c.gain > CLOSE_CALL:
        return f"Because {alternative.phrase} would leave you about {money(c.gain)} worse off."
    if c.gain >= -CLOSE_CALL:
        return f"It's a close call: {alternative.phrase} would come out about the same."
    return f"At the forecast prices, {alternative.phrase} looks about {money(c.gain)} better, but the plan has a reason not to."


def _table(c: Comparison, alternative: Alternative, today: Any) -> dict[str, Any]:
    block, record = c.block, c.record
    during = period(record.time(block.start), record.time(block.end), today)
    after = period(record.time(block.end), record.time(c.end), today)
    rows = []

    def add(label: str, start: int, end: int) -> None:
        if end <= start:
            return
        plan, other = c.totals(c.plan, start, end), c.totals(c.alternative, start, end)
        for verb in ("sold", "bought"):
            kwh = [getattr(totals, f"{verb}_kwh") for totals in (plan, other)]
            if max(kwh) >= 0.05:
                rows.append([f"{verb.capitalize()} {label}"] + [f"{energy(k)}, {signed(getattr(totals, verb))}" for k, totals in zip(kwh, (plan, other))])

    add(during, block.start, block.end)
    add(after, block.end, c.end)
    both = (c.plan, c.alternative)
    if c.wear_price > 0 and min(c.wear(flows) for flows in both) < -0.005:
        rows.append(["Battery wear"] + [signed(c.wear(flows)) for flows in both])
    if record.parameters["demand_peak_price"] > 0:
        rows.append(["Demand charge"] + [signed(c.demand[id(flows)]) for flows in both])
    rows.append(["Result"] + [signed(c.result(flows)) for flows in both])
    rows.append([f"Battery at {clock(record.time(c.end), today)}"] + [energy(flows.soc[c.end]) for flows in both])
    return {"columns": [period(record.time(block.start), record.time(c.end), today), "The plan", alternative.label], "rows": rows}


def _follow_ups(c: Comparison, question_id: str, question: Question, today: Any, past: bool) -> list[dict[str, str]]:
    block, record = c.block, c.record
    answers: list[dict[str, str]] = []

    def add(ask: str, answer: str) -> None:
        answers.append({"question": ask, "answer": answer})

    if c.gain < -CLOSE_CALL:
        from_prices = c.adjusted_gain - c.gain
        if from_prices >= c.decision_gain - c.adjusted_gain:
            add("Why not pick the better one?", "Forecast prices get less reliable the further ahead they are, so the plan values later prices a little less favourably. "
                "That was enough to change this decision.")
        else:
            add("Why not pick the better one?", "The plan gives a small bonus for keeping energy in the battery, mostly for it being full when solar ends for the day. "
                "It's protection against forecasts being wrong, and it was enough to change this decision.")

    selling = question_id in ("sell_tonight", "sell_wait")
    wear_difference = c.wear(c.plan) - c.wear(c.alternative) # + when the plan wears the battery less
    if selling:
        floor = record.parameters["soc_min"]
        end_soc = [flows.soc[c.end] for flows in (c.plan, c.alternative)]
        if c.settled and max(end_soc) - floor < 1.0:
            add("Isn't it wasteful to empty the battery?", f"It's down to about {energy(end_soc[0])} by {clock(record.time(c.end), today)} either way. "
                "What changes is whether that energy is sold, or used by your house.")
        if c.wear_price > 0:
            add("Doesn't selling wear the battery more?", "No. About the same amount is discharged either way." if abs(wear_difference) < 0.03
                else f"Yes, by about {money(wear_difference)}, and that's already included in the result." if wear_difference < 0
                else f"No. The plan uses the battery slightly less over this time, by about {money(wear_difference)} of wear.")
        next_day = slice(block.end, min(block.end + 288, len(record)))
        peaks = [float(np.max(flows.soc[next_day])) for flows in (c.plan, c.alternative)]
        if block.end < len(record):
            peak_time = record.time(block.end + int(np.argmax(c.plan.soc[next_day] >= peaks[0] - 0.1)))
            if peaks[0] - c.plan.soc[block.end] > 1.0 and abs(peaks[0] - peaks[1]) < 1.0:
                add("Will the battery recover?", f"Yes. It's forecast to reach {energy(peaks[0])} by {clock(peak_time, today)}, about the same as with the alternative.")
            elif peaks[1] - peaks[0] >= 1.0:
                add("Will the battery recover?", f"Not as far. It's forecast to reach {energy(peaks[0])} over the next day, compared with {energy(peaks[1])}. The cost of that is included.")

    tipping = c.tipping_price(question.flow)
    if tipping:
        now, tip = tipping
        kind = "feed-in" if question.flow == "grid_export" else "import"
        if abs(tip - now) >= 0.005 and -1 < tip < 20:
            add("What would have changed its mind?" if past else "What would change its mind?",
                f"An average {kind} price {'above' if tip > now else 'below'} about {cents(tip)}/kWh {span(c.record, c.block, today)}. "
                f"{'It was forecast to be' if past else 'It\'s forecast to be'} about {cents(now)}/kWh.")

    risk = _risk(c, selling, today)
    if risk:
        add("What could go wrong?", risk)
    return answers


def _risk(c: Comparison, selling: bool, today: Any) -> Optional[str]:
    block = c.block
    bought_kwh, bought_price = c.price_of_difference("grid_import", block.end, c.end, True)
    text = ""
    if selling and bought_kwh > NOTICEABLE_KWH and c.gain > 0:
        text = f"If the price to buy it back averages more than about {cents(bought_price + c.gain / bought_kwh)}/kWh, the alternative would have been better. "
    text += "It relies on the price, solar and house load forecasts. The plan is made again every 5 minutes as they change"
    text += ", but energy that's already been sold can't be recovered." if selling else "."
    if const.LOAD_INFLATION_PERCENTAGE > 0:
        text += f" It allows for your house using {const.LOAD_INFLATION_PERCENTAGE:g}% more than forecast."
    return text


def _chart(c: Comparison, alternative: Alternative) -> dict[str, Any]:
    record, start, end = c.record, c.block.start, min(max(c.end, c.block.end) + 12, len(c.record))
    end = min(end, start + 2 * 288)
    return {
        "time": [record.time(step).isoformat() for step in range(start, end)],
        "plan_soc": np.round(c.plan.soc[start:end], 2).tolist(), "alternative_soc": np.round(c.alternative.soc[start:end], 2).tolist(),
        "alternative": alternative.label,
        "prices_buy": np.round(record.prices_buy[start:end] * 100, 1).tolist(), "prices_sell": np.round(record.prices_sell[start:end] * 100, 1).tolist(),
        "soc_min": record.parameters["soc_min"], "soc_max": record.parameters["soc_max"],
    }


def answer(model: comparison.AlternativeModel, record: PlanRecord, block: Block, question_id: str, alternative_id: str, today: Any, past: bool = False) -> dict[str, Any]:
    """Answer a question by comparing the plan with an alternative."""
    question = QUESTIONS[question_id]
    alternative = question.alternatives[alternative_id]
    c = Comparison(model, record, block, alternative.force)
    result = {"title": question.past_label if past else question.label, "notes": []}
    moved = sum(float(np.sum(np.abs(getattr(c.plan, flow) - getattr(c.alternative, flow)))) for flow in ("grid_import", "grid_export", "curtail")) * STEP_HOURS
    if moved < 0.2:
        return {**result, "headline": "There isn't a real alternative.", "summary": [question.same]}
    result.update(
        headline=_headline(c, alternative), summary=question.summary(c, alternative, today),
        table=_table(c, alternative, today), follow_ups=_follow_ups(c, question_id, question, today, past), chart=_chart(c, alternative),
    )
    if not c.settled:
        result["notes"].append("The two options don't fully settle back to the same place, so this compares them over the whole 7 day plan.")
    if np.max(record.optional_load[block.start:c.end], initial=0.0) > const.POWER_THRESHOLD_KW:
        result["notes"].append("Your optional loads, such as an EV or hot water, run at their planned times in both options.")
    return result


def empty_battery_answer(record: PlanRecord, block: Block, title: str, history_known: bool) -> dict[str, Any]:
    """For a house on the grid with an empty battery, when there's no earlier sale to explain it."""
    reason = ("It wasn't sold to the grid over the last day, so your house used what was stored, and there wasn't enough spare solar or cheap power to refill it."
              if history_known else "How it got there isn't known, as decisions from before MPC Energy last started aren't kept.")
    return {
        "title": title, "headline": "Because the battery is at its minimum level.", "notes": [],
        "summary": [f"It's at about {energy(record.flows.soc[block.start])}, and the plan never goes below your backup level of {energy(record.parameters['soc_min'])}.", reason],
    }


MODE_MEANINGS = {
    "Self Consumption": "Solar and the battery supply the house. Spare solar charges the battery.",
    "Exporting Excess Solar": "Solar supplies the house and charges the battery. The rest is exported.",
    "Exporting All Solar": "Solar is exported, and the battery isn't charged from it unless there's more than the inverter can use.",
    "Dispatching": "The battery is discharging to the grid.",
    "Grid Import": "The grid is supplying the house and charging the battery.",
    "Partial Grid Import": "The grid covers what solar can't, and the battery isn't discharged.",
    "Solar To Load": "Solar supplies the house only. The battery isn't charged.",
}


def overview(record: PlanRecord, block: Block, today: Any, past: bool) -> dict[str, Any]:
    question = QUESTIONS["overview"]
    flows = record.flows
    return {
        "title": question.past_label if past else question.label, "headline": f"{block.mode} {span(record, block, today)}.", "notes": [],
        "summary": [MODE_MEANINGS.get(block.mode, ""), f"Very little is bought, sold or curtailed, and there's little stored to sell, so there's no other choice worth comparing. "
                    f"The battery goes from {energy(flows.soc[block.start])} to {energy(flows.soc[block.end])}."],
    }


