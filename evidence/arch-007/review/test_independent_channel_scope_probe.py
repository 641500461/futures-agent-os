"""Independent actual CLI and worker installed label propagation, isolated DB."""

import sys
from pathlib import Path

from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests" / "integration"))
sys.path.insert(0, str(ROOT / "tests" / "contract"))
sys.path.insert(0, str(ROOT / "scripts"))
from test_arch_007_producer_postgresql import setup as producer_setup, owner_setup, simulation_db, move  # noqa: E402,F401
from futures_agent_os.channel_gateway import grok_cli  # noqa: E402
from futures_agent_os.channel_gateway.grok_pull import GrokBinding  # noqa: E402
import run_arch_grok_channel as worker  # noqa: E402


def test_real_cli_then_worker_use_validated_installed_bridge_binding(request, monkeypatch):
    db, _, intent, _, _ = request.getfixturevalue("producer_setup")
    move(db, intent)
    account = str(intent.plan.account_id.value)
    binding = GrokBinding(account, "test", ("strategy:test",), "futures-agent-os")
    prefix = [
        "--database-url",
        str(db.url),
        "--account",
        account,
        "--scope",
        "test",
        "--strategy",
        "strategy:test",
        "--installed-config-version",
        "v1",
    ]
    assert grok_cli.main(prefix + ["register"]) == 0
    assert grok_cli.main(prefix + ["sync"]) == 0

    def sources():
        with db.connect() as c:
            return [
                row["payload"]["source"]
                for row in c.execute(
                    text("SELECT payload FROM fao.outbox WHERE payload->'payload'->>'binding_key'=:key"),
                    {"key": binding.key},
                ).scalars()
            ]

    first = sources()
    assert first and all(x["evidence_scope"] == "INSTALLED_LOCAL_RESEARCH_AND_SIMULATION" for x in first)
    move(db, intent, 1, state="SHADOW")
    monkeypatch.setattr(sys, "argv", ["run_arch_grok_channel.py"] + prefix + ["--steps", "1"])
    assert worker.main() == 0
    second = sources()
    assert len(second) > len(first)
    assert all(x["evidence_scope"] == "INSTALLED_LOCAL_RESEARCH_AND_SIMULATION" for x in second)
    monkeypatch.setattr(sys, "argv", ["run_arch_grok_channel.py"] + prefix + ["--steps", "1"])
    assert worker.main() == 0
    assert sources() == second
