"""Compare human-readable evidence to the independently reconciled report payloads."""

from functools import lru_cache
from pathlib import Path
import re

import pytest
from quality_rules import HERE, PRIMARY, PRODUCTS, NAMES, REFERENCE, read

ROOT = HERE.parents[3]


@lru_cache(maxsize=1)
def pages():
    return read(HERE / "overview-result.json")


def table(prefix):
    lines = (HERE / "README.md").read_text(encoding="utf-8").splitlines()
    i = next(i for i, s in enumerate(lines) if s.startswith("| " + prefix + " |"))
    rows = []
    for line in lines[i + 2 :]:
        if not line.startswith("|"):
            break
        rows.append([a.strip() for a in line[1:-1].split("|")])
    return rows


def period(n, y=2021):
    return pages()["accounts"][n]["periods"][str(y) + "_stress"]


def amount(v):
    return f"{v / 100:,.2f}"


def test_compare_table():
    names = [REFERENCE, PRIMARY, "pp.local", "pp.trend", "single.normal", "opposite.normal", "shared.normal"]
    for row, n in zip(table("方案 | 完整开平"), names, strict=True):
        z = period(n)
        v = period(n, 2023)
        assert row[1:] == [
            str(z["trades"]),
            str(z["lots"]),
            amount(z["net"]),
            amount(z["dd"]),
            f"{z['factor']:.3f}",
            amount(v["net"]),
            f"{v['factor']:.3f}",
        ]


def test_annual_cash_and_quantity_table():
    current = period(PRIMARY)
    control = period(REFERENCE)
    for row, y in zip(table("年度"), sorted(current["annual"]), strict=True):
        assert row[0].startswith(y)
        assert row[1:5] == [
            str(current["counts"][y]),
            str(current["by_year"][y]),
            amount(control["annual"][y]),
            amount(current["annual"][y]),
        ]
        assert int(row[5].replace("−", "-").replace(",", "")) * 100 == current["annual"][y] - control["annual"][y]


def test_contract_and_allocation_table():
    assert sum(len(v["rolls"]) for v in pages()["products"].values()) == 152
    for p, row in zip(PRODUCTS, table("品种"), strict=True):
        individual = read(HERE / "products" / (p + "-result.json"))["accounts"][p + ".normal"]["periods"]["2021_stress"]
        x = period(PRIMARY)["products"][p]
        assert row == [
            NAMES[p],
            str(x["n"]),
            str(x["lots"]),
            f"{x['unit_margin'] / 100:,.0f}",
            amount(x["unit_risk"]),
            amount(x["cash"]),
            amount(individual["net"]),
        ]


def test_window_table():
    for n, row in zip([REFERENCE, PRIMARY, "pp.local", "pp.trend", "shared.normal"], table("方案 | 加压"), strict=True):
        shocks = period(n)["shocks"]
        expected = [
            str(shocks[k]["negative"]) if k in shocks else "未测"
            for k in (
                "stress",
                "extra_tick_fixed",
                "plus5_stress",
                "plus10_stress",
                "combined",
                "without_hog",
                "loss_of_best",
            )
        ]
        assert row[1:] == expected


@pytest.mark.parametrize("name", ("README.md", "METHOD.md"))
def test_references_work(name):
    links = re.findall(r"\]\(([^)]+)\)", (HERE / name).read_text(encoding="utf-8"))
    assert len(links) >= 15
    for link in links:
        if link.startswith("https://"):
            continue
        target = (HERE / link.partition("#")[0]).resolve()
        assert target.is_relative_to(ROOT) and target.is_file(), link


@pytest.mark.parametrize("name", ("ROADMAP.md", "HANDOFF.md"))
def test_status_and_links_by_section(name):
    sections = (ROOT / "docs" / name).read_text(encoding="utf-8").split("\n## ")
    marker = f"../{HERE.relative_to(ROOT).as_posix()}/compare.html"
    (section,) = [s for s in sections if marker in s]
    assert "IN_PROGRESS" in section and "INDEPENDENT_REVIEW_PENDING" in section
    links = re.findall(r"\]\(([^)]+)\)", section)
    assert {Path(s).name for s in links} == {
        "compare.html",
        "report.html",
        "README.md",
        "METHOD.md",
        "verification.json",
    }
    for link in links:
        target = (ROOT / "docs" / link).resolve()
        assert target.is_file() and target.parent == HERE


def test_model_review_and_weekly_boundaries():
    data = read(HERE / "verification.json")
    assert data["task"] == "ARCH-008" and data["status"] == "IN_PROGRESS"
    assert data["development"]["subagents"] == 0
    assert data["development"]["reviewer"]["status"] == "INDEPENDENT_REVIEW_PENDING"
    assert data["weekly"]["through"] == "2026-12-25" and data["weekly"]["status"] == "VERIFIED"
    assert not data["outcomes"]["eligible"] and not data["outcomes"]["promoted"]
    assert data["scope"]["mode"] == pages()["mode"] == "pure_script"
    assert data["checks"]["node"]["views"] == 4 * 138
