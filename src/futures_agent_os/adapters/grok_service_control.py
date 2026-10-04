"""launchd entry points for the dedicated local simulation service.

Process control never reaches trading state. It refuses to act unless the
database the operator is querying is the one bound in the installed plist, so a
test or rehearsal database can never stop or restart the production service.
The stop guard is checked while holding the durable operator control row lock.
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, text
from sqlalchemy.engine import make_url

from .grok_operations import service_guard

DEFAULT_LABEL = "com.qiu.futures-agent-os.simulation"
DEFAULT_PLIST = Path.home() / "Library" / "LaunchAgents" / f"{DEFAULT_LABEL}.plist"
# Top-level properties carry one tab; nested endpoint sections repeat "state =" deeper.
_PID = re.compile(r"^\tpid = (\d+)\s*$", re.MULTILINE)
_STATE = re.compile(r"^\tstate = ([^\n]+)$", re.MULTILINE)

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]
CONTROL_LOCK_KEY = 78307938004


class ServiceControlError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def request_stop(connection: Connection) -> tuple[dict[str, Any], UUID | None]:
    """Commit this transaction before calling launchctl; risk admission uses the same row lock."""
    row = connection.execute(
        text("SELECT stop_token FROM fao.grok_operator_control WHERE singleton FOR UPDATE")
    ).first()
    guard = service_guard(connection, "stop", datetime.now(UTC))
    if not guard["allowed"]:
        return guard, None
    assert row is not None  # PAUSE_REQUIRED prevents a missing control row.
    token = row.stop_token or uuid4()
    if row.stop_token is None:
        connection.execute(
            text("""UPDATE fao.grok_operator_control
                SET stop_token=:token,stop_requested_at=clock_timestamp(),stop_ack_token=NULL,stop_ack_at=NULL
                WHERE singleton"""),
            {"token": token},
        )
    return guard, token


def stop_acknowledged(connection: Connection, token: UUID) -> bool:
    return connection.execute(
        text("SELECT stop_ack_token=:token FROM fao.grok_operator_control WHERE singleton"), {"token": token}
    ).scalar_one()


def clear_stop(connection: Connection, token: UUID) -> None:
    connection.execute(
        text("""UPDATE fao.grok_operator_control SET stop_token=NULL,stop_requested_at=NULL,
            stop_ack_token=NULL,stop_ack_at=NULL WHERE singleton AND stop_token=:token"""),
        {"token": token},
    )


def _run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(list(argv), capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ServiceControlError("SERVICE_CONTROL_FAILED", f"{argv[1]} could not complete") from exc


def database_identity(url: str) -> tuple[str, int, str, str]:
    parsed = make_url(url)
    host = parsed.host or parsed.query.get("host")
    port = parsed.port or parsed.query.get("port") or 5432
    if not host or not parsed.database or not parsed.username:
        raise ServiceControlError("SERVICE_DATABASE_MISMATCH", "database URL must name host, database, and user")
    try:
        return (str(host), int(str(port)), parsed.database, parsed.username)
    except ValueError as exc:
        raise ServiceControlError("SERVICE_DATABASE_MISMATCH", "database URL port is not an integer") from exc


@dataclass(frozen=True, slots=True)
class LaunchdServiceControl:
    label: str = DEFAULT_LABEL
    plist: Path = DEFAULT_PLIST
    runner: Runner = _run
    uid: int = os.getuid()

    @property
    def target(self) -> str:
        return f"gui/{self.uid}/{self.label}"

    def bound_database(self) -> str:
        try:
            content = plistlib.loads(self.plist.read_bytes())
        except (OSError, plistlib.InvalidFileException) as exc:
            raise ServiceControlError("SERVICE_NOT_INSTALLED", "launchd plist is missing or unreadable") from exc
        if content.get("Label") != self.label:
            raise ServiceControlError("SERVICE_NOT_INSTALLED", "launchd plist label does not match the service")
        url = (content.get("EnvironmentVariables") or {}).get("FAO_DATABASE_URL")
        if not isinstance(url, str) or not url:
            raise ServiceControlError("SERVICE_NOT_INSTALLED", "launchd plist does not bind FAO_DATABASE_URL")
        return url

    def require_same_database(self, operator_url: str) -> None:
        if database_identity(self.bound_database()) != database_identity(operator_url):
            raise ServiceControlError(
                "SERVICE_DATABASE_MISMATCH", "operator database is not the database bound to the launchd service"
            )

    def status(self) -> dict[str, Any]:
        result = self.runner(["launchctl", "print", self.target])
        if result.returncode == 113:
            return {"label": self.label, "loaded": False, "running": False, "pid": None}
        if result.returncode != 0:
            raise ServiceControlError("SERVICE_STATE_UNKNOWN", f"launchctl print exited {result.returncode}")
        pid = _PID.search(result.stdout)
        state = _STATE.search(result.stdout)
        if state is None:
            raise ServiceControlError("SERVICE_STATE_UNKNOWN", "launchctl print did not report service state")
        return {
            "label": self.label,
            "loaded": True,
            "running": state.group(1).strip() == "running",
            "pid": int(pid.group(1)) if pid else None,
        }

    def start(self) -> dict[str, Any]:
        before = self.status()
        if not before["loaded"]:
            self._checked(["launchctl", "bootstrap", f"gui/{self.uid}", str(self.plist)])
        elif not before["running"]:
            self._checked(["launchctl", "kickstart", self.target])
        return {"before": before, "after": self.status()}

    def stop(self) -> dict[str, Any]:
        before = self.status()
        if before["loaded"]:
            self._checked(["launchctl", "bootout", self.target])
        return {"before": before, "after": self.status()}

    def restart(self) -> dict[str, Any]:
        before = self.status()
        if not before["running"]:
            raise ServiceControlError("SERVICE_RESTART_UNSAFE", "service is not running; use start instead")
        self._checked(["launchctl", "kickstart", "-k", self.target])
        return {"before": before, "after": self.status()}

    def _checked(self, argv: Sequence[str]) -> None:
        result = self.runner(argv)
        if result.returncode != 0:
            raise ServiceControlError("SERVICE_CONTROL_FAILED", f"{argv[1]} exited {result.returncode}")


__all__ = ["DEFAULT_LABEL", "DEFAULT_PLIST", "LaunchdServiceControl", "ServiceControlError", "database_identity"]
