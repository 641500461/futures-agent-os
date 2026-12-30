from datetime import date, timedelta
import math
import pytest
import numpy as np

from riskbase import START, MARGIN_LIMIT, LOSS_LIMIT
from ledger import caps, reject, shared, replay, load, Event, Day, Trial, Gate, Result, half
from assessment import sample, measures, previous, shortlist, walk, statistic
from triggers import Back

PP = "DCE.pp"
BASE = Gate(20000, 30000, 500000, 505000, 24, 3, 48)
WIN = Result(340, "time", 8000, 200, 200, 1000, 0, 0, 0, 18000, 500000, 150, 490000)


def point(day="2024-01-03", code="gap", p=PP, result=WIN, gate=BASE, regime=True, late=None):
    trial = Trial(gate, (result, late or result))
    event = Event(code, 1, ((1, regime),) * 3, trial, trial)
    return Day(day, p, "DCE.pp2405", True, Back(0, 0, 0, 10000, 0, 0), {code: event}, 345, 120)


def test_cents_and_pretrade_limits():
    assert caps(START, START, "base") == LOSS_LIMIT
    assert caps(START - 123456, START, "base") == 99876
    assert caps(START, START, "snapshot") == 99866
    assert caps(START - 999999, START, "base") == 1
    assert caps(START - 1000000, START, "base") == 0
    assert reject(BASE, BASE.capital, BASE.risk) is None
    assert reject(BASE, BASE.capital - 1, BASE.risk) == "funds"
    assert reject(BASE, START, BASE.risk - 1) == "risk"
    assert reject(BASE._replace(reward=0), START, BASE.risk) == "reward"
    assert reject(BASE._replace(margin=MARGIN_LIMIT + 1), 2 * START, BASE.risk) == "funds"


def test_dynamic_risk_before_open_not_after():
    rows = [point(result=WIN._replace(gross=-14000)), point(day="2024-01-04", gate=BASE._replace(risk=99999))]
    b = replay(rows)
    assert len(b.deals) == 1 and b.stages["risk"] == 1
    assert list(b.daily.values()) == [-15200, 0]
    assert b.cash == START - 15200
    assert b.cut("2024-01-04").start == b.cash


def test_scenarios():
    d = point(result=WIN._replace(thin=1), late="band")
    assert replay([d]).cash - START == 6800
    assert replay([d], "project").cash - START == 6850
    assert replay([d], "double").cash - START == 5800
    assert replay([d], "stress").cash - START == 5600
    assert replay([d], "thin").cash - START == 0
    assert replay([d], "combined").stages["band"] == 1
    assert replay([point(p="DCE.i")], "stress").cash - START == 5200
    bad = point(result=WIN._replace(gross=-2000, thin=1))
    assert replay([bad], "thin").cash - START == -3200
    assert replay([point(regime=False)]).stages["veto"] == 1
    assert replay([point(regime=False)], "unfiltered").stages["filled"] == 1


def test_competing_entries_do_not_know_future_fill():
    second = point(p="DCE.c")
    b = shared({"DCE.c": [second], PP: [point(result="expired")]})
    assert not b.deals and b.stages["occupied"] == 1
    missing = point(gate=BASE._replace(risk=LOSS_LIMIT + 1))
    assert shared({PP: [missing], "DCE.c": [second]}).deals[0].product == "DCE.c"


def test_friday_night_exit_releases_monday_capacity():
    # 22:00 Friday to 09:10 Monday, 5 minutes before another decision.
    day = "2026-12-21"
    late = point(day, "night", "SHFE.fu", WIN._replace(end=2 * 1440 + 670, kind="target"))
    am = point(day)
    b = shared({PP: [am], "SHFE.fu": [late]})
    assert len(b.deals) == 2 and b.deals[0].time_out == "09:10"
    assert b.deals[0].after == b.deals[1].before
    same = point(day, "night", "SHFE.fu", WIN._replace(end=2 * 1440 + 675, kind="target"))
    assert len(shared({PP: [am], "SHFE.fu": [same]}).deals) == 1


def test_one_fill_not_one_attempt():
    first = point()
    second = point(code="fade", result=WIN._replace(end=295))
    for r, n in [(WIN, 1), ("no_print", 2), ("expired", 2)]:
        trial = point(result=r)
        d = first._replace(events={**trial.events, **second.events})
        b = replay([d])
        assert b.stages["submitted"] == n and len(b.deals) == 1
        assert b.deals[0].code == ("fade" if n == 2 else "gap")


def test_no_exit_invalidates_earlier_gains():
    b = replay([point(), point("2024-01-04", result="no_exit")])
    assert not measures(b)["complete"] and measures(b)["net"] is None
    t = point(result=WIN._replace(gross=-105000))
    assert measures(replay([t]))["breach"] == 1


def test_bad_issued_receipts():
    with pytest.raises(ValueError, match="UNSAFE_FILL"):
        replay([point(result=WIN._replace(risk=120000))])
    with pytest.raises(ValueError, match="BAD_DAY"):
        load({PP: [["2024-01-03", "DCE.pp2401", 225, 0, [75, 60, 90], [], {}]]})


def test_bootstrap_agrees_with_direct_rotation():
    v = list(range(-21, 14))
    w = 10
    draws = 971
    rng = np.random.default_rng(np.random.SeedSequence([20261223, 0, w]))
    offsets = rng.integers(len(v), size=(draws, len(v) // w + 1))
    scores = sorted(sum(v[(row[i // w] + (i % w)) % len(v)] for i in range(len(v))) for row in offsets)
    b = sample(v, PP, w, draws=draws)
    assert b["low"] == scores[math.ceil(draws * 0.005) - 1]
    assert b["below"] == sum(x <= 0 for x in scores)
    assert abs(statistic(v) - np.mean(v) / np.std(v) * math.sqrt(len(v))) < 1e-9


def test_rolling_does_not_see_evaluation_data():
    assert previous("2024H2") == ["2022H2", "2023H1", "2023H2", "2024H1"]
    seq = [
        point((date(2022, 1, 1) + timedelta(days=k)).isoformat(), result=WIN._replace(gross=9500 + k % 10))
        for k in range(1000)
    ]
    train = [a for a in seq if a.date < "2024"]
    assert shortlist(PP, train, "2024H1")["choice"] == "gap"
    with pytest.raises(ValueError, match="TRAIN_LEAK"):
        shortlist(PP, seq, "2024H1")
    a, first = walk(PP, seq)
    b, second = walk(PP, train + [point(d.date, result=WIN._replace(gross=-1000)) for d in seq[len(train) :]])
    assert a["log"][0] == b["log"][0] and first["base"].cash > second["base"].cash
    assert b["log"][1]["choice"] is None
    assert sum(x for d, x in second["base"].daily.items() if half(d) == "2024H2") == 0


def test_second_ledger_detects_account_drift():
    import inspector

    seq = [point(), point("2024-01-04", result=WIN._replace(gross=-15000))]
    source = inspector.mapped({PP: seq})
    book = replay(seq)
    assert inspector.audit(book, source)["closed"] == 2
    t = book.deals[-1]
    book.deals[-1] = t._replace(net=t.net + 3)
    with pytest.raises(ValueError, match="RECONCILE_FEES"):
        inspector.audit(book, source)
    book.deals[-1] = t
    book.stages["veto"] += 1
    with pytest.raises(ValueError, match="TALLIES"):
        inspector.audit(book, source)


def test_foresight_in_another_market_does_not_affect_entry():
    import inspector

    day = "2026-12-21"
    row = point(day)
    for outcome in (WIN, WIN._replace(gross=-12000), "expired"):
        competing = point(day, p="DCE.c", result=outcome)
        table = {PP: [row], "DCE.c": [competing]}
        b = shared(table)
        assert b.deals == replay([row]).deals
        assert inspector.audit(b, inspector.mapped(table))["closed"] == 1


def test_full_and_late_cash_reconcile():
    seq = [point("2023-12-29"), point("2024-01-03", result=WIN._replace(gross=-14000)), point("2024-01-05")]
    full = replay(seq)
    recent = full.cut("2024")
    assert measures(recent)["dd"] == 15200
    assert recent.cash == full.cash
    assert recent.start == START + 6800
    assert measures(recent)["halves"] == {"2024H1": -8400}
