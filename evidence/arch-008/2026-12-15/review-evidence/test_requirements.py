from old_requirements import ANNOTATIONS, classify, count_later
from datetime import datetime, timedelta
from decimal import Decimal as D

START = datetime.fromisoformat("2026-12-15T10:00:00+08:00")
END = START + timedelta(minutes=5)


def q(b, a, bs, az, t=60):
    tm = (START + timedelta(seconds=t)).isoformat()
    return dict(
        bid_price=str(b),
        ask_price=str(a),
        bid_size=str(bs),
        ask_size=str(az),
        event_time=tm,
        available_time=tm,
        as_of=tm,
        observation_sha256=str(t),
    )


def test_long_spread_and_20_percent_boundary():
    x = ANNOTATIONS["0eba2552"]
    assert classify(q(8328, 8329, 3, 2), x, D("1")) == (True, True, True)
    assert classify(q(8328, 8330, 3, 2), x, D("1")) == (True, False, False)
    assert classify(q(8329, 8330, 29, 20), x, D("1")) == (True, True, False)
    assert classify(q(8330, 8331, 3, 2), x, D(1)) == (False, False, False)


def test_short_bid_and_special_price_guard():
    x = ANNOTATIONS["05a5fa82"]
    assert classify(q(8949, 8950, 2, 3), x, D(1)) == (True, True, True)
    assert classify(q(8950, 8951, 2, 3), x, D(1)) == (True, False, False)
    assert classify(q(8948, 8950, 3, 2), x, D(1)) == (True, True, False)


def test_balanced_allowed_only_for_single_special_case():
    x = ANNOTATIONS["44b16f08"]
    assert classify(q(9368, 9369, 2, 2), x, D(1)) == (True, True, True)
    assert classify(q(9368, 9369, 2, 3), x, D(1)) == (True, True, False)


def test_never_includes_same_quote_or_expiry():
    x = ANNOTATIONS["44b16f08"]
    series = [q(9368, 9369, 3, 2, t) for t in (0, 61, 122, 240, 300)]
    assert count_later(series, x, D(1), START, END, 0) == [3, 3, 3, 3]
    assert count_later(series, x, D(1), START, END, 180) == [1, 1, 1, 1]
    assert count_later(series, x, D(1), START, END, 240) == [0, 0, 0, 0]


def test_exact_set():
    assert len(ANNOTATIONS) == 32
    assert sum(a.sequence for a in ANNOTATIONS.values()) == 16
