"""Use only the standard library and published outputs to check every numeric table in the research note."""

import csv
from pathlib import Path
import json
import math
import re

HERE = Path(__file__).resolve().parent


def cash(value):
    return f"{value / 100:,.2f}"


def read(name):
    return json.loads((HERE / name).read_text())


def rows(name):
    with (HERE / name).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def selected(name):
    return [v for v in rows(name) if v["restart"] == "2021" and v["cost"] == "stress"]


def ensure(check, reason):
    if not check:
        raise ValueError(reason)


def check():
    root = read("overview-result.json")["accounts"]
    summary = {(v["account"], v["cost"]): v for v in rows("summary.csv") if v["restart"] == "2021"}
    annual = {(v["account"], v["year"]): v for v in selected("annual.csv")}
    roll = read("rolling.json")
    moves = read("copper.json")["2021"]["stress"]["stages"]
    times = {(v["account"], int(v["lag"])): int(v["net"]) for v in selected("minute-delay.csv")}
    worst = {v["account"]: int(v["net"]) for v in selected("adverse-delay.csv")}
    headline = "C05 audit-F FN21 FN22 CPQ CPD CVR CVA CPQF FHI FL CS5 CB1 CS6 CW1 CW4 AV PL3 PL5 P35 P3W AV+PL3 AV+PL5 AV+P35".split()
    years = "original C05 audit-F FN21 FN22 CPQ CS5 CW1 AV PL3 PL5 AV+PL5".split()
    rules = ["to_night", "first_hour", "late_night", "remaining"]
    clocks = ["FN21", "FN22"]
    labels = {"原五品种": "original", "周五 14:45": "audit-F", "周五 14:45 退出": "audit-F"}
    lines = (HERE / "README.md").read_text().splitlines()
    table = []
    for line in lines:
        if line.startswith("| "):
            table.append([v.strip() for v in line.strip("|").split("|")])
    block = total = 0
    for row in table:
        if row[0] in ("方案", "从早到晚", "规则", "策略"):
            block += 1
            continue
        label = row[0]
        k = labels.get(label, label.replace(" 与 ", "+").split()[0])
        if block in (1, 4, 5):
            ensure(k == headline.pop(0), "Scope " + label)
            b = summary[k, "base"]
            d = summary[k, "stress"]
            v = roll[k]["2021"]["stress"]
            count = int(d["trades"])
            wins = sum(int(annual[k, str(y)]["wins"]) for y in range(2021, 2027))
            wanted = [
                str(count),
                cash(int(b["net"])),
                cash(int(d["net"])),
                f"{int(d['net']) / 1000000:.2f}%",
                cash(int(d["dd"])),
                f"{100 * wins / count:.2f}%",
                f"{float(d['factor']):.2f}",
                f"{100 * v['positive'] / v['n']:.1f}%",
            ]
        elif block == 2:
            v = moves[rules.pop(0)]
            wanted = [f"{v['net'] / 100:+,.2f}", str(v["gains"]), str(v["losses"])]
        elif block == 3:
            ensure(k == clocks.pop(0), "Clock " + label)
            wanted = [cash(times[k, i]) for i in (0, 1, 3, 5, 10, 15)] + [cash(worst[k])]
        else:
            ensure(block == 6 and k == years.pop(0), "Annual " + label)
            period = [annual[k, str(y)] for y in range(2021, 2027)]
            wanted = [v["count"] + " / " + cash(int(v["net"])) for v in period]
        ensure(wanted == row[1:], "Values " + label)
        total += 1
    ensure(not years and not headline and not rules and not clocks and total == 42, "Row count")
    nominees = {q["account"] for q in rows("screen.csv") if int(q["early_pass"])}
    ensure(nominees == {"CW1", "FN21", "FN22"}, "Shortlist")
    ensure({k for k in nominees if not root[k]["later_failures"]} == {"FN21", "FN22"}, "Recent results")
    ensure(nominees == set(read("nominations.json")["names"]), "Sealed shortlist")
    for k, expected in (("FN21", (11990000, 308930, 780000)), ("FN22", (11345000, 308884, 780000))):
        v = summary[k, "stress"]
        ensure(tuple(int(v[f]) for f in ("gross", "fee", "slip")) == expected, "Friction " + k)
        ensure(expected[0] - sum(expected[1:]) == int(v["net"]), "After-cost " + k)
    unchanged = {v["product"]: (int(v["trades"]), int(v["lots"]), int(v["net"])) for v in selected("unchanged.csv")}
    ensure(unchanged["DCE.lh"] == (17, 17, 12455720) and unchanged["DCE.y"] == (24, 24, 695000), "Hog and oil")
    ensure(tuple(map(sum, zip(*unchanged.values(), strict=True))) == (172, 238, 18893688), "Original bookings")
    for symbol, expected in (("SHFE.cu", 71), ("CZCE.CF", 18), ("DCE.pp", 17)):
        ensure(sum(v["product"] == symbol for v in rows("rolls.csv")) == expected, "Roll count " + symbol)
    trials = [v for v in root.values() if v["kind"] == "hypothesis"]
    ensure(len(trials) == 51 and sum(v["baseline"]["2021"]["stress"]["net"] > 0 for v in trials) == 44, "Profit count")
    ensure(sum(v["qualified"] for v in trials) == 0, "No approval")
    rank = math.ceil(200000 / (20 * len(trials)))
    for k in ("FN21", "FN22"):
        v = root[k]
        ensure(len(v["bounds"]["stress"]) == len(v["recent_bounds"]["stress"]) == 3, "Block lengths")
        ensure(all(u["low"] > 0 and u["corrected"] < 0 for u in v["bounds"]["stress"]), "Full intervals")
        ensure(
            rank == 197 and min(u["below"] for u in v["recent_bounds"]["stress"]) >= rank, "Smaller comparison family"
        )
        delays = [q for q in selected("minute-delay.csv") if q["account"] == k]
        ensure(len(delays) == 6 and all(int(q["positive"]) == 6 for q in delays), "Delays")
    for f in ("README.md", "METHOD.md"):
        for link in re.findall(r"\]\(([^)]+)\)", (HERE / f).read_text()):
            if link.startswith("https://"):
                continue
            ensure((HERE / link.split("#")[0]).is_file(), link)
    print(
        "Verified six numerical tables,",
        total,
        "rows, temporal shortlist, costs, smaller comparison family and note links",
    )


if __name__ == "__main__":
    check()
