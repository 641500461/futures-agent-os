"""Signal choice, risk and settlement stay separate. The old cashbook checks admission before accessing paths."""

from __future__ import annotations
from dataclasses import dataclass
from session_source import CASES, CLOCKS, SPEC, STUDY, PRODUCTS, NAMES_BY_SLOT, prior, require, read
from session_rules import DESIGNS
from session_paths import VARIANTS, unpack
from cashbook import operate


@dataclass(frozen=True)
class Policy:
    slot: int
    rule: int
    flat: bool

    @property
    def tag(self):
        return ("AM", "PM", "END")[self.slot] + ("1", "2", "R")[self.rule] + ("_day" if self.flat else "_swing")

    @property
    def style(self):
        return "日内" if self.flat else "波段"

    def text(self, p):
        return (
            DESIGNS[p][2 * self.slot + self.rule]
            if self.rule != 2
            else (
                f"{NAMES_BY_SLOT[self.slot]}逐年估计",
                "过去完整年份分方向估算扣费后净额与事前风险的比值，较高一边超过 0.05 才尝试。",
            )
        )


def family(numbers):
    return tuple(Policy(c, r, m) for c in range(3) for r in numbers for m in ((False, True) if c < 2 else (False,)))


FIXED = family((0, 1))
RIDGE = family((2,))
ALL = {k.tag: k for k in (*FIXED, *RIDGE)}
require(len(FIXED) * len(PRODUCTS) == SPEC["fixed"] and len(RIDGE) * len(PRODUCTS) == SPEC["adaptive"], "POLICY_SCOPE")
SCREENS = ("base", "stress", "delay")


def tape(p):
    return read(STUDY / "tapes" / (p + ".json.gz"))


def arm(item, side):
    require(side in (1, -1), "UNKNOWN_SIDE")
    return item[2 if side > 0 else 3]


@dataclass
class Access:
    p: str
    days: list
    index: int
    item: list
    sign: int
    flat: bool

    def __getitem__(self, variant):
        reverse = variant == "reverse"
        pos = VARIANTS.index("base" if reverse else variant)
        record = arm(self.item, -self.sign if reverse else self.sign)
        return unpack(self.p, self.days, self.index, record, pos + 4 * self.flat)


def instructions(p, rows, policy, learnt=None):
    """At most one policy per product and calendar day. An empty annual selection remains cash."""
    days = [r[0] for r in rows]
    require(days and days == sorted(set(days)), "DATES")
    seq = []
    ranking = {}
    for i, (d, s, reason, slots) in enumerate(rows):
        yr = d[:4]
        chosen = policy if isinstance(policy, Policy) else policy[yr]
        signal = {}
        if chosen:
            name = chosen.tag
            ranking[yr] = name
            trigger = slots[chosen.slot]
            if trigger is not None:
                if chosen.rule == 2:
                    side = learnt.get(d)
                else:
                    side = trigger[0][chosen.rule]
                if side:
                    a = arm(trigger, side)
                    b = arm(trigger, -side)
                    signal[name] = dict(
                        products=[p],
                        months=[s],
                        side=side,
                        risk=a[0],
                        reserve=a[1],
                        reverse_risk=b[0],
                        reverse_reserve=b[1],
                        paths=Access(p, days, i, trigger, side, chosen.flat),
                    )
                elif side == 0:
                    signal[name] = 0
        else:
            ranking[yr] = None
        seq.append(dict(day=d, events={p: signal}))
    return seq, ranking


def books_for(p, rows, policy, learnt=None, cases=CASES):
    series, keys = instructions(p, rows, policy, learnt)
    signals = sum(any(m.values()) for d in series for m in d["events"].values())
    books = {c: operate(series, p, keys, case=c) for c in cases}
    for book in books.values():
        count = book.stages
        require(
            sum(count[k] for k in ("budget", "capital", "band", "empty", "trades", "unresolved")) <= signals,
            "SIGNAL_MATCH",
        )
        require(book.cash == prior.START + sum(book.net), "CHECK_CASH")
    return books, signals


def yearly_choice(p, rows, year):
    years = sorted({r[0][:4] for r in rows})
    require(
        years == [str(y) for y in range(2021, year)] and year >= 2023 and rows[-1][0][:4] < str(year), "PICK_FUTURE"
    )
    report = {}
    allowed = []
    for item in FIXED:
        group, _ = books_for(p, rows, item, cases=SCREENS)
        m = group["base"].metric
        stress = group["stress"].metric
        delayed = group["delay"].metric
        score = min(m["ex3"], stress["net"], delayed["net"])
        clean = all(not b.incomplete and not b.metric["margin_call"] for b in group.values())
        ok = (
            clean
            and m["trades"] >= 12
            and min(m["counts"].values()) >= 2
            and not (m["breach"] or stress["breach"])
            and sum(v > 0 for v in m["annual"].values()) >= 2
            and score > 0
        )
        report[item.tag] = dict(
            trades=m["trades"],
            net=m["net"],
            stress=stress["net"],
            delay=delayed["net"],
            ex3=m["ex3"],
            score=score,
            eligible=ok,
        )
        if ok:
            allowed.append((-score, item.tag))
    return dict(selected=min(allowed)[1] if allowed else None, candidates=report)


def time_of(policy):
    end = CLOCKS[policy.slot]
    return f"{end // 60:02d}:{end % 60:02d}"
