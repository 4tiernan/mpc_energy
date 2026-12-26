import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

from mpc_logger import NO_BANNER, STICKY
from recent_issues import MAX_ISSUES, SHOW_FOR_S, RecentIssuesHandler, load_recent_issues


@pytest.fixture
def log(tmp_path):
    logger = logging.Logger("test")
    logger.path = str(tmp_path / "issues.json")
    logger.addHandler(RecentIssuesHandler(logger.path))
    return logger


def messages(log, **kwargs):
    return [(i["level"], i["message"], i["count"]) for i in load_recent_issues(log.path, **kwargs)]


def test_repeats_are_grouped_and_errors_are_first(log):
    log.error("Solve failed")
    log.warning("Load is -2.52 kW")
    log.warning("Load is -3.1 kW")
    log.info("Not an issue")
    log.warning("Automatic Control turned on.", extra=NO_BANNER)
    assert messages(log) == [("error", "Solve failed", 1), ("warning", "Load is -3.1 kW", 2)]


def test_different_entities_are_not_grouped(log):
    log.warning("sensor.plug_1 failed")
    log.warning("sensor.plug_2 failed")
    log.error("Day 5 is in Wh", extra=STICKY)
    log.error("Day 6 is in Wh", extra=STICKY)
    assert len(messages(log)) == 4


def test_old_issues_are_hidden_unless_sticky(log):
    log.error("Wrong unit", extra=STICKY)
    log.error("Glitch")
    last_seen = load_recent_issues(log.path)[0]["last_seen"]
    assert messages(log, now=last_seen + SHOW_FOR_S + 60) == [("error", "Wrong unit", 1)]


def test_sticky_issues_survive_the_limit(log):
    log.error("Wrong unit", extra=STICKY)
    for i in range(MAX_ISSUES + 10):
        log.warning(f"sensor.plug_{i} failed")
    found = messages(log)
    assert len(found) == MAX_ISSUES and found[0][1] == "Wrong unit"


def test_restart_clears_issues_and_bad_files_are_ignored(log, tmp_path):
    log.error("Old run")
    RecentIssuesHandler(log.path)
    assert messages(log) == []
    assert load_recent_issues(str(tmp_path / "missing.json")) == []
    (tmp_path / "bad.json").write_text("not json")
    assert load_recent_issues(str(tmp_path / "bad.json")) == []
