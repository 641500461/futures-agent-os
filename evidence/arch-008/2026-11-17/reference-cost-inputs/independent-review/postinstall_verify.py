"""Bounded read-only natural-input verifier. No model, IPC, controls or messages.

Run only after authorized installation/resume, passing the actual aware resume time:
  PYTHONPATH=src .venv/bin/python .../postinstall_verify.py --after <aware-time> [--pid <actual-pid>]
All SQL runs in one REPEATABLE READ READ ONLY snapshot; only local report is written.
"""

import argparse
from collections import Counter
from datetime import datetime, UTC
from decimal import Decimal as D
import hashlib
import json
from pathlib import Path
import subprocess
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[5]
BASE = Path(__file__).resolve().parent.parent
SCOPE = "main-lh-i-simulation"
CONFIG = "8ed7fff5ee3692de30c74ae48e5ac37e03b75a48903df2dd94eed5c872271119"
ACCOUNT = "00000000-0000-7636-a58b-971d39e5c4f2"
INSTRUMENTS = {"DCE.LH2701", "DCE.I2701"}
SOURCE_EXPECTED = {r["instrument"]: r for r in json.loads((BASE / "sources/records.json").read_text())}


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def aware(raw):
    value = datetime.fromisoformat(raw)
    if value.utcoffset() is None:
        raise argparse.ArgumentTypeError("aware timestamp required")
    return value.astimezone(UTC)


def economics_check(p, instrument):
    findings = []
    try:
        assert p["execution_authority"] is False and p["slippage"]["status"] == "UNKNOWN"
        reference = p["reference"]
        assert reference["instrument"] == instrument
        assert {key: reference[key] for key in SOURCE_EXPECTED[instrument]} == SOURCE_EXPECTED[instrument]
        assert reference["published_at"] is None
        assert reference["source_updated_text"] == "2026-11-13 20:33:24"
        assert "governed_simulation" in p["primary_cost_basis"]
        for basis in ["vendor_baseline", "governed_simulation"]:
            b = p[basis]
            q = b["quote_basis"]
            bid, ask = D(q["bid_price"]), D(q["ask_price"])
            params = reference["parameters"] if basis == "vendor_baseline" else b["rule_binding"]["parameters"]
            mult, tick = D(params["multiplier"]), D(params["tick_size"])
            assert D(b["tick_value_cny_per_lot"]) == tick * mult
            assert D(b["spread_cny_per_lot"]) == (ask - bid) * mult
            assert (tick, mult) == ((D(5), D(16)) if "LH" in instrument else (D(".5"), D(100)))
            if basis == "governed_simulation":
                assert q["snapshot_sha256"] == b["rule_binding"]["snapshot_sha256"]
                assert b["rule_binding"]["instrument"] == instrument
                assert D(params["margin_long_rate"]) == D(".15")
                assert all(
                    D(f["value"]) == D(".0002" if "LH" in instrument else ".0001") for f in params["fees"].values()
                )

            def fee(offset, price):
                f = params["fees"][offset]
                return D(f["value"]) if f["basis"] == "CNY_PER_LOT" else price * mult * D(f["value"])

            for side, entry, exit in [("LONG", ask, bid), ("SHORT", bid, ask)]:
                scenario = b["one_lot_scenarios"][side]
                assert D(scenario["entry_price"]) == entry
                assert D(scenario["open_fee_cny"]) == fee("open", entry)
                for offset in ["close_today", "close_yesterday"]:
                    leg = scenario["exit_scenarios"][offset]
                    total = fee("open", entry) + fee(offset, exit)
                    assert D(leg["round_trip_fees_cny"]) == total
                    assert D(leg["spread_plus_fees_cny_excluding_slippage"]) == total + (ask - bid) * mult
        assert p["protection_capabilities"]["protection_kind"] == "ABSOLUTE_PRICE"
    except (AssertionError, KeyError, TypeError, ValueError) as exc:
        findings.append("ECONOMICS_OR_PROVENANCE_MISMATCH:" + type(exc).__name__)
    return findings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--after", required=True, type=aware)
    parser.add_argument("--pid", type=int)
    parser.add_argument(
        "--started-after",
        type=aware,
        help="Actual new-process start boundary; pre-resume runs are separate paused wiring evidence",
    )
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("postinstall-readback.json"))
    args = parser.parse_args()
    assert ROOT == Path("/Users/qiu/work/futures-agent-os")
    cfg = json.loads((ROOT / ".runtime/maint004/installed.json").read_text())
    assert cfg["decision_scope"] == SCOPE and cfg["config_version"] == CONFIG
    assert cfg["account_id"] == "simulation_account_" + ACCOUNT and not cfg["real_routing_enabled"]
    source_review = json.loads((BASE / "independent-review/source-review.json").read_text())
    profiles = {}
    for reg in ["experts.json", "full.json"]:
        profiles.update(json.loads((ROOT / ".runtime/maint004" / reg).read_text())["profiles"])
    preserved = {n: sha(ROOT / n) == h for n, h in source_review["unchanged_pins"].items()}
    assert all(preserved.values()), "original14/config/rule pins changed"
    deployed = {n: sha(ROOT / n) == h for n, h in source_review["reviewed_files"].items()}
    assert all(deployed.values()), "reviewed deployed bytes changed"
    pid_readback = None
    if args.pid:
        assert args.pid > 0
        proc = subprocess.run(
            ["ps", "-p", str(args.pid), "-o", "pid=,lstart=,command="], capture_output=True, text=True, check=True
        )
        pid_readback = proc.stdout.strip()
        assert "run_live_event_pilot.py" in pid_readback
    engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp", hide_parameters=True)
    with engine.connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        c.execute(text("SET LOCAL statement_timeout='15s'"))

        def rows(sql, p=None):
            return [dict(r) for r in c.execute(text(sql), p or {}).mappings()]

        meta = rows(
            "SELECT clock_timestamp() cutoff,current_database() database,current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation"
        )[0]
        assert meta["read_only"] == "on" and meta["isolation"] == "repeatable read"
        assert args.after <= meta["cutoff"] and (meta["cutoff"] - args.after).total_seconds() <= 86400, (
            "after must identify actual recent resume"
        )
        query_start = args.started_after or args.after
        assert query_start <= args.after and (meta["cutoff"] - query_start).total_seconds() <= 86400
        params = {
            "account": ACCOUNT,
            "typed": "simulation_account_" + ACCOUNT,
            "scope": SCOPE,
            "config": CONFIG,
            "after": query_start,
        }
        producer = rows(
            "SELECT producer_id,generation,state,config_version FROM fao.arch_producer_binding WHERE account_id::text=:account AND decision_scope=:scope",
            params,
        )
        assert producer == [
            {"producer_id": "internal-main", "generation": 7, "state": "ACTIVE", "config_version": CONFIG}
        ]
        control = rows(
            "SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton"
        )
        service = rows(
            "SELECT status,started_at,heartbeat_at,last_quote_at FROM fao.grok_simulation_service WHERE singleton"
        )
        resume = rows(
            "SELECT request_id,command,status,submitted_at,processed_at FROM fao.grok_operator_command WHERE request_id='arch008-reference-20261117-resume'"
        )
        assert (
            len(resume) == 1
            and resume[0]["command"] == "resume"
            and resume[0]["status"] == "COMPLETED"
            and resume[0]["processed_at"] == args.after
        ), "after must equal actual canonical resume processed_at"
        assert control == [{"paused": False, "fenced": False, "request_id": "arch008-reference-20261117-resume"}]
        schema = rows("SELECT version_num FROM alembic_version")
        assert schema == [{"version_num": "0037_arch_008_contract_reference"}]
        runs = rows(
            """SELECT r.run_id,r.created_at,r.trigger_origin,r.trigger_payload->>'instrument' instrument,
       a.content snapshot,a.content_sha256 snapshot_sha256
     FROM agent_checkpoint.v3_autonomy_workflow_run r
     LEFT JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='SNAPSHOT'
     WHERE r.trigger_payload->>'account_id' IN (:account,:typed)
       AND r.trigger_payload->>'decision_scope'=:scope
       AND upper(r.trigger_payload->>'instrument') IN ('DCE.LH2701','DCE.I2701')
       AND r.trigger_origin IN ('SCHEDULE','MARKET') AND r.created_at>=:after
       AND EXISTS(SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id
         AND pc.task_key='arch007:producer-claim' AND pc.content->'producer_claim'->>'producer_id'='internal-main'
         AND pc.content->'producer_claim'->>'account_id'=:account
         AND pc.content->'producer_claim'->>'decision_scope'=:scope
         AND pc.content->'producer_claim'->>'config_version'=:config
         AND pc.content->'producer_claim'->>'generation'='7')
     ORDER BY r.created_at,r.run_id""",
            params,
        )
        observed = []
        counts = Counter()
        paused_counts = Counter()
        findings = []
        for r in runs:
            item = {k: r[k] for k in ["run_id", "created_at", "trigger_origin", "instrument", "snapshot_sha256"]}
            item["classification"] = (
                "STRICT_POSTRESUME_ORDINARY_RUN" if r["created_at"] >= args.after else "PAUSED_INPUT_WIRING_EVIDENCE"
            )
            snapshot = r["snapshot"]
            item["snapshot_persisted"] = snapshot is not None
            if snapshot is None:
                item["status"] = "PENDING_SNAPSHOT"
                observed.append(item)
                continue
            proposal = snapshot.get("proposal_reference_inputs")
            item["proposal_reference_inputs"] = proposal
            item["findings"] = (
                ["MISSING_PROPOSAL_INPUTS"] if proposal is None else economics_check(proposal, r["instrument"])
            )
            traces = rows(
                "SELECT task_key,recorded_at,content_sha256,content FROM agent_shadow.expert_trace WHERE run_id=:id AND task_key IN ('main_select','strategy','main_synthesis') ORDER BY task_key",
                {"id": r["run_id"]},
            )
            selected = []
            for t in traces:
                trace = t["content"]
                inp = trace.get("input", {})
                p = inp.get("snapshot", {}).get("proposal_reference_inputs")
                tfind = [] if p == proposal else ["MODEL_INPUT_DIFFERS_FROM_PERSISTED_SNAPSHOT"]
                expected = profiles[t["task_key"]]
                if (
                    trace.get("profile_sha256") != expected["qualification"]["profile_sha256"]
                    or trace.get("profile", {}).get("config") != expected["config"]
                    or trace.get("tool_calls") != []
                ):
                    tfind.append("ACTUAL_TRACE_PROFILE_OR_TOOLSET_CHANGED")
                item["findings"] += tfind
                selected.append(
                    {
                        "role": t["task_key"],
                        "recorded_at": t["recorded_at"],
                        "content_sha256": t["content_sha256"],
                        "input_sha256": trace.get("input_sha256"),
                        "status": trace.get("status"),
                        "profile_config": trace.get("profile", {}).get("config"),
                        "tools": trace.get("tool_calls"),
                        "proposal_inputs_exact_snapshot": p == proposal,
                        "proposal_reference_inputs": p,
                        "output": trace.get("output"),
                        "error": trace.get("error"),
                    }
                )
                if t["task_key"] == "strategy" and trace.get("status") == "COMPLETED" and not item["findings"]:
                    target = counts if r["created_at"] >= args.after else paused_counts
                    target[r["instrument"]] += 1
            item["traces"] = selected
            item["status"] = "FAIL" if item["findings"] else "OBSERVED_INPUTS"
            findings.extend(item["findings"])
            observed.append(item)
        economics = {}
        for kind in ["account", "order", "fill", "ledger", "lot"]:
            economics[kind] = rows(
                f"SELECT count(*) n,md5(coalesce(string_agg(row_to_json(t)::text,E'\\n' ORDER BY row_to_json(t)::text),'')) fingerprint FROM fao.grok_simulation_{kind} t"
            )[0]
        refs = rows(
            "SELECT instrument,reference_sha256,acquired_at,published_at,recorded_at,source_url,source_updated_text,payload FROM fao.contract_reference_parameter ORDER BY instrument"
        )
    assert len(refs) == 2 and {r["instrument"] for r in refs} == INSTRUMENTS
    baseline = json.loads((BASE / "baseline/readback.json").read_text())["economics"]
    changed = economics != baseline
    report = {
        "task": "ARCH-008 bounded postinstall natural input verification",
        "reviewer_identity": "/root/reference_independent_review",
        "actual_model": "gpt-6.1-sol",
        "reasoning_effort": "medium",
        "meta": meta,
        "after_actual_resume": args.after,
        "after_actual_process_start": args.started_after,
        "pid_readback": pid_readback,
        "producer": producer,
        "control": control,
        "service": service,
        "canonical_resume": resume,
        "schema": schema,
        "reviewed_deployed_file_hashes": deployed,
        "original14_and_authority_file_pins": preserved,
        "persisted_references": refs,
        "ordinary_runs": observed,
        "completed_strategy_valid_inputs_by_instrument": dict(counts),
        "paused_wiring_valid_strategy_inputs_by_instrument": dict(paused_counts),
        "economics": economics,
        "economics_changed_from_preinstall": changed,
        "economics_interpretation": "CHANGED_REQUIRES_NATURAL_EVENT_ATTRIBUTION; not automatically failure"
        if changed
        else "UNCHANGED_HISTORICAL_12ORDER_12FILL_18LEDGER_0LOT_NOT_NEW_TRADE_PROOF",
        "status": "FAIL_INPUT_FINDINGS"
        if findings
        else "PASS_BOUNDED_NEW_NATURAL_INPUTS"
        if all(counts[i] >= 1 for i in INSTRUMENTS)
        else "PASS_PAUSED_INPUT_WIRING_ONLY_POSTRESUME_PENDING"
        if all(counts[i] + paused_counts[i] >= 1 for i in INSTRUMENTS)
        else "PENDING_NEW_APPLICABLE_NATURAL_INPUTS",
        "limits": [
            "Actual provider outputs are preserved verbatim, including concrete DEFER/NO_TRADE reasons; costs do not force a candidate",
            "One per instrument is only bounded input proof; original2+2/full-day/positive trade-and-learning acceptance remains separately pending",
            "No current execution freshness inferred from reference age, historical inputs, or service heartbeats",
            "No model invocation, control mutation, messaging, order creation or background watcher; all SQL RR READ ONLY; local evidence write only",
        ],
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n")
    print(
        json.dumps(
            {
                "report": str(args.output),
                "status": report["status"],
                "ordinary_runs": len(runs),
                "valid_completed_strategy": dict(counts),
                "paused_wiring": dict(paused_counts),
                "economics_changed": changed,
            }
        )
    )
    engine.dispose()


if __name__ == "__main__":
    main()
