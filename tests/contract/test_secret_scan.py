"""Secret scanning keeps the original exclusions and fails closed."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "verify_secret_scan", Path(__file__).resolve().parents[2] / "scripts/verify_secret_scan.py"
)
assert SPEC is not None and SPEC.loader is not None
scan = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scan)


def test_pruning_preserves_original_file_filter_and_untracked_source(tmp_path: Path) -> None:
    paths = (
        ".runtime/deep/raw.json",
        ".git/objects/data",
        ".venv/lib/code.py",
        "src/__pycache__/code.pyc",
        "datasets/mvp-r-001/data.json",
        "evidence/v5-011/run.json",
        "evidence/v5-012/run.json",
        "evidence/restricted-shfe/data.json",
        ".secrets.baseline",
        "src/untracked.py",
        "src/.runtime/config.py",
        "datasets/mvp-r-001-extra/code.py",
        "evidence/v5-011-extra/check.py",
        "evidence/arch-002/check.json",
        ".runtime-extra/code.py",
        "src/normal.py",
    )
    for relative in paths:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("placeholder")
    original_included = {path for path in paths if not re.search(scan.EXCLUDED_PATHS, path)}
    enumerated = scan._included_files(tmp_path)
    assert {path for path in enumerated if not re.search(scan.EXCLUDED_PATHS, path)} == original_included
    assert "src/untracked.py" in enumerated
    assert ".runtime/deep/raw.json" not in enumerated
    assert "src/.runtime/config.py" in enumerated


def test_excluded_directories_are_never_walked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original_walk = scan.os.walk
    (tmp_path / ".runtime/deep").mkdir(parents=True)
    (tmp_path / "new.py").write_text("placeholder")
    visited: list[str] = []

    def monitored_walk(*args, **kwargs):
        for directory, subdirectories, filenames in original_walk(*args, **kwargs):
            visited.append(Path(directory).relative_to(tmp_path).as_posix())
            yield directory, subdirectories, filenames

    monkeypatch.setattr(scan.os, "walk", monitored_walk)
    assert scan._included_files(tmp_path) == ("new.py",)
    assert visited == ["."]


@pytest.mark.parametrize("audit_flag, expected", [(False, 0), (True, 1), (None, 1), ("missing", 1)])
def test_unknown_findings_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_flag, expected) -> None:
    baseline = tmp_path / ".secrets.baseline"
    baseline.write_text('{"results": {}}')
    (tmp_path / "untracked.py").write_text("placeholder")
    monkeypatch.setattr(scan, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(scan, "SECRET_BASELINE", baseline)

    def fake_run(command, **kwargs):
        assert "untracked.py" in command[command.index("--") + 1 :]
        assert kwargs["check"] is True
        finding = {} if audit_flag == "missing" else {"is_secret": audit_flag}
        Path(command[command.index("--baseline") + 1]).write_text(json.dumps({"results": {"untracked.py": [finding]}}))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(scan.subprocess, "run", fake_run)
    assert scan.main() == expected


def test_walk_errors_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_walk(root, *, topdown, onerror):
        onerror(PermissionError("unreadable source directory"))
        return iter(())

    monkeypatch.setattr(scan.os, "walk", broken_walk)
    with pytest.raises(PermissionError):
        scan._included_files(tmp_path)
