import pytest

from intervals import Leg
from opportunities import trace_signals

P = "DCE.c"


def link(profit):
    return Leg(profit, 300, 300, 500, 500, 300, 500, 200, 200, 0, 0, 0, 0, min(0, profit) - 200, 70000, 0)


def sample(code, horizon, signs, legs):
    return dict(
        signals=[code],
        records=[
            [f"2025-03-{i + 1:02}", "DCE.c2505", 1, 31 if s != "x" else 0, "0" if s == "x" else s, {horizon: [leg] * 4}]
            for i, (s, leg) in enumerate(zip(signs, legs, strict=True))
        ],
    )


def test_traces_real_openings_and_carry_without_terminal_proposal():
    book = sample("trend", "SW", "x0+++++", [link(800)] * 7)
    v = trace_signals(P, book, "trend")
    assert (v["days"], v["ready"], v["no_signal"], v["signals"], v["last"]) == (6, 5, 1, 4, 1)
    assert (v["carried"], v["entries"], v["longest"]) == (3, 1, 3)
    assert (v["gross"], v["net"], v["net_wins"]) == (3200, 2600, 1)
    with pytest.raises(ValueError, match="ONE_LOCKED_POLICY"):
        trace_signals(P, book, "slow")
    with pytest.raises(ValueError, match="CHANGED_RESULT"):
        trace_signals(P, book, "trend", {})


def test_separates_expired_entry_and_each_cost_threshold():
    book = sample(
        "opening", "A", "++++0++", ["unfilled", "budget", link(200), link(600), link(700), link(-50), link(601)]
    )
    v = trace_signals(P, book, "opening")
    assert (v["entries"], v["signals"], v["budget"], v["unfilled"], v["longest"]) == (4, 6, 1, 1, 2)
    assert (v["gross_wins"], v["fees_lost"], v["slip_lost"], v["net_wins"]) == (3, 1, 1, 1)
    assert v["gross"] - v["fees"] - v["slip"] == v["net"]


def test_truncated_or_empty_history_does_not_fabricate_fills():
    r = sample("on_week", "ON", "++-", [link(1200), link(500), "unresolved"])
    v = trace_signals(P, r, "on_week")
    assert not v["valid"] and "net" not in v and "entries" not in v
    v = trace_signals(P, sample("on_week", "ON", "000", [link(900)] * 3), "on_week")
    assert v["net"] == v["entries"] == 0 and v["longest"] == 2


def test_document_reconciles_both_stages_without_counting_interrupted_exits(monkeypatch):
    import opportunities as audit
    from pack import evaluate, unpack

    other = "DCE.m"
    a = sample("trend", "SW", "+++", [link(900)] * 3)
    b = sample("trend", "SW", "+++", [link(500), link(900), "unresolved"])
    for row in b["records"]:
        row[1] = "DCE.m2505"
    records = {P: a, other: b}
    frozen = {
        x: {"trend": {"base": evaluate(x, unpack(x, tape), "trend")[1]["base"].metrics}} for x, tape in records.items()
    }
    monkeypatch.setattr(audit, "PRODUCTS", tuple(records))
    monkeypatch.setattr(audit, "read", lambda _: {"items": {x: {"choice": "trend"} for x in records}})
    monkeypatch.setattr(audit, "read_package", lambda _: {"receipts": records})
    monkeypatch.setattr(audit, "metrics", lambda _: frozen)
    text = audit.document()
    assert text.count("完整的 1 个品种共 2 次方向信号") == 2
    assert text.count("豆粕 在 2025-03-02/unresolved 中断") == 2
    assert text.count("|玉米|1|1|0|0|1|18.00|2.00|4.00|12.00|") == 2
