from __future__ import annotations

from datetime import date, timedelta
import json
import pytest

import assessment
import inspector
import study
from ledger import replay
from riskbase import POOLS, src
from test_ledger import point, WIN, PP


def series():
    # Made-up monotone fixture on working days, used only for protocol tests.
    out = []
    for i in range(5 * 365):
        dt = date(2021, 1, 1) + timedelta(days=i)
        if dt.weekday() < 5:
            out.append(
                point(dt.isoformat(), result=WIN._replace(gross=9000 + i % 10))._replace(
                    symbol="DCE.pp" + str(dt.year - 2000 + 1) + "05"
                )
            )
    return out


def test_decomposition_distinguishes_slot_substitution():
    first = point(regime=False)
    second = point(code="fade", result=WIN._replace(end=295, gross=7100))
    d = first._replace(events={**first.events, **second.events})
    skip = point("2024-02-21", result=WIN._replace(gross=-2000), regime=False)
    fixed = replay([d, skip])
    raw = replay([d, skip], "unfiltered")
    actual = study.decomposition(fixed, raw)
    assert actual["swapped"] == 1 and actual["avoided_losses"] == 1
    assert actual["effect"] == actual["swapped_effect"] + actual["avoided_effect"] == 2300


def test_unsupported_window_not_accepted(tmp_path, monkeypatch):
    monkeypatch.setattr(study, "HERE", tmp_path)
    with pytest.raises(ValueError, match="UNSUPPORTED_PERIOD"):
        study.run("past")


def test_preflight_rejects_missing_product_or_wrong_length():
    with pytest.raises(ValueError, match="MISSING_PRODUCTS"):
        study.verify_sample("known", {"series": {}})
    assert set(src.PRODUCTS) == set(POOLS)


def test_walk_and_report_round_trip(monkeypatch):
    # Exercise the complete drill down without a provider or model.
    monkeypatch.setattr(assessment, "sample", lambda values, p, w: {"low": 1})
    table = {PP: series()}
    res = study.compute("known", table, paced=False)
    m = res.public()
    assert m == json.loads(json.dumps(m, allow_nan=False))
    assert m["audit"]["paths"] == 45 and m["audit"]["interrupted"] == 0
    prod = m["products"][PP]
    assert prod["all"]["metrics"]["base"]["trades"] == len(table[PP])
    assert not prod["all"]["passed"] and "direction" in prod["all"]["failed"]
    assert prod["walk"]["log"][0]["target"] == "2023H1"
    assert prod["walk"]["log"][0]["choice"] == "gap"
    assert res.changes == inspector.prior_equivalence(table)
    assert len(res.changes) == 4


def test_subset_limits_and_warmup():
    from harvest import subset

    def row(day):
        return [day, "symbol", 225, 1, 0, [7], {"gap": 1}]

    rows = [row("2020-12-31"), *[row(d.date) for d in series()[:22]], row("2026-12-21"), row("2026-12-22")]
    scoped = subset(rows)
    assert len(scoped) == 23 and scoped[0][0] == rows[1][0]
    assert all(v[5:] == [[], {}] for v in scoped[:21])
    assert scoped[21:] == rows[22:-1] and scoped[-1][0] == "2026-12-21"
    assert subset(scoped) == scoped


@pytest.mark.parametrize("day", ["2020-12-31", "2026-12-22"])
def test_compute_does_not_use_outside_history(day):
    with pytest.raises(ValueError, match="OUT_OF_WINDOW"):
        study.compute("known", {PP: [point(day)]}, with_walk=False, paced=False)


def test_source_discrepancy_cannot_cancel_between_products():
    import sourcecheck
    from riskbase import NAMES
    from copy import deepcopy

    details = {f"{k}_{f}": 0 for k in ("m5", "m15", "day") for f in ("prices", "volume", "oi")}
    details.update(
        day_count=1, day_week_checks=1, products=1, m5_count=3, m15_count=1, minutes=15, features=1, brackets=1, fills=1
    )
    data = {d: {p: deepcopy(details) for p in NAMES} for d in sourcecheck.DATES["known"]}
    assert sourcecheck.summarize("known", data)["products"] == 70
    data["2021-02-24"][PP]["m5_prices"] = 1
    with pytest.raises(ValueError, match="CHECK_BAR"):
        sourcecheck.summarize("known", data)
