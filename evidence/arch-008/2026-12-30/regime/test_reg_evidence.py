"""Cross-check the economics, sample hierarchy, collateral, duplicate paths and fixed boundaries."""

from collections import Counter, defaultdict
from datetime import datetime
import pytest
import reg_rules as r
import reg_collect as archive
import reg_select as selection
import reg_book as accounts
import reg_eval as trial
import reg_states as cu
import reg_scale as pp
import reg_family as broad
import reg_sensitivity as stress
from reg_output import read_rows
from comp_contribution import booked, identity
from quality_book import operate as prior


def csv(name):
    return read_rows(r.HERE / (name + ".csv"))


@pytest.fixture(scope="module")
def panel():
    return accounts.build()


@pytest.fixture(scope="module")
def agendas(panel):
    return accounts.schedule(panel)


@pytest.fixture(scope="module")
def report():
    return r.read(trial.SUMMARY)


@pytest.fixture(scope="module")
def reference():
    return r.read(trial.CASH)


def test_data_coverage_and_history():
    counts = archive.archive()
    assert len(r.DAYS) == 1446 and r.DAYS[0] == "2021-01-04" and r.DAYS[-1] == "2026-12-21"
    assert not r.PLAN["change_weekly"] and not r.PLAN["order_authority"]
    assert r.PLAN["inputs"]["seconds"] == [300, 86400]
    for p in r.GROUP:
        row = counts[p]
        assert row["main_days"] == 1446
        assert row["main_5m"] == 3 * row["main_bars"] == (132558 if p == r.CU else 98814)
        assert row["main_empty_5m"] == row["main_empty"] == 0
        assert row["ready"] + row["skip_roll"] + row["skip_end"] + row["skip_warm"] == 1446
        assert row["skip_warm"] == 62 and row["skip_end"] == 6
    assert counts[r.PP]["later_empty_5m"] == 408
    assert counts[r.CU]["C05"] == 55
    assert sum(counts[p]["control"] for p in r.GROUP) == 272
    docs = r.read(archive.INDEX)["parts"]
    assert len(docs) == 24 and docs[15]["closed"] < docs[16]["started"]
    assert all(datetime.fromisoformat(v["started"]) < datetime.fromisoformat(v["closed"]) for v in docs)
    assert datetime.fromisoformat(r.PLAN["recorded"]) < datetime.fromisoformat(docs[0]["started"])


def test_nominations_and_windows_are_separate(report):
    sealed = r.read(selection.SEAL)
    assert sealed == selection.select(accounts.build(prefix=True))
    assert sealed["names"] == report["selected"] == ["PL2"]
    assert len(sealed["rules"]) == 40 and len(sealed["lot_controls"]) == 24
    assert sealed["failure_counts"]["discovery_sample"] == 37
    assert report["qualified"] == [] and not report["promotion_eligible"]
    for code in accounts.TRIAL:
        row = report["accounts"][code]
        assert row["screened"] == (not row["early_failures"])
        assert row["later_failures"] and not row["gate"]["full"]
    assert report["accounts"]["PL2"]["baseline"]["2025"]["stress"]["counts"]["2025"] == 1
    assert report["accounts"]["PL2"]["baseline"]["2025"]["stress"]["annual"]["2025"] == -24900


def test_reference_accounts_all_reconciled(panel, agendas, reference):
    old = r.read(r.PREV / "accounts.json.gz")["accounts"]
    for y, label in trial.PERIOD.items():
        shown = reference["proof"][str(y)]
        assert shown["controls"] == len(accounts.ORIGINALS) * 20
        assert shown["accounts"] == 97 * 20 and shown["replicas"] == 97 * 3
        for k in accounts.ORIGINALS:
            assert reference["accounts"][k][label] == old[k][label]
        for c in r.BOTH:
            u = accounts.run(agendas, "original", c, y, check=True)
            v = prior(panel.original, accounts.ORIGINAL, c, y)
            assert u.net == v.net and u.orders == v.orders
            rows = booked(u, r.HOG)
            assert list(map(identity, rows)) == list(map(identity, booked(v, r.HOG)))
            if c == "stress" and y == 2021:
                assert len(rows) == 17 and sum(o.priced.net for o in rows) == 12455720
                assert len(u.orders) == 172 and sum(o.quantity for o in u.orders) == 238
                assert sum(u.net) == 18893688


def test_copper_attribution_matches_original_fills(panel, agendas):
    states = r.read(cu.OUT)
    assert len(panel.copper) == 1310
    for axis, labels in accounts.STATES.items():
        for k in accounts.COPPER:
            assert sorted(s.i for group in labels for s in panel.groups[k + "-" + group]) == [
                s.i for s in panel.groups[k]
            ]
            for y in trial.PERIOD:
                for c in (*r.BOTH, *accounts.LAG):
                    rows = states[str(y)][c]
                    head = "c05" if k == "C05" else "friday"
                    order = accounts.run(agendas, k, c, y)
                    for rank, key in enumerate(labels, -1):
                        group = rows[key]
                        actual = [o for o in order.orders if panel.copper[o.signal.i][axis] == rank]
                        assert group[head]["net"] == sum(o.priced.net for o in actual)
                        assert group[head]["trades"] == len(actual)
                        assert group["delta"] == group["same_entry"] + group["released_net"] - group["lost_net"]
                    assert sum(rows[key]["proposals"] for key in labels) == rows["all"]["proposals"]
    v = states["2021"]["stress"]
    assert [v[x]["delta"] for x in ("low", "mid", "high")] == [-2004270, 1511202, 423446]
    assert v["all"]["same_entry"] == 230082 and v["all"]["released_net"] == -299704
    assert v["all"]["delta"] == -69622 and v["all"]["released"] == 3 and v["all"]["lost"] == 0
    assert all(row["all"]["friday"]["dd"] < row["all"]["c05"]["dd"] for row in states["2021"].values())
    assert all(row["expand"]["delta"] > 0 for row in states["2021"].values())
    assert states["2021"]["plus10_stress"]["high"]["delta"] < 0
    assert v["mid"]["delta"] - v["mid"]["friday"]["yearly"]["2025"] + v["mid"]["c05"]["yearly"]["2025"] == -264974


def test_filter_acts_on_shared_clock_without_new_cash(panel):
    veto = csv("cotton-filters")
    chosen = [x for x in veto if x["restart"] == 2021 and x["cost"] == "stress" and x["rule"] == "CS1V"]
    assert len(chosen) == 1 and chosen[0]["delta"] == 1100
    for x in veto:
        assert x["delta"] == x["direct"] + x["other"]
        assert x["direct"] == x["avoided_loss"] - x["missed_profit"]
    for key in accounts.COTTON:
        assert {s.i for s in panel.groups[key + "V"]} == {s.i for s in panel.groups[key]} - panel.vetoed[key + "V"]
    data = r.read(stress.RESULT)["cotton"]["stress"]
    assert data == dict(arms=32, schedules=13, different=23, profitable=15, distinct_positive=10)


def test_no_invalid_or_fractional_exits(panel):
    counts = Counter()
    for k in accounts.TRIAL:
        for s in panel.groups[k]:
            paths = panel.paths[s.key]
            for case, u in paths.items():
                if isinstance(u, str):
                    assert u in ("band", "empty")
                    continue
                if k.endswith("X"):
                    before = panel.paths[s.i, s.p, k[:-1]][case]
                    assert before["start"] == u["start"] <= u["end"] <= before["end"]
                    if u["reason"] == "invalid":
                        assert len(u["marks"]) > 1 and u["through"] > r.DAYS[s.i]
                        if case == "base":
                            assert u["end"] == u["carry"][-1][0]
                        counts["invalid"] += 1
                elif k in accounts.LONGS:
                    alt = panel.first_lot[s.key][case]
                    assert u["start"] == alt["start"] <= alt["end"] <= u["end"]
                    assert u["marks"][: len(alt["marks"]) - 1] == alt["marks"][:-1]
                    if case == "base":
                        distance = panel.terms[s.key].distance
                        assert alt["reward"] == distance and u["reward"] == 2 * distance
                    counts["matched"] += 1
    assert min(counts["invalid"], counts["matched"]) > 0


def test_legs_sum_to_aggregate_and_no_duplicate_reinvestment():
    totals = csv("pp-sizing")
    fills = csv("pp-fills")
    tickets = defaultdict(list)
    for v in fills:
        tickets[v["account"], v["method"], v["cost"], v["date"]].append(v)
        assert v["order_risk"] <= v["order_cap"] <= 150000
        assert v["order_cap"] == min(v["cash_before"], r.START) * 1500 // 1_000_000
        assert v["net"] == v["gross"] - v["fee_in"] - v["fee_out"] - v["slip_in"] - v["slip_out"]
        assert v["slip_in"] == v["slip_out"] == 500 * ((2 if v["cost"] == "stress" else 1) + v["lot"] - 1)
    summaries = defaultdict(Counter)
    for (account, method, c, day), group in tickets.items():
        assert len(group) == group[0]["quantity"] in (1, 2)
        assert len(set(v["open"] for v in group)) == 1
        if len(group) > 1:
            assert group[0]["close"] <= group[1]["close"]
            assert group[0]["rule"] in accounts.LONGS
        summaries[account, method, c].update(lots=len(group), trades=1, net=sum(x["net"] for x in group))
    assert len(totals) == 3840 and r.read(pp.OUT)["proof"] == 960
    assert not any(x["scale_out_supported"] for x in r.read(pp.VERDICT).values())
    for row in totals:
        if row["restart"] == 2021 and row["cost"] in r.BOTH:
            assert all(row[k] == n for k, n in summaries[row["account"], row["method"], row["cost"]].items())
    key = [q for q in totals if q["restart"] == 2021 and q["cost"] == "stress" and q["account"] == "PL2"]
    assert [q["net"] for q in key] == [350300, 377500, 339000, 228100]
    assert key[2]["two_lots"] == 17 and key[2]["different_closes"] == 9 and key[2]["separate_days"] == 7


def test_budget_gap_does_not_relax_cap(panel):
    import reg_gap as gap

    event = next(s for s in panel.groups["PL1"] if r.DAYS[s.i] == "2025-04-02")
    assert gap.buffer(event, 0) == event
    for s in panel.groups["AV"]:
        assert gap.buffer(s, 200) is s
    assert [gap.buffer(event, v).risk - event.risk for v in gap.BPS] == [0, 37000, 74000]
    rows = [
        v
        for v in csv("pp-gap-event")
        if v["account"] == "PL1" and v["method"] == "split" and v["restart"] == 2021 and v["cost"] == "stress"
    ]
    assert [v["lots"] for v in rows] == [2, 2, 1]
    assert [v["net"] for v in rows] == [-155800, -155800, -77400]
    assert rows[0]["risk"] == 42800 and rows[0]["cap"] == 149834 and rows[0]["excess"] == 5966
    assert r.read(gap.OUT)["over_budget_contract_dates"] == [["DCE.pp2505", "2025-04-02", "2025-04-07"]]
    assert len(csv("pp-gap")) == 1296


def test_all_root_interactions_are_diagnostic_only(panel):
    families = r.read(broad.PANEL)
    assert len(families) == 16
    assert not any(v["nominated"] for v in families.values())
    for p, suffix in ((r.CF, ""), (r.CF, "V"), (r.PP, "")):
        proposed, lookup = broad.pool(panel, p, suffix)
        assert len({s.i for s in proposed}) == len(proposed) == len(lookup)
        assert all(s.k in lookup[s.i] for s in proposed)
    m = families["PP.unit+AV"]["baseline"]["2021"]["stress"]
    assert m["trades"] == 157 and m["net"] == 1772200 and m["dd"] == 382700
    assert m["annual"]["2023"] < 0 and m["annual"]["2025"] < 0
    assert len(csv("pp-holding")) == 576
    for row in csv("pp-holding"):
        assert row["net_change"] == row["fixed_change"] + row["rebooking"]
        assert row["net"] == row["gross"] - row["fee"] - row["slip"]
