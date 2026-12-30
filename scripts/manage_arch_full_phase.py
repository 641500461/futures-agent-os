#!/usr/bin/env python3
"""Qualify and scope-activate new complete-plan profiles; no order authority."""

from __future__ import annotations
import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseProfile, FullPhaseRegistry, ROLES, invoke
from futures_agent_os.agent_orchestration.arch_shadow import canonical, digest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("qualify", "activate"))
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--context", type=Path)
    parser.add_argument("--runner-binary")
    parser.add_argument("--model", choices=("gpt-6.1-sol", "gpt-6.2-sol"), default="gpt-6.2-sol")
    parser.add_argument("--revision", type=int, default=1)
    parser.add_argument("--roles", nargs="+", choices=ROLES, default=list(ROLES))
    parser.add_argument("--account-id")
    parser.add_argument("--decision-scope")
    parser.add_argument("--strategy-ref")
    duration = parser.add_mutually_exclusive_group()
    duration.add_argument("--active-minutes", type=int, default=120)
    duration.add_argument("--active-until", help="Explicit installed simulation authority cutoff (timezone required)")
    duration.add_argument(
        "--standing-authority",
        action="store_true",
        help="Explicit standing installed simulation authority; requires exact SQL validation",
    )
    parser.add_argument("--installed-runtime", type=Path)
    parser.add_argument("--database-url")
    args = parser.parse_args()
    root = json.loads(args.registry.read_text()) if args.registry.exists() else {"profiles": {}}
    if args.command == "qualify":
        if args.context is None or args.runner_binary is None:
            raise ValueError("frozen research context and absolute runner required")
        context = json.loads(args.context.read_text())
        if context.get("snapshot", {}).get("purpose") != "RESEARCH" or not context.get("allowed_refs"):
            raise ValueError("explicit research purpose and PIT references required")
        root.pop("activation", None)
        for role in args.roles:
            profile = FullPhaseProfile(role, args.runner_binary, revision=args.revision, model=args.model)
            role_context = {**context, "subject_sha256": context.get("subject_sha256", "")}
            trace = invoke(profile, role_context, OfficialCodexAppServerTransport(codex_bin=args.runner_binary))
            root["profiles"][role] = {"config": trace["profile"]["config"], "qualification": trace}
            args.registry.parent.mkdir(parents=True, exist_ok=True)
            args.registry.write_text(canonical(root) + "\n")
            print(
                canonical({"role": role, "status": trace["status"], "failure_code": trace.get("failure_code")}),
                flush=True,
            )
            if trace["status"] != "COMPLETED":
                return 2
        return 0
    if (
        not args.account_id
        or not args.decision_scope
        or not args.strategy_ref
        or not 1 <= args.active_minutes <= 1440
        or set(root["profiles"]) != set(ROLES)
    ):
        raise ValueError("complete five-role scoped activation required")
    now = datetime.now(UTC)
    until = now + timedelta(minutes=args.active_minutes)
    authority = None
    if args.active_until is not None or args.standing_authority:
        if args.installed_runtime is None or args.database_url is None:
            raise ValueError("continuous activation requires installed runtime and read-only SQL authority")
        from futures_agent_os.agent_orchestration.scoped_activation import continuous_activation

        until, authority = continuous_activation(
            active_until=args.active_until,
            installed_runtime=args.installed_runtime,
            database_url=args.database_url,
            registry=root,
            kind="full_phase",
            account_id=args.account_id,
            decision_scope=args.decision_scope,
            strategy_ref=args.strategy_ref,
            now=now,
        )
    root["activation"] = {
        "mode": "SIMULATION_PROPOSAL_ONLY",
        "account_id": args.account_id,
        "decision_scope": args.decision_scope,
        "strategy_ref": args.strategy_ref,
        "active_from": now.isoformat(),
        "active_until": until.isoformat() if until is not None else None,
        "profiles_sha256": digest({r: e["qualification"]["profile_sha256"] for r, e in root["profiles"].items()}),
    }
    if authority is not None:
        root["activation"]["installed_authority"] = authority
    if args.standing_authority:
        root["activation"]["duration_policy"] = "STANDING_SIMULATION"
        from futures_agent_os.agent_orchestration.registry_activation import activation_is_current

        if not activation_is_current(root["activation"], now):
            raise ValueError("standing activation requires exact installed standing authority")
    # Validate current binding and receipt before replacing the registry.
    temporary = args.registry.with_suffix(args.registry.suffix + ".activation-check")
    temporary.write_text(canonical(root) + "\n")
    try:
        for role in ROLES:
            FullPhaseRegistry(temporary).resolve(
                role,
                account_id=args.account_id,
                decision_scope=args.decision_scope,
                strategy_ref=args.strategy_ref,
                now=now,
            )
    finally:
        temporary.unlink(missing_ok=True)
    args.registry.write_text(canonical(root) + "\n")
    print(canonical({"status": "ACTIVE_PROPOSAL_ONLY", "activation": root["activation"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
