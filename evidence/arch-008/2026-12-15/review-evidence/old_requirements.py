"""Read-only audit of the 32 original invalid proposals, distinct from 5 replays.

The bands below are hand annotations of MODEL proposals only. They are not
raw books and are never supplied to a live agent, approval or execution API.
A one-sample match is a necessary filter; no path, trade or stop is inferred.
"""

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
from datetime import datetime, timedelta
from decimal import Decimal as D
from sqlalchemy import create_engine, text
from coverage_check import checked_quote, extract, malformed, group_id, DataRequirement, _quote_suffix_facts
from observe import PREVIOUS_END, TZ

dt = datetime.fromisoformat


@dataclass(frozen=True)
class A:
    instrument: str
    side: int
    lo: str
    hi: str
    width: int
    sequence: bool = False
    exact: bool = False
    special: str = ""


ANNOTATIONS = {
    "bf40a0e7": A("DCE.M2701", 1, "3190", "3200", 1),
    "0eba2552": A("DCE.Y2705", 1, "8329", "8330", 1, False, True, "bid_at_least_8328"),
    "e9d517b4": A("SHFE.CU2701", 1, "94000", "94100", 2),
    "685db4c3": A("SHFE.FU2701", -1, "3969", "3969", 1, True),
    "a71918e0": A("DCE.Y2705", 1, "8311", "8312", 1, False, True),
    "51fbdbcc": A("DCE.M2701", -1, "3180", "3190", 1),
    "f1b461cd": A("DCE.Y2705", 1, "8323", "8323", 1, True, True, "bid_8322"),
    "4d89f78e": A("SHFE.AU2702", 1, "809.40", "809.60", 5),
    "9c1c2d2f": A("DCE.Y2705", 1, "8380", "8390", 1),
    "48d29a9f": A("DCE.Y2705", 1, "8410", "8420", 1, True),
    "44b16f08": A("DCE.PP2701", 1, "9368", "9370", 1, False, True, "not_sell_heavy"),
    "c554c982": A("SHFE.CU2701", -1, "93890", "93890", 1, True),
    "70e22e63": A("DCE.PP2701", -1, "9438", "9440", 1),
    "b3e799a1": A("SHFE.AU2702", 1, "817.40", "817.60", 3),
    "afdd3831": A("DCE.PP2701", 1, "9502", "9502", 1, True, True, "bid_9501"),
    "18d50ad3": A("DCE.Y2705", 1, "8436", "8438", 1, True, True),
    "123c6993": A("SHFE.FU2701", -1, "3978", "3979", 1, True),
    "12778124": A("SHFE.FU2701", -1, "3958", "3960", 1),
    "e8fadbf3": A("SHFE.AU2702", -1, "814.80", "815.00", 3, True),
    "684b81a9": A("DCE.PP2701", 1, "8970", "8980", 1, False, True),
    "ce664c57": A("SHFE.AU2702", -1, "793.32", "793.40", 3, True),
    "50c5e4d7": A("DCE.Y2705", -1, "8215", "8220", 1, True),
    "fa19dc03": A("DCE.PP2701", 1, "8930", "8940", 1, True),
    "05a5fa82": A("DCE.PP2701", -1, "8948", "8950", 2, False, False, "ask_below_8951"),
    "e0740536": A("DCE.Y2705", -1, "8218", "8219", 1, True),
    "8cbed20e": A("DCE.PP2701", -1, "8939", "8940", 1, True),
    "a4a71cbb": A("SHFE.FU2701", 1, "3613", "3615", 1),
    "6c534132": A("CZCE.CF701", -1, "15685", "15685", 1, True),
    "90909091": A("SHFE.CU2701", -1, "89700", "89800", 1, True),
    "edf65908": A("SHFE.FU2701", 1, "3570", "3572", 1),
    "8b03c7bf": A("DCE.PP2701", 1, "9210", "9220", 1),
    "e5bd5010": A("SHFE.CU2701", -1, "89750", "89770", 1, True),
}


def classify(row, a, tick):
    b, s, bs, az = (D(row[k]) for k in ("bid_price", "ask_price", "bid_size", "ask_size"))
    assert checked_quote(row, tick) and a.side in (1, -1)
    in_band = D(a.lo) <= (s if a.side == 1 else b) <= D(a.hi)
    diff = (s - b) / tick
    width = (diff == a.width) if a.exact else (diff <= a.width)
    relative = (bs - az) / (bs + az)
    bias = (relative > D("-.2")) if a.special == "not_sell_heavy" else a.side * relative >= D(".2")
    extra = {
        "": True,
        "not_sell_heavy": True,
        "bid_at_least_8328": b >= 8328,
        "bid_8322": b == 8322,
        "bid_9501": b == 9501,
        "ask_below_8951": s < 8951,
    }[a.special]
    return in_band, in_band and width and extra, in_band and width and extra and bias


def count_later(series, a, tick, start, end, delay):
    cutoff = start + timedelta(seconds=delay)
    samples = [
        q
        for q in series
        if cutoff < min(dt(q["event_time"]), dt(q["available_time"]))
        and dt(q["as_of"]) < end
        and checked_quote(q, tick)
    ]
    flags = [classify(q, a, tick) for q in samples]
    return [len(samples)] + [sum(int(row[i]) for row in flags) for i in range(3)]


def digest_thesis(txt):
    return hashlib.sha256(txt.encode()).hexdigest()


def analysis(records):
    future = defaultdict(dict)
    for row in records:
        snap = row.snap
        for q in (snap or {}).get("research_quote_window", {}).get("records", []):
            if _quote_suffix_facts(snap, DataRequirement("quotes", 60, 1, 90), [q]):
                key = q["observation_sha256"]
                dest = future[group_id(snap)]
                if key in dest:
                    assert dest[key] == q
                dest[key] = q
    rows = []
    originals = {}
    repeats = {}
    for row in records:
        if not malformed(row):
            continue
        uid = str(row.run_id)
        slug = uid[:8]
        assert slug not in originals
        a = ANNOTATIONS[slug]
        snap = row.snap
        thesis = json.loads(row.raw)["strategy_intent"]["thesis"]
        originals[slug] = thesis
        assert a.instrument == row.symbol == snap["instrument"]
        assert "heavy" in thesis.lower() and "fresh" in thesis.lower()
        start = dt(snap["snapshot_at"])
        end = min(dt(snap["phase_end"]), start + timedelta(minutes=5))
        tick = D(row.economics["tick_size"])
        assert tick == D(
            snap["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]["tick_size"]
        )
        current = snap["quote_records"][0]
        assert dt(current["as_of"]) <= start and start < end
        by_delay = {
            str(sec): count_later(future[group_id(snap)].values(), a, tick, start, end, sec)
            for sec in [0, 120, 180, 240]
        }
        rows.append(
            dict(
                run_id=uid,
                symbol=row.symbol,
                as_of=start.astimezone(TZ).isoformat(),
                thesis_sha256=digest_thesis(thesis),
                multiple_observations_required=a.sequence,
                one_sample_snapshot_flags=list(classify(current, a, tick)),
                observed_after=by_delay,
            )
        )
        repeats[slug] = digest_thesis(thesis)
    assert set(originals) == set(ANNOTATIONS) and len(rows) == 32
    totals = {}
    for d in ["0", "120", "180", "240"]:
        ordered = [r["observed_after"][d] for r in rows]
        totals[d] = dict(
            summed_samples=[sum(r[i] for r in ordered) for i in range(4)],
            cases_with_at_least_one=[sum(r[i] > 0 for r in ordered) for i in range(4)],
            single_observation_cases_meeting_point_filters=sum(
                not r["multiple_observations_required"] and bool(r["observed_after"][d][3]) for r in rows
            ),
        )
    return dict(
        type="ORIGINAL_INVALID_RECEIPTS_ANNOTATED_NO_AUTHORITY",
        cases=len(rows),
        requires_future_book_check=len(rows),
        explicit_multiple_observations=sum(r["multiple_observations_required"] for r in rows),
        snapshot_columns=[
            "price",
            "price_and_width_and_extra_price_constraint",
            "single_point_conditions_including_imbalance",
        ],
        snapshot_totals=[sum(r["one_sample_snapshot_flags"][i] for r in rows) for i in range(3)],
        post_snapshot_columns=[
            "all_valid_samples",
            "price",
            "price_and_width_and_extra_price_constraint",
            "single_point_conditions_including_imbalance",
        ],
        totals=totals,
        rows=rows,
        limitations=[
            "Only manually annotated point-in-time prerequisites from proposal theses. No inferred validation of paths, review, approval, risk, expiration beyond source/phase, orders or profit.",
            "Specific confirmation prices override broader illustrative bands where given. Imbalance uses the existing summary definition. Point filters cannot replace sequence checks.",
            "Samples are distinct observed books in later stored windows. Missing and sub-minute intervals are unknown. Delay is hypothetical.",
            "The strategy output was originally invalid. No numeric loss was inferred or substituted. These are not the five regenerated proposals.",
        ],
    )


if __name__ == "__main__":
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=45000"},
    )
    with db.connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        c.execute(text("SET LOCAL timezone='Asia/Shanghai'"))
        assert c.scalar(text("SHOW transaction_read_only")) == "on"
        rows = extract(c, dt("2026-12-09T15:20:00+08:00"), dt(PREVIOUS_END))
    db.dispose()
    print(json.dumps(analysis(rows), indent=2))
