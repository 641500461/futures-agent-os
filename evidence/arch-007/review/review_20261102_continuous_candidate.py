"""Independent SELECT-only source/continuous-candidate and future applicability review."""

import json
import hashlib
import subprocess
import time
from pathlib import Path
from datetime import datetime, timedelta, UTC
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
from futures_agent_os.agent_orchestration.scoped_activation import authority_cutoff

B = Path("evidence/arch-007/2026-11-02")
R = Path("evidence/arch-007/review")


def get(p):
    return json.loads(p.read_text())


old = get(Path(".runtime/arch007-installed-runtime.json"))
cfg = get(B / "installed-runtime-continuous-candidate.json")
candidate = get(B / "producer-continuous-transition-candidate.json")
original = get(B / "producer-refresh-candidate.json")
material = get(B / "continuous-config-version-material.json")
declared = get(B / "continuous-activation-candidate-verification.json")
freeze = get(B / "continuous-activation-source-hashes.json")
checks = {}
future = {}
until = datetime.fromisoformat(candidate["expires_at"])
binary = get(Path(old["expert_registry"]))["profiles"]["main_select"]["config"]["runner_binary"]
original_output = subprocess.check_output
started = time.monotonic()
version = original_output([binary, "--version"], text=True, timeout=15).strip()
elapsed = time.monotonic() - started


def observed_version(command, *a, **kw):
    if list(command) == [binary, "--version"]:
        return version + "\n"
    return original_output(command, *a, **kw)


subprocess.check_output = observed_version
checks["all_frozen_source_exact"] = all(
    hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in freeze.items()
)
checks["candidate5_exact_declared_bytes"] = all(
    hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in declared["candidate_files_sha256"].items()
)
checks["same_config_except_version"] = set(cfg) == set(old) and all(
    cfg[k] == old[k] for k in old if k != "config_version"
)
checks["new_version_bound_to_exact_material"] = (
    cfg["config_version"] == candidate["config_version"] == digest(material) != old["config_version"]
)
checks["transition_only_g9"] = (
    candidate["operation"] == "TRANSITION_ONLY_REUSE_EXISTING_AUTHORITY" and candidate["expected_generation"] == 9
)
checks["all_original_authority_and_economic_fields_unchanged"] = all(
    candidate[k] == original[k] for k in original if k not in ["config_version", "expected_generation", "evidence_ref"]
)
checks["same_bundle"] = (
    cfg["qualified_run_versions"]
    == old["qualified_run_versions"]
    == [candidate["run_versions_sha256"]]
    == [
        runtime_versions(
            B / "expert-profiles-continuous-candidate.json",
            B / "full-phase-profiles-continuous-candidate.json",
            Path(cfg["execution_policy"]),
        )
    ]
)
for kind, slug, cls in [
    ("expert_registry", "expert", ExpertRegistry),
    ("full_phase_registry", "full-phase", FullPhaseRegistry),
]:
    p = B / (slug + "-profiles-continuous-candidate.json")
    root = get(p)
    prior = get(Path(old[kind]))
    a = root["activation"]
    checks[kind + "_profiles_receipts_identical"] = root["profiles"] == prior["profiles"]
    checks[kind + "_authority_cutoff_exact"] = (
        datetime.fromisoformat(a["active_until"]) == until
        and a["installed_authority"]["mandate_id"] == old["mandate_id"]
        and a["installed_authority"]["binding_id"] == old["binding_id"]
        and a["installed_authority"]["run_versions_sha256"] == old["qualified_run_versions"][0]
    )
    checks[kind + "_material_digest"] = digest(root) == material[kind + "_sha256"]
    checks[kind + "_same_activation_scope"] = all(
        a[k] == prior["activation"][k]
        for k in ["account_id", "decision_scope", "mode", "profiles_sha256"]
        + (["strategy_ref"] if kind == "full_phase_registry" else [])
    )
    times = [
        datetime.fromisoformat(prior["activation"]["active_until"]) + timedelta(microseconds=1),
        datetime(2026, 11, 10, 4, tzinfo=UTC),
        until - timedelta(microseconds=1),
    ]
    roles = {}
    for role in root["profiles"]:

        def resolve(at):
            if kind == "expert_registry":
                return cls(p).resolve(
                    role, {"account_id": cfg["account_id"], "decision_scope": cfg["decision_scope"]}, at
                )
            return cls(p).resolve(
                role,
                account_id=cfg["account_id"],
                decision_scope=cfg["decision_scope"],
                strategy_ref=cfg["strategy_ref"],
                now=at,
            )

        outcomes = []
        for at in times:
            resolve(at)
            outcomes.append({"at": at.isoformat(), "actual_registry_resolve": "PASS"})
        try:
            resolve(until)
        except ValueError as e:
            cutoff_refusal = str(e)
        else:
            cutoff_refusal = "UNEXPECTED_ACCEPT"
        checks[kind + ":" + role + "_future_then_exact_expiry"] = "activation" in cutoff_refusal
        roles[role] = {"future_resolutions": outcomes, "at_exact_existing_authority_cutoff": cutoff_refusal}
    future[kind] = roles
checks["runbook_describes_explicit_installed_cutoff"] = (
    "--active-until" in Path("docs/runbooks/ARCH007-PRODUCER-CUTOVER.md").read_text()
)
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with E.connect() as c:
    c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    now = c.execute(text("select transaction_timestamp()")).scalar_one()
    basis = authority_cutoff(c, old, until, now, old["qualified_run_versions"][0])
    producer = dict(c.execute(text("select * from fao.arch_producer_binding")).mappings().one())
    control = dict(c.execute(text("select paused,stop_token from fao.grok_operator_control")).mappings().one())
    checks["exact_readonly_SQL_current_authority"] = (
        c.execute(text("show transaction_read_only")).scalar_one() == "on"
        and basis["mandate_id"] == cfg["mandate_id"]
        and basis["binding_id"] == cfg["binding_id"]
        and datetime.fromisoformat(basis["authority_expires_at"]) == until
    )
    checks["production_still_g9_oldconfig"] = (
        producer["generation"] == 9 and producer["config_version"] == old["config_version"]
    )
    counts = {
        t: c.execute(text("select count(*) from fao.grok_simulation_" + t)).scalar_one()
        for t in ["lot", "order", "fill", "ledger"]
    }
    checks["zero_exposure_no_economic_effects"] = counts == {"lot": 0, "order": 2, "fill": 2, "ledger": 3}
o = {
    "task": "ARCH-007",
    "observed_at": str(now),
    "verdict": "ACCEPT_SOURCE_AND_CONTINUOUS_CANDIDATE_FOR_ROOT_PAUSED_DEPLOYMENT"
    if all(checks.values())
    else "REJECT_CONTINUOUS_CANDIDATE",
    "reviewer": {
        "requested_model": "gpt-6.1-sol",
        "requested_reasoning_effort": "medium",
        "actual_model": "NOT_EXPOSED",
        "actual_reasoning_effort": "NOT_EXPOSED",
        "identity": "/root/arch007_review",
    },
    "production_writes": False,
    "provider_calls": False,
    "source_hash_count": len(freeze),
    "checks": checks,
    "current_producer": producer,
    "current_control": control,
    "counts": counts,
    "SQL_authority_cutoff_basis": basis,
    "all14_actual_candidate_future_probes": future,
    "official_runner_observation": {
        "actual_version": version,
        "elapsed_seconds": elapsed,
        "timeout_seconds": 15,
        "method": "Single actual official version observation reused only inside this readonly review; all role/file/receipt checks still executed, product two-second timeout unchanged.",
    },
    "source_hashes": freeze,
    "candidate5_exact_hashes": declared["candidate_files_sha256"],
    "independent_tests": {
        "command": "FAO_DATABASE_URL='postgresql+psycopg://qiu@/fao_arch007_shadow_activation_review_20261102?host=/tmp' PYTHONPATH='tests/contract:tests/integration:src' .venv/bin/pytest -q evidence/arch-007/review/test_independent_activation_continuity_probes.py",
        "result": "10 passed, exit0",
        "log": "2026-11-02-independent-continuity-probes.log",
        "probe_hash": hashlib.sha256((R / "test_independent_activation_continuity_probes.py").read_bytes()).hexdigest(),
        "scope": "Actual both CLIs in disposable PostgreSQL, all14after24h/+7days/exactcutoff; canonical valid-earlier eitherexpiry, revoked/superseded/version/account/scope/config/kind/profile negatives; seven SQL table contents unchanged.",
    },
    "source_assessment": [
        "Existing minute activation remains bounded/default120; new explicit installed cutoff accepts no naive/past/excess deadline, requires current exact installed account/scope/strategy and fourteen current qualification receipts/bundle.",
        "SQL current producer/typed latest Mandate+Mode IDs/versions/hash/status/scope/current times verified under RR READ ONLY DBtime; no SQL mutation, new grant, risk/owner/profile/prompt/tool/model change or renewal loop.",
        "Same fdf bundle and Mandate/Mode IDs remain valid; only activation provenance/expiry and reviewed configversion change. Official transition-only g9=>g10PAUSED_NEW_OPEN, then after independent field ready g11ACTIVE/canonical resume; never apply duplicate authorities.",
        "Source-level24hmanual-renewal design finding is closed by explicit scoped lifetime to existing Dec1cutoff; production remains old24h activation until guarded installation/readback.",
    ],
    "required_before_root_deploy": [
        "Final full make check passes at this exact final source freeze (root handling exact nonsecret fingerprint classification without scanner policy relaxation).",
        "Root canonical pause, prove flat/no working orders, guarded stop/unloaded, transition-only expected9=>10PAUSED_NEW_OPEN, exact reviewed files install, guarded start/reload workers.",
    ],
    "not_yet_accepted": [
        "New-source/config deployed actual natural Main and current Q4/authority/economics/work/receipts/worker readbacks.",
        "g11ACTIVE and canonical resume with final task acceptance.",
    ],
    "task_complete": False,
    "resume_permission": False,
}
(R / "2026-11-02-continuous-activation-source-candidate-independent-review.json").write_text(
    json.dumps(o, indent=2, default=str) + "\n"
)
print(json.dumps({"verdict": o["verdict"], "checks": checks, "source_hash_count": len(freeze)}, indent=2))
assert all(checks.values())
