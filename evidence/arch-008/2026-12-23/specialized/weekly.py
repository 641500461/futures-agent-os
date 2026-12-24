"""Optional weekly research stage of the existing local maintenance pass. No scheduler here."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta, date
import fcntl
import gzip
import os
import tempfile

from market_scope import HERE, WEEKLY, WORK, PRODUCTS, NAMES, ZONE, prior, src, read, require, publish
from specialized_rules import studies
from weekly_series import BRIDGE, FIRST_FRIDAY, FIRST_SCORE, FROZEN, PROFILE, close_week, extend, fetch, required_weeks
from cashbook import track
from week_changes import digest, headline, difference
from weekly_priority import view as priority_view
from weekly_capacity import report as capacity_view
import weekly_pp_budget
from specialized_inputs import signature
from retry_watch import compare as retry_compare, csv_bytes as retry_csv, SINCE

ENABLE = {"profile": PROFILE, "study": "ARCH-008", "weekly_research": True, "orders": False}
STALE = "BACKFILL_PENDING"


def replace(path, data):
    """A completed receipt alone advances the cursor. A terminated write cannot advance it."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    body = data if isinstance(data, bytes) else prior.encode(data, pretty=path.suffix == ".json")
    if path.suffix == ".gz":
        body = gzip.compress(body, compresslevel=5, mtime=0)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".partial-", delete=False) as f:
        f.write(body)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def read_series(root, verify=False, reports=None):
    paths = sorted((root / "weeks").glob("*.json.gz"))
    series = []
    cursor = None
    for n, path in enumerate(paths):
        expected = FIRST_FRIDAY + timedelta(days=7 * n)
        require(path.name == expected.isoformat() + ".json.gz", "WEEK_GAP")
        receipt = read(path)
        require(
            receipt["friday"] == expected.isoformat()
            and receipt["from"] == max(BRIDGE, expected - timedelta(days=6)).isoformat(),
            "BAD_WEEK",
        )
        series = extend(series, receipt)
        require(
            receipt["added"] == [r["day"] for r in receipt["rows"] if r["day"] >= receipt["from"]], "WRONG_ADDITIONS"
        )
        if verify or n == len(paths) - 1:
            require(receipt["snapshot"] == track(series), "WEEKLY_REPLAY")
            require(receipt["retry"] == retry_compare(series), "WEEKLY_RETRY_REPLAY")
        cursor = receipt["friday"]
        if reports is not None:
            reports.append((cursor, receipt["added"], receipt["snapshot"]))
    return cursor, series


def human(snapshot, info, changes, priority):
    label = {
        "CURRENT": "已追平完整周",
        "WAITING": "首周尚未结束",
        "PAUSED": "已暂停",
        "BLOCKED": "权限或额度异常，已暂停取数",
        "ERROR": "核验未通过，保留上次进度",
        STALE: "尚有整周待补",
    }[info["state"]]
    through = f"已核对至 {info['through']}。" if info["through"] else "尚无已结算的完整周。"
    out = [
        "# 十品种每周新增行情验证",
        "",
        f"**{label}**。上次核对时间为 {info['checked']}（上海时间）。",
        "",
        f"{through}下个待核对周截至 {info['next_friday']}，最早在次日处理。",
        "",
        *priority,
        "## 全部固定对照",
        "",
        f"规则于 {FROZEN:%Y-%m-%d %H:%M:%S} 固定。{BRIDGE} 和 2026-12-23 仅供衔接。自 {FIRST_SCORE} 起累计纳入 {info['days']} 个新交易日。每条规则单独使用 100 万元模拟资金，各行盈亏不能相加。",
        "",
        "按每边一跳和项目费率计费。组合压力将入场延迟一根 15 分钟线，滑点翻倍，手续费翻倍，铁矿石按四倍。未平仓仅扣已发生的费用。金额单位为元。每周只核对固定规则，不会改变交易权限。",
        "",
        f"[原区间再试一次的独立对照](weekly-retry.csv)从 {SINCE} 才计分，比较同一起点的全部七十条新规则。下表保留原始执行口径。",
        "",
        headline(info, changes),
        "",
        "[每周变动和未成交原因](weekly-changes.csv)列出四种情景。空仓无信号表示当日可以判断但规则未触发。条件不可用包括换月、年度边界、前置数据不足或无量等情况。数据核验失败的周不入账。下表本周变化包含持仓浮动的增减，其余金额从计分起点累计。",
        "",
        "## 上轮保留规则",
        "",
    ]
    head = [
        "| 品种 | 规则 | 本周变化 | 已平仓 | 已实现 | 持仓浮动 | 净额 | 组合压力净额 | 预算拦截 | 亏损超限 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for kind in ("prior", "new"):
        if kind == "new":
            out += ["", "## 本轮七十条规则", ""]
        out += head
        for p in PRODUCTS:
            for study in studies(p, True):
                if (study.kind == "prior") != (kind == "prior"):
                    continue
                m = snapshot[p + "/" + study.key]
                a = m["base"]

                def fmt(v):
                    return f"{v / 100:,.2f}" if info["days"] else "—"

                delta = fmt(changes[p + "/" + study.key]["base"]["net"]) if changes else "—"
                out.append(
                    f"| {NAMES[p]} | {study.title} | {delta} | {a['closed']} | {fmt(a['realized'])} | {fmt(a['mark'])} | {fmt(a['net'])} | {fmt(m['combined']['net'])} | {a['budget']} | {a['breach']} |"
                )
    return ("\n".join(out) + "\n").encode()


def report(root, now, state, cursor, series, reports, code=None):
    following = FIRST_FRIDAY if cursor is None else date.fromisoformat(cursor) + timedelta(days=7)
    info = dict(
        profile=PROFILE,
        checked=now.astimezone(ZONE).strftime("%Y-%m-%d %H:%M:%S"),
        state=state,
        through=cursor,
        days=len(series),
        first=series[0]["day"] if series else None,
        last=series[-1]["day"] if series else None,
        next_friday=following.isoformat(),
        fault=code,
        added=reports[-1][1] if reports else [],
    )
    table, changes = digest(reports)
    retries = retry_compare(series)
    priority, focus_table = priority_view(series, reports, retries)
    paired, totals, traces = weekly_pp_budget.report(series, [r[0] for r in reports])
    priority.extend(paired)
    shared, shared_table = capacity_view(series, [r[0] for r in reports])
    priority.extend(shared)
    replace(root / weekly_pp_budget.TOTALS, totals)
    replace(root / weekly_pp_budget.TRACES, traces)
    replace(root / "priority-capacity.csv", shared_table)
    replace(root / "priority.csv", focus_table)
    replace(root / "weekly-changes.csv", table)
    replace(root / "weekly-retry.csv", retry_csv(retries))
    replace(root / "weekly.md", human(reports[-1][2] if reports else track(series), info, changes, priority))
    replace(root / "status.json", info)
    return info


def denied(error):
    return any(
        word in str(error).lower()
        for word in (
            "权限",
            "授权",
            "专业版",
            "配额",
            "认证",
            "登录失败",
            "permission",
            "entitlement",
            "login failed",
            "unauthorized",
            "forbidden",
            "denied",
            "quota",
            "credential",
            "authentication",
            "unauthenticated",
        )
    )


def cycle(root, now, reader=fetch, *, limit=4, verify=False):
    require(now.tzinfo is not None and limit >= 1, "BAD_CLOCK")
    if not (root / "enabled.json").is_file():
        return {"state": "DISABLED"}
    with (root / "weekly.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"state": "BUSY"}
        require(read(root / "enabled.json") == ENABLE, "WRONG_OPT_IN")
        reports = []
        cursor, series = read_series(root, verify, reports)
        if verify:
            digest(reports)
            priority_view(series, reports, retry_compare(series))
            capacity_view(series, [r[0] for r in reports])
            _, totals, traces = weekly_pp_budget.report(series, [r[0] for r in reports])
            for filename, expected in ((weekly_pp_budget.TOTALS, totals), (weekly_pp_budget.TRACES, traces)):
                path = root / filename
                if reports or path.exists():
                    require(path.is_file() and path.read_bytes() == expected, "PP_REPLAY")
            return {"state": "VERIFIED", "through": cursor, "days": len(series)}
        if (root / "PAUSE").exists() or (root / "BLOCKED").exists():
            return report(root, now, "BLOCKED" if (root / "BLOCKED").exists() else "PAUSED", cursor, series, reports)
        due = required_weeks(cursor, now)
        if not due:
            return report(root, now, "CURRENT" if cursor else "WAITING", cursor, series, reports)
        try:
            require(signature() == read(HERE / "collection.json")["lineage"], "PROFILE_CHANGE")
            for friday in due[:limit]:
                if (root / "PAUSE").exists():
                    return report(root, now, "PAUSED", cursor, series, reports)
                updated, receipt = close_week(series, friday, reader=reader)
                receipt["retry"] = retry_compare(updated)
                target = root / "weeks" / (friday + ".json.gz")
                require(not target.exists() and track(updated) == receipt["snapshot"], "EXISTING_WEEK")
                last = reports[-1][2] if reports else {}
                for key, variants in receipt["snapshot"].items():
                    for case, account in variants.items():
                        difference(account, last.get(key, {}).get(case, {}), receipt["added"])
                weekly_pp_budget.report(updated, [r[0] for r in reports] + [friday])
                replace(target, receipt)
                cursor, series = friday, updated
                reports.append((friday, receipt["added"], receipt["snapshot"]))
        except Exception as exc:
            code = "BLOCKED" if denied(exc) else "ERROR"
            if code == "BLOCKED":
                replace(root / "BLOCKED", b"Review provider access locally before resuming.\n")
            # Never retain a provider exception string, account name, URL or any raw market detail.
            return report(root, now, code, cursor, series, reports, "DATA_OR_REPLAY_CHECK")
        return report(root, now, STALE if len(due) > limit else "CURRENT", cursor, series, reports)


def bootstrap():
    data = fetch(BRIDGE.isoformat(), "2026-12-23", "PROBE")
    require([r["day"] for r in data["series"]] == ["2026-12-22", "2026-12-23"], "NO_BRIDGE")
    require(all(v["main_days"] == 2 for v in data["coverage"].values()), "NO_CONTEXT")
    # Confirm covered days, without publishing or scoring the already seen signals.
    publish(WORK / "bridge.json", dict(first=data["first"], last=data["last"], coverage=data["coverage"], scored=[]))
    src.log("bridge", data["first"], data["last"], "scored", 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--due", action="store_true")
    modes.add_argument("--verify", action="store_true")
    modes.add_argument("--bridge", action="store_true")
    args = parser.parse_args()
    if args.bridge:
        bootstrap()
    else:
        state = cycle(WEEKLY, datetime.now(UTC), verify=args.verify)
        src.log("weekly", state["state"], state.get("through"), state.get("days"))
        if state["state"] in ("BLOCKED", "ERROR"):
            raise SystemExit(2)


if __name__ == "__main__":
    src.scoped(main)
