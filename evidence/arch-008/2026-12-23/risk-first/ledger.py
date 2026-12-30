"""Sequential one-lot cash books. A proposal never gets order or model capabilities."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from itertools import groupby
from typing import NamedTuple
from riskbase import (
    START,
    MARGIN_LIMIT,
    LOSS_LIMIT,
    DAY_LIMIT,
    DAY_DIV,
    SINGLE_DIV,
    SNAPSHOT_CAP,
    SLOTS,
    SCALES,
    NAMES,
    POOLS,
    DELAYS,
    require,
    fee_mult,
    old,
)
from triggers import Back, Features, signal
from intraday import Gate, Result
from harvest import code_valid


class Case(NamedTuple):
    title: str
    delay: int = 3
    scale: int = 100
    skid: int = 1
    stress: bool = False


CASES = {
    "base": Case("主情景"),
    "project": Case("项目原费率"),
    "double": Case("每边两跳", skid=2),
    "stress": Case("成本加压", skid=2, stress=True),
    "later": Case("等五分钟", delay=5),
    "combined": Case("延迟及成本加压", delay=5, skid=2, stress=True),
    "thin": Case("薄量盈利归零"),
    "snapshot": Case("再限 998.66 元"),
    "reverse": Case("反向重算"),
    "unfiltered": Case("撤去状态过滤"),
    "loose": Case("触发幅度八折", scale=80),
    "tight": Case("触发幅度提高两成", scale=120),
}


def half(day):
    return day[:4] + ("H1" if day[5:7] <= "06" else "H2")


def clock(key):
    h, m = map(int, SLOTS[key].split(":"))
    return (h * 60 + m - 21 * 60) % (24 * 60)


class Trial(NamedTuple):
    gate: Gate
    paths: tuple


class Event(NamedTuple):
    code: str
    side: int
    scores: tuple  # one direction, state and magnitude eligibility per registered trigger multiplier
    primary: Trial | None
    reverse: Trial | None


class Day(NamedTuple):
    date: str
    product: str
    symbol: str
    full: bool
    back: Back | None
    events: dict
    minutes: int
    night: int


def decode_trial(raw, p, d):
    gate, paths = raw
    gate = Gate(*gate)
    require(
        gate.risk > 0
        and gate.capital >= gate.margin > 0
        and gate.stop_ticks >= 4
        and 0 < gate.band_ticks * 2 < gate.stop_ticks
        and 0 <= gate.target_ticks <= 2 * gate.stop_ticks
        and (gate.target_ticks > 0 or gate.reward <= 0),
        "BAD_GATE",
    )
    require(len(paths) == (2 if gate.reward > 0 else 0), "BAD_VARIANTS")
    out = []
    for item in paths:
        if isinstance(item, str):
            require(item in ("no_exit", "no_print", "expired", "band", "gap_before"), "BAD_REASON")
            out.append(item)
        else:
            v = Result(*item)
            unit = old.tick(p, d) * old.economics(p).mult
            require(
                v.kind in ("time", "stop", "target")
                and v.slip == 2 * unit
                and v.gross % unit == 0
                and min(v.fee, v.fee2, v.project) >= 0
                and v.project <= v.fee
                and v.risk <= gate.risk
                and v.margin <= gate.margin
                and v.capital <= gate.capital,
                "INVALID_EXECUTION",
            )
            out.append(v)
    return Trial(gate, tuple(out))


def decode(p, row):
    stamp, s, total, night, hours, background, points = row
    d = date.fromisoformat(stamp)
    require(
        code_valid(p, s, d)
        and night >= 0
        and night + sum(hours) == total
        and all(0 <= v <= m for v, m in zip(hours, (75, 60, 90), strict=True)),
        "BAD_DAY",
    )
    context = Back(*background) if background else None
    require(not points or context is not None, "MISSING_DAY_CONTEXT")
    events = {}
    for rule, x in points.items():
        require(rule in POOLS[p], "WRONG_RULE")
        f = Features(*x[0])
        scores = tuple(signal(rule, context, f, scale) for scale in SCALES)
        sides = {s for s, _ in scores} - {0}
        if sides:
            require(len(x) == 4 and sides == {x[1]} and x[1] in (-1, 1), "WRONG_TRIGGER")
            events[rule] = Event(rule, x[1], scores, decode_trial(x[2], p, d), decode_trial(x[3], p, d))
        else:
            require(len(x) == 1, "EXTRA_TRIGGER")
            events[rule] = Event(rule, 0, scores, None, None)
    return Day(stamp, p, s, hours == [75, 60, 90], context, events, total, night)


def load(data):
    table = {}
    for p in NAMES:
        if p not in data:
            continue
        seq = [decode(p, row) for row in data[p]]
        dates = [x.date for x in seq]
        require(dates and sorted(set(dates)) == dates, "DATE_ORDER")
        table[p] = seq
    return table


def caps(balance, start, case):
    draw = max(0, start - balance)
    room = max(0, min(start // DAY_DIV, DAY_LIMIT) - draw)
    limit = min(LOSS_LIMIT, max(balance, 0) // SINGLE_DIV, room)
    return min(limit, SNAPSHOT_CAP) if case == "snapshot" else limit


def reject(gate, cash, cap):
    if gate.risk > cap:
        return "risk"
    if gate.margin > MARGIN_LIMIT or gate.capital > cash:
        return "funds"
    if gate.reward <= 0:
        return "reward"
    return None


def settlement(p, item, case):
    sc = CASES[case]
    fee = item.fee if sc.skid == 1 else item.fee2
    if sc.stress:
        fee *= fee_mult(p)
    if case == "project":
        fee = item.project
    drag = sc.skid * item.slip
    adjustment = max(0, item.gross - fee - drag) if case == "thin" and item.thin else 0
    return fee, drag, adjustment, item.gross - fee - drag - adjustment


class Deal(NamedTuple):
    date: str
    product: str
    symbol: str
    code: str
    side: int
    delay: int
    end: int
    kind: str
    gross: int
    fee: int
    slip: int
    adjustment: int
    net: int
    before: int
    cap: int
    reserve: int
    capital: int
    entry_risk: int
    margin: int
    jump: int
    thin: int
    both: int
    partial: int
    trend: int
    volatility: int
    stop_ticks: int
    target_ticks: int
    band_ticks: int

    @property
    def after(self):
        return self.before + self.net

    @property
    def time_out(self):
        # Minutes from the signal day 21:00, collapsing non-trading weekend nights.
        minutes = (clock(self.code) + self.end + 1260) % 1440
        return f"{minutes // 60:02d}:{minutes % 60:02d}"

    @property
    def time_in(self):
        return (clock(self.code) + self.delay + 1260) % 1440


@dataclass
class Ledger:
    case: str
    start: int = START
    daily: dict = field(default_factory=dict)
    deals: list = field(default_factory=list)
    stages: Counter = field(default_factory=Counter)
    slots: dict = field(default_factory=lambda: defaultdict(Counter))
    history: list = field(default_factory=list)
    broken: str | None = None

    @property
    def cash(self):
        return self.deals[-1].after if self.deals else self.start

    def cut(self, begin, end="9999"):
        require(not self.broken or self.broken >= begin, "CUT_BROKEN_LEDGER")
        m = Ledger(self.case, self.start + sum(v for k, v in self.daily.items() if k < begin))
        m.daily = {k: v for k, v in self.daily.items() if begin <= k < end}
        m.deals = [x for x in self.deals if begin <= x.date < end]
        m.broken = self.broken if self.broken and self.broken < end else None
        for key, day, reason in self.history:
            if begin <= day < end:
                m.add(key, day, reason)
        return m

    def add(self, key, day, why):
        self.stages[why] += 1
        self.slots[key][why] += 1
        self.history.append((key, day, why))


def compete(book, entries, only=None):
    """Never decide between same-time candidates using future fills. A submitted attempt blocks ties."""
    today = entries[0].date
    require(all(x.date == today for x in entries) and today not in book.daily, "DUPLICATE_DAY")
    share = book.cash
    case = book.case
    sc = CASES[case]
    priority = {p: i for i, p in enumerate(NAMES)}
    queue = sorted(
        (clock(code), priority[d.product], code, d)
        for d in entries
        for code in POOLS[d.product]
        if only is None or only == code
    )
    busy = -1
    traded = set()
    for now, _, code, d in queue:
        key = (d.product, code)
        book.add(key, today, "scheduled")
        if d.back is None or code not in d.events:
            book.add(key, today, "data")
            continue
        event = d.events[code]
        side, regime = event.scores[SCALES.index(sc.scale)]
        if not side:
            book.add(key, today, "silent")
            continue
        book.add(key, today, "raw")
        if not regime and case != "unfiltered":
            book.add(key, today, "veto")
            continue
        if d.product in traded:
            book.add(key, today, "already")
            continue
        if now <= busy:
            book.add(key, today, "occupied")
            continue
        chosen = event.primary
        if case == "reverse":
            side = -side
            chosen = event.reverse
        cash = book.cash
        cap = caps(cash, share, case)
        reason = reject(chosen.gate, cash, cap)
        if reason:
            book.add(key, today, reason)
            continue
        book.add(key, today, "submitted")
        busy = now + sc.delay
        item = chosen.paths[DELAYS.index(sc.delay)]
        if isinstance(item, str):
            book.add(key, today, item)
            if item == "no_exit":
                book.broken = today
                return
            continue
        require(
            item.end >= sc.delay and item.risk <= cap and item.capital <= cash and item.margin <= MARGIN_LIMIT,
            "UNSAFE_FILL",
        )
        fee, slip, adjust, net = settlement(d.product, item, case)
        deal = Deal(
            today,
            d.product,
            d.symbol,
            code,
            side,
            sc.delay,
            item.end,
            item.kind,
            item.gross,
            fee,
            slip,
            adjust,
            net,
            cash,
            cap,
            chosen.gate.risk,
            chosen.gate.capital,
            item.risk,
            item.margin,
            item.jump,
            item.thin,
            item.both,
            int(not d.full),
            d.back.trend,
            d.back.volatility,
            chosen.gate.stop_ticks,
            chosen.gate.target_ticks,
            chosen.gate.band_ticks,
        )
        # The scheduled open can also gap beyond a resting stop, even without
        # an earlier touch. Keep its actual loss in the breach count.
        require(net >= -item.risk or item.jump or item.kind == "time", "LOSS_BEYOND_STRESSED_STOP")
        book.deals.append(deal)
        traded.add(d.product)
        # A Friday evening and Monday day session share a single trading date.
        # The raw elapsed minutes contain the weekend, the decision clock does not.
        busy = (now + item.end) % 1440
        require(now + sc.delay <= busy <= 1077, "INVALID_CLOSE_CLOCK")
        book.add(key, today, "filled")
    book.daily[today] = book.cash - share


def replay(seq, case="base", only=None, start=START, assignment=None):
    book = Ledger(case, start)
    require(only is None or assignment is None, "TWO_POLICIES")
    for row in seq:
        rule = only
        if assignment is not None:
            rule = assignment[half(row.date)]
            if not rule:
                book.daily[row.date] = 0
                continue
        compete(book, [row], rule)
        if book.broken:
            break
    return book


def shared(table, case="base", start=START):
    book = Ledger(case, start)
    all_days = sorted((row for seq in table.values() for row in seq), key=lambda x: x.date)
    for _, by_day in groupby(all_days, key=lambda x: x.date):
        compete(book, list(by_day))
        if book.broken:
            break
    return book
