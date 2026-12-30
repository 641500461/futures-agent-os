"""Boundary and information-set tests using artificial integer-fen opportunities."""

from collections import Counter
from dataclasses import replace
from quality_rules import PP, CF, Y, CU, HOG, START, Signal, Terms, MODES
from quality_book import schedule, target

S = Signal(10, PP, "AV", "core", "x", 645, -1, 28500, 890000, 500)
T = Terms(2400, 22000, 0, -1, -1, -1)


def size(s=S, t=T, m="normal", capital=START, dd=0, closed=0, committed=0):
    return target(s, t, m, capital, dd, Counter({s.p: closed}), committed)


def book(group, *events, active=(), mode="normal", realized=None):
    return schedule(START, START, realized or Counter(), group, mode, events, active, {s.key: T for s in events})


def test_marginal_ticks_and_pp_limit():
    assert size() == 4  # 5*285 + 4*4*5 > 1500
    assert size(replace(S, risk=28400)) == 5
    assert size(replace(S, risk=28401)) == 4
    assert size(m="wide") == 4
    assert size(m="duo") == 2
    assert size(m="small") == 3
    assert size(replace(S, reserve=5000000)) == 1
    assert size(replace(S, p=CU, reserve=7000000), m="wide") == 1
    assert size(replace(S, p=HOG, risk=440000)) == 1
    assert set(MODES) == {"one", "small", "normal", "wide", "duo", "cost", "trend", "calm", "earned", "local"}


def test_quantity_only_gates():
    assert size(m="calm", dd=499999) == 4 and size(m="calm", dd=500000) == 1
    assert size(m="cost", t=replace(T, friction=2850)) == 4
    assert size(m="cost", t=replace(T, friction=2851)) == 1
    assert size(m="cost", t=replace(T, gap=T.distance + 1)) == 1
    assert size(m="trend", t=replace(T, move20=0)) == 1
    assert size(m="trend", s=replace(S, side=1)) == 4
    assert size(m="earned", closed=29500) == 2
    assert size(m="earned", closed=29500, committed=1) == 1
    assert size(m="local", closed=-2) == 1
    assert size(m="local", closed=59000) == 3
    assert size(m="earned", capital=0) == 1
    assert book("single", S, mode="earned", realized=Counter({CF: 29500}))[0][3] == 2
    assert book("single", S, mode="local", realized=Counter({CF: 29500}))[0][3] == 1


def test_secondary_cannot_use_same_day_proceeds_or_outcomes():
    a = replace(S, p=CU, cut=600, risk=350000, side=1)
    b = replace(S, p=Y)
    assert book("single", a, S)[1][1] == "competing"
    assert book("all", a, S, b)[2][1] == "competing"
    assert book("all", S, S)[1][1] == "held"
    assert book("ppOnly", a, b)[1][1] == "condition"
    assert book("ppOnly", a, S)[1][3] == 4
    assert book("opposite", a, S)[1][1] == "attempt"
    assert book("prior", a, S)[1][1] == "condition"
    assert book("prior", S, active=[(replace(a, i=9), 350000, 900000)])[0][1] == "attempt"
    assert book("prior", S, active=[(replace(a, i=9, side=-1), 350000, 900000)])[0][1] == "condition"
    assert book("counter", a, replace(b, p=HOG))[1][1] == "condition"
    assert book("lightOnly", a, b)[1][1] == "attempt"


def test_aggregate_and_conditional_ceiling():
    a = replace(S, p=CU, risk=460000)
    assert book("all", a, S)[1][3] == 1
    assert book("all", replace(a, risk=480000), S)[1][1] == "joint"
    assert book("single", replace(S, risk=150001))[0][1] == "budget"
    assert book("spare", S, replace(S, p=Y, risk=150001))[1][1] == "sleeve"
    assert book("all", S, replace(S, p=Y, risk=150001))[1][1] == "attempt"
    assert book("spare", S, replace(S, p=CF), mode="earned", realized=Counter({Y: 29500}))[1][3] == 1
    assert book("all", replace(a, reserve=START), S)[1][1] == "capital"
