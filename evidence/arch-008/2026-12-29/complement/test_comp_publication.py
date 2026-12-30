"""The public tables must be consistent with the account, annual and position ledgers."""

from pathlib import Path
import re

import pytest
from comp_rules import HERE, PRODUCTS, NAMES, PRIMARY, HOG, read, source

ROOT = source.ROOT
SUMMARY = (HERE / "README.md").read_text()
METHOD = (HERE / "METHOD.md").read_text()


def money(v):
    return f"{v / 100:,.2f}".replace("-", "−")


def row(values):
    return "| " + " | ".join(map(str, values)) + " |"


@pytest.fixture(scope="module")
def report():
    return read(HERE / "overview-result.json")


def test_per_product_net_and_marginal(report):
    d = report["evidence"]["pp.normal/2021/stress"]
    for p in PRODUCTS:
        v = d["products"][p]
        a = v["amount"]
        assert (
            row(
                (
                    NAMES[p],
                    a["trades"],
                    a["lots"],
                    money(a["net"]),
                    money(v["scenarios"]["rescheduled"]["net"]),
                    money(v["increment"]),
                )
            )
            in SUMMARY
        )
        terms = report["products"][p]
        assert (
            f"| {NAMES[p]} | {terms['bars']:,} | {terms['bars15']:,} | {terms['ready']:,} | {len(terms['rolls'])} |"
            in METHOD
        )


def test_annual_exclusion_results(report):
    d = report["evidence"]["pp.normal/2021/stress"]
    z = report["accounts"][PRIMARY]["periods"]["2021/stress"]
    for yr, v in d["annual"].items():
        a = z["annual"][yr]
        assert (
            row(
                [
                    yr if yr != "2026" else "2026 至 12 月 21 日",
                    a["trades"],
                    v["hog_count"],
                    money(v["hog"]),
                    money(v["others"]),
                    money(a["net"]),
                    money(v["rebook"]),
                    money(a["net"] - v["rebook"]),
                ]
            )
            in SUMMARY
        )
    for k in ("net", "risk", "loss", "tail_loss", "risk_days"):
        assert f"{d['products'][HOG]['share'][k]:.2f}%" in SUMMARY


def test_portfolios_and_rolling_counts(report):
    labels = {
        "pp.normal": "聚丙烯按预算加手",
        "pp.local": "聚丙烯自身盈利支持加手",
        "old5.one": "固定一手",
        "CS": "自身盈利加手和沪铜开盘参照",
        "CH": "沪铜改用半倍止损距离",
        "FB": "棉花窄幅后突破日内",
        "FN": "棉花窄幅后突破波段",
        "follow": "棉花豆油日内顺势",
        "swing": "棉花豆油顺势波段",
        "CS.normal": "追加诊断，按预算加手和沪铜开盘参照",
    }
    for n, label in labels.items():
        if n != "CS.normal":
            v = report["accounts"][n]["periods"]
            if n != "CS":
                z = v["2021/stress"]["m"]
                assert (
                    row(
                        [
                            label,
                            z["trades"],
                            z["lots"],
                            money(z["net"]),
                            money(z["dd"]),
                            f"{z['factor']:.3f}",
                            money(v["2023/stress"]["m"]["net"]),
                        ]
                    )
                    in SUMMARY
                )
        if n in ("old5.one", "CH", "swing"):
            continue
        w = report["effects"]["windows"]["2021"] if n == "CS.normal" else report["accounts"][n]["windows"]["2021"]
        assert (
            row(
                [
                    label,
                    *[
                        w[k]["negative"]
                        for k in (
                            "stress",
                            "extra_tick_fixed",
                            "plus5_stress",
                            "plus10_stress",
                            "combined",
                            "without_hog",
                            "omit_best_hog",
                        )
                    ],
                ]
            )
            in SUMMARY
        )


@pytest.mark.parametrize("doc", [SUMMARY, METHOD], ids=["readme", "method"])
def test_links(doc):
    urls = re.findall(r"\]\(([^)]+)\)", doc)
    assert len(urls) >= 25
    for url in urls:
        if url.startswith("https://"):
            continue
        dest = (HERE / url.partition("#")[0]).resolve()
        assert dest.is_file() and dest.is_relative_to(ROOT), url


@pytest.mark.parametrize("name", ["ROADMAP.md", "HANDOFF.md"])
def test_research_status(name):
    sections = (ROOT / "docs" / name).read_text().split("\n## ")
    marker = f"../{HERE.relative_to(ROOT).as_posix()}/compare.html"
    (section,) = [v for v in sections if marker in v]
    assert "IN_PROGRESS" in section and "INDEPENDENT_REVIEW_PENDING" in section
    targets = [(ROOT / "docs" / path).resolve() for path in re.findall(r"\]\(([^)]+)\)", section)]
    assert {Path(u).name for u in targets} == {
        "compare.html",
        "report.html",
        "README.md",
        "METHOD.md",
        "verification.json",
    }
    assert all(t.is_file() and t.parent == HERE for t in targets)


def test_verification_record(report):
    v = read(HERE / "verification.json")
    assert v["task"] == "ARCH-008" and v["status"] == "IN_PROGRESS"
    assert v["development"]["actual_model_family"] == "GPT-6"
    assert v["development"]["reviewer"]["status"] == "INDEPENDENT_REVIEW_PENDING"
    assert not v["scope"]["promotion_eligible"] and not v["scope"]["weekly_change"]
    assert v["weekly"]["status"] == "VERIFIED" and v["weekly"]["through"] == "2026-12-25"
    assert v["scope"]["decision_mode"] == report["mode"] == "pure_script"
    z = report["accounts"][PRIMARY]["periods"]["2021/stress"]["m"]
    for k in ("net", "dd", "fee", "slip", "gross", "trades", "lots"):
        assert z[k] == v["outcomes"]["stress_fen"][k]
    assert v["checks"]["node"]["executions"] == 25710
