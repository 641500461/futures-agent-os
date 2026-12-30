#!/usr/bin/env python3
"""Fail closed when detect-secrets finds a credential-like value in source control."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SECRET_BASELINE = PROJECT_ROOT / ".secrets.baseline"
# MVP-R and V5-011 keep governed datasets, local trust roots, and
# content-addressed run artifacts under local-only directories. They must never
# enter source control and their expected hashes/signatures are not source-code
# findings. Final V5-011 evidence is intentionally committed, but remains a
# generated hash-bearing artifact rather than executable configuration.
EXCLUDED_PATHS = (
    r"(^|/)(\.git|\.venv|\.pytest_cache|\.mypy_cache|\.ruff_cache|__pycache__)(/|$)"
    r"|^\.secrets\.baseline$"
    r"|^datasets/mvp-r-001/"
    r"|^\.runtime/"
    r"|^\.runtime/v5-011/"
    r"|^evidence/v5-011/"
    r"|^evidence/v5-012/"
    r"|^evidence/restricted-shfe/"
)


def _excluded_subtree(relative_directory: str) -> bool:
    """Prune only when the existing file filter covers every descendant."""
    match = re.search(EXCLUDED_PATHS, f"{relative_directory}/__scan_descendant__")
    return match is not None and match.end() <= len(relative_directory) + 1


def _raise_walk_error(error: OSError) -> None:
    raise error


def _included_files(root: Path) -> tuple[str, ...]:
    """Enumerate all files, including untracked ones, without excluded walks."""
    files: list[str] = []
    for directory, subdirectories, filenames in os.walk(root, topdown=True, onerror=_raise_walk_error):
        current = Path(directory)
        subdirectories[:] = [
            name for name in subdirectories if not _excluded_subtree((current / name).relative_to(root).as_posix())
        ]
        files.extend((current / name).relative_to(root).as_posix() for name in filenames)
    return tuple(sorted(files))


def main() -> int:
    files = _included_files(PROJECT_ROOT)
    if not files:
        raise RuntimeError("secret scan found no files to inspect")
    with tempfile.TemporaryDirectory(prefix="fao-secret-scan-") as temporary_directory:
        scan_baseline = Path(temporary_directory) / "baseline.json"
        shutil.copyfile(SECRET_BASELINE, scan_baseline)
        subprocess.run(
            [
                sys.executable,
                "-m",
                "detect_secrets",
                "scan",
                "--all-files",
                "--baseline",
                str(scan_baseline),
                "--force-use-all-plugins",
                "--exclude-files",
                EXCLUDED_PATHS,
                "--",
                *files,
            ],
            check=True,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
        )
        findings = json.loads(scan_baseline.read_text(encoding="utf-8")).get("results", {})
    unaudited_findings = {
        path: [finding for finding in path_findings if finding.get("is_secret") is not False]
        for path, path_findings in findings.items()
    }
    unaudited_findings = {path: path_findings for path, path_findings in unaudited_findings.items() if path_findings}
    if unaudited_findings:
        print("Secret scan failed; remove the value or replace it with a non-secret reference.", file=sys.stderr)
        for path in sorted(unaudited_findings):
            print(path, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
