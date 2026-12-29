"""Cross-check fixed tariff, day-trade sensitivity and economic interpretation in the new report."""

from collections import Counter

from next_rules import HERE, CF, PP, CU, CORE, BY_PRODUCT, BOTH, read
from next_fees import OUT, discount, driver
from next_compare import OUT as COMPARISON
from next_increment import OUT as PAIRED
from next_eval import SUMMARY


def test_primary_charges_unchanged():
    plan = {"marks": [[0]], "costs": [[430, 430, 430, 430, 2500, 2500, 2]]}
    assert discount(plan)["costs"] == [[430, 0, 430, 0, 2500, 2500, 2]]
    assert plan["costs"][0][3] == 430
    overnight = dict(plan, marks=[[0], [0]])
    assert discount(overnight) is overnight
    assert discount("band") == "band"


def test_measured_quote_and_ledger():
    findings = read(OUT)
    for k in (*BY_PRODUCT[CF], CORE[CF]):
        r = findings[k]
        for label, q in r["ordinary"].items():
            assert q["driver"] == driver(q["base"], q["stress"])
            for c in BOTH:
                m = q[c]
                cost = 430 * (1 if c == "base" else 2)
                assert m["fee"] == 2 * cost * m["trades"]
                low = r["discount"][label][c]
                assert low["fee"] == cost * (2 * low["trades"] - low["today"])
                if k != CORE[CF]:
                    assert m["today"] == m["trades"]
                    assert low["net"] - m["net"] == cost * m["today"]
    assert findings["CF2"]["discount"]["full"]["stress"]["net"] == 6220
    assert findings["CF2"]["discount"]["full"]["stress"]["ex1"] == -170420
    assert all(r["failures"] for k, r in findings.items() if k in BY_PRODUCT[CF])


def test_all_controls_and_signs():
    comparison = read(COMPARISON)
    report = read(SUMMARY)
    assert report["selected"] == report["qualified"] == comparison["passed"] == []
    results = report["accounts"]
    counts = Counter(
        q["product"] for q in results.values() if q["kind"] == "new" and q["baseline"]["2021"]["stress"]["net"] > 0
    )
    assert counts == {CU: 8, PP: 3}
    f = read(OUT)
    for k in BY_PRODUCT[CF]:
        p = comparison["details"][k]["2021"]["stress"]
        assert p["effect"]["indirect"] == 0 and p["effect"]["same"] == 80
        assert p["diff"]["delta"] == p["shadow"]["net"] < 0
        assert p["before"]["net"] == f["FL"]["ordinary"]["full"]["stress"]["net"]
    state = read(PAIRED)
    w = state["PP4"]["by"]["2021"]["stress"]["windows"]
    assert (w["better"], w["both"], w["worse"]) == (285, 0, 910)
    assert state["CU3"]["by"]["2021"]["stress"]["months"]["hurt"] == 0


def test_2024_drives_reopening_audit():
    report = read(HERE / "copper.json")["stress"]
    assert report["buckets"]["range_inside"]["net"] == -310984
    z = read(HERE / "attribution.json.gz")["C05"]["2021"]["stress"]
    q = z["concentration"]["annual"]["2024"]
    assert q["gap_net"] == -645000 and q["net"] == -639118
    assert q["remove_all_gaps"] == 5882
    assert q["trades"] == 6
