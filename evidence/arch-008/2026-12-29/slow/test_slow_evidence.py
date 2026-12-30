"""Assertions for the frozen slow-turnover study. Uses only local derived data."""

from collections import Counter
from datetime import datetime, UTC
from statistics import median
import pytest

import slow_rules as s
import slow_collect as archive
import slow_book as books
import slow_select as selection
import slow_eval as ev
import slow_compare as pair
import slow_windows as windows
import slow_blocks as blocks
import slow_audit as attribution
from slow_intraday import extrema
from slow_output import read_rows


@pytest.fixture(scope="module")
def reports():
    return s.read(ev.SUMMARY)["accounts"]


@pytest.fixture(scope="module")
def panel():
    return books.build()


@pytest.fixture(scope="module")
def views(panel):
    return books.schedule(panel)


@pytest.fixture(scope="module")
def contrasts():
    return s.read(pair.OUT)


def csvdata(name):
    return read_rows(s.HERE / (name + ".csv"))


def test_local_source_coverage():
    counts = archive.archive()
    assert s.DAYS[0] == "2021-01-04" and s.DAYS[-1] == "2026-12-21" and len(s.DAYS) == 1446
    assert len(archive.BATCHES) == 24
    for p in s.GROUP:
        record = counts[p]
        assert record["main_5m"] == 98814 and record["main_empty_5m"] == 0
        assert record["main_bars"] * 3 == record["main_5m"]
        assert record["control"] == (121 if p == s.CF else 61)
        assert record["ready"] - record["long_warm"] == (1360 if p == s.CF else 1303)
    assert counts[s.PP]["later_5m"] == 98814 and counts[s.PP]["later_empty_5m"] == 408
    assert Counter(r["product"] for r in csvdata("rolls")) == {s.CF: 18, s.CU: 71, s.PP: 17}


def test_prefix_uses_only_16_data_parts(monkeypatch):
    raw = books.read
    seen = []

    def watch(path):
        if path.parent == archive.SAVED:
            seen.append(int(path.name[:2]))
            assert seen[-1] < 16
        assert path not in (ev.CASH, ev.SUMMARY, selection.SEAL)
        return raw(path)

    monkeypatch.setattr(books, "read", watch)
    subset = books.build(prefix=True)
    assert seen == list(range(16))
    assert max(q.i for q in subset.signals) < s.FIRST[2025]
    record = selection.select(subset)
    assert record == s.read(selection.SEAL) and not record["names"]
    assert record["rules"]["S1"]["failed"] == ["check_net"]
    assert not any(record["rules"][k]["check"]["net"] > 0 for k in s.NAMES_BY[s.PP])


def test_new_budgets_and_counts(reports):
    assert [s.TIERS[p] for p in (s.CF, s.CU, s.PP)] == [5000, 5000, 1500] and s.CAP == 5000
    assert s.START == 100000000 and len(reports) == 69
    assert len(csvdata("summary")) == 414 and len(csvdata("scenarios")) == 4140
    assert all(not reports[k]["qualified"] for k in reports)
    assert not s.read(pair.PLACEMENT)["passed"]
    assert not any(s.PLAN[k] for k in ("promotion_eligible", "change_weekly", "order_authority"))
    assert {k for k in books.TRIAL if reports[k]["baseline"]["2021"]["stress"]["net"] > 0} == {"S1", "S6", "L2", "L7"}
    assert {k for k in books.TRIAL if reports[k]["baseline"]["2021"]["stress"]["ex3"] > 0} == set()


@pytest.mark.parametrize("k", books.TRIAL)
def test_clock_and_paths(panel, views, reports, k):
    p = books.PRODUCT[k]
    proposed = panel.groups[books.FREE[k]]
    kept = panel.groups[k]
    alias = panel.groups[books.BRIEF[k]]
    assert len(kept) == len(alias) == reports[k]["candidates"]
    days = []
    for sig in proposed:
        assert sig.p == p and sig.cut == 600
        if p == s.PP:
            assert sig.side == 1
        if not days or (sig.i - days[-1] >= 10 if p == s.CF else s.week(s.DAYS[sig.i]) != s.week(s.DAYS[days[-1]])):
            days.append(sig.i)
    assert [q.i for q in kept] == days == [q.i for q in alias]
    baseline = books.run(views, k, "stress", check=True)
    for o in baseline.orders:
        assert o.signal.i in days and o.quantity == 1 and o.risk <= o.cap
        assert o.cap == min(s.START, o.before) * s.TIERS[p] // 1000000
        assert len(o.leg.marks) <= (21 if p == s.CF else 41)
        assert o.leg.start % 1440 == 630
        assert o.priced.fee_in == o.priced.fee_out == (860 if p == s.CF else 200)
        assert o.priced.slip_in == o.priced.slip_out == (5000 if p == s.CF else 1000)
    assert sum(baseline.net) == reports[k]["baseline"]["2021"]["stress"]["net"]


@pytest.mark.parametrize("kind", ["horizon", "spacing", "pair", "copper"])
def test_paired_cash_and_dates(contrasts, kind):
    assert len(contrasts[kind]) == (1 if kind == "copper" else 16)
    for cases in contrasts[kind].values():
        for by_cost in cases.values():
            for info in by_cost.values():
                m = info["row"]
                assert m["net"] - m["prior_net"] == m["delta"] == m["gross_change"] - m["cost_change"]
                assert m["delta"] == m["exit_or_new_net"] + m["rescheduled"]
                assert m["delta"] == sum(info["annual"].values()) == sum(v["delta"] for v in info["impacts"]["changes"])
                if kind == "horizon":
                    z = info["constant"]
                    assert m["same_entries"] + m["queue"] == m["delta"]
                    assert m["same_entries"] == sum(v[-1] for v in z["trades"])
                    assert len(z["trades"]) == m["trades"] and all(r[1] <= r[2] for r in z["trades"])
                if kind == "pair":
                    assert m["shadow_net"] == info["shadow"]["net"]


def test_published_turnover_tradeoff(contrasts):
    def item(k, label):
        return contrasts[label][k]["2021"]["stress"]["row"]

    v = item("S1", "horizon")
    assert (v["prior_trades"], v["trades"], v["delta"], v["same_entries"], v["queue"]) == (
        51,
        43,
        1451260,
        1355000,
        96260,
    )
    pair_s1 = item("S1", "pair")
    assert (pair_s1["exit_or_new_count"], pair_s1["exit_or_new_net"], pair_s1["rescheduled"]) == (32, 1479960, -1492320)
    assert (pair_s1["old_lost"], pair_s1["new_released"], pair_s1["delta"], pair_s1["delta_dd"]) == (
        20,
        1,
        -12360,
        403980,
    )
    pp = [item(k, "horizon") for k in s.NAMES_BY[s.PP]]
    assert sum(r["delta"] < 0 for r in pp) == 6 and sum(r["delta"] == 0 for r in pp) == 2


def test_copper_filled_at_friday_1445(panel, views, contrasts):
    assert [q.i for q in panel.groups["audit-F"]] == [q.i for q in panel.groups["C05"]]
    b = books.run(views, "audit-F", "stress")
    friday = [o.leg.end for o in b.orders if o.leg.reason == "calendar"]
    assert len(friday) == 23 and all(
        t % 1440 == 885 and datetime.fromtimestamp(t * 60, UTC).weekday() == 4 for t in friday
    )
    m = contrasts["copper"]["audit-F"]["2021"]["stress"]["row"]
    assert (m["prior_trades"], m["trades"], m["new_released"], m["old_lost"]) == (38, 41, 3, 0)
    assert (m["delta"], m["delta_dd"], m["exit_or_new_net"], m["rescheduled"]) == (-69622, -1727672, 230082, -299704)


def test_legacy_and_hog_unchanged(panel, views, reports):
    for c in s.BOTH:
        for y in ev.PERIOD:
            a = books.run(views, "original", c, y, check=True)
            b = ev.legacy(panel.original, ev.ORIGINAL, c, y)
            assert (a.orders, a.net) == (b.orders, b.net)
    m = reports["original"]["baseline"]["2021"]["stress"]
    assert m["hs"] == {"count": 17, "net": 12455720, "identical": True}
    assert (m["net"], m["dd"], m["trades"], m["lots"]) == (18893688, 1719428, 172, 238)


def test_scarcity_and_budget(views):
    q = s.read(s.HERE / "products/DCE.pp-result.json")
    totals = [r for r in q["regimes"] if r["product"] == s.PP and r["year"] == 2025]
    assert len(totals) == 1 and [totals[0][k] for k in ("ready", "weekly_up", "up120", "any_raw")] == [239, 0, 4, 0]
    rejects = []
    for k in s.NAMES_BY[s.PP]:
        log = []
        books.run(views, k, "stress", journal=log)
        for sig, _, cap, *_, got, _risk, _funded, why in log:
            if why == "budget":
                assert not got and sig.risk > cap
                rejects.append((s.DAYS[sig.i], sig.risk))
    latest = [(d, r) for d, r in rejects if d.startswith("2026")]
    assert len(rejects) == 33 and len(latest) == 29 and len(set(d for d, _ in latest)) == 23
    assert median(r for _, r in latest) == 191400
    a = s.read(attribution.OUT)
    pp = [r for k in s.NAMES_BY[s.PP] for r in a[k]["2021"]["stress"]["trades"]]
    assert len(pp) == 72 and len(set(v["date"] for v in pp)) == 55 and max(v["nights"] for v in pp) == 21
    assert Counter(v["reason"] for v in pp) == dict(stop=66, roll=5, cut=1)
    assert sum(v["reason"] == "stop" and v["net"] > 0 for v in pp) == 12


@pytest.mark.parametrize("year,size,offsets", [(2021, 5, 187), (2023, 3, 206), (2025, 1, 226)])
def test_partition_no_overlap(year, size, offsets):
    first = s.FIRST[year]
    starts = list(blocks.layout(first))
    assert len(starts) == offsets and starts[0][0] == first and starts[-1][-1] + 252 == len(s.DAYS)
    assert all(len(row) == size and all(b - a == 252 for a, b in zip(row, row[1:])) for row in starts)


def test_restarts_match_direct_ledger():
    a = s.read(windows.RAW)
    assert len(a) == 69 and windows.COUNT == 1195
    stats = s.read(blocks.BLOCKS)
    left = a["C05"]["ledger"]["stress"]
    right = a["audit-F"]["ledger"]["stress"]
    assert sum(b[1] > u[1] for b, u in zip(right, left, strict=True)) == 806
    assert sum(b[5] < u[5] for b, u in zip(right, left, strict=True)) == 1108
    z = stats["audit-F"]["2021"]["stress"]["copper"]
    assert z == blocks.partition(left, right, 0)
    assert [z["summary"][f] for f in ("protected_min", "protected_max", "earned_min", "earned_max")] == [4, 5, 2, 4]


def test_skip_keeps_tie_order(panel):
    for k in books.OVERLAY.values():
        w = books.view(panel, [k])
        for kind, year, alt, _ in windows.subsets(panel, w):
            if kind == "skip":
                expected = {j: r for j, r in w.agenda().items() if not s.DAYS[j].startswith(year)}
                assert alt.agenda() == expected


def synthetic(low_time, high_time):
    return dict(
        i=4, start=1, end=10, cost=[1, 1, 1, 1], net=-4, gross=0, trace=[[low_time, -30, high_time, 60, 10]], marks=[-4]
    )


def test_intraday_does_not_assume_high_before_low():
    v = extrema([synthetic(3, 6)])
    assert v["lower"] == 62 and v["upper"] == 90 and v["trough_at"] == 10
    v = extrema([synthetic(6, 3)])
    assert v["lower"] == v["upper"] == 90 and v["peak_at"] == 3 and v["trough_at"] == 6
    assert extrema([])["lower"] == extrema([])["upper"] == 0
    with pytest.raises(ValueError):
        extrema([synthetic(4, 4)])
    with pytest.raises(ValueError):
        extrema([synthetic(6, 3)] * 2)


def test_real_intraday_bound():
    rows = csvdata("intraday")
    assert len(rows) == 414 and all(r["day_close"] <= r["lower"] <= r["upper"] for r in rows)
    assert sum(r["lower"] < r["upper"] for r in rows) == 16
    entries = {r["account"]: r for r in rows if r["cost"] == "stress" and r["restart"] == 2021}
    a, b = entries["C05"], entries["audit-F"]
    assert a["upper"] == a["lower"] == 3039680
    assert (b["lower"], b["upper"]) == (1412916, 1610000)
    assert b["upper"] < a["lower"]


def test_scanner_annotations_are_exact_local_file_checksums():
    from hashlib import sha1

    index = s.read(archive.INDEX)
    fingerprints = archive.provenance()
    assert fingerprints == index["inputs"]
    for i, item in enumerate(index["parts"]):
        target = archive.part(archive.SAVED, i)
        digest = s.src.digest(target)
        assert item["index"] == i and item["digest"] == digest
        fingerprints[str(target.relative_to(s.source.ROOT))] = digest
    key = str(archive.INDEX.relative_to(s.source.ROOT))
    baseline = s.read(s.source.ROOT / ".secrets.baseline")["results"][key]
    lines = archive.INDEX.read_text().splitlines()
    observed = set()
    for row in baseline:
        assert row["filename"] == key and row["is_secret"] is False
        assert row["type"] == "Hex High Entropy String" and not row["is_verified"]
        checksum = lines[row["line_number"] - 1].split('"')[-2]
        assert len(checksum) == 64 and sha1(checksum.encode()).hexdigest() == row["hashed_secret"]
        observed.add(checksum)
    assert set(fingerprints.values()) == observed
    assert len(observed) == len(baseline) == 36
