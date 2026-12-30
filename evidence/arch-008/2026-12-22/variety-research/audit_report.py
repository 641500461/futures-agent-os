"""Generate readable audit tables without rereading source-market data."""

from __future__ import annotations
from collections import Counter
import argparse
import gzip
import json
from math import isclose

from control import CONTROL_PLAN, DETAILS
from pack import read_package
from reporting import money, table, NAMES, TITLES, FAMILIES
from screening import PLAN, STAGES, report_path, read, metrics
from sources import HERE, OUT, PRODUCTS, require
from spotcheck import SAMPLE
from signals import BOOK


def audit_path():
    return HERE / "source-recheck.json"


def aggregate():
    checks = []
    for k, targets in SAMPLE.items():
        for d in targets:
            r = read(OUT / "audit" / f"{d}.json")
            require(r["stage"] == k and r["day"] == d and set(r["checks"]) == set(targets[d]), "SAMPLE_CHANGED")
            checks.append(r)
    return json.dumps(checks, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def summarize(studies):
    totals = Counter()
    rows = []
    for item in studies:
        counters = Counter()
        phase, stamp = item["stage"], item["day"]
        require(set(item["checks"]) == set(SAMPLE[phase][stamp]), "INCOMPLETE_SAMPLE")
        for portion in item["checks"].values():
            require(portion["minutes"] == portion["m5_count"] * 5 == portion["m15_count"] * 15, "NATIVE_COUNT")
            require(
                portion.get("day_count", 0) + portion.get("day_missing_mismatch", 0) == 1
                and portion.get("prior_checks") in (5, 6)
                and portion.get("weekly_checks") == 1,
                "DAILY_WEEKLY_COUNT",
            )
            counters.update(portion)
        totals.update(counters)
        mismatch = sum(
            v
            for k, v in counters.items()
            if k.endswith(("_mismatch", "_prices", "_oi", "_volume")) and k != "availability_mismatch"
        )
        rows.append(
            [
                TITLES[phase],
                stamp,
                len(item["checks"]),
                counters["minutes"],
                counters["m5_count"],
                counters["m15_count"],
                counters["intervals"],
                mismatch,
            ]
        )
    require(
        [(z["stage"], z["day"]) for z in studies] == [(s, d) for s, days in SAMPLE.items() for d in days],
        "SAMPLE_ORDER",
    )
    return totals, rows


def coverage(receipts):
    from intervals import CROSS

    counts = Counter()
    failed = Counter()
    for item in receipts.values():
        data = item["records"]
        horizons = [BOOK[c].horizon for c in item["signals"]]
        for i, row in enumerate(data):
            for h, projections in row[5].items():
                context = data[i - int(h in CROSS)]
                for j, outcome in enumerate(projections):
                    counts[outcome if isinstance(outcome, str) else "priced"] += 1
                    if outcome != "unresolved":
                        continue
                    sign = "-" if j % 2 else "+"
                    same = any(x == h and s == sign for x, s in zip(horizons, context[4], strict=True))
                    counts["direction_matches"] += int(same)
                    failed[(context[1], context[0], row[0], h, same)] += 1
    return dict(counts=counts, gaps=[[*k, v] for k, v in failed.items()])


def resources():
    rows = []
    raw = {}
    for phase in STAGES:
        report = read_package(phase)
        meta = report["collection"]
        z = meta["runs"]
        wall = sum(r["wall"] for r in z)
        cpu = sum(r["cpu"] for r in z)
        qa = {k: v["quality"] for k, v in report["receipts"].items()}
        for name in ("minutes", "days"):
            require(sum(r[name] for r in z) == sum(q[name] for q in qa.values()), "COUNT_ERROR")
        raw[phase] = dict(
            coverage=coverage(report["receipts"]),
            days=sum(q["days"] for q in qa.values()),
            minutes=sum(q["minutes"] for q in qa.values()),
            cpu=round(cpu, 3),
            wall=round(wall, 3),
            cpu_share=round(cpu / wall, 4),
            n=len(z),
            maximum_mib=round(max(r["max_rss"] for r in z) / 1048576, 1),
            first=z[0]["first"],
            last=z[-1]["last"],
            contracts=meta["contract_count"],
        )
        r = raw[phase]
        require(isclose(r["cpu_share"], cpu / wall, abs_tol=0.0001), "RATIO")
        rows.append(
            [
                TITLES[phase],
                r["n"],
                r["contracts"],
                f"{r['days']:,}",
                f"{r['minutes']:,}",
                f"{wall / 60:,.1f}",
                r["cpu_share"],
                r["maximum_mib"],
            ]
        )
    return raw, rows


def unpriced(stats):
    rows = []
    gaps = []
    for stage, values in stats.items():
        lookup = values["coverage"]
        w = lookup["counts"]
        rows.append(
            [
                TITLES[stage],
                *[f"{w.get(k, 0):,}" for k in ("priced", "unfilled", "budget", "unresolved", "direction_matches")],
            ]
        )
        for sym, start, end, h, match, count in lookup["gaps"]:
            gaps.append([TITLES[stage], sym, start, end, h, "有" if match else "无", count])
    return [
        "## 无法成交的区间",
        "每阶段只统计主方案当时保留的时段。每个时段按多空和两种延迟各测一次，即使没有出现信号也可以有价格投影。以下计数不代表成交笔数。缺退出价且有同向提案时，还须检查对应规则是否实际开仓。未能平仓的路径中断。",
        table(["阶段", "可计价", "无入场价", "预算不足", "无退出价", "无退出价且有同向提案"], rows),
        table(["阶段", "月份合约", "信号交易日", "退出交易日", "时段", "同向提案", "路径数"], gaps)
        if gaps
        else "所有开仓投影都有可用的退出价格。",
    ]


def shown(flag):
    return "通过" if flag else "未过"


def fmt(v):
    return money(v, 2, True)


def annual_tables():
    cash = {name: metrics(name) for name in STAGES}
    choices = read(report_path("check"))["items"]
    dev = read(report_path("fit"))["items"]
    years, stages, rolls = [], [], []
    for p in PRODUCTS:
        selected = choices[p]["choice"]
        annual = []
        for phase in STAGES:
            m = cash[phase][p][selected]["base"]
            labels = (
                ("2019", "2020", "2021", "2022", "2023")
                if phase == "fit"
                else ("2024",)
                if phase == "check"
                else ("2025", "2026")
                if phase == "test"
                else ("2026",)
            )
            for y in labels:
                annual.append(fmt(m["annual"][y]) if m["valid"] and y in m["annual"] else "—" if m["valid"] else "中断")
        years.append([NAMES[p], BOOK[selected].title, *annual])
    for y in (2021, 2022, 2023):
        for p in PRODUCTS:
            for item in dev[p]["walk"]:
                if item["year"] == y:
                    rolls.append(
                        [
                            y,
                            NAMES[p],
                            BOOK[item["code"]].title,
                            shown(item["qualified"]),
                            item["trades"],
                            fmt(item["net"]),
                            fmt(item["stress"]),
                        ]
                    )
    for stage in STAGES:
        records = [entry for p in PRODUCTS for entry in cash[stage][p].values()]
        base = [a["base"] for a in records if a["base"]["valid"]]
        stages.append(
            [
                TITLES[stage],
                len(records),
                len(base),
                sum(item["gross"] > 0 for item in base),
                sum(item["gross"] > item["fees"] for item in base),
                sum(item["net"] > 0 for item in base),
                sum(r["stress"]["valid"] and r["stress"]["net"] > 0 for r in records),
                sum(r["combined"]["valid"] and r["combined"]["net"] > 0 for r in records),
            ]
        )
    return [
        "## 手续费与滑点筛掉了多少组合",
        "各列以完整路径计数，正收益要求严格大于零。开发期为全部组合，筛选期每品种三个代表，后续每品种一个固定对象。压力与联合加压独立核算，延迟会改变成交路径。",
        table(
            ["阶段", "比较数", "主路径完整", "毛利正", "扣手续费后正", "再扣滑点后正", "加压后正", "联合加压后正"],
            stages,
        ),
        "## 同一条规则的逐年表现",
        "以 2024 年结束时确定的规则回看各年，每格为主情景净额。2019 至 2023 年参与开发，2024 年参与筛选。2025 年和 2026 年上半年为留出期，末列截至 12 月 21 日。空白横线代表当时没有样本。跨年按每日重估归属。",
        table(
            ["品种", "选定规则", "2019", "2020", "2021", "2022", "2023", "2024", "2025", "2026 上", "2026 下"], years
        ),
        "## 当时只看过去会怎样",
        "另用开发期逐年向前走。每个年初只看此前至少 400 个交易日，在该品种全部规则中选一条，再以空仓开始检验当年。每年可以不同，与最终固定对象分开列示。未达到此前门槛的对象只作诊断。生猪到 2023 年才有足够前序日期。",
        table(["回放年", "品种", "年初选定规则", "此前门槛", "当年笔数", "当年净额", "当年加压净额"], rolls),
    ]


def fee_table():
    from datetime import date
    from intervals import economics, tick
    from sources import COSTS

    def price(rule):
        basis, value = rule
        if basis == "CNY_PER_LOT":
            return f"{money(value)} 元"
        return f"万分之{value / 10:g}"

    rows = []
    for p in PRODUCTS:
        spec = economics(p)
        require(spec.today[0] == spec.old[0], "CLOSE_FEE_BASIS")
        entry, last = [tick(p, d) * spec.mult for d in (date(2019, 1, 2), date(2026, 12, 21))]
        ticks = money(last) if entry == last else f"{money(entry)} → {money(last)}"
        rows.append(
            [
                NAMES[p],
                COSTS[p.upper()]["name"],
                spec.mult,
                ticks,
                price(spec.start),
                price(spec.today),
                price(max(spec.today, spec.old)),
                price(spec.old),
            ]
        )
    return [
        "## 一手手续费与价格变动成本",
        "下表从[项目快照](../bar-review/costs.json)读取。示例月份仅标识费率来源。各日使用当时对应的交割月计算价差。"
        "固定费用以每手每边计，按比例收费的使用含滑点的成交价乘合约乘数，手续费向上取整到分。"
        "滑点列是单边一跳的金额。箭头表示按[生效交易日](METHOD.md)更改跳值。"
        "跨日持有只在实际开平时扣费，平仓按是否跨交易日归类。"
        "例如，黄金按后期跳值开平一手，主情景扣手续费 40 元和滑点 40 元，成本加压扣 80 元和 80 元。"
        "费率仅用作情景假设，未还原每日经纪账单。",
        table(["品种", "费率来源合约", "乘数", "一跳金额（元）", "开仓", "原平今", "主平今", "平昨"], rows),
    ]


def group_screens():
    """Follow only the three original representatives, without testing rejected alternatives again."""
    fit = read(report_path("fit"))["items"]
    check = read(report_path("check"))["items"]
    stages = {k: metrics(k) for k in ("fit", "check")}
    rows = []
    records = []
    for g, label in FAMILIES.items():
        kept = []
        for stage, data in stages.items():
            scores = []
            for p in PRODUCTS:
                candidate = fit[p]["leaders"][g]["code"]
                for c, record in data[p].items():
                    if BOOK[c].group != g:
                        continue
                    require(stage == "fit" or candidate == c, "UNPLANNED_PATH")
                    passed = fit[p]["screen"][c]["pass_screen"] and fit[p]["source_ok"]
                    if stage == "check":
                        passed = passed and check[p]["source_ok"] and check[p]["screen"][c]["pass_screen"]
                        if passed:
                            kept.append(NAMES[p])
                    scores.append((record, passed))
            base = [x["base"] for x, _ in scores if x["base"]["valid"]]
            rows.append(
                [
                    TITLES[stage],
                    label,
                    len(scores),
                    len(base),
                    sum(a["gross"] > 0 for a in base),
                    sum(a["gross"] > a["fees"] for a in base),
                    sum(a["net"] > 0 for a in base),
                    sum(a["stress"]["valid"] and a["stress"]["net"] > 0 for a, _ in scores),
                    sum(allowed for _, allowed in scores),
                ]
            )
        records.append(
            [
                label,
                "、".join(kept) or "无",
                "、".join(NAMES[p] for p in PRODUCTS if check[p]["qualified"] and BOOK[check[p]["choice"]].group == g)
                or "无",
            ]
        )
    return [
        "## 哪类持仓能进入下一阶段",
        "开发期比较全部候选，筛选期只看每个品种事先选出的三条代表。表中盈利列分别按当段结果统计，"
        "最后一列要求截至当时的所有资格同时满足。费用加压只作压力观察，不单独决定前两阶段的资格。",
        table(
            ["阶段", "类别", "组合", "完整", "毛利正", "扣手续费后正", "再扣滑点后正", "成本加压正", "资格通过"], rows
        ),
        "同一品种可有多个类别通过前两段，但最多只有一个合格对象进入留出检验，其他规则不再用后面的数据比较。",
        table(["类别", "代表通过前两段的品种", "按既定排序入选且有资格的品种"], records),
    ]


def other_budget(selected, bench):
    """Same rules and nominal risk budget as the test, no new qualification decisions."""
    from control import veto
    from pack import unpack

    summaries = []
    for stage in ("check", "seen"):
        data = read_package(stage)["receipts"]
        measures = metrics(stage)
        for p in PRODUCTS:
            if not selected[p]["qualified"]:
                continue
            code = selected[p]["choice"]
            original = measures[p][code]["base"]
            limited = veto(p, unpack(p, data[p]), code)
            if stage == "seen":
                require(bench[stage][p]["budget"] == limited, "BUDGET_REPLAY")
            summaries.append(
                [
                    TITLES[stage],
                    NAMES[p],
                    original["trades"],
                    fmt(original["net"]),
                    limited["vetoed_intervals"],
                    limited["trades"],
                    fmt(limited["net"]),
                    fmt(limited["stress"]),
                ]
            )
    return [
        "### 筛选期与近期观察的预算对照",
        "仅展示前两阶段都通过的品种。筛选期沿用原来选出的规则。零笔时净额为零，表示预算内没有成交样本。",
        table(["阶段", "品种", "原笔数", "原净额", "拦截区间", "重算笔数", "重算净额", "重算加压净额"], summaries),
    ]


def details():
    rc = read(HERE / "cash-audit.json")
    bench = json.loads(gzip.decompress(DETAILS.read_bytes()))
    main = metrics("test")
    test = read(report_path("test"))["items"]
    selected = read(report_path("check"))["items"]
    joint, limits, by_year = [], [], []
    count = Counter()
    for p in PRODUCTS:
        mark = bench["test"][p]
        regular = main[p][selected[p]["choice"]]["base"]
        common = mark["stats"]["base"]
        require(mark["selected"] == selected[p]["choice"] == test[p]["choice"], "UNREGISTERED_CONTROL")
        require(mark["primary_joint"] <= test[p]["passed"], "INCONSISTENT_JOINT")
        eligible = bench["fit"][p]["passed"] and bench["check"][p]["passed"]

        def floor_lower(key):
            return min((b["low"] for b in mark[key]), default=None)

        joint.append(
            [
                NAMES[p],
                regular["trades"],
                fmt(regular["net"]),
                fmt(floor_lower("primary_bounds")),
                shown(mark["primary_joint"]),
                common["trades"],
                fmt(common["net"]),
                fmt(floor_lower("bounds")),
                shown(eligible),
                shown(mark["passed"]),
            ]
        )
        count["primary"] += int(mark["primary_joint"])
        count["control"] += int(mark["passed"])
        count["control_eligible"] += int(eligible)
        count["compared"] += int(regular["valid"] and common["valid"])
        count["more"] += int(regular["valid"] and common["valid"] and regular["net"] > common["net"])
        b = mark["budget"]
        limits.append(
            [
                NAMES[p],
                regular["trades"],
                fmt(regular["net"]),
                b["vetoed_intervals"],
                b["trades"],
                fmt(b["net"]),
                fmt(b["stress"]),
                b["losses_above"],
            ]
        )
        by_year.append(
            [
                NAMES[p],
                *[fmt(bench[s][p]["stats"]["base"]["net"]) for s in STAGES],
                fmt(mark["stats"]["stress"]["net"]),
                fmt(mark["stats"]["combined"]["net"]),
                shown(bench["seen"][p]["passed"]),
            ]
        )
    totals, sample = summarize(read(audit_path()))
    stats, batches = resources()
    stamp = [["方案登记", read(PLAN)["registered"]], ["共用对照登记", read(CONTROL_PLAN)["at"]]]
    for k in STAGES:
        stamp.append([TITLES[k] + "冻结", read(report_path(k))["at"]])
    all_fills = sum(v["reconciled"] for v in rc.values())
    unclosed = sum(v["interrupted"] for v in rc.values())
    lines = [
        "# 稳定性、预算与复核明细",
        "[主结果](report.md) · [共用对照约定](CONTROL.md) · [主方案](METHOD.md) · [验证命令](README.md)",
        *annual_tables(),
        *group_screens(),
        "## 逐品种选择与共用趋势规则",
        f"在 {count['compared']} 个路径都完整的品种中，主选择的留出净额有 {count['more']} 个高于共用规则。按同一组 20 项检查，主选择通过 {count['primary']} 个，共用趋势通过 {count['control']} 个。共用趋势有 {count['control_eligible']} 个品种通过开发与筛选。结果不改变原始选择。",
        "两列下界都使用 20 项校正，取 10 日和 20 日区块重采样总净额第 0.25 百分位中的较小值。损益均为一手人民币，前置栏只检查共用规则的开发和筛选资格。这里比较的是固定规则各自的净额，没有检验二者差额的统计显著性。",
        table(
            [
                "品种",
                "主笔数",
                "主净额",
                "主下界",
                "主判定",
                "共用笔数",
                "共用净额",
                "共用下界",
                "共用前置",
                "共用判定",
            ],
            joint,
        ),
        "## 共用规则各段结果",
        "所有品种用相同五票方向与续持条件，属于对照研究。加压两列均为留出期。近期观察单列，不能改变此前的结果。",
        table(["品种", "开发期", "2024 年", "留出期", "近期观察", "成本加压", "联合加压", "近期判定"], by_year),
        "## 若按当前单手预算限制原选择",
        "下表覆盖留出期。按 998.66 元预算对原策略的每次开仓或续持进行额外测算。拦截区间可能导致提前退出或另一次重新入场，费用重新计算。此诊断使用 3 分钟延迟，不重新选规则。实际亏损超限以完整持仓统计。即使测算通过，也不意味着业务风险服务会允许下单。",
        table(["品种", "原笔数", "原净额", "拦截区间", "重算笔数", "重算净额", "重算加压净额", "亏损超限笔数"], limits),
        *other_budget(selected, bench),
        *fee_table(),
        *unpriced(stats),
        "## 价格与账本交叉检查",
        f"主研究的第二套账本按方向和持有区间先拼成完整交易，再计算手续费、滑点及每日现金变化。{all_fills:,} 条完整情景路径与原计算一致，另有 {unclosed} 条中断路径按中断处理。重复使用同一份市场资料的自查无法替代独立模型复核。",
        f"抽样共 {totals['repeated_days']} 个品种交易日，含 {totals['rolls']} 次换月。重新读取 {totals['minutes']:,} 根分钟线，复算 {totals['m5_count']:,} 根 5 分钟线、{totals['m15_count']:,} 根 15 分钟线和 {totals['day_count']} 根日线，逐根核对开高低收、成交量与期末持仓量。另以完整日线核对 {totals['prior_checks']} 个前期变化值，按 ISO 周重组 {totals['weekly_checks']} 组上一完整交易周的方向与幅度。周线没有独立供应商对照。",
        f"对 {totals['intervals']:,} 条区间另用逐分钟条件、精确分数止损距离和十进制费用计算。差异列合计 {sum(r[-1] for r in sample)}，包括原生聚合差异、前序日周变化、重读不一致和标量计算不一致。",
        table(["阶段", "交易日", "品种数", "1 分钟", "5 分钟", "15 分钟", "交易区间", "差异项"], sample),
        "## 采集负荷",
        "主回放串行。下表从成功窗口内的计时合计，包含连接和主动限速，不含外层启动、失败重试、后续抽样与离线计算。逻辑核用量为进程 CPU 秒除以经过秒数，峰值内存为单个回放子进程的最大常驻内存。跨阶段合约会重复，不能直接相加。",
        table(["阶段", "批次", "合约数", "品种日", "1 分钟线", "耗时（分）", "平均逻辑核", "峰值 MiB"], batches),
        f"主回放共 {sum(v['minutes'] for v in stats.values()):,} 根分钟线，{sum(v['days'] for v in stats.values()):,} 个品种交易日。",
        "## 版本顺序",
        "下表采用 UTC。每个后续窗口的首次采集必须晚于前一阶段候选冻结。完整性由离线命令复算。",
        table(["步骤", "时间"], stamp),
    ]
    return "\n\n".join(lines) + "\n", stats


def main():
    from opportunities import document

    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if not args.check:
        audit_path().write_text(aggregate())
    text, stats = details()
    for name, body in [
        ("audit.md", text),
        ("opportunities.md", document()),
        ("resources.json", json.dumps(stats, indent=2, sort_keys=True) + "\n"),
    ]:
        dest = HERE / name
        if args.check:
            require(dest.read_text() == body, "AUDIT_CHANGED")
        else:
            dest.write_text(body)
    print("audit report ok")


if __name__ == "__main__":
    main()
