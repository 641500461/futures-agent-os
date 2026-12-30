"""Cross-check tables in the research note against underlying ledgers. Run with python without -O."""

from pathlib import Path
import csv
import json
import re
from decimal import Decimal as Dec

d = Path(__file__).resolve().parent
if not __debug__:
    raise RuntimeError("Verification requires assertions")


def table(f):
    with (d / (f + ".csv")).open(encoding="utf-8-sig") as inp:
        return list(csv.DictReader(inp))


def sample(f):
    return [r for r in table(f) if r.get("cost", "stress") == "stress" and r.get("restart", "2021") == "2021"]


def value(s):
    return Dec(s.replace(",", "").replace("%", ""))


def cash(s):
    return int(value(s) * 100)


txt = (d / "README.md").read_text()


def tab(n):
    stack = txt.split("\n| " + n + " |", 1)[1].split("\n\n", 1)[0].splitlines()[2:]
    return [[u.strip() for u in row.strip("|").split("|")] for row in stack]


ref = json.loads((d / "overview-result.json").read_text())["accounts"]
kys = ["original", "C05", "audit-F", "FL", "CS1", "CS1V", "CS1X", "CS1VX", "AV", "PL2", "AV+PL2"]
for k, (q, trades, normal, fees, net, ret, dd, win, pf), (w, *yrs) in zip(
    kys, tab("独立复算账户"), tab("方案"), strict=True
):
    assert q == w
    books = ref[k]["baseline"]["2021"]
    v = books["stress"]
    assert int(trades) == v["trades"] and cash(normal) == books["base"]["net"] and cash(fees) == v["fee"] + v["slip"]
    assert cash(net) == v["net"] and cash(dd) == v["dd"]
    assert abs(value(ret) - Dec(str(v["pct"]))) <= Dec("0.00005")
    assert abs(value(win) - Dec(str(v["winrate"]))) <= Dec("0.05")
    assert abs(value(pf) - Dec(str(v["factor"]))) <= Dec("0.005")
    assert len(yrs) == 6
    for j, cell in enumerate(yrs, 2021):
        count, money = cell.split(" / ")
        assert int(count) == v["counts"][str(j)] and cash(money) == v["annual"][str(j)]
for code, (label, sig, ori, new, change, ex, dds) in zip(
    ("low", "mid", "high", "contract", "normal", "expand"), tab("入场波动"), strict=True
):
    (pair,) = [v for v in sample("friday-groups") if {v["level"], v["expansion"]} == {code, "all"}]
    assert [int(sig), cash(change), cash(ex)] == [int(pair[x]) for x in ("signals", "delta", "without_2025")]
    for tag, s, prefix, t in zip(("C05", "audit-F"), (ori, new), ("c05", "friday"), dds.split(" / "), strict=True):
        n, net = s.split(" / ")
        book = ref[tag + "-" + code]["baseline"]["2021"]["stress"]
        assert (
            book["dd"] == cash(t)
            and int(n) == book["trades"]
            and cash(net) == book["net"] == int(pair[prefix + "_net"])
        )
for k, n, net, delta, ex, loss, dd, scale in tab("多头"):
    v = ref[k]["baseline"]["2021"]["stress"]
    assert cash(net) == v["net"] and int(n) == v["trades"]
    (row,) = [r for r in sample("comparisons") if r["rule"] == k and r["comparison"] == "pair"]
    assert [cash(delta), cash(loss), cash(dd)] == [int(row[f]) for f in ("delta", "on_losses", "delta_dd")]
    assert [cash(ex)] == [
        int(r["less_best"]) for r in sample("delivery-summary") if r["kind"] == "difference" and r["rule"] == k
    ]
    assert [cash(scale)] == [
        int(r["net_change"]) for r in sample("pp-effects") if r["account"] == k and r["method"] == "split"
    ]
for mode, (_, trades, net, dd, win) in zip(("unit", "both2", "split", "both1"), tab("退出规则"), strict=True):
    (test,) = [r for r in sample("pp-sizing") if r["account"] == "PL2" and r["method"] == mode]
    assert list(map(int, trades.split(" / "))) == [int(test["trades"]), int(test["lots"])]
    assert cash(net) == int(test["net"]) and cash(dd) == int(test["dd"])
    assert abs(value(win) - Dec(test["winrate"])) <= Dec("0.005")
for p, (_, *numbers) in zip(("CS", "PL"), tab("八种规则分别运行"), strict=True):
    q = [v for v in sample("entry-funnel") if len(v["account"]) == 3 and v["account"].startswith(p)]
    assert list(map(int, numbers)) == [
        sum(int(v[f]) for v in q) for f in ("raw", "cooldown", "submitted", "held", "budget", "band", "trades")
    ]
print(
    "Verified 11 account totals, 66 annual cell pairs, 6 copper groups, 8 PP rows, 4 lot configurations, 2 submission records."
)
links = 0
for path in [d / "README.md", d / "METHOD.md"]:
    doc = path.read_text()
    for u in re.findall(r"\]\(([^)]+)\)", doc):
        if u.startswith("https://"):
            continue
        f = path.parent / u.split("#")[0]
        assert f.is_file(), f
        links += 1
print("Checked local references", links)
