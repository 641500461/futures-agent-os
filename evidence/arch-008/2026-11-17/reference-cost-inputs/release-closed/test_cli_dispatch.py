"""Exercise frozen active main() at 16:00 without opening any production port."""

from contextlib import nullcontext
from datetime import datetime
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("active_cli_dispatch", HERE.parent / "release/controller.py")
active = importlib.util.module_from_spec(spec)
spec.loader.exec_module(active)


@pytest.mark.parametrize("action", ["--deploy", "--check", "--resume"])
def test_active_cli_after_close(action, monkeypatch, tmp_path):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 17, 16, tzinfo=tz)

    monkeypatch.setattr(active, "datetime", Clock)
    monkeypatch.setattr(active.sys, "argv", ["controller.py", action])
    plan = active.read(HERE.parent / "release/plan.json")
    monkeypatch.setattr(active, "read", lambda path: {**plan, "state": "REVIEWED_READY", "out": str(tmp_path)})
    entered = []
    monkeypatch.setattr(
        active, "create_engine", lambda *a, **k: SimpleNamespace(connect=lambda: nullcontext("isolated"))
    )
    monkeypatch.setattr(active, "coordination", lambda conn: nullcontext())
    monkeypatch.setattr(
        active, "Deployment", lambda plan: SimpleNamespace(deploy=lambda conn, stream: entered.append(conn))
    )
    if action == "--deploy":
        active.main()
        assert entered == ["isolated"]
    else:
        with pytest.raises(active.Gate, match="NO_PILOT_OBSERVATION_WINDOW"):
            active.main()
        assert not entered
