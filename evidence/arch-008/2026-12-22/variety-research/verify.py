"""One offline verification entry point, no database, SDK session, model or order endpoint."""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from decimal import Decimal
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent


def exported_cash(comparisons, deals):
    """Read the two user-facing tables in yuan, independently of the reporting module."""
    from sources import require

    columns = ("毛利元", "手续费元", "滑点元", "净额元")

    def money(row):
        gross, fee, loss, net = (Decimal(row[k]) for k in columns)
        require(min(fee, loss) >= 0 and gross - fee - loss == net, "CSV_NET")
        return Counter(dict(zip(columns, (gross, fee, loss, net), strict=True)))

    def group(row):
        return row["品种"], row["阶段"], row["情景"], row["规则代码"]

    ledger = defaultdict(Counter)
    prev = {}
    totals = Counter()
    for t in csv.DictReader(deals):
        key = group(t)
        cash = money(t)
        require(prev.get(key, "") <= t["入场交易日"] <= t["退出交易日"], "CSV_OVERLAP")
        prev[key] = t["退出交易日"]
        ledger[key].update(cash)
        ledger[key].update(笔数=1, 盈利笔数=int(cash["净额元"] > 0))
        totals["deals"] += 1
    seen = set()
    for s in csv.DictReader(comparisons):
        key = group(s)
        require(key not in seen, "CSV_DUPLICATE")
        seen.add(key)
        totals["records"] += 1
        final = s["阶段"] in ("留出期", "近期观察")
        if final:
            require(s["最终选择"] == "1", "CSV_POLICY")
            totals["paths"] += 1
        if s["路径完整"] == "0":
            require(not any(s[k] for k in columns) and key not in ledger, "CSV_INVALID_PATH")
            continue
        expected = money(s)
        if final:
            expected.update(笔数=int(s["笔数"]), 盈利笔数=int(s["盈利笔数"]))
            require(ledger.pop(key, Counter()) == expected, "CSV_BOOK")
    require(not ledger, "CSV_UNKNOWN_TRADE")
    return totals


def main():
    for threads in (
        "OPENBLAS_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "OMP_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "MKL_NUM_THREADS",
    ):
        os.environ[threads] = "1"
    tasks = [
        ["screening.py", "verify"],
        ["control.py", "verify"],
        ["reconcile.py", "--check"],
        ["audit_report.py", "--check"],
        ["reporting.py", "--check"],
        ["timing.py", "--check"],
    ]
    for filename, *options in tasks:
        subprocess.run([sys.executable, "-B", str(HERE / filename), *options], check=True)
    with (
        (HERE / "comparisons.csv").open(encoding="utf-8-sig", newline="") as a,
        (HERE / "trades.csv").open(encoding="utf-8-sig", newline="") as b,
    ):
        totals = exported_cash(a, b)
    if totals["records"] != (330 + 30 + 10 + 10) * 6 or totals["paths"] != 2 * 10 * 6:
        raise ValueError("CSV_TOTAL")
    print("CSV cash matches", dict(totals))
    node = shutil.which("node")
    if node:
        subprocess.run([node, str(HERE / "check-report.mjs")], check=True)
    else:
        print("No Node runtime, skipped optional browser-script test")
    print("Verified offline cash projections, decisions and reports.")


if __name__ == "__main__":
    main()
