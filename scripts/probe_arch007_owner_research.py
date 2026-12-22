"""Read-only installed owner-facts preview; no model, trigger, authority or order writes."""

from __future__ import annotations
import argparse
import json
import runpy
from datetime import UTC, datetime
from pathlib import Path
from sqlalchemy import create_engine, text
from futures_agent_os.shared_kernel import EntityId
from futures_agent_os.agent_orchestration.arch_shadow import SourceQuoteReader, due_calendar_events
from futures_agent_os.agent_orchestration.owner_research import OwnerResearchProjection
from futures_agent_os.decision.producer_fence import require_installed_config


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--database-url", required=True)
    p.add_argument("--installed-runtime", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    args = p.parse_args()
    config = json.loads(args.installed_runtime.read_text())
    if config.get("schema_version") != "arch007-installed-runtime/1" or config.get("real_routing_enabled") is not False:
        raise ValueError("INSTALLED_SIMULATION_CONFIG_REQUIRED")
    engine = create_engine(args.database_url)
    with engine.connect() as c:
        with c.begin():
            c.execute(text("SET TRANSACTION READ ONLY"))
            require_installed_config(c, config["account_id"], config["decision_scope"], config["config_version"])
    constitution = runpy.run_path(str(Path(__file__).with_name("run_grok_simulation_service.py")))[
        "owner_constitution"
    ]()
    now = datetime.now(UTC)
    events = due_calendar_events(
        Path(config["calendar_file"]),
        config["calendar_sha256"],
        account_id=config["account_id"],
        decision_scope=config["decision_scope"],
        instrument=config["instrument"],
        now=now,
    )
    active = [event for event in events if event.phase_start.astimezone(UTC) <= now < event.phase_end.astimezone(UTC)]
    if not active:
        raise ValueError("NO_ACTIVE_PINNED_CALENDAR_BASE_FOR_PREVIEW")
    projection = OwnerResearchProjection(
        account_id=EntityId.parse(config["account_id"]),
        decision_scope=config["decision_scope"],
        strategy_ref=config["strategy_ref"],
        constitution=constitution,
    )
    values = SourceQuoteReader(engine, owner_projection=projection).read(active[-1], now)
    output = {
        "record_type": "READ_ONLY_OWNER_RESEARCH_PREVIEW",
        "model_called": False,
        "trigger_created": False,
        "owner_submitted": False,
        "execution_authority": False,
        "not_deployed_process_evidence": True,
        "calendar_base": active[-1].payload(),
        "snapshot": values,
    }
    args.output.write_text(json.dumps(output, indent=2) + "\n")
    print(
        json.dumps(
            {
                "record_type": output["record_type"],
                "output": str(args.output),
                "owner_facts_status": values.get("owner_facts_status"),
                "snapshot_at": values.get("snapshot_at"),
                "model_called": False,
                "trigger_created": False,
                "owner_submitted": False,
            }
        )
    )
    engine.dispose()


if __name__ == "__main__":
    main()
