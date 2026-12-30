#!/usr/bin/env python3
"""Qualify and separately activate exact ARCH-003 read-only role profiles.

Input context may contain frozen historical PIT research facts. This tool never
reads credentials or writes business databases, and never activates trading.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, MISSIONS, invoke
from futures_agent_os.agent_orchestration.arch_shadow import canonical, digest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("qualify", "activate"))
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--context", type=Path)
    parser.add_argument("--runner-binary")
    parser.add_argument("--model", choices=("gpt-6.1-sol", "gpt-6.2-sol"), default="gpt-6.2-sol")
    parser.add_argument("--revision", type=int, default=1, help="Explicit new profile revision for requalification")
    parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=60,
        help="Independent qualification deadline; runtime narrows each turn to profile and remaining graph/fan-in deadline",
    )
    parser.add_argument("--roles", nargs="+", choices=tuple(MISSIONS), default=list(MISSIONS))
    parser.add_argument(
        "--continue-on-failure", action="store_true", help="Explicitly continue qualification after a failed role"
    )
    parser.add_argument("--account-id")
    parser.add_argument("--decision-scope")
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
            raise ValueError("qualification requires frozen research context and pinned binary")
        context = json.loads(args.context.read_text())
        if not context.get("allowed_refs") or context.get("snapshot", {}).get("purpose") != "RESEARCH":
            raise ValueError("qualification needs explicit research purpose and source references")
        root.pop("activation", None)
        for role in args.roles:
            profile = ExpertProfile(
                role,
                f"arch003-{role}",
                args.revision,
                args.model,
                "low",
                args.runner_binary,
                timeout_seconds=args.timeout_seconds,
            )
            receipt = invoke(profile, context, OfficialCodexAppServerTransport(codex_bin=args.runner_binary))
            root["profiles"][role] = {"config": receipt["profile"]["config"], "qualification": receipt}
            args.registry.parent.mkdir(parents=True, exist_ok=True)
            args.registry.write_text(canonical(root) + "\n")
            print(canonical({"role": role, "status": receipt["status"], "failure_code": receipt.get("failure_code")}))
            if receipt["status"] != "COMPLETED" and not args.continue_on_failure:
                return 2
        return 0 if all(entry["qualification"]["status"] == "COMPLETED" for entry in root["profiles"].values()) else 2
    if not args.account_id or not args.decision_scope or not 1 <= args.active_minutes <= 1440:
        raise ValueError("activation requires scoped account, decision scope and bounded duration")
    if not root["profiles"] or any(
        entry["qualification"]["status"] != "COMPLETED" for entry in root["profiles"].values()
    ):
        raise ValueError("all supplied profiles must be successfully qualified")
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
            kind="expert",
            account_id=args.account_id,
            decision_scope=args.decision_scope,
            strategy_ref=None,
            now=now,
        )
    root["activation"] = {
        "mode": "SHADOW",
        "account_id": args.account_id,
        "decision_scope": args.decision_scope,
        "active_from": now.isoformat(),
        "active_until": until.isoformat() if until is not None else None,
        "profiles_sha256": digest(
            {role: entry["qualification"]["profile_sha256"] for role, entry in root["profiles"].items()}
        ),
    }
    if authority is not None:
        root["activation"]["installed_authority"] = authority
    if args.standing_authority:
        root["activation"]["duration_policy"] = "STANDING_SIMULATION"
        from futures_agent_os.agent_orchestration.registry_activation import activation_is_current

        if not activation_is_current(root["activation"], now):
            raise ValueError("standing activation requires exact installed standing authority")
    args.registry.write_text(canonical(root) + "\n")
    print(canonical({"state": "SHADOW_ACTIVE", "roles": list(root["profiles"]), "activation": root["activation"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
