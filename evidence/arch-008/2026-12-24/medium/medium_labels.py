"""Chinese captions for this research release. Calculations remain in integer fen."""

from __future__ import annotations
from medium_source import NAMES, CASES, STOPS, require
from medium_rules import LOCAL, LABELS
from swing_book import stamp

MARKETS = {**NAMES, "all": "十品种共用资金"}
TYPES = {"hour": "前一小时", "wide": "日波幅", "annual": "按年选择"}
REGIMES = {"quiet": "低波", "normal": "常态", "turbulent": "高波"}
EXITS = {"roll": "换月", "cut": "年度或样本结束", "stop": "保护退出", "time": "到期"}
SCENARIOS = dict(
    base="基础",
    double="每边两跳",
    stress="费用和滑点加压",
    delay="延迟十五分钟",
    combined="延迟并加压",
    shorter="持有上限缩短",
    longer="持有上限延长",
    reverse="反向",
    thin="薄量盈利归零",
    quarter="十五分钟撮合",
)
REASONS = {
    "sample": "不足30笔",
    "years": "盈利年份不足5年",
    "ending": "最后两年未分别盈利",
    "without_three": "剔除最大三笔盈利后未盈利",
    "direction": "未胜过反向",
    "funded": "保证金不足",
    "budget": "风险超限",
    "frequency": "逐年或近两年笔数不足",
    "halves": "盈利半年不足7个",
    "periods": "分阶段表现不稳",
    "stress_test": "近两年加压未盈利",
    "concentration": "净额非正或最佳年贡献超六成",
    "stress_ex3": "加压后剔除前三笔未盈利",
    "quarter_risk": "十五分钟风险超限",
    "individual": "单项统计未通过",
    "family": "220项校正未通过",
    "strong": "1000项敏感性未通过",
    **{k: v + "未盈利" for k, v in SCENARIOS.items()},
}
require(tuple(SCENARIOS) == CASES and tuple(TYPES)[:2] == STOPS, "LABELS")
EXTRAS = {"annual": "年度择一", "long": "固定做多", "short": "固定做空"}
TITLES = {**LABELS, **EXTRAS}
DETAIL = {
    "trend": "20、60、120 日及周线同向，60 日标准化动量绝对值至少 0.5。",
    "persist": "把最近 120 日拆成互不重叠的 60、40、20 日三段，三段同向并站在 55 日均线同侧。",
    "cross": "综合强弱前两位做多、后两位做空，要求周线和近 20 日同向，临界同分不入选。",
    "residual": "只用较早 105 日估计与参照市场的关系。最近 20 日超出参照的动量达到一单位，且在 24 日均线同侧。",
    "fade": "先看周区间边沿收复或前周极端位置，短期走向相反后，末小时和末刻钟确认回摆，最多 8 个交易日。",
    "specific": "每个品种单独固定方向条件。共用账户按各自条件发出候选，再从预算允许的品种中择一。",
    "avoid": "沿用三段中期趋势。波动位于此前同品种窗口的最高四分之一区域时暂停入场。",
    "switch": "低波做周边沿回摆，常态做三段中期趋势，高波等待。持仓期间维持原来的保护。",
    "follow": "低波做周边沿回摆，常态按十品种强弱，高波做三段中期趋势。",
    "blend": "三段中期趋势与十品种相对强弱必须发出相同方向。",
    "annual": "每年仅用此前完整年度，按已冻结筛选条件选一条或全年空仓。计分始于 2023 年。",
}
SPECIFIC = {
    "DCE.pp": "60 日与周线同向，燃料油 20 日沿同方向走强，聚丙烯近五日还没有明显追涨或追跌。",
    "CZCE.CF": "9 至 12 月观察放量及中期同向，其他月份在前一周边沿尝试反向收复。",
    "DCE.c": "与豆粕的 20 日强弱差和周区间收复方向相反，要求收盘前出现回转。",
    "SHFE.fu": "20 日走势领先或落后聚丙烯与豆油，周线实体和日内收盘位置同向。",
    "SHFE.au": "60 日与周线同向，20 日走势相对沪铜继续分化。",
    "SHFE.cu": "铜的 20 日与 60 日同向、铁矿石同侧，铜近五日持仓量增加。",
    "DCE.lh": "生猪相对玉米与豆粕出现较大偏离并减仓，收盘转回时尝试短波段。",
    "DCE.i": "周线与 60 日同向，五日反向且减仓，等日内收盘位置回到原方向。",
    "DCE.m": "豆粕相对豆油的 20 日强弱差明显，周线和成交活跃度确认。",
    "DCE.y": "油粕强弱差与燃料油方向一致，豆油 20 日与 60 日方向吻合。",
}


def title(p, key):
    return LOCAL[p] if key == "specific" and p in LOCAL else TITLES[key]


def words(p, key):
    return SPECIFIC[p] if key == "specific" and p in SPECIFIC else DETAIL[key]


def cny(cash):
    if cash is None:
        return ""
    require(type(cash) is int, "NON_FEN")
    return ("-" if cash < 0 else "") + str(abs(cash) // 100) + "." + f"{abs(cash) % 100:02d}"


def point(t):
    return stamp(t)
