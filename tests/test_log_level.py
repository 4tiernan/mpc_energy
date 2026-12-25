import builtins
import io
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mpc_energy"))

import mpc_logger


@pytest.mark.parametrize("files, level", [
    ({"options": '{"log_level": "info"}', "mpc_config": '{"log_level": "debug"}'}, "debug"),
    ({"options": '{"log_level": "warning"}', "mpc_config": '{}'}, "warning"),
    ({"options": '{"log_level": "warning"}'}, "warning"),
    ({"mpc_config": "not json"}, "info"),
    ({}, "info"),
])
def test_web_ui_log_level_is_used(monkeypatch, files, level):
    def fake_open(path, *args, **kwargs):
        name = Path(path).stem
        if name not in files:
            raise FileNotFoundError(path)
        return io.StringIO(files[name])

    monkeypatch.setattr(builtins, "open", fake_open)
    result = mpc_logger.load_log_level()
    monkeypatch.undo()
    assert result == level
