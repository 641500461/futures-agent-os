"""Audit the numerical claims and chronology on the local archive only."""

from collections import Counter
import csv
from types import SimpleNamespace as N

import pytest

import solo_rules as s
import solo_collect as archive
import solo_eval as ev
import solo_book as books
import solo_select as selection
import solo_windows as windows
import solo_placement as supplement
import solo_overlap as overlap
import solo_audit as attribution
import solo_output as output


@pytest.fixture(scope="module")
def reports():
    return s.read(ev.SUMMARY)["accounts"]


@pytest.fixture(scope="module")
def panel():
    return books.build()


@pytest.fixture(scope="module")
def views(panel):
    return ev.schedule(panel, s.read(ev.RANK))


def csvdata(name):
    with (s.HERE / (name + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_days_and_observation_shape():
    counts = archive.archive()
    assert len(s.DAYS) == 1446 and s.DAYS[0] == "2021-01-04" and s.DAYS[-1] == "2026-12-21"
    assert sum(a["main_5m"] for a in counts.values()) == 330186
    assert sum(a["main_empty_5m"] for a in counts.values()) == 0
    assert counts[s.PP]["later_5m"] == 98814
    assert [counts[p]["control"] for p in s.GROUP] == [121, 90, 61]
    assert [counts[p]["ready"] for p in s.GROUP] == [1360, 1310, 1361]
    rolls = csvdata("rolls")
    assert Counter(a["product"] for a in rolls) == {s.CF: 18, s.CU: 71, s.PP: 17}
    for n in range(24):
        rows = s.read(archive.part(archive.SAVED, n))["series"]
        for day in rows:
            assert set(day) == {"day", "markets"}
            for p, m in day["markets"].items():
                if isinstance(m, str):
                    assert m in ("warm", "roll", "end")
                    continue
                assert set(m) == {"events", "slots"}
                confirmed = {}
                for slot, z in m["slots"].items():
                    assert all(a in (-1, 0, 1) for a in z.values())
                    confirmed.update(s.vote(p, slot, z))
                assert confirmed == {k: a["side"] for k, a in m["events"].items()}


def test_seal_does_not_read_late_quarters(monkeypatch):
    original = books.read

    def watch(path):
        if path.parent == archive.SAVED:
            assert int(path.name[:2]) < 16
        assert path not in (archive.INDEX, ev.SUMMARY, ev.CASH)
        return original(path)

    monkeypatch.setattr(books, "read", watch)
    t = books.build(prefix=True)
    assert len(t.digests) == 16 and max(o.i for o in t.signals) < s.FIRST[2025]
    m = selection.select(t)
    assert m == s.read(selection.SEAL)
    assert m["names"] == ["F09"] and m["through"] == "2024-12-31"
    assert m["rules"]["C05"]["failed"] == ["check_net"]


def test_frozen_algorithms(views):
    rankings = s.read(ev.RANK)
    for y, a in rankings.items():
        assert selection.rank(a["inputs"], int(y)) == a["ranking"]
    choices = ev.calendars(rankings)
    assert choices["RC1"] == {y: ["C05"] for y in range(2023, 2027)}
    for k, (p, n) in ev.ROT.items():
        w = views[k, False]
        for i, row in w.agenda().items():
            year = int(s.DAYS[i][:4])
            assert year >= 2023 and len(row) <= n
            assert all(q.k in choices[k][year] and q.p == p for q in row)
    assert all(not views[k, False].slots for k in ("RP1", "RP3"))


@pytest.mark.parametrize("year", ev.YEARS)
@pytest.mark.parametrize("cost", s.BOTH)
def test_full_ledger(views, reports, year, cost):
    for k in ev.NAMES:
        b = ev.run(views, k, cost, year, check=True)
        m = books.measured(b)
        archived = reports[k]["baseline"][str(year)][cost]
        assert all(m[key] == v for key, v in archived.items() if key in m)
        assert m["net"] == m["gross"] - m["fee"] - m["slip"]
        assert sum(m["counts"].values()) == m["trades"]
        if k != ev.POOL:
            assert all(t.signal.p == ev.PRODUCT[k] != s.HOG and t.quantity == 1 for t in b.orders)
        else:
            assert archived["hs"]["identical"]
            if year == 2021 and cost == "stress":
                assert (m["net"], m["dd"], m["trades"], m["lots"]) == (18893688, 1719428, 172, 238)
                assert archived["hs"] == dict(count=17, net=12455720, identical=True)


def test_results_not_promoted(reports):
    assert not s.read(ev.SUMMARY)["promotion_eligible"]
    assert len(reports) == 40 and sum(v["qualified"] for v in reports.values()) == 0
    assert not any(s.PLAN[k] for k in ("change_weekly", "promotion_eligible", "order_authority"))
    assert not any(reports[k]["gate"]["full"] for k in s.SPECS)
    checks = []
    for p in s.GROUP:
        group = [reports[k]["baseline"]["2021"]["stress"] for k in s.BY_PRODUCT[p]]
        checks.append(
            (sum(z["trades"] for z in group), sum(z["net"] > 0 for z in group), sum(z["ex3"] > 0 for z in group))
        )
    assert checks == [(520, 6, 0), (531, 3, 2), (502, 1, 0)]
    assert [output.chosen(reports, p) for p in s.GROUP] == ["F09", "C05", "P03"]


def test_screens_and_bounds(reports):
    live = s.read(ev.CASH)["accounts"]
    for k, m in reports.items():
        f = live[k]
        assert m["gate"] == ev.evaluate_gate(f)
        assert m["late_failures"] == ev.later(f["late"])
        for label in ("metrics", "recent", "late"):
            assert set(f[label]) == set(s.CASES)
        for key, field in [("bounds", "metrics"), ("recent_bounds", "recent")]:
            for case in s.BOTH:
                v = m[key][case]
                assert (len(v) == 3) == (f[field][case]["net"] > 0)
                assert all(z["draws"] == 200000 and z["low"] >= z["corrected"] >= z["joint"] for z in v)
    assert all(z["low"] > 0 > z["corrected"] for z in reports["C05"]["bounds"]["stress"])


def test_supplement_does_not_change_hog():
    placement = s.read(supplement.OUT)
    assert placement["eligible"] == ["F09"] and placement["passed"] == []
    for y, group in placement["details"]["F09"].items():
        for c, a in group.items():
            assert a["delta"]["delta"] == a["direct"]["net"] + a["rescheduled"]
    v = placement["details"]["F09"]["2021"]["stress"]
    assert v["hog"]["identical"] and v["hog"]["same"] == 17
    assert (v["shadow"]["net"], v["direct"]["net"], v["rescheduled"], v["delta"]["delta"]) == (
        -173620,
        -141740,
        -1991698,
        -2133438,
    )
    assert v["shadow"]["trades"] == 21 and v["direct"]["trades"] == 17


def test_actual_slot_changes():
    d = s.read(overlap.LEDGER)["F09"]
    for period in d.values():
        for case in period.values():
            assert sum(row["delta"] for row in case["changes"]) + case["direct"] == case["total"]
            assert all(row["product"] != s.HOG for row in case["changes"])
    q = d["2021"]["stress"]
    assert Counter(v["change"] for v in q["changes"]) == {"missed": 5, "released": 2}
    loss = min(q["changes"], key=lambda row: row["delta"])
    assert (loss["seat_exit"], loss["entry"]) == ("2021-10-14T10:00", "2021-10-14T10:30")
    assert loss["delta"] == -1912656 and loss["seat_net"] == 8280 and q["without_largest"] == -220782


@pytest.mark.parametrize(
    "reason,gap,opening,close,allocated",
    [
        ("stop", 0, -100, -300, -100),
        ("stop", 1, -300, -300, -300),
        ("target", 0, 70, 180, 70),
        ("target", 0, 320, 180, 180),
    ],
)
def test_at_open_or_on_first_candle(reason, gap, opening, close, allocated):
    i = 80
    month = s.source.prior.dates()[1][s.CF][s.DAYS[i]][0]
    sig = N(p=s.CF, i=i, month=month, k="F09", side=1, tick=2500)
    leg = N(
        start=10,
        end=20,
        trace=[[10], [20]],
        carry=[[20, opening, 100]],
        marks=[[0], [close]],
        reason=reason,
        gap=gap,
        costs=[[0, 0, 0, 0, 2500, 2500, 2]],
    )
    priced = N(fee_in=0, fee_out=0, slip_in=0, slip_out=0, net=close)
    o = N(signal=sig, leg=leg, priced=priced, quantity=1, begin=i, end=i + 1, risk=1, cap=100000)
    assert attribution.ticket(o)["change"] == allocated


def test_attribution_and_rolling():
    d = s.read(attribution.OUT)
    q = d["C05"]["2021"]["stress"]
    v = q["metrics"]
    assert v["roll_trades"] == 7
    assert v["switch_net"] == v["switch_open"] + v["pre_switch_net"] == 7040638
    assert v["gap_net"] == 2645000 and v["no_roll"] == 2782928
    assert q["omission"]["worst"] == 7280206 and q["omission"]["positive"] == 38
    assert q["omission"]["without_three"] == 5391740
    assert q["concentration"]["after_two_years"] == 1540644
    assert sum(c["omission"]["attempts"] for k in d.values() for y in k.values() for c in y.values()) == 7911
    data = s.read(windows.RESULT)
    summary = s.read(windows.SUMMARY_WINDOWS)
    assert len(data) == 40 and all(len(v) == 1195 for k in data.values() for v in k["series"].values())
    assert summary == windows.analyze(data)[0]
    assert summary["C05"]["2021"]["stress"]["positive"] == 757
    assert summary["AV"]["2021"]["stress"]["positive"] == 1018
    assert summary["F09"]["2021"]["stress"]["positive"] == 653
    assert summary["P03"]["2021"]["stress"]["positive"] == 823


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
    assert len(observed) == len(baseline) == 34
