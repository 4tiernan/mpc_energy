# Answers questions from the dashboard's Decision Explainer page. Comparisons are only solved when someone asks.
import json
import queue
import re
import time
from datetime import timedelta
from typing import Any, Optional

import paho.mqtt.client as mqtt

import config_manager
import const
from decision_explainer import answers, topics
from decision_explainer.comparison import AlternativeModel
from decision_explainer.plan_record import Block, PlanHistory, PlanRecord, plan_blocks
from mpc_logger import logger

PLAN_HOURS = 36         # How far into the plan can be asked about
EARLIER_SALE_HOURS = 18 # How far back to look for why the battery is empty
MAX_WAITING = 5
MAX_REQUEST_AGE_S = 90  # The page has stopped waiting by then
MAX_SAVED_ANSWERS = 50
_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


class DecisionExplainer:
    """Records each plan and answers questions about them. Everything except receiving a request runs in the main loop."""

    def __init__(self, mpc: Any, ha_mqtt: Any, override_manager: Any, client: Any = None):
        self.mpc, self.ha_mqtt, self.override_manager = mpc, ha_mqtt, override_manager
        self.history = PlanHistory()
        self.requests: queue.Queue = queue.Queue(maxsize=MAX_WAITING)
        self._model: Optional[AlternativeModel] = None
        self._answers: dict[tuple, dict[str, Any]] = {}
        self.client = client or self._connect()
        mpc.plan_listener = self.on_plan

    def _connect(self) -> Any:
        client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
        client.username_pw_set(config_manager.MQTT_USER, config_manager.MQTT_PASS)
        client.on_connect = lambda client, *args: client.subscribe(topics.REQUEST, qos=1) # Also after a reconnect
        client.on_message = self.on_request
        client.connect_async(const.MQTT_HOST, const.MQTT_PORT)
        client.loop_start()
        return client

    def on_request(self, client: Any, userdata: Any, message: Any) -> None:
        """Runs in the MQTT thread, so it only queues the request."""
        try:
            request = json.loads(message.payload)
            if not _REQUEST_ID.fullmatch(request["id"]):
                return
            request = {key: str(request.get(key) or "") for key in ("id", "block", "question", "alternative")}
        except (ValueError, KeyError, TypeError, AttributeError):
            logger.debug("Ignored an invalid Decision Explainer request.")
            return
        try:
            self.requests.put_nowait({**request, "received": time.time()})
        except queue.Full:
            self._respond(request["id"], {"error": "Too many questions are waiting. Please try again in a minute."})

    def on_plan(self, output: dict[str, Any]) -> None:
        """Record a new plan. Called by the MPC, so it must never raise."""
        try:
            self.history.add(PlanRecord.from_mpc(self.mpc, output, self._not_controlling()))
            self._answers.clear()
            self.client.publish(topics.MENU, json.dumps(self.menu()), retain=True)
        except Exception as e:
            logger.warning(f"Couldn't record the plan for the Decision Explainer. Error: {e}")

    def _not_controlling(self) -> Optional[str]:
        if self.ha_mqtt.automatic_control_switch.state != True:
            return "Automatic Control was off"
        if self.override_manager.state["active"]:
            return f"a manual override was set to {self.override_manager.state['mode']}"
        if self.ha_mqtt.energy_controller_selector.state != "MPC":
            return f"Energy Controller was set to {self.ha_mqtt.energy_controller_selector.state}"
        return None

    def _plan_blocks(self) -> list[tuple[str, Block]]:
        plan = self.history.latest
        blocks = plan_blocks(plan.modes, PLAN_HOURS * 12)
        return [("now" if block.start == 0 else f"plan {plan.time(block.start).isoformat()}", block) for block in blocks]

    def menu(self) -> dict[str, Any]:
        """What can be asked about: now, the rest of the plan's next 36 hours, then the last 24 hours."""
        plan = self.history.latest
        today = plan.start.date()
        entries = []

        def add(key: str, record: PlanRecord, block: Block, label: str, past: bool) -> None:
            questions = []
            for question_id, alternative_ids in answers.questions_for(record, block).items():
                question = answers.QUESTIONS[question_id]
                questions.append({"id": question_id, "label": question.past_label if past else question.label,
                                  "alternatives": [{"id": a, "label": question.alternatives[a].label} for a in alternative_ids]})
            entries.append({"key": key, "label": label, "questions": questions})

        for key, block in self._plan_blocks():
            if key == "now":
                label = f"Now: {block.mode} until {answers.clock(plan.time(block.end), today)}"
            else:
                label = f"Planned: {answers.period(plan.time(block.start), plan.time(block.end), today)}, {block.mode}"
            add(key, plan, block, label, False)
        for past in self.history.past_blocks():
            label = f"Earlier: {answers.period(past.start, past.end, today)}, {past.mode}" + (" (planned, but not used)" if past.not_controlling else "")
            record = past.record
            add(f"past {past.start.isoformat()}", record, plan_blocks(record.modes, 1)[0], label, True)
        return {"blocks": entries}

    def run_pending(self) -> None:
        """Answer one question, if any are waiting. Takes about a second, so only call it when the main loop has time to spare."""
        try:
            request = self.requests.get_nowait()
        except queue.Empty:
            return
        if time.time() - request["received"] > MAX_REQUEST_AGE_S:
            return
        key = (request["block"], request["question"], request["alternative"])
        try:
            if key not in self._answers:
                start = time.time()
                response = self.explain(*key)
                if len(self._answers) >= MAX_SAVED_ANSWERS:
                    self._answers.clear()
                self._answers[key] = response
                logger.debug(f"Decision Explainer answered '{request['question']}' in {time.time() - start:.2f} seconds.")
            response = self._answers[key]
        except LookupError:
            response = {"error": "The plan has changed since the page loaded. Please choose again."}
        except Exception as e:
            logger.warning(f"The Decision Explainer couldn't answer '{request['question']}'. Error: {e}")
            response = {"error": "This couldn't be worked out. The app's log has the details."}
        self._respond(request["id"], response)

    def _respond(self, request_id: str, response: dict[str, Any]) -> None:
        self.client.publish(f"{topics.RESPONSE}/{request_id}", json.dumps(response, default=float), qos=1)

    def _find(self, key: str) -> tuple[PlanRecord, Block, bool]:
        if self.history.latest:
            if key.startswith("past "):
                for past in self.history.past_blocks():
                    if key == f"past {past.start.isoformat()}":
                        record = past.record
                        return record, plan_blocks(record.modes, 1)[0], True
            else:
                for block_key, block in self._plan_blocks():
                    if key == block_key:
                        return self.history.latest, block, False
        raise LookupError(key)

    def explain(self, block_key: str, question_id: str, alternative_id: str) -> dict[str, Any]:
        record, block, past = self._find(block_key)
        available = answers.questions_for(record, block)
        if question_id not in available or (available[question_id] and alternative_id not in available[question_id]):
            raise LookupError(question_id)
        today = self.history.latest.start.date()

        if question_id == "overview":
            response = answers.overview(record, block, today, past)
        elif question_id == "house_on_grid" and answers.battery_empty(record, block):
            response = self._explain_empty_battery(record, block, today, past)
        else:
            response = answers.answer(self._get_model(record), record, block, question_id, alternative_id, today, past)

        if record.not_controlling:
            response["notice"] = f"The plan wasn't in control, as {record.not_controlling}. This explains what it would have done."
        response["plan_time"] = answers.clock(record.start, today)
        return response

    def _explain_empty_battery(self, record: PlanRecord, block: Block, today: Any, past: bool) -> dict[str, Any]:
        """The battery can't run the house, so explain the sale that emptied it."""
        question = answers.QUESTIONS["house_on_grid"]
        title = question.past_label if past else question.label
        sale = self._earlier_sale(record, block)
        if sale is None:
            first = self.history.first_start
            known = first is not None and record.time(block.start) - first >= timedelta(hours=EARLIER_SALE_HOURS)
            return answers.empty_battery_answer(record, block, title, known)
        sale_record, sale_block, sale_past = sale
        alternative_id = answers.questions_for(sale_record, sale_block)["sell_tonight"][0]
        response = answers.answer(self._get_model(sale_record), sale_record, sale_block, "sell_tonight", alternative_id, today, sale_past)
        when = answers.span(sale_record, sale_block, today)
        was = "was" if past or block.start == 0 else "will be"
        response["title"] = title
        response["summary"].insert(0, f"The battery {was} at its minimum level by then, so the grid has to supply the house. "
                                      f"That comes from selling the battery {when}. This compares selling it with keeping it.")
        if sale_past and sale_record.not_controlling:
            response["notes"].append(f"The plan wasn't in control when the battery was sold, as {sale_record.not_controlling}.")
        return response

    def _earlier_sale(self, record: PlanRecord, block: Block) -> Optional[tuple[PlanRecord, Block, bool]]:
        """The last sale before a block, from the same plan or the ones before it."""
        for earlier in reversed(plan_blocks(record.modes, block.start)):
            if earlier.end <= block.start and "sell_tonight" in answers.questions_for(record, earlier):
                return record, earlier, False
        since = record.time(block.start) - timedelta(hours=EARLIER_SALE_HOURS)
        for past in self.history.past_blocks():
            if past.start < record.start and past.end > since:
                sale_record = past.record
                sale_block = plan_blocks(sale_record.modes, 1)[0]
                if "sell_tonight" in answers.questions_for(sale_record, sale_block):
                    return sale_record, sale_block, True
        return None

    def _get_model(self, record: PlanRecord) -> AlternativeModel:
        """Built when it's first needed, then kept."""
        if self._model is None or self._model.steps != len(record):
            self._model = AlternativeModel(self.mpc, len(record))
        return self._model
