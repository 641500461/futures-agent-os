"""Fixed 8+4 independent swing hypotheses per market, drafted before outcome extraction."""

from __future__ import annotations

from statistics import median

from swing_base import PRODUCTS, HOLDS, require

# Meaningful complements to the earlier close-to-close daily-reset and intraday candidates.
RULES = {
    "ribbon": ("rider", "日周均线排列", "8、24、55 日均线与四周相对八周方向一致，尾盘未逆向急变。"),
    "pivot": ("wave", "回踩均线再启动", "中期趋势中触及八日均线，收盘回到趋势侧，末小时顺向。"),
    "stair": ("wave", "高效率趋势延续", "近十日单向位移占总路程至少四成，三日动量、周线与尾盘同向。"),
    "band": ("short", "震荡区间回摆", "趋势效率低、三日收盘变化偏向一侧，在二十日区间边沿等 15 分钟反转。"),
    "spring": ("wave", "波动收缩后放量扩张", "前五日振幅收缩后放量扩张，日收盘破前十日边界，末小时不反向。"),
    "failed": ("short", "十日假突破", "刷新十日极值却收回箱内，收在当日反侧，最后 15 分钟确认。"),
    "rank": ("rider", "跨品种双周期强弱", "20 日和 60 日波幅标准化动量的综合排名在两端，周均线同向。"),
    "climax": ("short", "放量长影反转", "日内振幅放大并放量，长影、收盘位置和末小时出现反转。"),
    "flow": ("wave", "增仓趋势确认", "五日增仓，10 日趋势、高成交量、末小时和成交量加权均价方向一致。"),
    "release": ("short", "减仓衰竭回归", "五日减仓，短期剧烈位移后尾盘回撤，末五分钟未继续追价。"),
    "peer": ("short", "相关品种偏离回归", "相对指定同组品种的五日标准化变动偏离，末小时逆转，单腿测试。"),
    "leader": ("wave", "同组领涨领跌", "相对同组品种领先且站在二十日均线同侧，前周方向与尾盘确认。"),
    "slope": ("rider", "周线转向跟随", "近四周收盘重心与前四周相比已有位移，前周收盘偏向该侧，五日线确认。"),
    "shield": ("rider", "低波上行持有", "收盘在 55 日均线上方，近五日波动不高于二十日，尾盘没有走弱，只做多。"),
    "slide": ("rider", "弱势反弹失败", "五十五日均线下且周趋势转弱，反弹未能站上 24 日均线，只做空。"),
    "drift": ("wave", "午后趋势跨周", "先看四周方向，再看下午量价与收盘方向，末五分钟、末一分钟不背离。"),
    "sync": ("rider", "市场广度共振", "七成以上同组研究品种的二十日方向一致，本品种趋势与末小时配合。"),
    "reverse": ("short", "剧烈偏离后企稳", "价格离开 20 日均值超过 1.8 倍日波幅，末 15 分钟与末五分钟共同反向。"),
    "retake": ("wave", "周区间收复", "昨日越过上一个已结束周的高低点，随后收回，末小时确认回归。"),
    "burst": ("wave", "量能冲击延续", "成交量超过十日均量 1.4 倍，近三日方向、收盘与末一刻钟同向。"),
}
CORE = tuple(RULES)[:8]
ASSIGNED = {
    "DCE.pp": ("leader", "flow", "drift", "release"),
    "CZCE.CF": ("slope", "drift", "retake", "flow"),
    "DCE.c": ("peer", "reverse", "retake", "shield"),
    "SHFE.fu": ("leader", "release", "sync", "burst"),
    "SHFE.au": ("shield", "slope", "drift", "sync"),
    "SHFE.cu": ("flow", "slope", "peer", "sync"),
    "DCE.lh": ("slide", "release", "reverse", "retake"),
    "DCE.i": ("leader", "flow", "release", "burst"),
    "DCE.m": ("peer", "retake", "leader", "burst"),
    "DCE.y": ("peer", "drift", "slope", "reverse"),
}
PEERS = {
    "DCE.pp": ("SHFE.fu", "DCE.i"),
    "SHFE.fu": ("DCE.pp", "DCE.i"),
    "SHFE.cu": ("DCE.i", "SHFE.au"),
    "DCE.i": ("SHFE.cu", "DCE.pp"),
    "DCE.m": ("DCE.y", "DCE.c"),
    "DCE.y": ("DCE.m", "DCE.c"),
    "DCE.c": ("DCE.m", "DCE.y"),
}
POOLS = {p: CORE + ASSIGNED[p] for p in PRODUCTS}
require(all(len(set(v)) == 12 for v in POOLS.values()), "RULE_VARIETY")
require(set(RULES) == set().union(*POOLS.values()) and all(v[0] in HOLDS for v in RULES.values()), "NO_DORMANT_RULES")


def cross(snapshots):
    """Same cutoff, no forward returns. Reject ranks on unavailable or tied cutoffs."""
    scores = {p: s["d20"] + s["d60"] * 0.5 for p, s in snapshots.items() if s.get("d60") is not None}
    ranks = sorted(scores.values())
    for p, s in snapshots.items():
        s.update(rank=0, breadth=0, peer=None)
        if len(scores) == len(PRODUCTS):
            u = scores[p]
            s["rank"] = int(u > ranks[-3]) - int(u < ranks[2])
            s["breadth"] = sum(sign(t["d20"]) for t in snapshots.values())
        if p in PEERS and all(k in snapshots for k in PEERS[p]):
            s["peer"] = round(s["d5"] - median(snapshots[k]["d5"] for k in PEERS[p]), 4)


def sign(x):
    return int(x > 0) - int(x < 0)


def proposes(key, f, d):
    """Each feature is a prior-close value. d is +1 or -1, never an open-position label."""

    def a(k):
        return d * f[k]

    end = a("hour")
    last = a("q15")
    now = a("loc")
    high = a("week")
    short = a("d3")
    medium = a("d20")
    if key == "ribbon":
        return min(a("fast"), a("slow"), a("weekly")) > 0 and end > -0.2 and last > -0.12
    if key == "pivot":
        return a("slow") > 0.35 and a("touch8") > 0 and end > 0 and now > 0.2 and a("week") > -0.7
    if key == "stair":
        return a("eff") > 0.4 and short > 0.3 and high > 0 and end > 0 and last >= 0
    if key == "band":
        return abs(f["eff"]) < 0.32 and a("rsi") < -0.50 and a("channel") < -0.5 and last > 0
    if key == "spring":
        return f["prior_rel"] < 0.95 and f["vol"] > 1.1 and f["range"] > 1.0 and a("break10") > 0 and end >= 0
    if key == "failed":
        return a("failed") > 0 and now > 0.3 and last > 0
    if key == "rank":
        return a("rank") == 1 and medium > 0 and a("weekly") > 0 and end > -0.2
    if key == "climax":
        return f["range"] > 1.25 and f["vol"] > 1.2 and a("wick") > 0.25 and now > 0.2 and end > 0
    if key == "flow":
        return f["oi"] > 0.03 and a("d10") > 0.8 and f["vol"] > 1.0 and end > 0 and a("vw") > 0
    if key == "release":
        return f["oi"] < -0.03 and short < -0.8 and end > 0 and a("m5") >= 0
    if key == "peer":
        return f["peer"] is not None and a("peer") < -1.25 and end > 0 and last >= 0
    if key == "leader":
        return f["peer"] is not None and a("peer") > 1 and a("mid") > 0 and high > 0 and end > 0
    if key == "slope":
        return a("weekly") > 0.35 and a("wpos") > 0.25 and a("d5") > 0 and last > -0.10
    if key == "shield":
        return d > 0 and f["level55"] > 0 and f["rel"] <= 1 and end >= 0
    if key == "slide":
        return (
            d < 0
            and f["level55"] < 0
            and f["weekly"] < 0
            and f["level24"] < 0
            and (f["d3"] > 0 or f["body"] < 0)
            and end >= 0
        )
    if key == "drift":
        return a("weekly") > 0 and a("vw") > 0 and now > 0.2 and end > 0 and a("m5") >= 0 and a("m1") >= 0
    if key == "sync":
        return a("breadth") >= 4 and medium > 0 and end > 0 and last >= 0
    if key == "reverse":
        return a("mid") < -1.8 and last > 0 and a("m5") > 0
    if key == "retake":
        return a("retake") > 0 and end > 0 and now > 0
    if key == "burst":
        return f["vol"] > 1.4 and short > 0.25 and now > 0.4 and last > 0
    raise ValueError("MISSING_RULE")


def signals(product, fields):
    if fields is None:
        return {}
    out = {}
    for rule in POOLS[product]:
        hit = [d for d in (1, -1) if proposes(rule, fields, d)]
        require(len(hit) <= 1, "TWO_WAY_SIGNAL")
        if hit:
            out[rule] = hit[0]
    return out
