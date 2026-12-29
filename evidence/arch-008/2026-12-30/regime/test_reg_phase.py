"""Verify clocks and prefix boundaries independently of the performance result."""

import reg_rules as r
import reg_book as b
import reg_select as nominations
import reg_eval as evaluation


def test_do_not_use_later_records_for_selection(monkeypatch):
    original = b.read
    opened = []

    def tracked(f):
        if f.parent in (b.raw.SAVED, b.raw.STAGE) and f.name.endswith("json.gz"):
            opened.append(int(f.name[:2]))
            assert opened[-1] < 16
        assert f not in (nominations.SEAL, evaluation.SUMMARY, evaluation.CASH)
        return original(f)

    monkeypatch.setattr(b, "read", tracked)
    t = b.build(prefix=True)
    assert opened == list(range(16))
    assert all(s.i < r.FIRST[2025] for s in t.signals)
    assert all(i < r.FIRST[2025] for i in t.copper)
    for k in b.TRIAL:
        root = b.SOURCE[k]
        assert {s.i for s in t.groups[k]} | t.vetoed[k] == {s.i for s in t.groups[root]}
        assert all(s.side == (-1 if s.p == r.CF else 1) for s in t.groups[k])
        if k.endswith("X"):
            assert [s.i for s in t.groups[k]] == [s.i for s in t.groups[k[:-1]]]
    assert len(b.TRIAL) == 40 and len(b.BENCH) == 97
