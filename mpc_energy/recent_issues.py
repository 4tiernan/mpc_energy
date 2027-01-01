# Keeps the controller's recent warnings and errors in a file, so the dashboard (a separate process) can show them.
import json
import logging
import os
import re
import tempfile
import time
from typing import Any

ISSUES_PATH = os.path.join(tempfile.gettempdir(), "mpc_energy_recent_issues.json") # Not in /data, as it's only for this run
SHOW_FOR_S = 60 * 60 # Hide an issue once it hasn't happened for this long
MAX_ISSUES = 50

# Numbers on their own, but not ones in names such as sensor.plug_2
_NUMBER = re.compile(r"(?<![\w.])-?\d+(?:\.\d+)?(?![\w])")


class RecentIssuesHandler(logging.Handler):
    """Logging handler that groups repeats of a message (even if its numbers change) and saves them for the dashboard."""

    def __init__(self, path: str = ISSUES_PATH):
        super().__init__(level=logging.WARNING)
        self.path = path
        self.issues: dict[str, dict[str, Any]] = {}
        self._save() # Clear the last run's issues

    def emit(self, record: logging.LogRecord) -> None:
        if not getattr(record, "banner", True):
            return
        try:
            message = record.getMessage()
            sticky = getattr(record, "sticky", False)
            key = message if sticky else _NUMBER.sub("#", message)
            previous = self.issues.pop(key, None)
            self.issues[key] = { # Added back at the end, so the oldest is first
                "level": "warning" if record.levelno < logging.ERROR else "error",
                "message": message,
                "count": previous["count"] + 1 if previous else 1,
                "last_seen": record.created,
                "sticky": sticky,
            }
            while len(self.issues) > MAX_ISSUES:
                oldest = next((k for k, issue in self.issues.items() if not issue["sticky"]), next(iter(self.issues)))
                del self.issues[oldest]
            self._save()
        except Exception:
            self.handleError(record)

    def _save(self) -> None:
        """Written to another file first, so the dashboard never reads half a file."""
        temp_path = f"{self.path}.tmp"
        try:
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(list(self.issues.values()), f)
            os.replace(temp_path, self.path)
        except OSError:
            pass # Only the banners are lost, the log still has the message


def load_recent_issues(path: str = ISSUES_PATH, now: float | None = None) -> list[dict[str, Any]]:
    """Issues to show on the dashboard: errors first, then the latest. Sticky ones (e.g. a wrong setting) stay until a restart."""
    now = time.time() if now is None else now
    try:
        with open(path, encoding="utf-8") as f:
            issues = json.load(f)
    except (OSError, ValueError):
        return []
    current = [issue for issue in issues if issue["sticky"] or now - issue["last_seen"] <= SHOW_FOR_S]
    return sorted(current, key=lambda issue: (issue["level"] != "error", -issue["last_seen"]))
