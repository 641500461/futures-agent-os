"""Exercise only the opt-in stage. No invocation of live cache retention, provider, or order services."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest


@pytest.fixture
def maintenance(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[2] / "scripts/prune_grok_quote_data.py"
    spec = importlib.util.spec_from_file_location("fixture_retention", source)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / ".runtime/grok-tq-data"
    root.mkdir(parents=True)
    weekly = root.parent / "arch008-weekly"
    weekly.mkdir()
    monkeypatch.setattr(module, "PROJECT", tmp_path)
    monkeypatch.setattr(module, "WEEKLY", weekly)
    monkeypatch.setattr(module, "LIVE_ROOT", root)
    monkeypatch.setattr(
        module, "retain_tq_quote_data", lambda *_a, **_k: SimpleNamespace(to_dict=lambda: {"cache": "ok"})
    )
    return module


def test_closed_week_stage_is_opt_in_for_installed_arguments_only(maintenance, monkeypatch):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))

    monkeypatch.setattr(subprocess, "run", run)
    m = maintenance
    monkeypatch.setenv("FAO_DATABASE_URL", "unrelated")
    assert m.main(["--apply"]) == 0 and not calls
    (m.WEEKLY / "enabled.json").touch()
    assert m.main([]) == 0 and not calls
    assert m.main(["--retention-days", "5", "--apply"]) == 0 and not calls
    assert m.main(["--root", str(m.LIVE_ROOT), "--retention-days", "7", "--apply"]) == 0
    assert len(calls) == 1
    cmd, options = calls[0]
    assert cmd[-1] == "--due" and cmd[-2].endswith("/specialized/weekly.py")
    assert options["cwd"] == m.PROJECT and options["timeout"] == 900
    assert options["stderr"] == options["stdout"] == options["stdin"] == subprocess.DEVNULL
    assert options["env"]["OMP_NUM_THREADS"] == "1" and "FAO_DATABASE_URL" not in options["env"]
    (m.WEEKLY / "PAUSE").touch()
    assert m.main(["--apply"]) == 0 and len(calls) == 1


def test_failure_domains_separate(maintenance, monkeypatch, capsys):
    m = maintenance
    calls = []
    (m.WEEKLY / "enabled.json").touch()

    def timeout(*_a, **_kw):
        calls.append(True)
        raise subprocess.TimeoutExpired("unpublished child details", 900)

    monkeypatch.setattr(subprocess, "run", timeout)
    assert m.main(["--apply"]) == 0
    lines = capsys.readouterr()
    assert (
        json.loads(lines.out) == {"cache": "ok"} and "unpublished" not in lines.err and "Weekly research" in lines.err
    )

    def fail(*_a, **_kw):
        raise ValueError("retention failure")

    monkeypatch.setattr(m, "retain_tq_quote_data", fail)
    assert m.main(["--apply"]) == 1 and calls == [True]
