"""Nov17 post-close control-only resume; deployment uses the frozen active helper."""

from datetime import UTC, datetime
from pathlib import Path
import importlib.util
import json
import sys
from sqlalchemy import create_engine, text

HERE = Path(__file__).resolve().parent


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


active = load(HERE.parent / "release/controller.py", "reference_cost_active")
session = load(HERE / "session.py", "reference_cost_dated_session")
require, read, sha, now, guard = active.require, active.read, active.sha, active.now, active.guard


class Deployment(active.Deployment):
    def closed(self, c):
        attest = HERE / "dated-session-match.json"
        require(sha(attest) == self.attestation_sha256, "DATED_ATTESTATION_CHANGED")
        proof = session.closed_session_proof(read(attest), now(c))
        c.execute(text("SET LOCAL ROLE fao_agent_worker"))
        for item in proof["source_metadata"]:
            row = c.execute(
                text("""SELECT a.content->>'calendar_source_ref',a.content->>'instrument',
                a.content->>'trading_date',r.trigger_origin,pc.content->'producer_claim'
                FROM agent_shadow.artifact a JOIN agent_checkpoint.v3_autonomy_workflow_run r ON r.run_id=a.run_id
                JOIN agent_shadow.expert_trace pc ON pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim'
                WHERE a.run_id=:rid AND a.kind='SNAPSHOT' AND a.content_sha256=:sha"""),
                {"rid": item["run_id"], "sha": item["artifact_sha256"]},
            ).one()
            require(
                row[0] == item["product_source_ref"]
                and row[1] == item["instrument"]
                and row[2] == "2026-11-17"
                and row[3] in ("SCHEDULE", "MARKET")
                and row[4]
                == {
                    "account_id": self.m["account_id"],
                    "decision_scope": self.m["scope"],
                    "producer_id": "internal-main",
                    "generation": 7,
                    "config_version": self.m["config_version"],
                },
                "DATED_PRODUCT_COMMITMENT_MISMATCH",
            )
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        service = (
            c.execute(text("SELECT status,heartbeat_at,last_quote_at FROM fao.grok_simulation_service WHERE singleton"))
            .mappings()
            .one()
        )
        reasons = (
            c.execute(text("SELECT reason FROM fao.grok_simulation_outage WHERE ended_at IS NULL")).scalars().all()
        )
        require(
            service["status"] in ("RUNNING", "RECOVERING")
            and (service["last_quote_at"] is None or service["last_quote_at"] <= proof["last_day_phase_ended"])
            and all(reason == "SERVICE_RESTART_GAP" for reason in reasons),
            "UNEXPLAINED_SERVICE_STATE",
        )
        return {
            **proof,
            "service": dict(service),
            "open_outage_reasons": reasons,
            "main_schedulers": self.main_health(),
        }

    def readiness(self, c, *, execute):
        self.initial = False
        self.files(True)
        installed = read(self.ready_file)
        require(
            installed["paused"] and not installed["fenced"] and installed["config"] == self.m["config_version"],
            "WRONG_INSTALLATION",
        )
        self.pid = installed["pid"]
        self.started = datetime.fromisoformat(installed["started_after"])
        self.only_launch()
        proof = {"kind": "MAINTENANCE_PREFLIGHT", "ordinary_natural_run": False, "execute": execute}
        with c.begin():
            if not execute:
                c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            c.execute(text("SET LOCAL ROLE fao_business_owner"))
            c.execute(text("SET LOCAL lock_timeout='5s'"))
            c.execute(text("SET LOCAL statement_timeout='10s'"))
            control = self.facts(c, locked=execute, allow_completed=True)
            if not control["paused"]:
                cmd = c.execute(
                    text("SELECT command,status FROM fao.grok_operator_command WHERE request_id=:r"),
                    {"r": self.m["resume_request"]},
                ).one()
                require(tuple(cmd) == ("resume", "COMPLETED"), "RESUME_NOT_COMPLETED")
                self.emit("already-completed", no_new_effect=True)
                return
            service_started = c.execute(
                text("SELECT started_at FROM fao.grok_simulation_service WHERE singleton")
            ).scalar_one()
            require(self.started <= service_started <= now(c), "CURRENT_SERVICE_START_NOT_CONFIRMED")
            proof["source"] = self.closed(c)
            self.only_launch()
            session.closed_session_proof(read(HERE / "dated-session-match.json"), now(c))
            if execute:
                receipt = self.out / ("before-resume-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + ".json")
                with receipt.open("x") as stream:
                    json.dump(
                        {**proof, "prewrite_validated": True, "commit": "NOT_ATTEMPTED"}, stream, default=str, indent=2
                    )
                proof["prewrite_receipt"] = str(receipt)
                guard.consume_exact_resume(c, control)
                require(
                    c.execute(
                        text(
                            "SELECT NOT paused AND stop_token IS NULL AND request_id=:r FROM fao.grok_operator_control WHERE singleton"
                        ),
                        {"r": self.m["resume_request"]},
                    ).scalar_one(),
                    "RESUME_READBACK_FAILED",
                )
            self.only_launch()
            self.main_health()
            self.closed(c)
            path = self.out / ("closed-control-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + ".json")
            with path.open("x") as f:
                json.dump({**proof, "commit": "NOT_YET_OBSERVED"}, f, indent=2, default=str)
        self.emit("canonical-resume-committed" if execute else "check-complete", proof=str(path), paused=not execute)


def main():
    require(sys.argv[1:] in (["--check-closed"], ["--resume-closed"]), "EXPLICIT_CLOSED_MODE_REQUIRED")
    m = read(HERE.parent / "release/manifest.json")
    review = read(HERE / "approval.json")
    require(review["verdict"] == "ACCEPT_BOUNDED_CLOSED_CONTROL", "CLOSED_REVIEW_REQUIRED")
    for name, digest in review["files"].items():
        require(sha(HERE / name) == digest, "REVIEWED_INPUT_CHANGED")
    require(
        m["state"] == "REVIEWED_READY"
        and Path.cwd() == Path(m["repository"])
        and m["old_pid"] == 794
        and m["database_name"] == "fao_maint003_pilot"
        and m["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp",
        "PILOT_ONLY",
    )
    expected = read(HERE.parent / "release/plan.json")
    require(
        {k: v for k, v in m.items() if k not in ("state", "reviews")}
        == {k: v for k, v in expected.items() if k not in ("state", "reviews")},
        "RELEASE_PLAN_CHANGED",
    )
    worker = Deployment(m)
    worker.attestation_sha256 = review["files"]["dated-session-match.json"]
    session.closed_session_proof(read(HERE / "dated-session-match.json"), datetime.now(UTC))
    with create_engine(m["db_url"], hide_parameters=True).connect() as c, active.coordination(c):
        worker.readiness(c, execute=sys.argv[1] == "--resume-closed")


if __name__ == "__main__":
    main()
