"""Installed learning queue runner; exact original Main binding or NEED_MORE_DATA."""

from __future__ import annotations
import argparse
import json
import time
from pathlib import Path
from uuid import UUID
from sqlalchemy import create_engine, text
from futures_agent_os.learning_review.arch_learning import LearningWorker
from run_arch_learning_worker import GovernedReplayBackend


def original_backend(registration):
    if registration.get("backend") == "arch008-current-ag-daily/1":
        from current_arch008_backend import CurrentFrozenBackend

        return CurrentFrozenBackend(registration)
    return GovernedReplayBackend(registration)


class ExactRegisteredBackend:
    def __init__(self, engine, registry):
        self.engine, self.registry = engine, registry

    def _entry(self, binding, *, cutoff=None):
        root = json.loads(self.registry.read_text())
        if root.get("schema_version") != "arch007-learning-bindings/1":
            raise ValueError("NEED_MORE_DATA:EXACT_BINDING_REGISTRY_REQUIRED")
        matches = [v for v in root["entries"] if v["research_binding"] == binding]
        if not matches and self.engine is not None:
            with self.engine.connect() as c:
                if c.execute(text("SELECT to_regclass('agent_shadow.research_proposal')")).scalar_one() is not None:
                    rows = (
                        c.execute(
                            text("""SELECT content,published_at FROM agent_shadow.research_proposal
                        WHERE content->'research_binding'=CAST(:binding AS jsonb)"""),
                            {"binding": json.dumps(binding)},
                        )
                        .mappings()
                        .all()
                    )
                    matches = [row["content"] for row in rows if cutoff is None or row["published_at"] <= cutoff]
                    # Re-publishing identical original registration metadata is
                    # not a different hypothesis or an activation.
                    matches = list(
                        {json.dumps(item["registration"], sort_keys=True): item for item in matches}.values()
                    )
        if len(matches) != 1:
            raise ValueError("NEED_MORE_DATA:NO_UNIQUE_REGISTERED_ORIGINAL_HYPOTHESIS")
        return matches[0]["registration"]

    def prepare(self, source):
        request = source["intent"]["request_key"]
        if not request.startswith("arch007:"):
            raise ValueError("NEED_MORE_DATA:ORIGINAL_MAIN_BINDING_UNAVAILABLE")
        run = UUID(request.removeprefix("arch007:"))
        with self.engine.connect() as c:
            row = c.execute(
                text("SELECT content FROM agent_shadow.artifact WHERE run_id=:run AND kind='OPPORTUNITY_SCAN'"),
                {"run": run},
            ).scalar_one_or_none()
        if row is None:
            raise ValueError("NEED_MORE_DATA:ORIGINAL_MAIN_ARTIFACT_UNAVAILABLE")
        binding = row.get("research_result", row).get("research_binding")
        if not binding:
            raise ValueError("NEED_MORE_DATA:ORIGINAL_MAIN_BINDING_UNAVAILABLE")
        # An after-trade publication cannot retroactively register the original
        # hypothesis. Require its actual membership in the frozen source input.
        with self.engine.connect() as c:
            snapshot = c.execute(
                text("SELECT content FROM agent_shadow.artifact WHERE run_id=:run AND kind='SNAPSHOT'"),
                {"run": run},
            ).scalar_one_or_none()
        if snapshot and snapshot.get("research_proposals"):
            exact = [entry for entry in snapshot["research_proposals"] if entry["research_binding"] == binding]
            if len(exact) != 1:
                raise ValueError("NEED_MORE_DATA:ORIGINAL_PROPOSAL_NOT_IN_SNAPSHOT")
            registration = exact[0]["registration"]
        else:
            # Legacy explicit file registrations retain their old behavior;
            # SQL proposals require membership in the original snapshot.
            registration = self._entry(binding)
            if "explicit_hypothesis" in registration:
                raise ValueError("NEED_MORE_DATA:ORIGINAL_PROPOSAL_NOT_IN_SNAPSHOT")
        value = original_backend(registration).prepare(source)
        if "explicit_hypothesis" in registration and value != exact[0]["prepared"]:
            raise ValueError("NEED_MORE_DATA:ORIGINAL_PROPOSAL_PREPARATION_CHANGED")
        if value["binding"] != binding:
            raise ValueError("NEED_MORE_DATA:REGISTERED_TEMPLATE_IS_NOT_ORIGINAL_HYPOTHESIS")
        return value

    def run(self, frozen):
        registration = frozen.get("registration", {})
        if "explicit_hypothesis" in registration:
            return original_backend(registration).run(frozen)
        return GovernedReplayBackend(self._entry(frozen["binding"])).run(frozen)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--database-url", required=True)
    p.add_argument("--installed-runtime", required=True, type=Path)
    p.add_argument("--binding-registry", required=True, type=Path)
    p.add_argument("--steps", type=int)
    p.add_argument("--poll-seconds", type=float, default=5)
    args = p.parse_args()
    if not 1 <= args.poll_seconds <= 60:
        raise ValueError("poll seconds must be 1..60")
    config = json.loads(args.installed_runtime.read_text())
    engine = create_engine(args.database_url, pool_pre_ping=True)
    worker = LearningWorker(
        engine,
        ExactRegisteredBackend(engine, args.binding_registry),
        installed_config=(config["account_id"], config["decision_scope"], config["config_version"]),
    )
    step = 0
    try:
        while args.steps is None or step < args.steps:
            step += 1
            try:
                result = worker.step()
            except Exception as error:
                result = {"status": "RETRY", "failure_kind": type(error).__name__}
            print(
                json.dumps({"step": step, "work": result, "boundary": "LEARNING_ONLY_NO_TRADING_AUTHORITY"}), flush=True
            )
            if args.steps is None or step < args.steps:
                time.sleep(args.poll_seconds)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
