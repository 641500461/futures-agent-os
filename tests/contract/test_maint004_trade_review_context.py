"""Main must cite prior actual closed trades without promoting them."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import pytest
from futures_agent_os.learning_review.arch_learning import digest
from futures_agent_os.learning_review.live_trade_reviews import validate_trade_review_inputs
from futures_agent_os.agent_orchestration.arch_experts import _validate_trade_review_consumption


def snapshot():
    now = datetime.now(UTC)
    facts = {"review": {"episode_id": "maint003:old-experiment"}, "executions": [], "ledger": []}
    return dict(
        snapshot_at=now.isoformat(),
        account_id="simulation_account_scoped",
        instrument="DCE.LH2701",
        decision_scope="main-lh",
        trade_review_inputs=[
            dict(
                review_ref="trade-review:old:hash",
                account_id="simulation_account_scoped",
                instrument="DCE.LH2701",
                decision_scope="main-lh",
                implementation_kind="DETERMINISTIC_OWNER_FACT_REVIEW",
                activation_allowed=False,
                qualification_changed=False,
                facts=facts,
                source_sha256=digest(facts),
                recorded_at=(now - timedelta(seconds=1)).isoformat(),
            )
        ],
    )


def test_main_cites_each_supplied_trade_review():
    source = snapshot()
    output = dict(evidence_refs=[], counter_evidence_refs=[], summary="Wait for more evidence")
    with pytest.raises(ValueError, match="failed to cite"):
        _validate_trade_review_consumption(output, {"snapshot": source})
    output["evidence_refs"] = [source["trade_review_inputs"][0]["review_ref"]]
    _validate_trade_review_consumption(output, {"snapshot": source})
    assert validate_trade_review_inputs({}) == []


@pytest.mark.parametrize(
    "change",
    [
        {"instrument": "DCE.I2701"},
        {"decision_scope": "other"},
        {"account_id": "different"},
        {"activation_allowed": True},
        {"source_sha256": "0" * 64},
        {"recorded_at": "2099-01-01T00:00:00+00:00"},
    ],
)
def test_trade_review_cannot_escape_scope_or_cutoff(change):
    source = deepcopy(snapshot())
    source["trade_review_inputs"][0].update(change)
    with pytest.raises(ValueError, match="trade review"):
        validate_trade_review_inputs(source)
