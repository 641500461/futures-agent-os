"""Cross-check exported evidence without asking the SDK for another observation."""

from collections import Counter, defaultdict
from datetime import datetime
from functools import lru_cache

import hp_rules as r
from hp_book import PREFIX, build
from hp_select import select
from slow_output import read_rows


@lru_cache
def rows(name):
    return read_rows(r.HERE / (name + ".csv"))


def stress(name, year=2021):
    return [v for v in rows(name) if v.get("restart") == year and v["cost"] == "stress"]


def test_inputs_are_closed_bounded_and_do_not_contain_raw_quotes():
    a = r.read(r.HERE / "collection.json")
    assert len(a["parts"]) == 24 and len(a["inputs"]) == 15
    assert datetime.fromisoformat(r.PLAN["recorded"]) <= datetime.fromisoformat(a["parts"][0]["started"])
    assert all(
        datetime.fromisoformat(u["closed"]) <= datetime.fromisoformat(v["started"])
        for u, v in zip(a["parts"], a["parts"][1:])
    )
    assert a["controls"]["C05"] == 55
    assert [a["coverage"][p]["main_5m"] for p in r.GROUP] == [132558, 98814, 98814]
    assert sum(a["controls"][p] for p in r.GROUP) == 272
    for i in range(24):
        z = r.read(r.HERE / "receipts" / f"{i:02d}.json.gz")
        assert set(z) == {"index", "coverage", "bounds", "series"}
        assert all(set(record) == {"day", "markets"} for record in z["series"])


def test_preselection_never_needs_any_new_partition(monkeypatch):
    import hp_collect as raw

    saved = raw.part
    observed = []

    def part(folder, n):
        if folder == raw.SAVED:
            assert 0 <= n < PREFIX
            observed.append(n)
        return saved(folder, n)

    monkeypatch.setattr(raw, "part", part)
    t = build(prefix=True)
    assert select(t) == r.read(r.HERE / "nominations.json")
    assert observed == list(range(PREFIX))
    assert max(s.i for s in t.signals) < r.FIRST[2025]


def test_original_and_previous_six_candidates_and_overlays_are_identical():
    keep = set(r.OLD) | set(r.MIRROR) | {r.OVERLAY[k] for k in r.MIRROR}

    def groups(records):
        out = defaultdict(list)
        for t in records:
            if t["account"] in keep:
                out[t["account"]].append(t)
        assert set(out) == keep
        return dict(out)

    assert groups(rows("orders")) == groups(read_rows(r.PREV / "orders.csv"))
    original = {v["product"]: v for v in stress("unchanged")}
    assert (original[r.HOG]["trades"], original[r.HOG]["net"]) == (17, 12455720)
    assert (original[r.Y]["trades"], original[r.Y]["net"]) == (24, 695000)


def test_cash_and_pretrade_admission_can_be_reconstructed():
    cash = defaultdict(lambda: r.START)
    trades = Counter()
    for t in rows("orders"):
        name = t["account"]
        key = name, t["restart"], t["cost"]
        assert t["gross"] - t["fee"] - t["slip"] == t["net"]
        assert t["before"] == cash[key] and t["reserve"] <= cash[key]
        assert t["risk"] <= t["cap"] <= min(cash[key], r.START) * r.TIERS[t["product"]] // 1_000_000
        if name != "original":
            assert t["lots"] == 1 and t["product"] == r.PRODUCT[name]
        if t["signal"] in r.TRIAL:
            assert t["start_minute"] % 1440 == 630
            assert t["overnights"] <= r.EXITS[t["product"]]["age"]
            if t["product"] == r.CF:
                assert t["side"] == -1
            if t["product"] == r.PP:
                assert t["side"] == 1
        trades[key] += 1
        cash[key] += t["net"]
    for z in rows("summary"):
        key = z["account"], z["restart"], z["cost"]
        assert (cash[key] - r.START, trades[key]) == (z["net"], z["trades"])
    assert len(rows("orders")) == 19506 and len(rows("summary")) == 558


def test_full_result_refuses_promotion_and_preserves_all_misses():
    h = r.read(r.HERE / "overview-result.json")
    both = r.read(r.HERE / "overlay-checks.json")
    assert h["selected"] == ["CW1", "FN21", "FN22"] and not h["qualified"] and not both["passed"]
    assert (
        set(both["assessments"]) == set(r.SUPPLEMENT) and not h["promotion_eligible"] and not both["promotion_eligible"]
    )
    assert len(rows("screen")) == 51 and not any(v["qualified"] for v in rows("screen"))
    assert len(rows("scenarios")) == 5580 and all(not v["breach"] for v in rows("scenarios") if v["case"] != "reverse")
    assert len(rows("overruns")) == 8 and all(r["case"] == "reverse" for r in rows("overruns"))
    for k in ("FN21", "FN22"):
        z = h["accounts"][k]
        assert z["screened"] and not z["later_failures"] and not z["gate"]["full"]
        assert all(x.endswith(("family", "strong")) for x in z["gate"]["failed"])
        assert z["baseline"]["2021"]["stress"]["positive_years"] == 6


def test_same_entry_decomposition_and_same_month_attribution():
    for z in rows("comparisons"):
        assert z["delta"] == z["net"] - z["prior_net"] == z["gross_change"] - z["cost_change"]
        assert z["delta"] == z["exit_or_new_net"] + z["rescheduled"]
        if z["same_entries"] is not None:
            assert z["same_entries"] + z["queue"] == z["delta"]
    assert len(rows("comparisons")) == 1560
    for v in rows("remove-delivery"):
        assert v["fixed_net"] == v["prior"] - v["contribution"]
        assert v["after"] == v["fixed_net"] + v["released_net"] - v["forfeited_net"]
    assert len(rows("remove-delivery")) == 6106


def test_night_segments_and_natural_dates_are_consistent():
    seq = stress("friday-dates")
    assert len(seq) == 22 and all(v["real_night"] for v in seq)
    for v in rows("friday-dates"):
        assert v["to_night"] + v["first_hour"] + v["late_night"] + v["remaining"] == v["c05_net"] - v["f_net"]
        assert v["f_time"].endswith("14:45") and datetime.fromisoformat(v["f_time"]).weekday() == 4
        assert v["to_night"] == v["tail_gross"] + v["open_gap_gross"] - v["first_cost_delta"] + v["after_open_gross"]
    gaps = stress("friday-gaps")
    assert Counter(q["boundary"] for q in gaps) == {"night_open": 26, "weekend": 17}
    assert all(q["reopened"][:10] != q["exchange_day"] for q in gaps if q["boundary"] == "night_open")


def test_non_uniform_delay_is_never_better_than_a_measured_uniform_delay():
    results = defaultdict(list)
    for v in rows("minute-delay"):
        results[v["account"], v["restart"], v["cost"]].append(v)
    for z in rows("adverse-delay"):
        trials = results[z["account"], z["restart"], z["cost"]]
        assert len(trials) == (5 if z["account"] == "audit-F" else 6)
        assert z["net"] <= min(v["net"] for v in trials) <= z["prior_net"]
        assert z["all_sides_tick"] == z["net"] - 10000 * z["trades"]
    assert len(results) == 18
    a = r.read(r.HERE / "night-pair.json")["2021"]["stress"]
    assert (a["shared"], a["net"], a["queue"], a["outside_year"]) == (39, 644954, 0, 5018)
