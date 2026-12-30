"""Separate natural recovery checks after the frozen observation. No network services or model calls."""

from collections import Counter
from datetime import datetime
import json
from zoneinfo import ZoneInfo

from diagnose import funnel
from read_funnel import load, END

UNTIL = "2026-12-22T11:23:00+08:00"


def followup():
    d = load(END, UNTIL)
    slots = {}
    for r in d["runs"]:
        assert r["origin"] == "SCHEDULE"
        slot = datetime.fromisoformat(r["slot"]).astimezone(ZoneInfo("Asia/Shanghai")).strftime("%H:%M")
        slots.setdefault(slot, []).append(r)
    result = {}
    for t, group in slots.items():
        result[t] = dict(
            **funnel(group),
            input_status=Counter((r["scan"]["strategy_data_assessment"] or {}).get("status", "absent") for r in group),
            source_gaps=Counter(
                gap for r in group for gap in (r["scan"]["strategy_data_assessment"] or {}).get("gaps", [])
            ),
            retained_missing_minutes=Counter(
                str(r["snap"].get("research_quote_window", {}).get("missing_minute_buckets")) for r in group
            ),
        )
    return dict(start=END, end_exclusive=UNTIL, slots=result, owner=d["owner"])


if __name__ == "__main__":
    print(json.dumps(followup(), ensure_ascii=False, indent=2, sort_keys=True))
