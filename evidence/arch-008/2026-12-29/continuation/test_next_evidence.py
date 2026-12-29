"""Audit the numerical claims and chronology on the local archive only."""

from collections import Counter
import csv

import pytest

import next_rules as s
import next_collect as archive
import next_eval as ev
import next_book as books
import next_select as selection
import next_windows as windows
import next_placement as supplement
import next_overlap as overlap
import next_audit as attribution
import next_output as output
import next_regime as regimes
import next_compare as compare
import next_increment as inc


@pytest.fixture(scope="module")
def reports():
    return s.read(ev.SUMMARY)["accounts"]


@pytest.fixture(scope="module")
def panel():
    return books.build()


@pytest.fixture(scope="module")
def views(panel):
    return ev.schedule(panel)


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
    assert m["through"] == "2024-12-31" and set(m["rules"]) == set(s.SPECS)
    assert m["names"] == sorted(k for k, z in m["rules"].items() if not z["failed"])
    assert all(
        not set(q["discovery"]["annual"]) - {"2021", "2022", "2023"} and set(q["check"]["annual"]) == {"2024"}
        for q in m["rules"].values()
    )


def test_origin_and_clocks(panel, views):
    assert len(panel.groups["C05"]) == len(panel.regimes) - sum(not z["c05"] for z in panel.regimes.values()) == 55
    assert sum(len(panel.groups[k]) for k in s.CORE.values()) == len(panel.legacy) == 377
    assert all(e.k != "C05" and e.k not in s.SPECS for e in views[ev.POOL, False].slots)
    for k in s.SPECS:
        p = s.SPECS[k]["p"]
        for v in panel.groups[k]:
            assert v.p == p and v.cut == s.SLOTS[s.SPECS[k]["slot"]][0]
            if p == s.CU:
                key = (v.i, p, "C05")
                assert panel.regimes[v.i]["c05"] == v.side
                assert panel.terms[v.key] == panel.terms[key]
                if k in ("CU1", "CU2", "CU3"):
                    assert panel.paths[v.key] == panel.paths[key]
            elif p == s.CF:
                assert v.cut > 600
            else:
                assert v.side == 1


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
    assert len(reports) == 29
    assert not any(s.PLAN[k] for k in ("change_weekly", "promotion_eligible", "order_authority"))
    for k, a in reports.items():
        assert a["qualified"] == (a["screened"] and a["gate"]["full"] and not a["late_failures"])
    for p in s.GROUP:
        assert (
            output.chosen(reports, p)
            == sorted(
                s.BY_PRODUCT[p],
                key=lambda k: (not reports[k]["screened"], -reports[k]["baseline"]["2021"]["stress"]["net"], k),
            )[0]
        )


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


def test_placement_filter_enforces_unchanged_hog():
    plan = s.read(supplement.OUT)
    changes = s.read(overlap.LEDGER)
    assert plan["eligible"] == s.read(selection.SEAL)["names"] == sorted(changes)
    assert not plan["promotion_eligible"]
    for k, series in plan["details"].items():
        stable = all(q["hog"]["identical"] for a in series.values() for q in a.values())
        assert plan["conclusions"][k]["checks"]["hog"] == stable
        assert stable or k not in plan["passed"]
        for y, by in changes[k].items():
            for c, d in by.items():
                m = series[y][c]
                assert d["total"] == m["delta"]["delta"] == d["direct"] + sum(e["delta"] for e in d["changes"])
                assert m["hog"]["identical"] == all(e["product"] != s.HOG for e in d["changes"])


def test_product_accounting(reports):
    doc = s.read(compare.OUT)
    assert set(doc["details"]) == set(s.SPECS)
    assert set(doc["passed"]) <= set(s.read(ev.SUMMARY)["qualified"])
    for k, series in doc["details"].items():
        for y, items in series.items():
            for c, d in items.items():
                x = d["diff"]
                assert x["delta"] == sum(x["annual"].values()) == d["after"]["net"] - d["before"]["net"]
                effects = d["effect"]
                assert x["delta"] == sum(e["delta"] for e in effects["changes"]) == sum(effects["amounts"].values())
                if c in s.BOTH:
                    assert d["standalone"]["net"] == reports[k]["baseline"][y][c]["net"]
                    assert d["before"]["net"] == reports[d["ref"]]["baseline"][y][c]["net"]
                    if int(y) in s.STARTS:
                        assert bool(d["paired"]) == (x["delta"] > 0)
                if d["replacement"]:
                    assert d["ref"] == "C05" and d["standalone"] == d["after"] and not d["available"]
                else:
                    assert sum(d["available"].values()) == d["standalone"]["flow"].get("signals", 0)
                    assert d["shadow"]["flow"].get("signals", 0) == d["available"].get("free", 0)
                    assert x["delta"] == effects["indirect"] + effects["amounts"].get("direct", 0)


def test_copper_separates_exit_and_rescheduling(reports):
    v = s.read(regimes.OUT)
    gaps = csvdata("copper-gaps")
    assert len(set(x["date"] for x in gaps)) == len(gaps)
    for c, u in v.items():
        buckets = u["buckets"]
        full = buckets["all"]
        m = reports["C05"]["baseline"]["2021"][c]
        assert full["net"] == m["net"] == buckets["directional"]["net"] + buckets["range"]["net"]
        assert full["gap_net"] == sum(int(x["change"]) for x in gaps)
        assert full["double_adverse"] == m["net"] + sum(min(0, int(x["change"])) for x in gaps)
        for k, w in u["fixed"].items():
            assert w["booked"] == reports[k]["baseline"]["2021"][c]["net"] == w["fixed"] + w["reentry"]
            assert w["fixed"] == m["net"] + w["gains"] + w["losses"]
            if k in ("CU4", "CU5", "CU6", "CU7", "CU8"):
                assert w["trades"] == m["trades"]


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
    assert sum(c["omission"]["attempts"] for k in d.values() for y in k.values() for c in y.values()) == sum(
        z["metrics"]["trades"] for r in d.values() for y in r.values() for z in y.values()
    )
    data = s.read(windows.RESULT)
    summary = s.read(windows.SUMMARY_WINDOWS)
    assert len(data) == 29 and all(len(v) == 1195 for k in data.values() for v in k["series"].values())
    assert summary == windows.analyze(data)[0]
    assert summary["C05"]["2021"]["stress"]["positive"] == 757
    assert summary["AV"]["2021"]["stress"]["positive"] == 1018


def test_independent_windows_are_paired_against_the_correct_control():
    totals = s.read(inc.OUT)
    detailed = s.read(windows.RESULT)
    pairs = s.read(compare.OUT)["details"]
    for k, u in totals.items():
        assert u["ref"] == s.PLAN["anchors"][s.SPECS[k]["p"]]
        origin = detailed[u["ref"]]["ledger"]
        book = u["combined"] or detailed[k]["ledger"]
        for y, test in u["by"].items():
            i = s.FIRST[int(y)]
            for c, entry in test.items():
                assert entry["windows"] == inc.paired(origin[c][i:], book[c][i:])
                assert entry["months"]["delta"] == pairs[k][y][c]["diff"]["delta"]
                assert sum(d[2] for d in entry["monthly"]) == entry["months"]["delta"]
                assert sum(d[2] for d in entry["monthly"] if d[1] < 0) == entry["months"]["on_losses"]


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
    assert len(observed) == len(baseline) == 38
