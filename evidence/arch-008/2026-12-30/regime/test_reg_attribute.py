"""Cross-verify post-screen explanations without inferring new signals or trading permissions."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta

import reg_rules as r
from reg_attribute import split_hold
from slow_output import read_rows


def rows(label):
    return read_rows(r.HERE / (label + ".csv"))


def test_first_open_is_not_the_whole_weekend_or_the_whole_return():
    def minute(text):
        return (datetime.fromisoformat(text) - datetime(1970, 1, 1)) // timedelta(minutes=1)

    friday = dict(
        start=1, end=minute("2025-12-12T14:45"), marks=[[300], [240]], reason="calendar", through="2025-12-12"
    )
    # Friday 14:45 vs later same-date exit. No opening gap can be extracted.
    prior = dict(start=1, end=minute("2025-12-12T14:55"), marks=[[300], [220]])
    same = split_hold(prior, friday)
    assert (same["friday_tail"], same["next_open"], same["later_move"], same["opened"]) == (20, 0, 0, "")
    for opened, is_evening in [("2025-12-12T21:00", 1), ("2025-12-15T09:00", 0)]:
        prior.update(
            end=minute("2025-12-15T10:00"), marks=[[300], [220], [145]], carry=[[1, 0, 0], [minute(opened), -55, 500]]
        )
        split = split_hold(prior, friday)
        assert (split["friday_tail"], split["next_open"], split["later_move"]) == (20, 55, -200)
        assert (split["same_evening"], split["opened"]) == (is_evening, opened)


def test_friday_effect_and_all_nine_cells_are_additive():
    data = rows("friday-groups")
    details = rows("friday-dates")
    assert len(data) == 96 and len(details) == 236
    for u in data:
        if u["level"] != "all" or u["expansion"] != "all":
            continue

        def fits(v):
            return u["cost"] == v["cost"] and u["restart"] == v["restart"]

        cells = [v for v in data if fits(v) and "all" not in (v["level"], v["expansion"])]
        points = [v for v in details if fits(v)]
        assert len(cells) == 9 and len(points) == u["signals"] == sum(x["signals"] for x in cells)
        for field in (
            "c05_net",
            "friday_net",
            "friday_tail",
            "next_open",
            "later_move",
            "friction",
            "extra_net",
            "removed_net",
            "delta",
        ):
            assert sum(x[field] for x in cells) == sum(x[field] for x in points) == u[field]
        assert all(v["opened"] == v["cutoff"] + "T21:00" for v in points if v["kind"] == "earlier")
        if u["restart"] == 2021 and u["cost"] == "stress":
            assert u["same_evening"] == u["earlier"] == 22
            assert [u[k] for k in ("friday_tail", "next_open", "later_move", "friction", "extra_net", "delta")] == [
                155000,
                -875000,
                990000,
                -39918,
                -299704,
                -69622,
            ]


def test_delivery_contributions_and_comparisons_with_zero_fill_contracts():
    parts = defaultdict(dict)
    for v in rows("deliveries"):
        key = v["rule"], v["kind"], v["restart"], v["cost"]
        group = parts[key]
        assert v["contract"] not in group
        group[v["contract"]] = v["delta"]
        assert v["delta"] == v["new_net"] - v["old_net"]
    for s in rows("delivery-summary"):
        k, h, y, c = s["rule"], s["kind"], s["restart"], s["cost"]
        d = parts[k, h, y, c]
        assert len(d) == s["contracts"] and sum(d.values()) == s["net"]
        if h == "difference":
            before, after = (parts[s[t], "account", y, c] for t in ("before", "after"))
            assert set(d) == set(before) | set(after)
            assert all(x == after.get(z, 0) - before.get(z, 0) for z, x in d.items())
        assert s["less_best"] == min([s["net"], *(s["net"] - v for v in d.values())])
        assert s["less_worst"] == max([s["net"], *(s["net"] - v for v in d.values())])
        if (k, h, y, c) == ("PL2", "difference", 2021, "stress"):
            assert (s["best"], s["largest_gain"], s["less_best"]) == ("DCE.pp2701", 320200, 3500)


def test_monthly_breakdown_reconciles_each_year_and_all_original_months():
    compared = defaultdict(Counter)
    for m in rows("paired-months"):
        assert m["months"] == m["improved"] + m["worse"] + m["same"]
        assert m["change"] == m["net"] - m["prior_net"]
        assert m["initial"] != "zero" or m["prior_net"] == 0
        compared[m["before"], m["after"], str(m["restart"]), m["cost"]].update(
            {k: m[k] for k in ("months", "prior_net", "net", "losses_after")}
        )
    saved = r.read(r.HERE / "overview-result.json")["accounts"]
    assert len(compared) == 41 * 6
    for (old, new, y, c), v in compared.items():
        assert v["months"] == (2027 - int(y)) * 12
        assert v["prior_net"] == saved[old]["baseline"][y][c]["net"]
        assert v["net"] == saved[new]["baseline"][y][c]["net"]
    assert compared["AV", "AV+PL2", "2021", "stress"]["losses_after"] == 14
