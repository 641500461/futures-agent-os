"""There must never be a second open or an attempt at a different rule after a miss."""

from types import SimpleNamespace
from session_source import prior
from watch_capacity import select, path_for, increment, PP, CORN, FUEL
from collections import Counter


def proposal(risk=1000, reserve=10000):
    return dict(risk=risk, reserve=reserve, paths={"base": "band", "delay": {"one": 1}})


def test_priority_excludes_later_information():
    a, b, c = proposal(), proposal(), proposal()
    c["paths"] = b["paths"] = None
    count = Counter()
    assert select([(PP, a), (CORN, b), (FUEL, c)], prior.START, count) == (PP, a)
    assert count["competing"] == 2
    a["risk"] = 100001
    b["reserve"] = prior.START + 1
    assert select([(PP, a), (CORN, b), (FUEL, c)], prior.START, count) == (FUEL, c)
    assert count["budget"] == count["capital"] == 1


def test_only_fuel_may_retry_and_only_after_matching_failure():
    v = proposal()
    for x in (PP, CORN):
        assert path_for(x, v, True) == ("band", False)
    assert path_for(FUEL, v, False) == ("band", False)
    assert path_for(FUEL, v, True) == ({"one": 1}, True)
    v["paths"]["base"] = {"first": 1}
    assert path_for(FUEL, v, True) == ({"first": 1}, False)


def test_displaced_executions_and_new_ones_count_toward_the_difference():
    def book(t, n):
        return SimpleNamespace(
            days=["a", "b", "c"],
            net=n,
            orders=[SimpleNamespace(begin=i, key=k, priced=SimpleNamespace(net=w)) for i, k, w in t],
        )

    a = book([(0, PP, 12), (1, CORN, 300)], [12, 300, 0])
    b = book([(0, PP, 12), (2, FUEL, 100)], [12, 0, 100])
    result = increment(a, b, None)
    assert result["net"] == -200 and result["added"] == 1 and result["lost"] == 1 and result["same"] == 1
    assert result["added_net"] == 100 and result["lost_net"] == 300
