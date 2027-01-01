from unittest.mock import MagicMock

import pytest

from test_main_loop import load_functions


class Restarted(Exception):
    """Stands in for handle_restart replacing the process, to get out of the wait loop."""


class Clock:
    def __init__(self): self.now = 0
    def time(self): return self.now
    def sleep(self, seconds): self.now += seconds


def run_check(states, seconds=5, switch=lambda now: True, plant=None, ha=None):
    """Run the startup check, restarting after the given time if it's waiting. Returns whether it waited, and its mocks."""
    clock, plant, ha, ha_mqtt = Clock(), plant or MagicMock(), ha or MagicMock(), MagicMock()

    def get_state(entity_id):
        current = states(clock.now) if callable(states) else states
        if entity_id not in current:
            raise Exception("not found")
        return current[entity_id]

    def handle_restart():
        if clock.now >= seconds:
            raise Restarted
        ha_mqtt.automatic_control_switch.state = switch(clock.now)

    ha.get_state.side_effect = get_state
    config = MagicMock(**{f"solcast_forecast_day_{day}_entity_id": f"sensor.day_{day}" for day in range(4, 8)})
    main = load_functions(
        "check_solcast_day_entities", "find_solcast_day_problems", "report_solcast_day_problems", "wait_in_self_consumption", time=clock, ha_mqtt=ha_mqtt, config_manager=config,
        logger=MagicMock(), handle_restart=handle_restart, GetPlant=MagicMock(return_value=plant),
        HAAPIError=Exception, SOLCAST_NOTIFICATION_ID="solcast",
    )
    try:
        main["check_solcast_day_entities"](ha)
        return False, plant, ha
    except Restarted:
        return True, plant, ha


GOOD = {f"sensor.day_{day}": {"attributes": {"detailedForecast": []}} for day in (5, 6, 7)}
MISSING_DAY_7 = {k: v for k, v in GOOD.items() if k != "sensor.day_7"}


def test_passing_check_dismisses_the_notification_and_leaves_the_plant():
    waited, plant, ha = run_check(GOOD)
    assert not waited
    ha.call_service.assert_called_once_with("persistent_notification", "dismiss", {"notification_id": "solcast"})
    ha.create_persistent_notification.assert_not_called()
    plant.self_consumption.assert_not_called()


def test_failing_check_notifies_and_sets_self_consumption_once():
    waited, plant, ha = run_check(MISSING_DAY_7, seconds=120)
    assert waited
    ha.create_persistent_notification.assert_called_once()
    message = ha.create_persistent_notification.call_args.kwargs["message"]
    assert "sensor.day_7" in message and "sensor.day_5" not in message
    plant.self_consumption.assert_called_once()


@pytest.mark.parametrize("switch, controlled", [(lambda now: False, 0), (lambda now: now >= 3, 1)])
def test_only_controls_the_plant_with_automatic_control_on(switch, controlled):
    _, plant, _ = run_check(MISSING_DAY_7, seconds=10, switch=switch)
    assert plant.self_consumption.call_count == controlled


def test_self_consumption_is_retried_after_an_error():
    plant = MagicMock()
    plant.self_consumption.side_effect = [Exception("offline"), None]
    run_check(MISSING_DAY_7, seconds=100, plant=plant)
    assert plant.self_consumption.call_count == 2


def test_failed_notification_still_sets_self_consumption():
    ha = MagicMock()
    ha.create_persistent_notification.side_effect = Exception("failed")
    _, plant, _ = run_check(MISSING_DAY_7, ha=ha)
    plant.self_consumption.assert_called_once()


def test_startup_continues_once_the_entities_appear():
    waited, plant, ha = run_check(lambda now: GOOD if now >= 90 else MISSING_DAY_7, seconds=300)
    assert not waited
    plant.self_consumption.assert_called_once()
    ha.create_persistent_notification.assert_called_once()
    ha.call_service.assert_called_once_with("persistent_notification", "dismiss", {"notification_id": "solcast"})


def test_keeps_waiting_if_home_assistant_goes_down_during_a_recheck():
    ha = MagicMock()
    ha.check_api_running.side_effect = [True, False, True] # First check, then the rechecks at 60 and 120 seconds
    waited, _, _ = run_check(lambda now: GOOD if now >= 150 else MISSING_DAY_7, seconds=300, ha=ha)
    assert not waited
