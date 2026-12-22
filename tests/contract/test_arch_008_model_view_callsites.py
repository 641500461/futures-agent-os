"""Provider requests compact the immutable full source; domain checks retain it."""

from copy import deepcopy
from datetime import UTC, datetime
from test_arch_003_experts import coordinator, snapshot, Transport, MemoryJournal, digest
from test_arch_008_research_model_view import snapshot as bulky_snapshot


def test_main_select_synthesis_and_specialists_receive_compact_view_bound_to_full_snapshot(tmp_path):
    now = datetime.now(UTC)
    full = snapshot(now)
    bulky = bulky_snapshot()
    full.update(
        {key: bulky[key] for key in ("research_bars", "research_fields", "research_bar_coverage") if key in bulky}
    )
    for field in full["research_fields"].values():
        field["available_at"] = now.isoformat()
    original = deepcopy(full)
    transport = Transport()
    journal = MemoryJournal()
    result = coordinator(tmp_path, now, transport).run(full, now, journal, "synthetic-provider-view")
    assert result["candidate_ready"] is True, result
    assert {"main_select", "main_synthesize", "market_regime", "research", "strategy"} <= set(transport.inputs)
    for inputs in transport.inputs.values():
        compact = inputs["snapshot"]
        assert compact["model_view_binding"]["full_snapshot_sha256"] == digest(original)
        assert compact["model_view_binding"]["full_snapshot_ref"] == inputs["source_ref"]
        assert "research_bars" not in compact
        assert len(compact["research_data"]["bar_table"]["rows"]) == 40
        assert compact["portfolio_facts"] == original["portfolio_facts"]
        assert compact["risk_facts"] == original["risk_facts"]
    assert full == original
    assert result["snapshot_sha256"] == digest(original)
