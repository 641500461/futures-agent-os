from medium_pairs import combination, simulate
from medium_source import INDEX, WEEK
from test_medium_book import row, leg, PP, C, FIRST, NoOutcome, feed


def matched(p, direction, outcomes, i=FIRST, risk=1000):
    e = row(p, direction * 2, outcomes, risk, i)
    e.stats.update(z20=direction, z120=direction, rank=direction, residual=direction * 1.2)
    e.votes.update(cross=(direction, False), residual=(direction, False))
    return e


def test_missed_leg_is_retained_and_cannot_generate_a_free_holding():
    rows = feed({FIRST: {PP: matched(PP, 1, {"h+main": leg([1000, 1000])}), C: matched(C, -1, {"h-main": "band"})}})
    ledger = simulate(rows, "extremes", "hour", "base")
    assert ledger["stats"]["single"] == 1
    assert ledger["stats"]["net"] == 1500
    assert ledger["episodes"][0]["misses"] == {C: "band"}


def test_pair_budget_applies_to_the_sum_before_lookup():
    g = {PP: matched(PP, 1, NoOutcome(), risk=60000), C: matched(C, -1, NoOutcome(), risk=40001)}
    result = simulate(feed({FIRST: g}), "cross", "hour", "base")
    assert result["stats"]["episodes"] == 0 and result["stats"]["reasons"]["budget"] == 1


def test_hedge_after_the_earlier_exit_is_not_credited_to_the_overlap():
    d = feed({FIRST: {PP: matched(PP, 1, {"h+main": leg([1000, 1000])}), C: matched(C, -1, {"h-main": leg([800])})}})
    result = simulate(d, "residual", "hour", "base")
    assert result["stats"]["complete"] == 1
    assert result["stats"]["tail"] == 750
    assert result["stats"]["net"] == 1800


def test_varying_overnight_schedules_are_not_simultaneous():
    i = INDEX["2021-08-02"]
    assert WEEK[i]
    g = {PP: matched(PP, 1, NoOutcome()), "DCE.lh": matched("DCE.lh", -1, NoOutcome())}
    assert combination(g, "extremes", i) == ([], 1)
