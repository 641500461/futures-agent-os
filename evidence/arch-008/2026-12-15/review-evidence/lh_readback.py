"""Local positive controls for the unchanged LH algorithm on frozen workflows.

Read-only. Does not rerun model roles, alter past assessments, repair periods
with later acquisitions, or call any order owner.
"""

from collections import Counter
from datetime import datetime
from argparse import ArgumentParser
from pathlib import Path
import json
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.lh_deterministic_entry import evaluate, configured, KEY
from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry
from observe import FIRST, LAST, SCOPE


def compare(records, policy):
    registry = StrategyDataRegistry.from_policy(policy)
    inputs = Counter()
    directions = Counter()
    verdicts = Counter()
    passed = []
    signals = []
    missing = []
    unchanged = 0
    complete = 0
    no_assessment = 0
    other_primary = 0
    for row in records:
        snap = row.snap
        original = row.signal
        if not original:
            missing.append(dict(id=str(row.run_id), reason=row.failure or "NOT_RECORDED"))
            continue
        assert configured(snap, policy)
        reassess = registry.assess(policy[KEY]["research_binding"], snap)
        # Recovery records put the first applicable contract at the top
        # level. The scanner itself always evaluates its own named binding.
        assessments = row.assessments or []
        if row.assessment is None:
            no_assessment += 1
        elif reassess["binding"] != row.assessment["binding"]:
            other_primary += 1
        else:
            assert all(reassess[k] == row.assessment[k] for k in ("status", "gaps"))
        matches = [a for a in assessments if a.get("binding") == reassess["binding"]]
        assert len(matches) == 1, "Expected a single registered LH assessment"
        assert all(reassess[k] == matches[0][k] for k in ("status", "gaps"))
        local = evaluate(snap, policy, reassess)
        same = local == original
        if not same:
            # An algorithm change would invalidate these positive controls.
            raise ValueError("LH_REPLAY_DRIFT " + str(row.run_id))
        unchanged += 1
        if local.get("input_failure"):
            inputs[local["input_failure"]] += 1
            continue
        complete += 1
        for item in local["evaluations"]:
            for reason in item["blockers"]:
                directions[(item["direction"], reason)] += 1
        if local["candidate"] is not None:
            assert row.strategy == "CANDIDATE"
            verdict = row.verdict or "NO_COMPLETED_CRITIC"
            verdicts[verdict] += 1
            signals.append(
                dict(
                    id=str(row.run_id),
                    as_of=str(row.created_at),
                    direction=local["candidate"]["direction"],
                    verdict=verdict,
                    ready=bool(row.ready),
                )
            )
        if row.ready:
            passed.append(str(row.run_id))
    return dict(
        source_runs=len(records),
        deterministic_replays=unchanged,
        replays_without_top_level_assessment=no_assessment,
        replays_with_another_primary_binding=other_primary,
        not_evaluated=missing,
        input_failures=inputs,
        evaluated_both_sides=complete,
        blocker_counts_by_side={s: {k: n for (d, k), n in directions.items() if d == s} for s in ("LONG", "SHORT")},
        proposals=signals,
        verdicts=verdicts,
        ready=passed,
        limits=[
            "Every directional evaluation can have several blockers.",
            "Uses only original snapshots and the registered LH rule. Original model decisions are read, not rerun.",
            "No post-snapshot market data or simulated owner calls.",
        ],
    )


def main(window):
    earlier = window == "prior"
    start, end = map(
        datetime.fromisoformat, ("2026-12-08T12:05:00+08:00", "2026-12-11T00:00:00+08:00") if earlier else (FIRST, LAST)
    )
    cfg = json.loads(Path(".runtime/maint004/installed.json").read_text())
    assert cfg["decision_scope"] == SCOPE and not cfg["real_routing_enabled"]
    policy = json.loads(Path(cfg["execution_policy"]).read_text())
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=45000"},
    )
    with db.connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        c.execute(text("SET LOCAL timezone='Asia/Shanghai'"))
        assert c.scalar(text("SHOW transaction_read_only")) == "on"
        end = min(end, c.scalar(text("SELECT transaction_timestamp()")))
        assert end > start
        rows = (
            c.execute(
                text("""select r.run_id,r.created_at,s.content AS snap,
          a.content->'deterministic_entry' AS signal,a.content->'strategy_data_assessment' AS assessment,
          a.content->'strategy_data_assessments' AS assessments,
          (a.content->>'candidate_ready')::boolean AS ready,a.content->>'failure_code' AS failure,
          case when t.content->>'status'='COMPLETED' then t.content#>>'{output,decision}' end AS strategy,
          case when p.content->>'status'='COMPLETED' then p.content#>>'{output,critic_verdict}' end AS verdict
          from agent_checkpoint.v3_autonomy_workflow_run r
          join agent_shadow.artifact s on s.run_id=r.run_id and s.kind='SNAPSHOT' and s.recorded_at<:end
          join agent_shadow.artifact a on a.run_id=r.run_id and a.kind='OPPORTUNITY_SCAN' and a.recorded_at<:end
          left join agent_shadow.expert_trace t on r.run_id=t.run_id and t.task_key='strategy' and t.recorded_at<:end
          left join agent_shadow.expert_trace p on r.run_id=p.run_id and p.task_key='pre_trade_critic' and p.recorded_at<:end
          where r.created_at>=:start and r.created_at<:end and r.trigger_payload->>'instrument'='DCE.LH2701'
          and r.trigger_payload->>'decision_scope'=:scope and r.trigger_payload->>'account_id'=:account order by r.created_at,r.run_id"""),
                dict(start=start, end=end, scope=SCOPE, account=cfg["account_id"]),
            )
            .mappings()
            .all()
        )
    db.dispose()
    assert len({row.run_id for row in rows}) == len(rows)
    return dict(start=start, end_exclusive=end, **compare(rows, policy))


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("window", choices=("prior", "next"))
    print(json.dumps(main(parser.parse_args().window), indent=2, default=str))
