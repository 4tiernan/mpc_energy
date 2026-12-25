import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

from External_Interfaces.amber_api import AmberAPI


def test_remaining_calls_come_from_amber_and_survive_a_missing_header():
    amber = AmberAPI("key", "")
    headers = {}
    amber.session = SimpleNamespace(get=lambda *a, **k: SimpleNamespace(status_code=200, headers=headers, json=lambda: []))
    amber.send_request("url")
    assert amber.rate_limit_remaining is None # Unknown, not 0
    headers.update({"RateLimit-Remaining": "42", "RateLimit-Reset": "100"})
    amber.send_request("url")
    assert amber.rate_limit_remaining == 42
    headers.clear()
    amber.send_request("url")
    assert amber.rate_limit_remaining == 42
