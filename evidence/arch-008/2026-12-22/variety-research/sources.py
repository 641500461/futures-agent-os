"""Bounded, read-only, exact-delivery K lines. Never persist a market bar or SDK output."""

from __future__ import annotations

from contextlib import contextmanager, redirect_stderr, redirect_stdout
from datetime import UTC, date, datetime, timedelta, timezone
from hashlib import sha256
from importlib.metadata import version
import json
import logging
import math
import os
from pathlib import Path
import re
import sys
import time
import traceback

HERE = Path(__file__).resolve().parent
OUT = Path(".runtime/arch008-20261222-variety")
LOCAL = timezone(timedelta(hours=8))
RULES = HERE.parent / "bar-review/costs.json"
USE = json.loads((HERE / "historical-use.json").read_text())
PRODUCTS = tuple(USE["products"])
COSTS = {re.sub(r"\d+$", "", k): v for k, v in json.loads(RULES.read_text()).items()}
EPOCH = date(1970, 1, 1)
SPLITS = {
    "fit": ("2019-01-01", "2023-12-31"),
    "check": ("2024-01-01", "2024-12-31"),
    "test": ("2025-01-01", "2026-06-30"),
    "seen": ("2026-07-01", "2026-12-21"),
}
CPU_SHARE = 0.23


def digest(p):
    return sha256(Path(p).read_bytes()).hexdigest()


def log(*items):
    print(datetime.now(LOCAL).isoformat(timespec="seconds"), *items, file=sys.__stdout__, flush=True)


def require(ok, code):
    if not ok:
        raise ValueError(code)


def save(path, data):
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        require(path.read_text() == text, "DIFFERENT_SAVED_RUN")
    else:
        temp = path.with_suffix(".partial")
        temp.write_text(text)
        temp.replace(path)


def scoped(fn):
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        try:
            fn()
        except Exception as exc:
            stack = [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(exc.__traceback__)][-8:]
            denial = any(
                w in str(exc).lower()
                for w in (
                    "权限",
                    "专业版",
                    "授权",
                    "配额",
                    "认证",
                    "permission",
                    "denied",
                    "quota",
                    "entitlement",
                    "unauthorized",
                    "forbidden",
                )
            )
            reason = str(exc) if type(exc) is ValueError and re.fullmatch("[A-Z_0-9]{3,54}", str(exc)) else None
            log("STOP", type(exc).__name__, reason, "denial_or_quota", denial, stack)
            raise SystemExit(2) from None


class Pacer:
    """Charge CPU time, including SDK initialization. No busy waits."""

    def __init__(self):
        self.wall, self.cpu = time.monotonic(), time.process_time()

    def pace(self):
        debt = (time.process_time() - self.cpu) / CPU_SHARE - (time.monotonic() - self.wall)
        if debt > 0.1:
            time.sleep(debt)


def scope():
    require(
        version("tqsdk") == USE["sdk"]
        and digest(RULES) == USE["costs_sha256"]
        and {p.upper() for p in PRODUCTS} == set(COSTS)
        and len(PRODUCTS) == 10
        and not USE["execution_authority"]
        and not USE["redistribution_allowed"]
        and set(USE["allowed_uses"]) == {"RESEARCH", "BACKTEST"}
        and datetime.fromisoformat(USE["record_time"]) <= datetime.now(UTC) < datetime.fromisoformat(USE["expires"]),
        "SOURCE_REVIEW_REQUIRED",
    )


@contextmanager
def connection(anchor):
    scope()
    require(
        date.fromisoformat(USE["history"][0]) <= anchor <= date.fromisoformat(USE["history"][1]) + timedelta(days=1),
        "BAD_ANCHOR",
    )
    from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials
    from tqsdk import TqApi, TqAuth, TqSim, TqBacktest

    user, secret = load_tq_credentials(Path(".runtime/tqsdk.toml"))
    api = TqApi(
        TqSim(), auth=TqAuth(user, secret), backtest=TqBacktest(anchor, anchor), debug=False, disable_print=True
    )
    try:
        yield api
    finally:
        api.close()


def exact(p, s):
    return (
        p in PRODUCTS
        and re.fullmatch(re.escape(p) + (r"\d{3}" if p == "CZCE.CF" else r"\d{4}"), s) is not None
        and 1 <= int(s[-2:]) <= 12
    )


def dated_map(days, rows):
    """Schedule for d uses strictly the prior exchange date. A missing symbol never means carry forward."""
    require(days == sorted(set(days)), "BAD_CALENDAR")
    out = []
    for prev, d in zip(days, days[1:]):
        require(prev in rows and len(rows[prev]) == len(PRODUCTS), "NO_PRIOR_MAP")
        row = rows[prev]
        require(
            all((p == "DCE.lh" and not s and d <= date(2021, 1, 11)) or exact(p, s) for p, s in zip(PRODUCTS, row)),
            "NON_DELIVERY_SYMBOL",
        )
        out.append([d.isoformat(), prev.isoformat(), *row])
    return out


def schedule():
    import itertools

    anchor = date(2026, 12, 22)
    start = date(2018, 6, 1)
    clock = Pacer()
    with connection(anchor) as api:
        cal = api.get_trading_calendar(start, anchor)
        days = [r.date.date() for r in cal.itertuples() if r.trading]
        keys = ["KQ.m@" + p for p in PRODUCTS]
        mapping = api.query_his_cont_quotes(keys, n=len(days) + 2)
        by_date = {r[0].date(): list(r[1:]) for r in mapping.itertuples(index=False, name=None)}
        data = dated_map(days, by_date)
        require(days[-1] == anchor and days[-2] == date(2026, 12, 21), "NO_FINAL_ANCHOR")
        for k, p in enumerate(PRODUCTS, 2):
            items = [r[k] for r in data if r[k] and r[0] >= "2019-01-01" and r[0] < anchor.isoformat()]
            log(p, "days", len(items), "contracts", len(set(items)), "runs", len(list(itertools.groupby(items))))
        save(OUT / "dates.json", data)
    clock.pace()
    log("schedule_ok", len(data), digest(OUT / "dates.json"))


def calendar():
    rows = json.loads((OUT / "dates.json").read_text())
    return [(date.fromisoformat(r[0]), date.fromisoformat(r[1]), dict(zip(PRODUCTS, r[2:], strict=True))) for r in rows]


def specs(api, keys):
    from importlib.resources import files
    import lzma
    from types import SimpleNamespace

    # The SDK distributes the older, delisted instruments with its backtest package.
    with lzma.open(files("tqsdk").joinpath("expired_quotes.json.lzma"), "rt", encoding="utf-8") as f:
        expired = json.load(f)
    rows = [SimpleNamespace(**expired[s]) for s in keys if s in expired]
    remaining = sorted(keys.keys() - expired.keys())
    if remaining:
        rows.extend(api.query_symbol_info(remaining).itertuples())
    found = {}
    ticks = {}
    for r in rows:
        s = r.instrument_id
        require(s in keys and r.ins_class == "FUTURE", "UNKNOWN_SPEC")
        p = keys[s]
        params = COSTS[p.upper()]["parameters"]
        require(
            exact(p, s)
            and r.price_tick in {"DCE.y": (1, 2), "SHFE.au": (0.02, 0.05)}.get(p, (float(params["tick_size"]),))
            and r.volume_multiple == int(params["multiplier"]),
            "DIFFERENT_SPEC",
        )
        found[s] = p
        ticks[s] = float(r.price_tick)
    require(found == keys, "INCOMPLETE_SPECS")
    return ticks


def minute_id(day, h=0, m=0):
    return (day - EPOCH).days * 1440 + 60 * h + m


def bars(frame, first, stop, duration):
    """Return [Shanghai local minute, id, O,H,L,C in fen per unit, volume, closing OI]."""
    import numpy as np

    require(
        list(frame.columns[:9]) == ["datetime", "id", "open", "high", "low", "close", "volume", "open_oi", "close_oi"],
        "UNSUPPORTED_COLUMNS",
    )
    t = frame.iloc[:, 0].to_numpy()
    keep = (t >= (first - 480) * 60_000_000_000) & (t < (stop - 480) * 60_000_000_000)
    a = frame.iloc[keep, [0, 1, 2, 3, 4, 5, 6, 8]].to_numpy(dtype=np.float64, copy=True)
    if not len(a):
        return np.empty((0, 8), dtype=np.int64)
    require(np.isfinite(a).all(), "NONFINITE")
    ts = a[:, 0].astype("int64")
    require((ts % 60_000_000_000 == 0).all(), "BAD_LABEL")
    a[:, 0] = ts // 60_000_000_000 + 480
    a[:, 2:6] *= 100
    require(abs(a - np.rint(a)).max() < 1e-5, "OFF_TICK")
    v = np.rint(a).astype("int64")
    require((np.diff(v[:, 0]) > 0).all() and (np.diff(v[:, 1]) == 1).all(), "SEQUENCE_GAP")
    require(
        (v[:, 2:6] > 0).all()
        and (v[:, 3] >= v[:, 2:6].max(1)).all()
        and (v[:, 4] <= v[:, 2:6].min(1)).all()
        and (v[:, 6:] >= 0).all(),
        "BAD_PRICES",
    )
    if duration == 86400:
        require((v[:, 0] % 1440 == 0).all(), "BAD_DAILY_LABEL")
    return v


def read(api, s, p, first_day, prev_day, last_day, lookback, minutes):
    require(exact(p, s) and 0 < minutes <= 10000 and math.isfinite(minutes), "INVALID_CONTRACT_OR_COUNT")
    daily = api.get_kline_serial(s, 86400, data_length=lookback)
    intraday = api.get_kline_serial(s, 60, data_length=minutes)
    lo = minute_id(prev_day, 14, 30)
    hi = minute_id(last_day, 15, 1)
    days = bars(daily, minute_id(first_day - timedelta(days=250)), minute_id(last_day + timedelta(days=1)), 86400)
    mins = bars(intraday, lo, hi, 60)
    return days, mins


if __name__ == "__main__":
    scoped(schedule)
