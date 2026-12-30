"""Synthetic cases verify window boundaries without fitting to a historical return."""

from types import SimpleNamespace as Bag
import pytest
import slow_rules as s
from slow_collect import market
from slow_audit import duration


def bar(d, p, volume=1):
    return [d, 0, p, p + 1, p - 1, p, volume, 1]


def run(i=220, history=160, bad=0):
    h = [bar(market.minute(s.DAYS[d]), 1000 + d) for d in range(i - 61, i)]
    am = [bar(market.minute(s.DAYS[i], slot), 1000 + i + j) for j, slot in enumerate((540, 555, 570, 585))]
    a = Bag(am=am, tr14=28, ref=am[-1][5])
    far = [bar(x[0], x[5] - 10) for x in h[-6:]]
    if bad == 1:
        far[-1][0] += 1440
    if bad == 2:
        far[-2][6] = 0
    if bad == 3:
        am.append(bar(am[-1][0] + 15, 9980))
    return s.features(s.PP, a, h, s.DAYS[i - history : i], list(range(history)), i, [], am[:4], far)


def test_lookback_and_deferred_history():
    assert run(history=120) == {"warm": 1}
    q = run()
    assert q["half"] == q["week"] == q["positive"] == q["d60"] == q["trend"] == 1
    assert q["slope"] == q["turn"] == q["night"] == 0
    assert all(v in (-1, 0, 1) for v in q.values())
    assert s.vote(s.PP, q)["L4"] == 1


@pytest.mark.parametrize("mode", [1, 2, 3])
def test_misaligned_or_incomplete_data_stop(mode):
    with pytest.raises(ValueError):
        run(bad=mode)


def test_duration_in_exchange_dates():
    dates = [0, 1, 4, 5, 11, 12, 19, 20, 40]
    rows = [dict(nights=d, net=1, side=1) for d in dates]
    value = duration("L1", rows)
    assert value["maximum"] == 40 and value["carried"] == 8 and value["median"] == 11
    assert value["longest_net"] == 4 and value["buckets"]["month"]["count"] == 2
    with pytest.raises(ValueError):
        duration("S1", rows)
    with pytest.raises(ValueError):
        duration("L1", [dict(nights=1, net=-1, side=-1)])
