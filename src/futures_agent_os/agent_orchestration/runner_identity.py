"""Exact local runner identity and bounded version probes, without provider calls."""

from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess


class RuntimeBindingError(ValueError):
    """A sanitized failure code suitable for durable evidence (no command/stderr)."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


# Exact shipped ChatGPT launcher, whose relative exec target can change while the
# launcher bytes stay identical. Unknown launchers remain byte-bound themselves;
# production installation uses the direct frozen executable, not a wrapper.
_CHATGPT_LAUNCHER_SHA256 = (
    "50ab38ba21d0d9f8346f32f41848382f15b556190f3c7a07e885a4fb73e379c8"  # pragma: allowlist secret
)


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def runner_identity(binary: str) -> dict[str, str]:
    """Retry only one transient probe timeout; changed identities never retry/qualify."""
    launcher = Path(binary).resolve(strict=True)
    launcher_sha = _sha(launcher)
    executable = (
        (launcher.parent / "../CodexCLI.app/Contents/MacOS/codex").resolve(strict=True)
        if launcher_sha == _CHATGPT_LAUNCHER_SHA256
        else launcher
    )
    executable_sha = _sha(executable) if executable != launcher else launcher_sha
    for attempt in range(2):
        try:
            version = subprocess.check_output([binary, "--version"], text=True, timeout=2).strip()
            break
        except subprocess.TimeoutExpired:
            if attempt:
                raise RuntimeBindingError("RUNNER_VERSION_PROBE_TIMEOUT") from None
        except subprocess.SubprocessError, OSError:
            raise RuntimeBindingError("RUNNER_VERSION_PROBE_FAILED") from None
    if not version:
        raise RuntimeBindingError("RUNNER_VERSION_PROBE_EMPTY")
    # A probe can straddle an application update. Never combine the old bytes
    # and the new version into an apparently qualified identity.
    if launcher.resolve(strict=True) != Path(binary).resolve(strict=True) or _sha(launcher) != launcher_sha:
        raise RuntimeBindingError("RUNNER_CHANGED_DURING_PROBE")
    if _sha(executable) != executable_sha:
        raise RuntimeBindingError("RUNNER_CHANGED_DURING_PROBE")
    return {
        "runner_binary_sha256": launcher_sha,
        "runner_version": version,
        "runner_executable_path": str(executable),
        "runner_executable_sha256": executable_sha,
    }
