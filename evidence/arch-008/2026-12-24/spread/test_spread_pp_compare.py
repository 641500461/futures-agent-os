"""Changes measure funded new and displaced entries. Historical PP attribution is independent of weekly state."""

from copy import deepcopy
from spread_source import DAYS
from spread_pp_compare import pp, simulate, changes, describe
from test_spread_account import offer


def signal(tape, i, name, net, risk):
    p, k = name.split("/")
    label = offer(i, net, risk)
    label["products"] = [p]
    label["months"] = [p + "2105"]
    tape[i]["events"][p] = {k: label}
    return label


def tape():
    return [dict(day=d, events={}) for d in DAYS[:252]]


def test_loss_avoided_is_positive_and_does_not_change_other_limits():
    x = tape()
    signal(x, 0, pp.PP, [2000, 2500], 120000)
    signal(x, 1, pp.CORN, [-1000], 60000)
    signal(x, 2, pp.CORN, [5000], 125000)
    a, b = [simulate(x, (pp.PP, pp.CORN), "base", cap) for cap in (1000, 1500)]
    assert len(a.orders) == len(b.orders) == 1
    assert a.orders[0].key == pp.CORN and b.orders[0].key == pp.PP
    d = changes(a, b)
    delta = [v - u for u, v in zip(a.net, b.net, strict=True)]
    m = describe(a.days, delta, d)
    assert m["net"] == 5500 and m["ex1"] == 2500 and m["ex3"] == m["exyear"] == 0
    assert m["windows"]["weakest"] == 5500 and m["windows"]["count"] == 1


def test_fuel_retry_and_overcap_fuel_can_never_take_extra_pp_budget():
    x = tape()
    for i, risk in enumerate((105000, 95000)):
        e = signal(x, i, pp.FUEL, [6000], risk)
        leg = deepcopy(e["paths"]["base"])
        e["products"].append("DCE.pp")
        e["months"].append("DCE.pp2105")
        leg["costs"].append(leg["costs"][0])
        leg["marks"][0].append(-500)
        e["paths"] = {"base": "band", "delay": leg}
    a, b = [simulate(x, (pp.PP, pp.CORN, pp.FUEL), "base", cap) for cap in (1000, 1500)]
    assert changes(a, b) == [] and a.metric == b.metric and a.metric["trades"] == 1
    assert a.orders[0].micro == [1] and a.orders[0].begin == 1 and a.orders[0].cap == 100000
