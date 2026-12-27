from collections import Counter
from pathlib import Path
import pytest
import focus_source as source
from focus_rules import CU, PP, HOG, PRODUCTS, DAYS, market, prior


def test_ranges_are_sequential_and_allow_old_contract_exit_without_crossing_year():
    assert len(source.spans()) == 18
    found = Counter()
    for n, (a, b, end, last) in enumerate(source.spans()):
        x = source.segment(n)
        keys = x.keys()
        assert x.days[-1] == DAYS[end - 1] and end == min(last + 1, b + 15)
        assert set(p for p, s in keys) == set(PRODUCTS)
        assert all((end - min(ix) + 4) * 3 * market.COUNT.get(p, 23) <= 10000 for (p, s), ix in keys.items())
        for p in PRODUCTS:
            for i in range(a, b):
                if not x.primary(i, p):
                    assert p == HOG and i < 5
                    continue
                found[p] += 1
                assert i in keys[p, prior.lots(p, DAYS[i])[0]]
                if p == PP:
                    assert i in keys[p, x.codes(i, p)[1]]
                for j in range(i + 1, min(i + 16, end)):
                    assert j in keys[p, x.primary(i, p)]
                    if x.primary(j, p) != x.primary(i, p):
                        break
    assert found == {PP: 1446, HOG: 1441, CU: 1446}


def test_prior_trigger_reconciliation_includes_unfilled_signals_and_every_path():
    q = Counter()
    event = dict(side=1, paths={"base": "band"})
    source.compare(PP, ("F0", "F2"), event, dict(T4=event), q)
    assert q == {"old_dates": 1, "old_triggers": 1}
    with pytest.raises(ValueError, match="ANCHOR_EXECUTION"):
        source.compare(PP, ("F2",), event, dict(T4=dict(side=1)), q)
    with pytest.raises(ValueError, match="ANCHOR_DATES"):
        source.compare(CU, ("C0",), None, dict(Q1=event), q)
    source.compare(HOG, ("H1",), event, None, q)
    assert q["old_triggers"] == 1


def test_closed_ledger_never_calls_the_provider(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(source, "HERE", tmp_path)
    (tmp_path / "collection.json").touch()
    monkeypatch.setattr(source, "archive", lambda: "offline")
    monkeypatch.setattr(source, "allowed", lambda: pytest.fail("unexpected provider preflight"))
    assert source.collect(18) == "offline"


def test_refuses_a_changed_plan_before_provider(monkeypatch):
    monkeypatch.setattr(source, "check", lambda: None)
    monkeypatch.setitem(source.PLAN["inputs"], "raw_persistence", True)
    with pytest.raises(ValueError, match="ONLY_HISTORY"):
        source.allowed()
