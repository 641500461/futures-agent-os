from types import SimpleNamespace
import pytest
from focus_clock import DAYS, CU, batches, until, triggers, wanted, execute, grouped, market, prior, TIMES
import focus_clock_source


def test_cu_dates_no_extra_markets_or_unnecessary_future_months():
    assert len(triggers()) == 90
    assert list(TIMES) == list(range(630, 646))
    assert len(batches()) == 43
    for v in batches():
        assert max(map(until, v)) - v[0] < 17
        assert all(s.startswith(CU) for s in wanted(v))
        for i in v:
            assert i <= until(i) <= i + 8
            assert DAYS[i][:4] == DAYS[until(i)][:4]
            assert set(range(i, until(i) + 1)) <= wanted(v)[prior.lots(CU, DAYS[i])[0]]


@pytest.mark.parametrize("side", [1, -1])
def test_first_exact_minute_respects_price_band_and_overnight_gap(side):
    i = next(iter(triggers()))
    step = 1000
    ref = 6000000
    first = market.minute(DAYS[i], 630)
    later = market.minute(DAYS[i], 1260)

    def bar(t, change):
        x = ref + side * change * step
        return [t, 1, x, x + step, x - step, x, 5, 1]

    slot = SimpleNamespace(
        products=(CU,),
        symbols=(prior.lots(CU, DAYS[i])[0],),
        refs=(ref,),
        bands=(step,),
        distance=5 * step,
        trail=10 * step,
        dirs=(side,),
    )
    tape = {i: [bar(first, 0), bar(first + 1, 2)], i + 1: [bar(later, -8)]}
    raw = execute(i, slot, tape, 630, i + 1)
    assert raw["reason"] == "stop" and raw["gap"] == 1 and sum(a[0] for a in raw["marks"]) == -40000
    assert execute(i, slot, tape, 631, i + 1) == "band"
    assert execute(i, slot, tape, 632, i + 1) == "empty"


def test_aggregate_ignores_filler_and_uses_first_actual_volume():
    a = [[660 + j, 1, 20 + j, 22 + j, 19 + j, 20 + j, int(j > 0), 10] for j in range(5)]
    assert grouped(a, 5) == [(660, 0, 21, 26, 20, 24, 4, 10)]
    assert len(grouped(a, 1)) == 4


def test_closed_replay_cannot_start_a_fresh_session(monkeypatch, tmp_path):
    file = tmp_path / "fake.json"
    file.write_text("{}")
    monkeypatch.setattr(focus_clock_source, "DATA", file)
    monkeypatch.setattr(focus_clock_source, "authorized", lambda: pytest.fail("unexpected provider"))
    monkeypatch.setattr(focus_clock_source, "validate", lambda x: x)
    focus_clock_source.run(True)
