"""One bounded research origination per dated window; never trading authority.

Source facts use the canonical source catalog. Reservations/outcomes live only
in agent_checkpoint. External calls never hold SQL locks. Ambiguous model calls
remain UNKNOWN; a restart cannot buy another call with a new artifact identity.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, UTC
from typing import Callable, Any
from uuid import uuid4
import json

from sqlalchemy import text, Engine, Connection
from futures_agent_os.learning_review.arch_learning import digest, normalized

TABLE = "agent_checkpoint.research_refresh_job"
TERMINAL = frozenset({"DECLINE", "UNKNOWN", "PUBLISHED", "NEED_MORE_DATA", "EXPIRED"})
WINDOW_FIELDS = (
    "account_id",
    "decision_scope",
    "strategy_ref",
    "instrument",
    "last_completed_close",
    "target_close",
    "criterion_policy",
)
CUTOFF = datetime(2026, 11, 30, 16, tzinfo=UTC)


def window_key(scope: dict[str, Any]) -> str:
    """Code/profile/source identities deliberately cannot reset the call budget."""
    value = {key: scope[key] for key in WINDOW_FIELDS}
    for key in ("last_completed_close", "target_close"):
        parsed = datetime.fromisoformat(value[key])
        if parsed.tzinfo is None:
            raise ValueError("AWARE_RESEARCH_WINDOW_REQUIRED")
        value[key] = parsed.astimezone(UTC).isoformat()
    return digest(value)


def check_scope(scope: dict[str, Any], now: datetime) -> None:
    """Validate a preflight-issued scope without selecting a pilot contract.

    Installed preflight binds these exact fields to its separately activated
    configuration; persisted jobs retain the same immutable window identity.
    """
    from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument

    parse_instrument(scope["instrument"])
    if (
        any(
            not isinstance(scope[key], str) or not scope[key].strip()
            for key in ("account_id", "decision_scope", "strategy_ref")
        )
        or not datetime.fromisoformat(scope["last_completed_close"])
        < now
        < datetime.fromisoformat(scope["target_close"])
        <= CUTOFF
    ):
        raise ValueError("RESEARCH_SCOPE_OR_WINDOW_EXPIRED")


@dataclass(frozen=True)
class RefreshPorts:
    # preflight must validate exact grant/calendar/qualification before credentials.
    preflight: Callable[[Connection, datetime], dict[str, Any]]
    fetch_store: Callable[[dict[str, Any]], dict[str, Any]]
    prepare: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
    originate: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
    validate: Callable[[dict[str, Any], dict[str, Any], str], dict[str, Any]]
    publish: Callable[[Connection, dict[str, Any], dict[str, Any], list[dict[str, Any]]], None]
    manual_verify: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
    recover: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any] | None] | None = None


class RefreshJobs:
    def __init__(self, engine: Engine):
        self.engine = engine

    def claim(self, scope: dict[str, Any], owner: str, recover=None) -> dict[str, Any] | None:
        key = window_key(scope)
        with self.engine.begin() as c:
            c.execute(
                text(
                    f"INSERT INTO {TABLE}(job_key,scope,state) VALUES (:key,CAST(:scope AS jsonb),'PENDING_SOURCE') ON CONFLICT DO NOTHING"
                ),
                {"key": key, "scope": json.dumps(normalized({k: scope[k] for k in WINDOW_FIELDS}))},
            )
            row = dict(
                c.execute(
                    text(f"SELECT *,clock_timestamp() AS now FROM {TABLE} WHERE job_key=:key FOR UPDATE"), {"key": key}
                )
                .mappings()
                .one()
            )
            now = row["now"]
            if row["state"] in TERMINAL:
                return None
            if row["lease_until"] is not None and row["lease_until"] > now:
                return None
            if row["state"] == "MODEL_RESERVED":
                outcome = recover(row["checkpoint"], row) if recover is not None else None
                if outcome is None:
                    c.execute(
                        text(f"UPDATE {TABLE} SET state='UNKNOWN',updated_at=clock_timestamp() WHERE job_key=:key"),
                        {"key": key},
                    )
                    return None
                cp = {**row["checkpoint"], "outcome": outcome}
                c.execute(
                    text(
                        f"UPDATE {TABLE} SET state='MODEL_COMPLETE',checkpoint=CAST(:cp AS jsonb),updated_at=clock_timestamp() WHERE job_key=:key"
                    ),
                    {"key": key, "cp": json.dumps(normalized(cp))},
                )
                row["state"] = "MODEL_COMPLETE"
                row["checkpoint"] = cp
            if row["next_attempt_at"] is not None and row["next_attempt_at"] > now:
                return None
            if datetime.fromisoformat(scope["target_close"]) <= now or now >= CUTOFF:
                c.execute(
                    text(f"UPDATE {TABLE} SET state='EXPIRED',updated_at=clock_timestamp() WHERE job_key=:key"),
                    {"key": key},
                )
                return None
            if row["state"] == "PENDING_SOURCE" and row["source_attempts"] >= 2:
                c.execute(
                    text(f"UPDATE {TABLE} SET state='NEED_MORE_DATA',updated_at=clock_timestamp() WHERE job_key=:key"),
                    {"key": key},
                )
                return None
            return dict(
                c.execute(
                    text(
                        f"UPDATE {TABLE} SET lease_owner=:owner,lease_until=clock_timestamp()+interval '900 seconds',fencing_token=fencing_token+1,updated_at=clock_timestamp() WHERE job_key=:key RETURNING *"
                    ),
                    {"key": key, "owner": owner},
                )
                .mappings()
                .one()
            )

    def locked(self, c: Connection, job: dict[str, Any]) -> dict[str, Any]:
        row = dict(
            c.execute(
                text(f"SELECT *,clock_timestamp() AS now FROM {TABLE} WHERE job_key=:key FOR UPDATE"),
                {"key": job["job_key"]},
            )
            .mappings()
            .one()
        )
        if (
            row["fencing_token"] != job["fencing_token"]
            or row["lease_owner"] != job["lease_owner"]
            or row["lease_until"] is None
            or row["lease_until"] <= row["now"]
        ):
            raise ValueError("RESEARCH_LEASE_LOST")
        check_scope(row["scope"], row["now"])
        return row

    def checkpoint(
        self, job: dict[str, Any], state: str, value: dict[str, Any], *, reserve: bool = False, release: bool = False
    ) -> dict[str, Any]:
        with self.engine.begin() as c:
            row = self.locked(c, job)
            if row["state"] in TERMINAL:
                raise ValueError("RESEARCH_JOB_ALREADY_TERMINAL")
            if reserve and row["model_reserved_at"] is not None:
                raise ValueError("RESEARCH_MODEL_ALREADY_RESERVED")
            params = {
                "key": job["job_key"],
                "state": state,
                "value": json.dumps(normalized(value)),
                "input": digest(value) if reserve else row["input_sha256"],
            }
            c.execute(
                text(
                    f"UPDATE {TABLE} SET state=:state,checkpoint=CAST(:value AS jsonb),input_sha256=:input,model_reserved_at="
                    + ("clock_timestamp()" if reserve else "model_reserved_at")
                    + ",lease_until="
                    + ("NULL" if release else "lease_until")
                    + ",updated_at=clock_timestamp() WHERE job_key=:key"
                ),
                params,
            )
        return {**job, "state": state, "checkpoint": normalized(value)}

    def source_attempt(self, job: dict[str, Any]) -> None:
        with self.engine.begin() as c:
            row = self.locked(c, job)
            if row["source_attempts"] >= 2:
                raise ValueError("RESEARCH_SOURCE_ATTEMPTS_EXHAUSTED")
            c.execute(
                text(f"UPDATE {TABLE} SET source_attempts=source_attempts+1 WHERE job_key=:key"),
                {"key": job["job_key"]},
            )

    def source_failed(self, job: dict[str, Any]) -> None:
        with self.engine.begin() as c:
            row = self.locked(c, job)
            c.execute(
                text(
                    f"UPDATE {TABLE} SET state=:state,next_attempt_at=clock_timestamp()+interval '900 seconds',lease_until=NULL,updated_at=clock_timestamp() WHERE job_key=:key"
                ),
                {"key": job["job_key"], "state": "NEED_MORE_DATA" if row["source_attempts"] >= 2 else "PENDING_SOURCE"},
            )


class ResearchRefresh:
    def __init__(self, engine: Engine, ports: RefreshPorts):
        self.engine, self.ports, self.jobs = engine, ports, RefreshJobs(engine)
        self.owner = "research-refresh:" + str(uuid4())

    def preflight(self, c: Connection) -> dict[str, Any]:
        now = c.execute(text("SELECT clock_timestamp()")).scalar_one()
        scope = self.ports.preflight(c, now)
        check_scope(scope, now)
        return scope

    def tick(self, *, manual: dict[str, Any] | None = None) -> str:
        with self.engine.connect() as c:
            scope = self.preflight(c)
        job = self.jobs.claim(scope, self.owner, self.ports.recover)
        if job is None:
            return "NO_NEW_WORK"
        cp = dict(job["checkpoint"])
        if manual is not None:
            if job["model_reserved_at"] is not None or job["state"] != "PENDING_SOURCE":
                raise ValueError("MANUAL_OUTCOME_CONFLICT")
            cp = self.ports.manual_verify(scope, manual)
            job = self.jobs.checkpoint(job, "MODEL_COMPLETE", cp, reserve=True)
            if cp["outcome"]["status"] in {"FAILED", "UNKNOWN"}:
                self.jobs.checkpoint(job, "UNKNOWN", cp, release=True)
                return "UNKNOWN"
        elif job["state"] == "PENDING_SOURCE":
            self.jobs.source_attempt(job)
            try:
                source = self.ports.fetch_store(scope)
                stage = self.ports.prepare(scope, source)
            except Exception:
                self.jobs.source_failed(job)
                return "SOURCE_UNAVAILABLE"
            cp = {"source": stage.get("source_refs", source), "stage": stage}
            job = self.jobs.checkpoint(job, "SOURCE_READY", cp)
        if job["state"] == "SOURCE_READY":
            # Recheck rights/profile/current target immediately before reservation.
            with self.engine.connect() as c:
                if window_key(self.preflight(c)) != job["job_key"]:
                    raise ValueError("RESEARCH_WINDOW_CHANGED")
            cp["qualified_profile_sha256"] = scope.get("profile_sha256")
            job = self.jobs.checkpoint(job, "MODEL_RESERVED", cp, reserve=True)
            try:
                outcome = self.ports.originate(cp["stage"], {**scope, "reservation_sha256": digest(cp)})
                cp["outcome"] = outcome
                job = self.jobs.checkpoint(job, "MODEL_COMPLETE", cp)
            except Exception:
                self.jobs.checkpoint(job, "UNKNOWN", cp, release=True)
                return "UNKNOWN"
        if job["state"] == "MODEL_COMPLETE":
            outcome = cp["outcome"]
            entries = outcome["entries"]
            if outcome["status"] == "DECLINE_NO_SUPPORTED_HYPOTHESIS":
                if entries:
                    raise ValueError("DECLINE_HAS_PROPOSALS")
            elif outcome["status"] != "PROPOSED" or not 1 <= len(entries) <= 3:
                raise ValueError("INVALID_NATIVE_OUTCOME")
            # Each immutable semantic proposal has its own deterministic receipt.
            results = cp.setdefault("results", [])
            semantics = [entry["semantic_key"] for entry in entries]
            if len(set(semantics)) != len(semantics):
                raise ValueError("DUPLICATE_COMPILED_PROPOSAL")
            for entry in entries[len(results) :]:
                results.append(self.ports.validate(cp["stage"], entry, job["job_key"]))
                job = self.jobs.checkpoint(job, "MODEL_COMPLETE", cp)
            job = self.jobs.checkpoint(job, "VALIDATED", cp)
        if job["state"] == "VALIDATED":
            with self.engine.begin() as c:
                self.jobs.locked(c, job)
                # Same transaction lock/fence/expiry plus current rights/profile gate.
                if window_key(self.preflight(c)) != job["job_key"]:
                    raise ValueError("RESEARCH_WINDOW_CHANGED")
                self.ports.publish(c, scope, cp["source"], cp["results"])
                self.jobs.locked(c, job)
                if window_key(self.preflight(c)) != job["job_key"]:
                    raise ValueError("RESEARCH_WINDOW_CHANGED_BEFORE_COMMIT")
                state = "DECLINE" if cp["outcome"]["status"] == "DECLINE_NO_SUPPORTED_HYPOTHESIS" else "PUBLISHED"
                c.execute(
                    text(
                        f"UPDATE {TABLE} SET state=:state,lease_until=NULL,updated_at=clock_timestamp() WHERE job_key=:key"
                    ),
                    {"state": state, "key": job["job_key"]},
                )
            return state
        return job["state"]


# These adapters compose existing project APIs; no script DB guard is bypassed.
def read_json(path):
    from pathlib import Path

    return json.loads(Path(path).read_text())


def immutable_json(path, value):
    from pathlib import Path
    import os

    target = Path(path)
    content = json.dumps(normalized(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("xb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
    except FileExistsError:
        if target.read_bytes() != content:
            raise ValueError("IMMUTABLE_RESEARCH_ARTIFACT_CONFLICT")
    return str(target.resolve())


class InstalledRefreshPorts:
    """Explicit reviewed composition; config contains paths, never secret values.

    Nothing runs on construction. preflight is required before fetch and before
    publication. The separate profile gate does not grant trading authority.
    """

    def __init__(self, engine, config):
        from pathlib import Path

        self.engine, self.config = engine, config
        self.repository = Path(__file__).resolve().parents[3]
        self.root = Path(config["source_root"]).resolve()
        self.artifacts = Path(config["artifact_root"]).resolve()
        if not self.root.is_relative_to(self.repository) or not self.artifacts.is_relative_to(self.repository):
            raise ValueError("REPOSITORY_OWNED_RESEARCH_ROOT_REQUIRED")

    def ports(self):
        return RefreshPorts(
            self.preflight,
            self.fetch_store,
            self.prepare,
            self.originate,
            self.validate,
            self.publish,
            self.manual_verify,
            self.recover,
        )

    def authority_key(self, namespace):
        from pathlib import Path
        import hashlib
        import hmac

        if namespace not in {"arch008-current-tq-daily-data", "arch008-current-tq-daily-results"}:
            raise ValueError("EXPLICIT_EXISTING_RESEARCH_KEY_NAMESPACE_REQUIRED")
        path = Path(self.config["governance_master_key_file"]).resolve()
        if not path.is_relative_to(self.repository):
            raise ValueError("PROJECT_GOVERNANCE_KEY_REQUIRED")
        master = path.read_bytes()
        if len(master) != 32:
            raise ValueError("EXISTING_GOVERNANCE_KEY_LENGTH_REQUIRED")
        return hmac.new(master, namespace.encode(), hashlib.sha256).digest()

    def profile_payload(self):
        from pathlib import Path
        import hashlib
        from futures_agent_os.agent_orchestration.runner_identity import runner_identity
        from futures_agent_os.adapters.provider_environment import empty_tool_environment_binding
        from futures_agent_os.agent_orchestration.arch_model_budget import (
            CURRENT_TOTAL_TOKEN_CAP,
        )
        import futures_agent_os.adapters.arch008_native_research as native
        import futures_agent_os.adapters.codex_app_server as transport
        import futures_agent_os.adapters.arch008_current_context as context
        import futures_agent_os.research_experiment.mvp_r_003.model_workloads as workloads
        from futures_agent_os.research_experiment.current_ag_daily import current_code_ref, CURRENT_POLICY

        return {
            "contract": "arch008-research-refresh-native/1",
            "native_contract": "arch008-native-current-ag-daily/3",
            "provider_environment": empty_tool_environment_binding(),
            "model_budget_policy": native.native_model_budget_policy(),
            "max_input_bytes": self.config["max_input_bytes"],
            "native_source_sha256": hashlib.sha256(Path(native.__file__).read_bytes()).hexdigest(),
            "transport_source_sha256": hashlib.sha256(Path(transport.__file__).read_bytes()).hexdigest(),
            "context_source_sha256": hashlib.sha256(Path(context.__file__).read_bytes()).hexdigest(),
            "workload_source_sha256": hashlib.sha256(Path(workloads.__file__).read_bytes()).hexdigest(),
            "refresh_source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "runner_script_sha256": hashlib.sha256(
                (self.repository / "scripts/run_arch008_research_refresh.py").read_bytes()
            ).hexdigest(),
            "compiler_source": current_code_ref(),
            "criterion_policy": CURRENT_POLICY,
            "model": "gpt-6.1-sol",
            "effort": "low",
            "timeout_seconds": 60,
            "max_output_tokens": native.CURRENT_NATIVE_OUTPUT_TOKEN_CAP,
            "max_total_tokens": CURRENT_TOTAL_TOKEN_CAP,
            "tools": [],
            **runner_identity(self.config["runner"]),
        }

    def qualification(self, now):
        profile = self.profile_payload()
        record = read_json(self.config["qualification_file"])
        activation = read_json(self.config["activation_file"])
        receipt = record["qualification"]
        if (
            record["profile"] != profile
            or receipt.get("status") != "COMPLETED"
            or receipt.get("profile_sha256") != digest(profile)
            or receipt.get("contract") != profile["contract"]
            or not receipt.get("request_sha256")
            or not receipt.get("response_sha256")
            or receipt.get("model_called") is not True
            or receipt.get("schema_validated") is not True
            or receipt.get("usage_observed") is not True
            or receipt["receipt"].get("request_sha256") != receipt["request_sha256"]
            or record.get("scope") != "SYNTHETIC_QUALIFICATION_ONLY"
            or record.get("publication_allowed") is not False
            or digest(receipt["observation"]["model_request"]) != receipt["request_sha256"]
            or digest(receipt["observation"]["model_observation"]) != receipt["response_sha256"]
            or "SYNTHETIC_QUALIFICATION_ONLY" not in receipt["observation"]["model_request"]["input"]
            or activation.get("status") != "ACTIVE"
            or activation.get("profile_sha256") != digest(profile)
            or activation.get("scope") != "RESEARCH_ONLY_NO_EXECUTION_AUTHORITY"
            or activation.get("account_id") != self.config["account_id"]
            or activation.get("instrument") != self.config["instrument"]
            or activation.get("strategy_ref") != self.config["strategy_ref"]
            or activation.get("decision_scope") != self.config["decision_scope"]
            or activation.get("criterion_policy") != profile["criterion_policy"]
            or activation.get("policy_revision_reviewed") is not True
            or not datetime.fromisoformat(activation["active_from"])
            <= now
            < datetime.fromisoformat(activation["active_until"])
            <= CUTOFF
        ):
            raise ValueError("EXACT_SEPARATE_RESEARCH_QUALIFICATION_REQUIRED")
        # Rebuild the exact synthetic request and replay the recorded response
        # through the same schema/usage/tool-free validator, with no provider.
        expected = qualify_research_profile(
            self, record["activation"], lambda request: receipt["observation"]["model_observation"]
        )
        if expected["qualification"] != receipt:
            raise ValueError("QUALIFICATION_RECEIPT_REPLAY_MISMATCH")
        return digest(profile)

    def calendar(self, now):
        from pathlib import Path
        import hashlib
        import tempfile
        from futures_agent_os.adapters.tqsdk_calendar_release import load_tq_trading_calendar
        from futures_agent_os.shared_kernel import RecordedAt

        raw = Path(self.config["calendar_file"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != self.config["calendar_sha256"]:
            raise ValueError("EXACT_RESEARCH_CALENDAR_REQUIRED")
        from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument, research_registry

        instrument = parse_instrument(self.config["instrument"])
        data = json.loads(raw)
        data["schedules"] = [s for s in data["schedules"] if s["variety"] == instrument.variety.reference_id]
        data["closures"] = [s for s in data["closures"] if s["exchange"] == instrument.variety.exchange.value]
        data["reference_events"] = [
            s for s in data["reference_events"] if s["exchange"] == instrument.variety.exchange.value
        ]
        with tempfile.TemporaryDirectory(prefix="arch008-refresh-calendar-") as tmp:
            p = Path(tmp) / "calendar.json"
            p.write_text(json.dumps(data))
            return load_tq_trading_calendar(
                p,
                instrument_registry=research_registry(instrument, RecordedAt.from_datetime(now)),
                as_of=RecordedAt.from_datetime(now),
            )

    def preflight(self, connection, now):
        from futures_agent_os.adapters.tqsdk_research_bars import validate_grant
        from futures_agent_os.reference_market_data import SessionPhase
        from futures_agent_os.research_experiment.current_ag_daily import CURRENT_POLICY

        if (
            self.config.get("enabled") is not True
            or self.config.get("real_routing_enabled") is not False
            or now >= CUTOFF
        ):
            raise ValueError("EXPLICIT_RESEARCH_ONLY_REFRESH_REQUIRED")
        grant = read_json(self.config["grant_file"])
        grant_hash = validate_grant(grant, now, instrument=self.config["instrument"])
        if grant_hash != self.config["grant_sha256"] or not {
            "RESEARCH",
            "LOCAL_RAW_RETENTION",
            "SIMULATION_DECISION",
            "BACKTEST",
        } <= set(grant["allowed_uses"]):
            raise ValueError("EXACT_FOUR_PURPOSE_SOURCE_GRANT_REQUIRED")
        profile = self.qualification(now)  # before fetch/credential loading
        calendar = self.calendar(now)
        from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument

        instrument = parse_instrument(self.config["instrument"])
        windows = []
        for schedule in calendar.schedules:
            phases = [p for s in schedule.sessions for p in s.phases if p.phase is SessionPhase.CONTINUOUS]
            if schedule.variety.reference_id == instrument.variety.reference_id and phases:
                windows.append(
                    (
                        max(p.ends_at.value for p in phases),
                        min(p.starts_at.value for p in phases),
                        str(schedule.trading_date.value),
                    )
                )
        windows.sort()
        prior = [v for v in windows if v[0] < now]
        upcoming = [v for v in windows if v[0] > now]
        if not prior or not upcoming or upcoming[0][1] > now:
            # Existing collector proves daily closure using actual successor start.
            raise ValueError("NEED_MORE_DATA_DATED_CALENDAR_OR_ACTUAL_SUCCESSOR")
        return {
            "account_id": self.config["account_id"],
            "decision_scope": self.config["decision_scope"],
            "strategy_ref": self.config["strategy_ref"],
            "instrument": self.config["instrument"],
            "last_completed_close": prior[-1][0].isoformat(),
            "target_close": upcoming[0][0].isoformat(),
            "target_trading_date": upcoming[0][2],
            "criterion_policy": CURRENT_POLICY,
            "calendar_sha256": self.config["calendar_sha256"],
            "profile_sha256": profile,
            "grant_sha256": grant_hash,
        }

    def fetch_store(self, scope):
        import subprocess
        import sys
        from pathlib import Path

        command = [
            sys.executable,
            str(self.repository / "scripts/capture_tqsdk_research_bars.py"),
            "--instrument",
            scope["instrument"],
            "--grant-file",
            self.config["grant_file"],
            "--credentials-file",
            self.config["credentials_file"],
            "--reference-file",
            self.config["reference_file"],
            "--calendar-file",
            self.config["calendar_file"],
            "--calendar-sha256",
            self.config["calendar_sha256"],
            "--root",
            str(self.root),
            "--data-length",
            "61",
            "--duration-seconds",
            "86400",
            "--timeout-seconds",
            "30",
            "--no-publish",
        ]
        result = subprocess.run(command, capture_output=True, text=True, timeout=35)
        # Never surface child stdout/stderr or account/provider error details.
        if result.returncode:
            raise ValueError("BOUNDED_RESEARCH_SOURCE_UNAVAILABLE")
        response = json.loads(result.stdout.strip().splitlines()[-1])
        if response["status"] != "RESEARCH_BARS_CAPTURED_NOT_PUBLISHED":
            raise ValueError("EXACT_STORE_ONLY_SOURCE_REQUIRED")
        from futures_agent_os.reference_market_data import LocalFileDataStore, DatasetLayer, dataset_manifest_sha256
        from futures_agent_os.shared_kernel import EntityId

        dataset = LocalFileDataStore(self.root, DatasetLayer.NORMALIZED_PIT).get(EntityId.parse(response["dataset_id"]))
        return {
            "root": str(self.root),
            "normalized_dataset_id": str(dataset.manifest.dataset_id),
            "normalized_manifest_sha256": dataset_manifest_sha256(dataset.manifest),
            "normalized_content_hash": dataset.manifest.content_hash,
            "grant_path": str(Path(self.config["grant_file"]).resolve()),
            "grant_sha256": scope["grant_sha256"],
            "calendar_path": str(Path(self.config["calendar_file"]).resolve()),
            "calendar_sha256": scope["calendar_sha256"],
        }

    def prepare(self, scope, source):
        from futures_agent_os.reference_market_data import LocalFileDataStore, DatasetLayer, dataset_manifest_sha256
        from futures_agent_os.adapters.tqsdk_research_bars import publish_research_bars
        from futures_agent_os.shared_kernel import EntityId, RecordedAt
        from futures_agent_os.research_experiment.current_ag_daily import (
            build_current_daily_dataset,
            issue_current_daily_episode,
            NORMALIZER,
            current_observation_evidence,
            CURRENT_CRITERIA,
        )
        from futures_agent_os.research_experiment.mvp_validation import DatasetAuthorizationAuthority
        from futures_agent_os.research_experiment.validation_tools import ValidationConfig

        existing_path = self.artifacts / window_key(scope) / "stage.json"
        if existing_path.exists():
            previous = read_json(existing_path)
            horizon = previous["advisory_horizon"]
            if any(
                datetime.fromisoformat(horizon[k]) != datetime.fromisoformat(scope[k])
                for k in ("last_completed_close", "target_close")
            ):
                raise ValueError("IMMUTABLE_STAGE_WINDOW_CONFLICT")
            self.native_request(previous)
            return previous
        native = LocalFileDataStore(self.root, DatasetLayer.NORMALIZED_PIT).get(
            EntityId.parse(source["normalized_dataset_id"])
        )
        if dataset_manifest_sha256(native.manifest) != source["normalized_manifest_sha256"]:
            raise ValueError("EXACT_SOURCE_MANIFEST_REQUIRED")
        with self.engine.begin() as c:
            self.preflight(c, c.execute(text("SELECT clock_timestamp()")).scalar_one())
            publish_research_bars(c, self.root, native.manifest)
        # Cutoff and MVCC are fixed only AFTER the canonical source TX committed.
        with self.engine.connect() as c:
            with c.begin():
                c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                now, snapshot = c.execute(text("SELECT clock_timestamp(),pg_current_snapshot()::text")).one()
                current = self.preflight(c, now)
                if window_key(current) != window_key(scope):
                    raise ValueError("RESEARCH_WINDOW_CHANGED")
                daily = build_current_daily_dataset(
                    c,
                    self.root,
                    instrument=scope["instrument"],
                    as_of=RecordedAt.from_datetime(now),
                    latest_closed_at=RecordedAt.parse(scope["last_completed_close"]),
                    calendar_ref="research-calendar:" + scope["calendar_sha256"],
                )
                # No LIMIT and no selected-proposal dependency: old applicable REJECTs remain visible.
                negatives = [
                    dict(row)
                    for row in c.execute(
                        text("""SELECT experiment_ref,proposal_ref,semantic_sha256,binding,payload,recorded_at
                    FROM agent_shadow.research_proposal_experiment WHERE account_id=:account AND decision_scope=:scope
                    AND strategy_ref=:strategy AND instrument=:instrument AND verdict='REJECT' AND recorded_at<=:cutoff
                    ORDER BY recorded_at,experiment_ref"""),
                        {
                            "account": scope["account_id"],
                            "scope": scope["decision_scope"],
                            "strategy": scope["strategy_ref"],
                            "instrument": scope["instrument"],
                            "cutoff": now,
                        },
                    ).mappings()
                ]
        mh = dataset_manifest_sha256(daily.dataset.manifest)
        key = self.authority_key("arch008-current-tq-daily-data")
        authority = DatasetAuthorizationAuthority(
            "arch008.current-tq-ag-daily",
            key,
            {mh: source["grant_sha256"]},
            frozenset(self.config["forbidden_content_hashes"]),
            frozenset({NORMALIZER}),
        )
        config = ValidationConfig.hydrate(self.config["validation_config"])
        horizon = {
            k: scope[k] for k in ["last_completed_close", "target_close", "target_trading_date", "calendar_sha256"]
        }
        horizon["as_of"] = now.isoformat()
        episode = issue_current_daily_episode(
            daily,
            authority=authority,
            provider_contract_sha256=source["grant_sha256"],
            config=config,
            cost_assumption_ref=self.config["cost_assumption_ref"],
            rule_ref="research-rule:exact-" + scope["instrument"] + "-D1:" + scope["calendar_sha256"],
            advisory_horizon=horizon,
        )
        directory = self.artifacts / window_key(scope)
        LocalFileDataStore(directory / "derived", DatasetLayer.NORMALIZED_PIT).put(daily.dataset)
        compact_negatives = [
            {
                "experiment_ref": n["experiment_ref"],
                "proposal_ref": n["proposal_ref"],
                "semantic_key": n["semantic_sha256"],
                "binding": n["binding"],
                "verdict": "REJECT",
                "criterion_policy": n["payload"]["criterion_policy"],
                "verdict_scope": n["payload"]["verdict_scope"],
                "hypothesis": n["payload"]["hypothesis"],
                "recorded_at": n["recorded_at"].isoformat(),
            }
            for n in negatives
        ]
        stage = normalized(
            {
                "schema_version": "arch008-current-research-stage/1",
                "source_refs": {**source, "source_refs": list(daily.source_refs)},
                "derived_root": str(directory / "derived"),
                "derived_dataset_id": str(daily.dataset.manifest.dataset_id),
                "derived_manifest_sha256": mh,
                "validation_config": config.to_dict(),
                "episode": episode.contract.to_dict(),
                "data_authorization": episode.data_authorization,
                "criterion_policy": scope["criterion_policy"],
                "criterion_parameters": dict(CURRENT_CRITERIA),
                "strategy_ref": scope["strategy_ref"],
                "strategy_version": scope["strategy_ref"],
                "decision_scope": scope["decision_scope"],
                "advisory_horizon": horizon,
                "snapshot_cutoff": now.isoformat(),
                "mvcc_snapshot": snapshot,
                "record_count": 40,
                "known_negative_evidence": compact_negatives,
                "observation_evidence": current_observation_evidence(episode),
            }
        )
        stage["path"] = str(directory / "stage.json")
        stage["observation_evidence"]["known_negative_evidence"] = compact_negatives
        stage["observation_evidence"]["negative_scope_policy"] = (
            "All supplied scoped REJECTs remain counter-evidence; new IDs/prose cannot promote identical rejected compiled comparisons."
        )
        immutable_json(stage["path"], stage)
        self.native_request(stage)  # all factual and negative inputs must fit BEFORE model reservation
        return stage

    def episode(self, stage):
        from pathlib import Path
        import hashlib
        from futures_agent_os.adapters.arch008_current_context import load_current_stage

        path = Path(stage["path"])
        restored, ep = load_current_stage(
            path,
            hashlib.sha256(path.read_bytes()).hexdigest(),
            data_authority_key=self.authority_key("arch008-current-tq-daily-data"),
        )
        if restored != stage:
            raise ValueError("FROZEN_STAGE_CHANGED")
        return ep

    def native_request(self, stage):
        from futures_agent_os.adapters.arch008_native_research import compiled_task_request, StructuredModelConfig

        ep = self.episode(stage)
        request = compiled_task_request(
            ep.contract,
            StructuredModelConfig("gpt-6.1-sol", "low", timeout_seconds=60, max_output_tokens=50_000),
            validation_config=ep.config,
            criterion_policy=stage["criterion_policy"],
            advisory_horizon=stage["advisory_horizon"],
            observation_evidence=stage["observation_evidence"],
        )
        if (
            len(request["input"].encode()) > self.config["max_input_bytes"]
            or not 1 <= self.config["max_input_bytes"] <= 100000
        ):
            raise ValueError("NEED_MORE_DATA_FACTUAL_AND_NEGATIVE_INPUT_BUDGET")
        return request

    def originate(self, stage, scope):
        from dataclasses import asdict
        from futures_agent_os.adapters.arch008_native_research import (
            SupportedNativeWorkloads,
            RecordingBoundedTransport,
            StructuredModelConfig,
        )
        from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
        from futures_agent_os.agent_orchestration.research_proposals import proposal_semantic_key

        ep = self.episode(stage)
        exact = self.native_request(stage)
        record: dict[str, Any] = {}
        from pathlib import Path

        directory = Path(stage["path"]).parent / "origination-attempt"
        directory.mkdir(parents=True, exist_ok=False)
        immutable_json(
            directory / "reservation.json",
            {
                "scope": {k: scope[k] for k in WINDOW_FIELDS},
                "profile_sha256": scope["profile_sha256"],
                "reservation_sha256": scope["reservation_sha256"],
                "request_sha256": digest(exact),
                "model_call_status": "RESERVED",
                "publication_allowed": False,
            },
        )
        immutable_json(directory / "request.json", exact)
        actual = OfficialCodexAppServerTransport(codex_bin=self.config["runner"])

        def passive(request):
            response = actual(request)
            immutable_json(directory / "passive-observation.json", normalized(response))
            return response

        transport = RecordingBoundedTransport(passive, record)

        def bound(request):
            if digest(exact) != digest(request):
                raise ValueError("QUALIFIED_NATIVE_TASK_CHANGED")
            return transport(exact)

        workloads = SupportedNativeWorkloads(bound)
        try:
            hypotheses, receipt = workloads.generate_hypotheses(
                ep.contract,
                StructuredModelConfig("gpt-6.1-sol", "low", timeout_seconds=60, max_output_tokens=50_000),
                validation_config=ep.config,
                criterion_policy=stage["criterion_policy"],
                advisory_horizon=stage["advisory_horizon"],
                observation_evidence=stage["observation_evidence"],
            )
            entries = []
            from pathlib import Path
            import hashlib

            stage_hash = hashlib.sha256(Path(stage["path"]).read_bytes()).hexdigest()
            from futures_agent_os.adapters.arch008_current_context import freeze_current_registration

            for h in hypotheses:
                binding, registration, prepared = freeze_current_registration(
                    ep, h, stage, Path(stage["path"]), stage_hash
                )
                entry = normalized(
                    {
                        "research_binding": binding,
                        "registration": registration,
                        "prepared": prepared,
                        "native_receipt": asdict(receipt),
                        "prepared_at": datetime.now(UTC).isoformat(),
                        "expires_at": scope["target_close"],
                        "current_stage_path": stage["path"],
                        "current_stage_sha256": stage_hash,
                    }
                )
                entries.append({"entry": entry, "semantic_key": proposal_semantic_key(entry)})
            outcome = normalized(
                {
                    "status": workloads.last_generation_status,
                    "reason": workloads.last_generation_reason,
                    "entries": entries,
                    "receipt": asdict(receipt),
                    "profile_sha256": scope["profile_sha256"],
                    "request_sha256": digest(exact),
                    "reservation_sha256": scope["reservation_sha256"],
                    "observation": record,
                }
            )
            immutable_json(Path(stage["path"]).parent / "native-outcome.json", outcome)
            return outcome

        except Exception as error:
            immutable_json(
                directory / "failed.json",
                {
                    "status": "UNKNOWN",
                    "error_type": type(error).__name__,
                    "request_sha256": digest(exact),
                    "profile_sha256": scope["profile_sha256"],
                    "passive_observation_recorded": (directory / "passive-observation.json").exists(),
                },
            )
            raise

    def recover(self, cp, job):
        from pathlib import Path

        # Only a complete immutable original outcome can recover a reservation.
        # Never invoke provider/model or infer completion from partial text.
        try:
            stage = cp["stage"]
            directory = Path(stage["path"]).parent
            record = read_json(directory / "origination-attempt/reservation.json")
            outcome = read_json(directory / "native-outcome.json")
            if (
                window_key(record["scope"]) != job["job_key"]
                or digest(cp) != job["input_sha256"]
                or record["reservation_sha256"] != job["input_sha256"]
                or outcome["reservation_sha256"] != job["input_sha256"]
                or cp["qualified_profile_sha256"] != digest(self.profile_payload())
                or record["profile_sha256"] != cp["qualified_profile_sha256"]
                or outcome["profile_sha256"] != cp["qualified_profile_sha256"]
                or record["request_sha256"] != outcome["request_sha256"]
                or digest(read_json(directory / "origination-attempt/request.json")) != outcome["request_sha256"]
                or digest(self.native_request(stage)) != outcome["request_sha256"]
                or outcome["receipt"]["request_sha256"] != outcome["request_sha256"]
                or read_json(directory / "origination-attempt/passive-observation.json")
                != outcome["observation"]["model_observation"]
            ):
                return None
            return outcome
        except OSError, ValueError, KeyError, TypeError:
            return None

    def validate(self, stage, selected, job_key):
        from pathlib import Path
        from futures_agent_os.adapters.arch008_current_context import CurrentFrozenBackend

        target = Path(stage["path"]).parent / ("validation-" + selected["semantic_key"] + ".json")
        if target.exists():
            existing = read_json(target)
            if existing["entry"] != selected["entry"]:
                raise ValueError("IMMUTABLE_VALIDATION_CONFLICT")
            return existing
        entry = selected["entry"]
        frozen = entry["prepared"]
        backend = CurrentFrozenBackend(
            entry["registration"],
            data_authority_key=self.authority_key("arch008-current-tq-daily-data"),
            result_authority_key=self.authority_key("arch008-current-tq-daily-results"),
        )
        payload = backend.run(frozen)
        result = {"entry": entry, "payload": payload, "semantic_key": selected["semantic_key"], "job_key": job_key}
        immutable_json(target, result)
        return normalized(result)

    def publish(self, connection, scope, source, results):
        from pathlib import Path
        from futures_agent_os.adapters.tqsdk_research_bars import publish_research_bars
        from futures_agent_os.reference_market_data import LocalFileDataStore, DatasetLayer
        from futures_agent_os.shared_kernel import EntityId
        from futures_agent_os.agent_orchestration.research_proposals import (
            publish_proposal,
            publish_proposal_experiment,
        )
        from futures_agent_os.learning_review.grok_candidate_validation import hydrate_experiment

        ds = LocalFileDataStore(Path(source["root"]), DatasetLayer.NORMALIZED_PIT).get(
            EntityId.parse(source["normalized_dataset_id"])
        )
        publish_research_bars(connection, Path(source["root"]), ds.manifest)
        for result in results:
            entry, payload = result["entry"], result["payload"]
            _, _, _, verdict = hydrate_experiment(payload)
            # Canonical enum is ACCEPT; policy_verdict is converted by the existing domain contract.
            known_reject = (
                connection.execute(
                    text("""SELECT 1 FROM agent_shadow.research_proposal_experiment
                WHERE account_id=:account AND decision_scope=:scope AND strategy_ref=:strategy AND instrument=:instrument
                AND semantic_sha256=:semantic AND verdict='REJECT' LIMIT 1"""),
                    {
                        "account": scope["account_id"],
                        "scope": scope["decision_scope"],
                        "strategy": scope["strategy_ref"],
                        "instrument": scope["instrument"],
                        "semantic": result["semantic_key"],
                    },
                ).first()
                is not None
            )
            if verdict.verdict.value == "ACCEPT" and not known_reject:
                publish_proposal(connection, account_id=scope["account_id"], entry=entry)
            publish_proposal_experiment(connection, account_id=scope["account_id"], entry=entry, payload=payload)

    def manual_verify(self, scope, manual):
        from pathlib import Path
        import hashlib

        # Reviewed one-off task provenance is distinct from this worker's profile
        # qualification. Import consumes the call budget; it never invokes a model.
        if (
            manual.get("reviewed") is not True
            or manual.get("window_key") != window_key(scope)
            or manual.get("criterion_policy") != scope["criterion_policy"]
            or manual.get("qualification_claim") is not False
            or not manual.get("independent_review_ref")
            or not manual.get("original_task_contract_sha256")
            or not manual.get("immutable_files")
        ):
            raise ValueError("EXACT_REVIEWED_MANUAL_OUTCOME_REQUIRED")
        for item in manual["immutable_files"]:
            if hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest() != item["sha256"]:
                raise ValueError("MANUAL_OUTCOME_ARTIFACT_CHANGED")
        cp = read_json(manual["checkpoint_file"])
        if (
            digest(cp) != manual["checkpoint_sha256"]
            or not manual.get("original_request_ref")
            or not manual.get("original_receipt_ref")
        ):
            raise ValueError("MANUAL_OUTCOME_PROVENANCE_REQUIRED")
        if manual.get("prior_attempts") and not manual.get("technical_wire_repair_replay_gate_ref"):
            raise ValueError("EXPLICIT_REVIEWED_TECHNICAL_REPLAY_GATE_REQUIRED")
        if cp["outcome"]["status"] not in {"FAILED", "UNKNOWN"}:
            horizon = cp["stage"]["advisory_horizon"]
            if any(
                datetime.fromisoformat(horizon[k]) != datetime.fromisoformat(scope[k])
                for k in ("last_completed_close", "target_close")
            ):
                raise ValueError("MANUAL_OUTCOME_WINDOW_CONFLICT")
            if cp["stage"]["criterion_policy"] != scope["criterion_policy"]:
                raise ValueError("MANUAL_OUTCOME_POLICY_CONFLICT")
        cp["manual_import_provenance"] = normalized(manual)
        return cp


def qualification_fixture(validation_config, *, instrument: str):
    """Typed synthetic task only. It has no StoredDataset/source grant/catalog.

    These rows are NOT exchange history and can never enter prepare/publish.
    """
    from futures_agent_os.research_experiment.mvp_r_003.contracts import (
        ResearchEpisodeInput,
        ArtifactRef,
        SignalOperator,
    )
    from futures_agent_os.research_experiment.current_ag_daily import CURRENT_POLICY, CURRENT_OBSERVATION_CONTRACT

    marker = "SYNTHETIC_QUALIFICATION_ONLY"

    def ref(kind):
        return ArtifactRef(kind, "qualification://" + marker + "/" + kind, digest({"fixture": marker, "kind": kind}))

    ep = ResearchEpisodeInput(
        episode_id=marker,
        instrument=instrument,
        as_of="2026-01-03T00:00:00+00:00",
        market_cutoff="2026-01-02T00:00:00+00:00",
        acquired_at="2026-01-03T00:00:00+00:00",
        dataset_ref=ref("dataset"),
        market_snapshot_ref=ref("market_snapshot"),
        feature_ref=ref("feature"),
        rule_ref=ref("rule"),
        cost_ref=ref("cost"),
        toolset_ref=ref("toolset"),
        signal_operators=(SignalOperator.PRIOR_CLOSE_RETURN_THRESHOLD,),
        allowed_parameter_values=(
            ("direction", ("FOLLOW", "INVERT")),
            ("threshold", (format(validation_config.signal_threshold, "f"),)),
        ),
        market_state="TREND",
        warnings=(marker, "NO_MARKET_EVIDENCE_NO_PUBLICATION"),
        unknowns=("real market state",),
        evidence_refs=(),
        tradable=False,
        future_result_present=False,
    )
    observation = {
        "contract": CURRENT_OBSERVATION_CONTRACT,
        "scope": marker,
        "synthetic_rows": [
            {
                "index": i,
                "open": str(100 + i),
                "high": str(102 + i),
                "low": str(99 + i),
                "close": str(101 + i),
                "volume": "10",
                "open_oi": "20",
                "close_oi": "21",
            }
            for i in range(40)
        ],
        "future_results_present": False,
        "publication_allowed": False,
    }
    horizon = {"last_completed_close": ep.market_cutoff, "target_close": "2026-01-03T07:00:00+00:00", "scope": marker}
    return ep, dict(
        validation_config=validation_config,
        criterion_policy=CURRENT_POLICY,
        advisory_horizon=horizon,
        observation_evidence=observation,
    )


def qualify_research_profile(adapter, activation, transport=None, *, attempt_dir=None):
    """Explicit synthetic qualifier, or pure recorded-response replay in verifier.

    Actual callers must choose a NEW private attempt directory. Immutable STARTED,
    request and passive observation precede response validation; failure survives.
    """
    from dataclasses import asdict
    from pathlib import Path
    from futures_agent_os.research_experiment.validation_tools import ValidationConfig
    from futures_agent_os.adapters.arch008_native_research import (
        SupportedNativeWorkloads,
        RecordingBoundedTransport,
        StructuredModelConfig,
        compiled_task_request,
    )
    from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport

    if transport is None and attempt_dir is None:
        raise ValueError("ACTUAL_QUALIFICATION_REQUIRES_NEW_PRIVATE_ATTEMPT_DIRECTORY")
    profile = adapter.profile_payload()
    episode, compiler = qualification_fixture(
        ValidationConfig.hydrate(adapter.config["validation_config"]), instrument=adapter.config["instrument"]
    )
    compiler["observation_evidence"]["known_negative_evidence"] = []
    compiler["observation_evidence"]["negative_scope_policy"] = (
        "All supplied scoped REJECTs remain counter-evidence; new IDs/prose cannot promote identical rejected compiled comparisons."
    )
    model = StructuredModelConfig("gpt-6.1-sol", "low", timeout_seconds=60, max_output_tokens=50_000)
    request = compiled_task_request(episode, model, **compiler)
    directory = Path(attempt_dir) if attempt_dir is not None else None
    if directory is not None:
        directory.mkdir(parents=True, exist_ok=False)
        immutable_json(
            directory / "started.json",
            {
                "status": "STARTED",
                "scope": "SYNTHETIC_QUALIFICATION_ONLY",
                "profile": profile,
                "profile_sha256": digest(profile),
                "request_sha256": digest(request),
                "activation_candidate": activation,
                "started_at": datetime.now(UTC).isoformat(),
                "publication_allowed": False,
            },
        )
        immutable_json(directory / "request.json", request)
    observation: dict[str, Any] = {}
    actual = transport or OfficialCodexAppServerTransport(codex_bin=adapter.config["runner"])
    called = False

    def observed(actual_request):
        nonlocal called
        if digest(actual_request) != digest(request):
            raise ValueError("QUALIFICATION_REQUEST_CHANGED")
        called = True
        response = actual(actual_request)
        if directory is not None:
            immutable_json(directory / "passive-observation.json", normalized(response))
        return response

    bounded = RecordingBoundedTransport(observed, observation)
    try:
        workloads = SupportedNativeWorkloads(bounded)
        hypotheses, receipt = workloads.generate_hypotheses(episode, model, **compiler)
        if adapter.profile_payload() != profile:
            raise ValueError("QUALIFICATION_PROFILE_CHANGED_DURING_CALL")
    except Exception as error:
        if directory is not None:
            immutable_json(
                directory / "failed.json",
                {
                    "status": "FAILED_CLOSED",
                    "scope": "SYNTHETIC_QUALIFICATION_ONLY",
                    "error_type": type(error).__name__,
                    "model_call_started": called,
                    "profile_sha256": digest(profile),
                    "request_sha256": digest(request),
                    "observation_recorded": (directory / "passive-observation.json").exists(),
                    "finished_at": datetime.now(UTC).isoformat(),
                    "publication_allowed": False,
                },
            )
        raise
    result = normalized(
        {
            "schema_version": "arch008-research-origination-qualification/1",
            "scope": "SYNTHETIC_QUALIFICATION_ONLY",
            "publication_allowed": False,
            "profile": profile,
            "qualification": {
                "status": "COMPLETED",
                "profile_sha256": digest(profile),
                "contract": profile["contract"],
                "model_called": True,
                "schema_validated": True,
                "usage_observed": True,
                "request_sha256": digest(observation["model_request"]),
                "response_sha256": digest(observation["model_observation"]),
                "receipt": asdict(receipt),
                "observation": observation,
                "generated_hypotheses": [h.to_dict() for h in hypotheses],
                "generation_status": workloads.last_generation_status,
            },
            "activation": activation,
        }
    )

    if directory is not None:
        immutable_json(directory / "completed.json", result)
    return result
