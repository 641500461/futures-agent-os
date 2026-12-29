"""Reconcile independently published cash, concentration and rolling-start observations."""

from collections import Counter
from csv import DictReader
from itertools import combinations
from math import comb

import pytest

import comp_rules as s
import comp_collect as archive
import comp_eval as ev
import comp_windows as w
import comp_contribution as share
import comp_margins as margins
import comp_effects as effects
import comp_reference as reference
import comp_fragility as fragile
from comp_book import build, operate, view


def records(name):
    with (s.HERE / (name + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        return list(DictReader(f))


@pytest.fixture(scope="module")
def panel():
    return build()


@pytest.fixture(scope="module")
def data():
    return s.read(s.HERE / "overview-result.json")


@pytest.fixture(scope="module")
def estimates():
    return s.read(ev.RESULT)["accounts"]


def test_derived_only_and_controls(panel):
    archive.archive()
    meta = s.read(archive.INDEX)
    assert len(meta["parts"]) == 24
    assert meta["controls"] == {s.CU: 90, s.CF: 121, s.Y: 56}
    assert sum(r["main_5m"] for r in meta["coverage"].values()) == 330186
    for p in s.GROUP:
        assert meta["coverage"][p]["main_empty_5m"] == 0
    assert panel.coverage == s.read(s.HERE / "sources.json")
    for i, z in enumerate(archive.BATCHES):
        part = s.read(archive.part(archive.SAVED, i))
        assert len(part["series"]) == z[1] - z[0]
        for r in part["series"]:
            for p, v in r["markets"].items():
                if p != s.CU and isinstance(v, dict):
                    assert set(v) == {"terms", "events"}
                    assert all(a in (-1, 0, 1) for a in v["terms"].values())
                    assert set(s.afternoon(p, v["terms"])) == v["events"].keys()


@pytest.mark.parametrize("year", s.STARTS)
@pytest.mark.parametrize("cost", s.BOTH)
def test_baseline_cash_hog_and_standalone(panel, year, cost, estimates):
    x = operate(panel, s.PRIMARY, cost, year)
    h = share.booked(x, s.HOG)
    assert len(h) == (17 if year == 2021 else 12)
    base = s.read(share.OUT)[f"{s.PRIMARY}/{year}/{cost}"]
    assert base["main"]["net"] == sum(x.net)
    assert base["products"][s.HOG]["amount"]["net"] == sum(t.priced.net for t in h)
    for p in s.PRODUCTS:
        b = operate(panel, s.PRIMARY, cost, year, exclude=p)
        frozen = sum(t.priced.net for t in x.orders if t.signal.p != p)
        z = base["products"][p]
        assert frozen == z["scenarios"]["exclude_fixed"]["net"]
        assert z["scenarios"]["rescheduled"]["net"] == sum(b.net)
        assert x.cash - b.cash == z["increment"] == z["amount"]["net"] - z["recovered"]
    for n in ("CS", "CM", "FB", "follow"):
        q = operate(panel, n, cost, year)
        assert share.unchanged(x, q)["identical"]
    for p in s.PRODUCTS:
        own = operate(panel, p, cost, year)
        assert all(t.signal.p == p for t in own.orders)
        assert sum(own.net) == estimates[p]["metrics" if year == 2021 else "recent"][cost]["net"]
        assert p == s.PP or all(t.quantity == 1 for t in own.orders)


def test_signal_flow_and_budgeted_loss(panel):
    journal = []
    b = operate(panel, s.PRIMARY, "stress", journal=journal)
    assert Counter(v[-1] for v in journal if v[0].p == s.HOG) == dict(
        held=28, trades=17, budget=12, competing=6, band=1
    )
    assert len(b.orders) == 172 and sum(t.quantity for t in b.orders) == 238
    gaps = [t for t in b.orders if -t.priced.net > t.risk]
    assert len(gaps) == 1 and gaps[0].leg.gap
    assert (gaps[0].signal.p, gaps[0].risk, -gaps[0].priced.net, gaps[0].cap) == (s.CF, 54220, 76720, 500000)
    assert all(t.risk <= t.cap and -t.priced.net <= t.cap for t in b.orders)
    alone = operate(panel, s.HOG, "stress")
    assert len(alone.orders) == 29 and sum(alone.net) == 12219414
    assert len({t.signal.i for t in alone.orders} & {t.signal.i for t in b.orders if t.signal.p == s.HOG}) == 15


def test_hog_positive_shares_are_not_limits(data):
    r = data["evidence"]["pp.normal/2021/stress"]
    v = r["products"][s.HOG]
    assert v["amount"]["net"] == 12455720
    assert v["amount"]["ex3"] == 4740862
    assert v["share"]["net"] == 65.925297 and v["share"]["loss"] == 22.454027
    assert v["share"]["risk"] == 22.145322 and v["share"]["risk_days"] == 46.114072
    assert v["amount"]["dd_contribution"] == 1294590
    assert sum(v["mark"] for v in r["drop"]) == -1719428
    assert {v["begin"]: v["mark"] for v in r["drop"] if v["asset"] == s.HOG} == {
        "2023-04-24": -874058,
        "2023-06-05": -420532,
    }
    assert v["scenarios"]["remove_three"]["net"] == 11178830
    assert v["scenarios"]["lose_only"]["net"] == 3626026
    assert v["scenarios"]["rescheduled"]["dd"] == 1992610
    assert v["increment"] == 9707060 and v["recovered"] == 2748660
    assert r["weak"] == dict(n=6, hog=-1953120, others=900592, net=-1052528, offset=5, positive=1)
    assert r["annual"]["2026"]["hog"] + r["annual"]["2026"]["others"] - r["annual"]["2026"]["rebook"] == -351292


def test_all_products_and_removal_permutations():
    d = s.read(margins.OUT)
    assert d["counts"] == dict(books=640, edges=1600, missed=2262)
    for sub in d["subsets"].values():
        assert len(sub["edges"]) == 80 and len(sub["values"]) == 32
        for key in ("net", "dd"):
            assert sum(r[key]["numerator"] for r in sub["parts"].values()) == 120 * sub["values"][-1][key]
        for z in sub["edges"]:
            assert z["net"] == z["others_change"] + z["standalone_in_combination"]
    part = d["subsets"]["pp.normal/2021/stress"]["parts"][s.HOG]
    assert part["net"]["positive"] == 16 and part["dd"]["negative"] == 6
    for name, z in d["missed"].items():
        population = 17 if name.endswith("2021") else 12
        assert len(z["rows"]) == sum(comb(population, k) for k in (1, 2, 3))
        singles = [r["dates"] for r in z["rows"] if r["missing"] == 1]
        assert {tuple(v["dates"].split("+")) for v in z["rows"]} == {
            q for n in (1, 2, 3) for q in combinations(singles, n)
        }
    stress = d["missed"]["pp.normal/2021"]["summary"]["3"]
    assert stress["worst"]["net"] == 11681944 and stress["largest_dd"]["dd"] == 3403348


def test_unique_paths_and_screen(estimates):
    z = s.read(ev.CASH)
    assert len(estimates) == 46 and len(ev.POOL) == 27
    assert sum(v["totals"]["previous"] for v in z.values()) == 400
    assert sum(v["totals"]["books"] for v in z.values()) == 1840
    assert sum(v["totals"]["fills"] for v in z.values()) == 253006
    assert (
        len({tuple(tuple(z[str(y)]["daily"][n][c]["net"]) for y in s.STARTS for c in s.BOTH) for n in estimates}) == 38
    )
    assert sum(r["gate"]["cost_and_tail"] for r in estimates.values()) == 28
    assert not any(r["gate"]["full"] for r in estimates.values())
    assert not any(estimates[n]["gate"]["improved"] for n in ev.POOL)
    assert sum(estimates[n]["gate"]["retained"] for n in ev.POOL) == 20
    assert sum(estimates[n]["gate"]["unchanged"] for n in ev.POOL) == 19
    assert s.read(reference.REF)["counts"] == dict(ledgers=276, dates=332166, trades=37575, what_if=552)
    assert min(v["corrected"] for v in estimates[s.PRIMARY]["bounds"]["stress"]) == -3011868


@pytest.mark.parametrize("code", ["FR", "FB", "FN", "FT", "FP", "YR", "YB", "YN", "YP", "YT2"])
def test_admissions_preserve_priority(panel, code):
    agenda = view(panel, code).agenda("pool")
    assert all(list(row) == sorted(row, key=lambda s: s.order()) for row in agenda.values())
    assert all(v.cut == 810 for row in agenda.values() for v in row if v.k == code)
    for c in ("stress", "combined", "supp_delay"):
        b = operate(panel, code, c)
        for t in b.orders:
            if t.signal.k != code:
                continue
            assert t.quantity == 1 and s.admissible(code, t.risk)
            assert t.leg.start % 1440 == (825 if c == "stress" else 840)
            assert s.LATE[code][2] or t.begin == t.end
            assert t.leg.start > t.leg.start // 1440 * 1440 + t.signal.cut


def test_affected_entries_are_isolated():
    d = s.read(effects.OUT)
    for year, z in d["details"].items():
        for prefix in (s.PRIMARY, s.ANCHOR):
            for case in ("plus5_stress", "plus10_stress"):
                info = z["copper"][prefix + "/" + case]
                (v,) = [r for r in info["changed"] if r["alone"]]
                assert v["date"] == "2024-07-17" and v["other"] == 0 and v["alone"] == info["delta"]
                assert info["same_hog"]
        for row in z["late"]:
            assert row["gross"] - row["paid"] == row["net"] == row["total"] - row["seat_effect"]
            assert int(year) == row["year"]
    r = {v["account"]: v for v in d["details"]["2021"]["late"] if v["cost"] == "stress"}
    assert (r["FN"]["net"], r["FN"]["seat_effect"]) == (-191440, 487196)
    assert r["follow"]["paid"] == 1080160 and r["follow"]["gross"] == 79500
    assert d["windows"]["2021"]["plus10_stress"]["negative"] == 44 and not d["gate"]["full"]


def test_no_hog_and_adverse_omission_windows():
    rows = records("missed-windows")
    windows = s.read(w.OUT)
    u = s.read(fragile.OUT)
    assert len(rows) == 2390 and len(windows) == 27 and len(windows[s.PRIMARY]["counts"]) == 1195
    for n in (s.PRIMARY, s.ANCHOR):
        panel = [r for r in rows if r["account"] == n]
        loss = [r for r in panel if int(r["after"]) < 0 <= int(r["baseline"])]
        assert Counter(r["missed_entry"] for r in loss) == u[n]["harmed"]
        assert [max(r["start"] for r in loss), min(r["end"] for r in loss)] == u[n]["common"]
        assert len([r for r in panel if int(r["hog_positions"]) == 0]) == 190
    assert u[s.PRIMARY]["harmed"] == {"2023-04-24": 93, "2022-03-07": 3}
    assert u[s.PRIMARY]["absent_min"] == 561782 and u[s.PRIMARY]["worst"]["after"] == -1824558
    assert windows[s.PRIMARY]["periods"]["2021"]["omit_best_hog"]["disjoint"] == 1
    assert windows[s.PRIMARY]["periods"]["2021"]["stress"]["minimum"] == 13528


def test_picks_use_prior_years_only():
    v = s.read(reference.WALK)
    assert v["out"]["roll"]["picks"] == {"2023": "FN", "2024": "FB", "2025": "pp.normal", "2026": "pp.normal"}
    for y, group in v["training"].items():
        assert reference.ranking(group) == v["ranking"][y]
        for n in group.values():
            for case in s.BOTH:
                assert max(n[case]["annual"]) == str(int(y) - 1)
    assert v["out"]["roll"]["cases"]["stress"]["net"] == 13867546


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
