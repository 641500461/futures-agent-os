"""Local project contract conventions. A Tq research session never gets an order instruction."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from importlib.metadata import version
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SWING = HERE.parent / "swing"
sys.path.insert(0, str(SWING))
import swing_base as prior  # noqa: E402

assert Path(prior.__file__).resolve().parent == SWING
ROOT = prior.ROOT
WORK = ROOT / ".runtime/arch008-20261223-specialized"
WEEKLY = ROOT / ".runtime/arch008-weekly"
src = prior.src
NAMES = prior.NAMES
PRODUCTS = prior.PRODUCTS
require = src.require
read = prior.read
publish = prior.publish
costs = prior.costs
grid = prior.grid
FIRST = prior.FIRST
LAST = prior.LAST
ZONE = src.LOCAL
CALENDAR_LEGS = {
    "SHFE.cu": tuple(range(1, 13)),
    "SHFE.au": (2, 4, 6, 8, 10, 12),
    **{p: (1, 3, 5, 7, 9, 11) for p in ("DCE.c", "DCE.lh", "SHFE.fu")},
}
COUNT = {"SHFE.au": 37, "SHFE.cu": 31, "DCE.lh": 15}
RESEARCH_PROFILES = ("CLOSED_ARCHIVE", "CLOSED_WEEK", "PROBE")


def minute(d, of_day=0):
    return src.minute_id(date.fromisoformat(d)) + of_day


def start_month(p, s, d):
    require(src.exact(p, s), "CONTRACT_SHAPE")
    y = date.fromisoformat(d).year
    suffix = s[len(p) :]
    radix = 10 if p == "CZCE.CF" else 100
    yr = y + (int(suffix[:-2]) - y) % radix
    number = yr * 12 + int(suffix[-2:]) - 1
    require(0 <= number - (y * 12 + int(d[5:7]) - 1) <= 18, "CONTRACT_MONTH")
    return number


def next_month(p, s, d):
    origin = start_month(p, s, d)
    for m in range(origin + 1, origin + 13):
        y, k = divmod(m, 12)
        if k + 1 in CALENDAR_LEGS.get(p, (1, 5, 9)):
            suffix = str(y % 10) if p == "CZCE.CF" else f"{y % 100:02}"
            return f"{p}{suffix}{k + 1:02}"
    raise ValueError("NO_CALENDAR_MONTH")


def check_use(end, kind, now):
    use = read(HERE / "use.json")
    require(
        kind in RESEARCH_PROFILES and now.tzinfo is not None and datetime.fromisoformat(use["recorded"]) <= now,
        "SOURCE_TIME",
    )
    require(
        use["task"] == "ARCH-008"
        and tuple(use["products"]) == PRODUCTS
        and use["first"] == FIRST
        and use["primary_through"] == LAST,
        "SOURCE_PRODUCTS",
    )
    require(
        use["seconds"] == [60, 300, 900, 86400]
        and use["use"] == ["RESEARCH", "BACKTEST"]
        and use["local_only"] is True
        and all(
            use[k] is False for k in ("raw_persistence", "redistribution", "order_authority", "simulation_promotion")
        ),
        "SOURCE_POLICY",
    )
    require(
        use["sdk"] == version("tqsdk") == src.USE["sdk"] and src.digest(src.RULES) == src.USE["costs_sha256"],
        "SOURCE_VERSION",
    )
    day = date.fromisoformat(end)
    require(day.isoformat() >= FIRST and (kind != "CLOSED_ARCHIVE" or end <= LAST), "SOURCE_BOUNDS")
    local = now.astimezone(ZONE)
    require(day < local.date() or (day == local.date() and local.hour >= 18), "NOT_FINAL")
    if kind == "CLOSED_WEEK":
        require(day.weekday() <= 4 and day + timedelta(days=5 - day.weekday()) <= local.date(), "PARTIAL_WEEK")
    require(not (WEEKLY / "PAUSE").exists(), "RESEARCH_PAUSED")


def anchor_after(end, sessions):
    # Only a clock anchor. The data reader still clips every array to end 15:00.
    key = date.fromisoformat(end)
    valid = [d for d in sessions if d > key]
    require(valid and valid == sorted(set(valid)) and (valid[0] - key).days <= 21, "NO_NEXT_SESSION")
    return valid[0]


def after_close(end):
    if end < LAST:
        return anchor_after(end, [date.fromisoformat(d) for d in prior.dates()[0]])
    # The pinned SDK builds its backtest clock from this very calendar. Use the same
    # function before constructing the API, including Mondays that are holidays.
    from tqsdk.calendar import _get_trading_calendar

    d = date.fromisoformat(end)
    table = _get_trading_calendar(d + timedelta(days=1), d + timedelta(days=21))
    return anchor_after(end, [r.date.date() for r in table.itertuples() if r.trading])


@contextmanager
def history(end, kind):
    check_use(end, kind, datetime.now(UTC))
    from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials
    from tqsdk import TqApi, TqSim, TqAuth, TqBacktest

    anchor = after_close(end)
    who, secret = load_tq_credentials(ROOT / ".runtime/tqsdk.toml")
    api = TqApi(
        TqSim(),
        auth=TqAuth(who, secret),
        backtest=TqBacktest(anchor, anchor),
        debug=False,
        disable_print=True,
    )
    try:
        yield api
    finally:
        api.close()


def dated(api, left, end):
    day = date.fromisoformat(end)
    first = date.fromisoformat(left)
    require(FIRST <= left <= end and (day - first).days <= 555, "CALENDAR_RANGE")
    cal = api.get_trading_calendar(first, day)
    labels = [row.date.date() for row in cal.itertuples()]
    require(labels == [first + timedelta(days=n) for n in range((day - first).days + 1)], "MISSING_DATES")
    days = [r.date.date() for r in cal.itertuples() if r.trading]
    require(len(days) > 1, "NO_CALENDAR")
    keys = ["KQ.m@" + p for p in PRODUCTS]
    hist = api.query_his_cont_quotes(keys, n=len(days) + 8)
    require(list(hist.columns[1:]) == keys, "KEY_ORDER")
    return by_symbol(days, list(hist.itertuples(index=False, name=None)))


def by_symbol(days, rows):
    # Keep provider column, product key and predecessor date together even when display priority changes.
    by_date = {r[0].date(): dict(zip(PRODUCTS, r[1:], strict=True)) for r in rows}
    require(len(by_date) == len(rows) and days == sorted(set(days)), "CALENDAR_DUPLICATE")
    out = {}
    for previous, day in zip(days, days[1:]):
        entry = by_date.get(previous, {})
        require(all(isinstance(entry.get(p), str) and src.exact(p, entry[p]) for p in PRODUCTS), "NO_PRIOR_MAPPING")
        out[day.isoformat()] = entry
    return out


def probe():
    end = "2026-12-23"
    with history(end, "PROBE") as api:
        mapped = dated(api, "2026-12-11", end)
        require(end in mapped, "LAST_CAL")
        picks = {k: p for p, v in mapped[end].items() for k in (v, next_month(p, v, end))}
        src.specs(api, picks)
        src.log("checked_calendar", len(mapped), "contracts", len(picks))
        for code, p in picks.items():
            counts = []
            for sec, n in ((86400, 24), (900, 190)):
                frame = api.get_kline_serial(code, sec, data_length=n)
                data = src.bars(frame, minute("2026-12-18"), minute(end, 901), sec)
                counts.append((len(data), int(data[-1, 0]) - minute(end) if len(data) else None))
            src.log(p, "main" if code == mapped[end][p] else "later", counts)


if __name__ == "__main__":
    if sys.argv[1:] == ["--probe"]:
        src.scoped(probe)
    else:
        raise SystemExit("Supply --probe for a coverage-only check.")
