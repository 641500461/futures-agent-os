"""Read a second bounded K-line window to cross-check four days and recover decision times.

A fresh API instance begins on the first *subsequent* trading date. Only fully
closed bars of the four prior days and their strictly earlier daily context are
used. No raw rows or API output leave process memory.
"""

import contextlib
from datetime import date, datetime, time as wall, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import logging
import os
import time

from audit import check, read
from historical import LOCAL, sessions, screen_day
from screen import DAYS, OUT, validate_protocol
from stream import (
    SOURCE,
    COSTS,
    engine,
    log,
    parse_time,
    read_candle,
    prior_context,
    write_once,
    load_tq_credentials,
    check as check_scope,
)
from pathlib import Path

CHECKS = ("2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21")
AFTER = date(2026, 12, 22)


def slots(name, day, previous, books, higher, arm, spec, econ):
    result = {}
    for _, start, length in sessions(name, day, previous):
        for index in range(30, length - 15, 10):
            at = start + timedelta(minutes=index)
            history = [books.get(at - timedelta(minutes=i)) for i in range(30, 0, -1)]
            if None in history or not higher:
                result[at.isoformat()] = "UNAVAILABLE"
                continue
            r = engine.propose(
                arm,
                history,
                higher,
                econ,
                Decimal(spec["cap"]),
                at,
                start,
                start + timedelta(minutes=length),
                spec["source_rule"],
            )
            result[at.isoformat()] = (
                "UNAVAILABLE"
                if "input_failure" in r
                else "NO_SIGNAL"
                if not r["candidate"]
                else r["candidate"]["direction"]
            )
    return result


def replay(symbol, choices):
    from tqsdk import TqAuth, TqApi, TqSim, TqBacktest

    check_scope(symbol)
    name = symbol.upper()
    arm = choices[name]["arm"]
    spec = COSTS[name]
    econ = engine.Economics.from_parameters(spec["parameters"])
    user, secret = load_tq_credentials(Path(".runtime/tqsdk.toml"))
    api = TqApi(TqSim(), auth=TqAuth(user, secret), backtest=TqBacktest(AFTER, AFTER), debug=False, disable_print=True)
    try:
        cal1 = api.get_trading_calendar(date(2026, 6, 1), AFTER)
        dates = [r.date.date() for r in cal1.itertuples() if r.trading]
        check(
            [d.isoformat() for d in dates[:-1]] == json.loads((DAYS / "calendar.json").read_text())
            and dates[-1] == AFTER,
            "DIVERGENT_TRADING_CALENDAR",
        )
        daily = api.get_kline_serial(symbol, 86400, data_length=20)
        serial = api.get_kline_serial(symbol, 60, data_length=2400)
        cutoff = datetime.combine(date(2026, 12, 21), wall(15, 1), LOCAL)
        while parse_time(serial.iat[-1, 0]) < cutoff:
            if not api.wait_update(deadline=time.time() + 30):
                raise TimeoutError("NO_SUCCESSOR")
        prior = [d for d in dates if d.isoformat() in CHECKS]
        check(len(prior) == 4 and dates[-5:-1] == prior, "BAD_WINDOW")
        first = datetime.combine(dates[-6], wall(20, 50), LOCAL)
        labels = []
        for idx in range(len(serial) - 1):
            if not serial.iat[idx, 0] > 0:
                continue
            at = parse_time(serial.iat[idx, 0])
            if first <= at < cutoff:
                seq = int(serial.iat[idx, 1])
                bar = read_candle((serial.iat[idx, k] for k in range(2, 7)), econ.tick)
                labels.append((seq, at, bar))
        result = {}
        for day in prior:
            previous = dates[dates.index(day) - 1]
            start = datetime.combine(previous, wall(20, 50), LOCAL)
            end = datetime.combine(day, wall(15, 1), LOCAL)
            source = [x for x in labels if start <= x[1] < end]
            check(source and all(a[0] + 1 == b[0] and a[1] < b[1] for a, b in zip(source, source[1:])), "SOURCE_GAP")
            books = {at: bar for seq, at, bar in source}
            digest = sha256()
            for seq, at, bar in source:
                digest.update(repr((seq, at.isoformat(), bar)).encode())
            higher, prior_hash = prior_context(daily, dates, day, econ.tick)
            data = screen_day(name, day, previous, econ, Decimal(spec["cap"]), spec["source_rule"], books, higher)
            data.update(
                minute_sha256=digest.hexdigest(),
                prior_sha256=prior_hash,
                first_id=source[0][0],
                last_id=source[-1][0],
                missing_ids=0,
                backwards=0,
            )
            original = json.loads((DAYS / name / (day.isoformat() + ".json")).read_text())
            if data != original:
                log(
                    name,
                    day,
                    "different fields",
                    sorted(k for k in set(data) | set(original) if data.get(k) != original.get(k)),
                )
                raise ValueError("NATIVE_REPEAT_DISAGREES")
            observations = slots(name, day, previous, books, higher, arm, spec, econ)
            check(
                sum(x in {"LONG", "SHORT"} for x in observations.values()) == data["arms"][arm]["candidates"],
                "BOUNDARY_MISMATCH",
            )
            result[day.isoformat()] = dict(verified=data, signals=observations, arm=arm)
        return result
    finally:
        api.close()


def main():
    validate_protocol()
    selection = read("selection.json")["instruments"]
    folder = OUT / "repeated"
    folder.mkdir(exist_ok=True)
    for symbol in SOURCE["symbols"]:
        target = folder / (symbol.upper() + ".json")
        if target.exists():
            continue
        log("repeat 1m+1d", symbol)
        items = replay(symbol, selection)
        write_once(target, items)
        log("matched", symbol, len(items), sum(v["verified"]["source_minutes"] for v in items.values()))


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        try:
            main()
        except Exception as exc:
            tb = exc.__traceback__
            while tb.tb_next and Path(tb.tb_next.tb_frame.f_code.co_filename).parent == Path(__file__).parent:
                tb = tb.tb_next
            denial = any(k in str(exc) for k in ("权限", "permission", "配额", "quota", "专业版"))
            log("stopped", type(exc).__name__, "permission_or_quota", denial, "at", tb.tb_lineno)
            raise SystemExit(2) from None
