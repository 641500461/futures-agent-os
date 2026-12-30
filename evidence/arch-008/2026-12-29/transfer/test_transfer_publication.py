"""Check reported cash, dates, exposure and navigation directly against committed structured data."""

import csv
from collections import Counter
from pathlib import Path
import re
import pytest
from transfer_rules import (
    NAMES,
    HERE,
    TRIPLE,
    TARGET,
    WITH_CU,
    WITHOUT_HOG,
    WINDOWS,
    PP,
    CU,
    HOG,
    CF,
    Y,
    PRODUCTS,
    SPECS,
    BENCH,
    with_copper,
    old,
    read,
)
from transfer_compare import OUTPUT
from transfer_eval import CASH
from transfer_mixed import OUTPUT as MIXED
from transfer_influence import OUTPUT as SHOCKS
from transfer_audit import AUDIT

ROOT = HERE.parents[3]
REPORT = (HERE / "README.md").read_text(encoding="utf-8")
METHOD = (HERE / "METHOD.md").read_text(encoding="utf-8")
DISPLAY = read(OUTPUT)
M = read(CASH)


def amount(n):
    return f"{n / 100:,.2f}"


def record(code):
    section = REPORT.split("## 五个品种各自单跑")[1] if len(SPECS[code].rules) == 1 else REPORT.split("## 豆油改 2R")[0]
    matching = [s for s in section.splitlines() if s.startswith("| ") and f"`{code}`" in s]
    assert len(matching) == 1
    return [v.strip() for v in matching[0].strip("|").split("|")][2:]


def test_reference_rows():
    for name in (BENCH, TARGET, TRIPLE, WITH_CU, WITHOUT_HOG, *WINDOWS[8:11]):
        a = M["2021"]["scores"][name]
        v = a["stress"]
        z = DISPLAY["epoch"]["2021"]["stress"]["books"][name]["window"]["reserved"]
        assert record(name) == [
            amount(a["base"]["net"]),
            amount(v["net"]),
            f"{v['pct']:.2f}%",
            amount(v["dd"]),
            str(v["trades"]),
            f"{v['winrate']:.2f}%",
            f"{v['factor']:.2f}",
            str(z["loss"]),
        ]
        assert v["net"] == v["gross"] - v["fee"] - v["slip"]


def test_single_market_rows():
    for code in DISPLAY["singles"].values():
        v = M["2021"]["scores"][code]["stress"]
        z = M["2023"]["scores"][code]["stress"]
        assert record(code) == [
            amount(v["net"]),
            f"{v['pct']:.2f}%",
            amount(v["dd"]),
            str(v["trades"]),
            f"{v['winrate']:.2f}%",
            f"{v['factor']:.2f}",
            amount(v["after_both"]),
            amount(z["after_both"]),
        ]


def test_scenario_table():
    runs = read(MIXED)
    names = ("四品种原跟踪", "四品种豆油 2R", "三品种去生猪", "五品种加沪铜", "四品种铜替生猪", "生猪降至 0.30%")
    for key, n in zip(names, (BENCH, TARGET, TRIPLE, WITH_CU, WITHOUT_HOG, WINDOWS[8]), strict=True):
        v = M["2021"]["scores"][n]["stress"]
        z = M["2023"]["scores"][n]["stress"]
        r, t = (runs[y]["one_in_ten"]["summary"][n] for y in ("2021", "2023"))
        assert (
            f"| {key} | {amount(v['after_both'])} | {amount(z['net'])} | {amount(z['after_both'])} | {r['positive_tail']} | {t['positive_tail']} | {t['all_positive']} |"
            in REPORT
        )


def test_two_distinct_copper_challenges():
    s = read(SHOCKS)
    lines = REPORT.split("## 沪铜在哪些")[1].split("## 更换入场")[0]
    for k in ("CA", "CDN", "CGH", "CDn", "CFS"):
        n = with_copper(TARGET, k)
        a, b = (s[y]["exclusions"]["stress"][n] for y in ("2021", "2023"))
        tail = s["2021"]["segments"]["stress"][TARGET + ">" + n]["after"]
        assert (
            f"| `{k}` | {amount(a['original'])} | {amount(b['original'])} | {amount(tail)} | {amount(b['both']['delta'])} |"
            in lines
        )


def test_accounting_claims_and_roles():
    m = M["2021"]["scores"][TARGET]["stress"]
    z = read(AUDIT)["2021"]["stress"][TARGET]
    a = z["hog"]
    assert f"{100 * a['total'] / m['net']:.2f}%" in REPORT
    for n in [
        m["gross"],
        m["fee"],
        m["slip"],
        z["tariff"]["net"],
        z["overall"]["extra_tick_net"],
        a["total"],
        a["remaining"],
        z["without"][HOG]["actual"],
        *m["annual"].values(),
    ]:
        assert amount(n) in REPORT
    assert m["flow"] == dict(band=5, budget=13, competing=11, held=127, signals=287, trades=131)
    assert sum(len(SPECS[n].rules) == 1 for n in SPECS) == 29
    assert len(DISPLAY["oil"]) == 4 and len(DISPLAY["parents"]) == 4
    assert DISPLAY["tested"] == 65 and DISPLAY["costs"] == 60 and DISPLAY["passed"] == 0


def test_dated_data_coverage():
    coverage = read(old.PREVIOUS / "collection.json")["coverage"]
    assert set(coverage) == set(PRODUCTS) == {PP, CU, HOG, CF, Y}
    assert "2021-01-04" in METHOD and "2026-12-21" in METHOD and "2023-01-03" in METHOD
    assert sum(m["main_5m"] for m in coverage.values()) == 493845
    with (old.PREVIOUS / "rolls.csv").open(encoding="utf-8-sig") as stream:
        changes = list(csv.DictReader(stream))
    observed = Counter(entry["品种"] for entry in changes)
    assert len(changes) == 152 and all(entry["旧主力"] != entry["新主力"] for entry in changes)
    assert len({(r["品种"], r["交易日"]) for r in changes}) == len(changes)
    assert all(r["品种"] == NAMES[CU] for r in changes if r["交易日"] < "2021-04-08")
    assert observed[NAMES[CU]] == coverage[CU]["skip_roll"] + 3 == 71
    assert sum(r["交易日"] >= "2021-04-08" for r in changes) == sum(m["skip_roll"] for m in coverage.values()) == 149
    for p, v in coverage.items():
        assert (
            f"| {NAMES[p]} | {v['main_5m']:,} | {v['main_bars']:,} | {v['ready']:,} | {observed[NAMES[p]]} |" in METHOD
        )


@pytest.mark.parametrize("path", ["README.md", "METHOD.md", "compare.html"])
def test_clickable_local_evidence(path):
    doc = (HERE / path).read_text(encoding="utf-8")
    pattern = r'href="([^"]+)"' if path.endswith(".html") else r"\]\(([^)]+)\)"
    links = re.findall(pattern, doc.split('<script id="data"')[0])
    assert links
    for link in links:
        if link.startswith(("https://", "#")):
            continue
        target = (HERE / link.split("#")[0]).resolve()
        assert target.is_relative_to(ROOT) and target.is_file(), link


def test_publication_is_research_only():
    for p in [*PRODUCTS, None]:
        folder = HERE / "products" if p else HERE
        result = read(folder / ((p or "overview") + "-result.json"))
        assert result["mode"] == "pure_script" and result["authority"] == "research_only"
        assert not result["promotion"] and not result["schedule_change"]
    for f in ("ROADMAP.md", "HANDOFF.md"):
        # Newer studies prepend sections. Verify this publication by its own directory.
        sections = (ROOT / "docs" / f).read_text(encoding="utf-8").split("\n## ")
        marker = f"../{HERE.relative_to(ROOT).as_posix()}/compare.html"
        (header,) = [s for s in sections if marker in s]
        assert "IN_PROGRESS" in header and "INDEPENDENT_REVIEW_PENDING" in header
        links = re.findall(r"\]\(([^)]+)\)", header)
        assert {Path(s).name for s in links} == {
            "compare.html",
            "report.html",
            "README.md",
            "METHOD.md",
            "verification.json",
        }
        for link in links:
            t = (ROOT / "docs" / link).resolve()
            assert t.is_file() and t.parent == HERE


def test_execution_identity_and_review():
    proof = read(HERE / "verification.json")
    assert proof["task"] == "ARCH-008"
    assert proof["development"]["reviewer"]["status"] == "INDEPENDENT_REVIEW_PENDING"
    assert proof["development"]["subagents"] == 0
    assert proof["weekly"]["through"] == "2026-12-25"
    assert proof["weekly"]["status"] == "VERIFIED"
    assert proof["checks"]["node"]["views"] == len(SPECS) * 4
