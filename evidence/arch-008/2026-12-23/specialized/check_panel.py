"""Coverage-only smoke check. Never evaluates a proposal."""

from __future__ import annotations
import sys
from market_scope import history, src
from panel import archive


def run():
    x = archive(int(sys.argv[1]))
    pace = src.Pacer()
    with history(x.days[-1], "CLOSED_ARCHIVE") as api:
        x.load(api, pace)
    for p, v in x.stats.items():
        src.log("integrity", p, v["main_days"], v["later_days"], v["unavailable_session"])


if __name__ == "__main__":
    src.scoped(run)
