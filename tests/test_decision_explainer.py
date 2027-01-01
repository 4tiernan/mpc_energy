import importlib
import json
import types

import cvxpy as cp
import numpy as np
import pytest

from explainer_helpers import make_explainer, run_plan
from test_effective_price import make_mpc, mpc_module  # noqa: F401 (mpc_module is a fixture)

MENU = "home/mpc/explainer/menu"


def evening(peak, other):
    return lambda hour: peak if 17 <= hour < 21 else other


EVENING_SALE = dict(hour=18, soc=19, buy=evening(0.55, 0.25), sell=evening(0.45, 0.02), uncertainty=1.0) # Just after solar ends


@pytest.fixture(scope="module")
def service(mpc_module):  # noqa: F811
    return importlib.import_module("decision_explainer.service")


@pytest.fixture(scope="module")
def shared_mpc(mpc_module):  # noqa: F811
    return make_mpc(mpc_module)


@pytest.fixture
def explain(mpc_module, service, shared_mpc, monkeypatch):  # noqa: F811
    """Returns a function that makes a plan, and the explainer it's recorded in."""
    explainer = make_explainer(service, shared_mpc)
    explainer.run = lambda **plan: run_plan(mpc_module, shared_mpc, monkeypatch, **plan)
    return explainer


def questions(explainer, key="now"):
    block = next(block for block in explainer.client.published[MENU]["blocks"] if block["key"] == key)
    return {question["id"]: [alternative["id"] for alternative in question["alternatives"]] for question in block["questions"]}


def key_of(explainer, text):
    return next(block["key"] for block in explainer.client.published[MENU]["blocks"] if text in block["label"])


def row(answer, start):
    return next(row[1:] for row in answer["table"]["rows"] if row[0].startswith(start))


def dollars(text):
    return float(text.split(", ")[-1].replace("−", "-").replace("$", "").replace("+", ""))


def follow_up(answer, start):
    return next(item["answer"] for item in answer["follow_ups"] if item["question"].startswith(start))


# ---------- Answers ----------
def test_evening_sale(explain):
    explain.run(**EVENING_SALE)
    assert questions(explain)["sell_tonight"] == ["keep_tonight", "sell_nothing"]
    answer = explain.explain("now", "sell_tonight", "keep_tonight")

    # What the house needs overnight is sold for 45c, then bought back for 25c
    plan, alternative = (dollars(value) for value in row(answer, "Result"))
    bought = float(row(answer, "Bought")[0].split()[0])
    assert 6.5 < bought < 8.0 # 0.8 kW from 9pm until solar takes over
    assert plan - alternative == pytest.approx(bought * 0.20, abs=0.05)
    assert f"${plan - alternative:.2f}" in answer["headline"] and "worse off" in answer["headline"]
    assert "45c" in answer["summary"][0] and "25c" in answer["summary"][1]
    assert follow_up(answer, "Doesn't selling wear").startswith("No.")
    assert "45c" in follow_up(answer, "What could go wrong")
    json.dumps(answer, default=float)


@pytest.mark.parametrize("plan, question, alternative, expected", [
    pytest.param(dict(hour=11, soc=5, buy=lambda h: 0.06 if 10 <= h < 15 else evening(0.55, 0.30)(h), sell=evening(0.35, 0.02), solar_peak=2),
                 "grid_charge", "no_charge_day", "worse off", id="charging from the grid"),
    pytest.param(dict(hour=17, soc=18, buy=evening(0.50, 0.30), sell=lambda h: 0.40 if 18 <= h < 21 else 0.05), "hold", "sell_now", "worse off", id="saving for a better price"),
    pytest.param(dict(hour=9, soc=20, buy=evening(0.50, 0.30), sell=lambda h: -0.05 if h < 14 else 0.10), "curtail", "use_all", "worse off", id="curtailing"),
    pytest.param(dict(hour=8, soc=5, buy=evening(0.50, 0.30), sell=lambda h: 0.20 if h < 10 else 0.02, solar_peak=9), "solar_not_charging", "charge_now", "worse off", id="exporting solar first"),
    pytest.param(dict(hour=12, soc=12, buy=lambda h: 0.01, sell=lambda h: 0.0, solar_peak=0), "house_on_grid", "battery", "worse off", id="grid is cheaper than battery wear"),
])
def test_other_questions(explain, plan, question, alternative, expected):
    explain.run(**plan)
    assert alternative in questions(explain)[question]
    answer = explain.explain("now", question, alternative)
    assert expected in answer["headline"]
    result = [dollars(value) for value in row(answer, "Result")]
    assert result[0] > result[1]


def test_every_answer_agrees_with_the_optimiser(explain):
    """The plan is the best option by its own measure. Comparison raises if an alternative beats it."""
    explain.run(**{**EVENING_SALE, "hour": 17})
    for block in explain.client.published[MENU]["blocks"][:6]:
        for question in block["questions"]:
            for alternative in question["alternatives"] or [{"id": ""}]:
                answer = explain.explain(block["key"], question["id"], alternative["id"])
                for row_ in answer.get("table", {"rows": []})["rows"]:
                    if row_[0] == "Result": # The money in the table adds up
                        for column in (1, 2):
                            parts = [dollars(r[column]) for r in answer["table"]["rows"] if r[0].startswith(("Sold", "Bought", "Battery wear", "Demand"))]
                            assert sum(parts) == pytest.approx(dollars(row_[column]), abs=0.03)


def test_alternative_follows_the_plan_until_the_block_starts(mpc_module, service, monkeypatch):  # noqa: F811
    # The battery has little to spare, so preparing earlier than the block would make the alternative look better than the plan
    mpc = make_mpc(mpc_module, demand_tarrif=True)
    explainer = make_explainer(service, mpc)
    run_plan(mpc_module, mpc, monkeypatch, hour=17, soc=6, buy=evening(0.55, 0.25), sell=evening(0.45, 0.02), demand_price=5.0)
    answer = explainer.explain(key_of(explainer, "Dispatching"), "sell_tonight", "keep_tonight")
    assert "worse off" in answer["headline"]
    assert row(answer, "Demand charge") == ["$0.00", "$0.00"]


def test_optional_loads_stay_at_their_planned_times(mpc_module, service, monkeypatch):  # noqa: F811
    class EV:
        name, debias_load = "EV", False

        def build_cvxpy(self, mpc):
            self.power = cp.Variable(int(mpc.N_5min), nonneg=True)
            return [self.power <= 7, cp.sum(self.power[72:132]) * mpc.dt_5min >= 20], 0.001 * cp.sum(self.power), self.power # 20 kWh from midnight to 5am

        def update_mpc_values(self, mpc, time_index): pass

        def plan_notice(self): return None

        def get_results(self, dt): return {"raw_power": self.power.value.tolist(), "power": self.power.value.tolist()}

    ev = EV()
    mpc = make_mpc(mpc_module, loads=[ev])
    explainer = make_explainer(service, mpc)
    run_plan(mpc_module, mpc, monkeypatch, **EVENING_SALE)
    record = explainer.history.latest
    assert record.optional_load.sum() / 12 == pytest.approx(20, abs=0.1)
    answer = explainer.explain("now", "sell_tonight", "keep_tonight")
    assert any("optional loads" in note for note in answer["notes"])
    bought = [float(value.split()[0]) for value in row(answer, "Bought")]
    assert bought[1] >= 19.9 # Still charges the EV from the grid, and only the house from the battery
    assert bought[0] > bought[1] + 5


# ---------- Earlier decisions ----------
def test_grid_use_overnight_is_explained_by_the_earlier_sale(explain):
    for step in range(3):
        explain.run(**{**EVENING_SALE, "hour": 18 + step / 12, "soc": 19 - step / 2})
    explain.run(**{**EVENING_SALE, "hour": 22, "soc": 2.0})
    answer = explain.explain("now", "house_on_grid", "battery")
    assert "from 6:00 pm" in answer["summary"][0]
    assert dollars(row(answer, "Result")[0]) > dollars(row(answer, "Result")[1])


def test_empty_battery_without_a_known_sale(explain):
    explain.run(**{**EVENING_SALE, "hour": 22, "soc": 2.0})
    answer = explain.explain("now", "house_on_grid", "battery")
    assert "minimum level" in answer["headline"] and "isn't known" in answer["summary"][1]


def test_yesterdays_sale_can_still_be_asked_about(explain):
    for step in range(4):
        explain.run(**{**EVENING_SALE, "hour": 18 + step / 12, "soc": 19 - step / 2})
    explain.run(**{**EVENING_SALE, "hour": 9, "soc": 2.0, "day": 7})
    key = key_of(explain, "Earlier: 6:00 pm")
    assert key.startswith("past ")
    answer = explain.explain(key, "sell_tonight", "keep_tonight")
    assert answer["title"].startswith("Why did it") and answer["plan_time"] == "6:00 pm yesterday"
    assert "worse off" in answer["headline"]


@pytest.mark.parametrize("settings, text", [(dict(automatic_control=False), "Automatic Control was off"), (dict(override="Self Consumption"), "manual override")])
def test_says_when_the_plan_was_not_in_control(mpc_module, service, shared_mpc, monkeypatch, settings, text):  # noqa: F811
    explainer = make_explainer(service, shared_mpc, **settings)
    run_plan(mpc_module, shared_mpc, monkeypatch, **EVENING_SALE)
    assert text in explainer.explain("now", "sell_tonight", "keep_tonight")["notice"]


# ---------- Keeping out of the way of the live plan ----------
def test_answering_does_not_change_the_live_plan(explain, shared_mpc):
    explain.run(**EVENING_SALE)
    problem, parameters = shared_mpc.prob, {p.name(): np.copy(p.value) for p in shared_mpc.prob.parameters()}
    variables = [np.copy(v.value) for v in shared_mpc.prob.variables()]
    explain.explain("now", "sell_tonight", "sell_nothing")
    assert shared_mpc.prob is problem
    for p in problem.parameters():
        np.testing.assert_array_equal(p.value, parameters[p.name()])
    for v, before in zip(problem.variables(), variables):
        np.testing.assert_array_equal(v.value, before)


def test_failing_to_record_a_plan_does_not_stop_it(explain, monkeypatch):
    monkeypatch.setattr(explain.history, "add", lambda record: 1 / 0)
    assert explain.run(**EVENING_SALE)["plan_modes"][0] == "Dispatching"


# ---------- Requests ----------
def ask(explainer, **request):
    payload = json.dumps({"id": "abc", "block": "now", "question": "sell_tonight", "alternative": "keep_tonight", **request})
    explainer.on_request(None, None, types.SimpleNamespace(payload=payload))
    explainer.run_pending()
    return explainer.client.published.get("home/mpc/explainer/response/abc")


def test_requests_are_only_solved_once_for_each_plan(explain, service, monkeypatch):
    explain.run(**EVENING_SALE)
    solved, answer = [], service.answers.answer
    monkeypatch.setattr(service.answers, "answer", lambda *args: solved.append(1) or answer(*args))
    explain.run_pending() # Nothing to do
    assert "worse off" in ask(explain)["headline"] and ask(explain) and len(solved) == 1
    explain.run(**EVENING_SALE)
    ask(explain)
    assert len(solved) == 2


@pytest.mark.parametrize("request_", [dict(block="plan 2020"), dict(block="past 2020"), dict(question="grid_charge"), dict(alternative="nope"), dict(question="__class__")])
def test_requests_that_no_longer_fit_the_plan(explain, request_):
    explain.run(**EVENING_SALE)
    assert "choose again" in ask(explain, **request_)["error"]


@pytest.mark.parametrize("payload", ["", "[]", "{}", "3", '{"id": 5}', '{"id": "a/b"}', '{"id": "#"}'])
def test_invalid_requests_are_ignored(explain, payload):
    explain.on_request(None, None, types.SimpleNamespace(payload=payload))
    assert explain.requests.empty()


def test_too_many_requests(explain, service):
    for i in range(service.MAX_WAITING + 1):
        explain.on_request(None, None, types.SimpleNamespace(payload=json.dumps({"id": f"r{i}"})))
    assert "try again" in explain.client.published[f"home/mpc/explainer/response/r{service.MAX_WAITING}"]["error"]


# ---------- Blocks ----------
def test_plan_blocks(service):
    a, b = "Self Consumption", "Dispatching"
    blocks = service.plan_blocks([a] * 12 + [b] + [a] * 12 + [b] * 12 + [a] * 5, steps=30)
    assert [(block.start, block.end, block.mode) for block in blocks] == [(0, 25, a), (25, 37, b)] # The single step is joined, and the last block is whole
    assert [(block.start, block.end) for block in service.plan_blocks([a] + [b] * 12, steps=13)] == [(0, 1), (1, 13)] # What it's doing now is always kept
