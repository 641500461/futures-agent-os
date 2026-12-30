"""Examine later publications only. Never put a later bar into a frozen decision."""

from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import text
from futures_agent_os.adapters.tqsdk_research_bars import read_research_bars

dt = datetime.fromisoformat


def fresh_pair(at, one, five):
    if not one or len(five) < 5:
        return False
    if any(dt(a["end"]) != dt(b["start"]) for a, b in zip(five[-5:-1], five[-4:], strict=True)):
        return False
    return all(
        0 <= (at - dt(rows[-1]["end"])).total_seconds() <= seconds + 60 for seconds, rows in ((60, one), (300, five))
    )


def bar_timing(c, items, config):
    assert c.scalar(text("show transaction_read_only")) == "on"
    assert config["selection_scope"] == "EVENT_PHASE"
    results = []
    for r in items:
        if (r["scan"].get("deterministic_entry") or {}).get("input_failure") != "STALE_COMPLETED_BAR":
            continue
        s = r["snap"]
        assert s["instrument"] == "DCE.LH2701"
        at = dt(s["snapshot_at"])
        phase_end = dt(s["phase_end"])
        horizon = min(phase_end, at + timedelta(seconds=120))
        publications = (
            c.execute(
                text("""select distinct published_at from fao.research_bar_publication
           where instrument=:symbol and purpose='RESEARCH' and published_at>:start and published_at<=:stop
           and published_at<:phase_end and metadata->>'duration_seconds' in ('60','300') order by 1"""),
                dict(symbol=s["instrument"], start=at, stop=horizon, phase_end=phase_end),
            )
            .scalars()
            .all()
        )
        original = s["research_bar_series"]
        age = {k: round((at - dt(original[k]["research_bars"][-1]["end"])).total_seconds(), 3) for k in ("60", "300")}
        result = dict(at=at.isoformat(), original_age_seconds=age, first_fresh_pair_after_seconds=None)
        for moment in [at, *publications]:
            by_duration = {}
            for series in config["series"]:
                sec = series["duration_seconds"]
                val = read_research_bars(
                    c,
                    Path(config["root"]),
                    instrument=s["instrument"],
                    as_of=moment,
                    phase_start=dt(s["phase_start"]),
                    phase_end=phase_end,
                    **series,
                )
                assert val["research_bar_decision_eligible"] is True
                bars = val["research_bars"]
                if moment == at:
                    assert bars[-1]["end"] == original[str(sec)]["research_bars"][-1]["end"]
                by_duration[sec] = bars
            if fresh_pair(moment, by_duration[60], by_duration[300]):
                assert moment > at
                result["first_fresh_pair_after_seconds"] = round((moment - at).total_seconds(), 3)
                break
        results.append(result)
    return results
