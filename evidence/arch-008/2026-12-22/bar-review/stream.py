"""Sequential local K-line research. Private account, in-memory source, no order or model port."""

import argparse
import contextlib
from datetime import date, datetime, timedelta, time as wall, UTC
from decimal import Decimal
from hashlib import sha256
from importlib.metadata import version
import json
import logging
import math
import os
from pathlib import Path
import sys
import time

from historical import LOCAL, screen_day
from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials
from futures_agent_os.agent_orchestration import bar_candidate as engine

HERE = Path(__file__).resolve().parent
OUT = Path(".runtime/arch008-20261222-bar-review")
PROTOCOL = "5235f649fb066bc068dea5ee98842022bec942fef0f4a815ea442fcf89f72eed"
SOURCE = json.loads((HERE / "historical-use.json").read_text())
COSTS = json.loads((HERE / "costs.json").read_text())
PLAN = json.loads((HERE / "protocol.json").read_text())
CPU_SHARE = 0.25


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def log(*fields):
    print(datetime.now(LOCAL).isoformat(timespec="seconds"), *fields, file=sys.__stdout__, flush=True)


def check(symbol):
    if not (
        digest(HERE / "protocol.json") == PROTOCOL
        and digest(HERE / "costs.json") == PLAN["costs_sha256"]
        and digest(HERE / "historical-use.json") == PLAN["source_sha256"]
        and PLAN["version"] == engine.VERSION
        and {s.upper() for s in SOURCE["symbols"]} == set(COSTS)
        and len(SOURCE["symbols"]) == len(COSTS) == 10
        and symbol in SOURCE["symbols"]
        and version("tqsdk") == SOURCE["sdk"]
        and not SOURCE["execution_authority"]
        and set(SOURCE["allowed_uses"]) == {"RESEARCH", "BACKTEST"}
        and datetime.fromisoformat(SOURCE["record_time"])
        <= datetime.now(UTC)
        < datetime.fromisoformat(SOURCE["expires"])
    ):
        raise ValueError("HISTORICAL_REVIEW_REQUIRED")


def write_once(path, data):
    value = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    if path.exists():
        if path.read_text() != value:
            raise ValueError("EXISTING_EVIDENCE_DIFFERS")
        return
    part = path.with_suffix(".part")
    part.write_text(value)
    part.replace(path)


def parse_time(nanos):
    if not math.isfinite(nanos) or int(nanos) <= 0 or int(nanos) % 60_000_000_000:
        raise ValueError("INVALID_MINUTE_LABEL")
    return datetime.fromtimestamp(int(nanos) // 1_000_000_000, LOCAL)


def read_candle(fields, tick):
    row = engine.Candle(*(Decimal(str(v)) for v in fields))
    if not row.valid(tick):
        raise ValueError("INVALID_CANDLE")
    return row


def prior_context(series, cal, today, step):
    # An observed successor for this trading date certifies the previous day.
    # Read no OHLC or volume fields from the current trading day.
    current = cal.index(today)
    required = cal[current - 12 : current + 1]
    if current < 12 or len(required) != 13:
        raise ValueError("DAILY_WARMUP")
    labels = {}
    for idx in range(len(series)):
        raw = series.iat[idx, 0]
        if not math.isfinite(raw) or raw <= 0:
            continue
        stamp = parse_time(raw)
        if stamp.time() != wall(0):
            raise ValueError("UNKNOWN_DAILY_LABEL")
        labels[stamp.date()] = idx
    if not all(d in labels for d in required):
        return None, None
    ids = [int(series.iat[labels[d], 1]) for d in required]
    if any(b != a + 1 for a, b in zip(ids, ids[1:])):
        raise ValueError("DAILY_SOURCE_GAP")
    data = [(d, read_candle((series.iat[labels[d], k] for k in range(2, 7)), step)) for d in required[:-1]]
    return engine.background(today, data, step), sha256(repr((ids, data)).encode()).hexdigest()


def run(symbol, first, last, folder, *, audit):
    from tqsdk import TqApi, TqSim, TqAuth, TqBacktest, BacktestFinished

    check(symbol)
    spec = COSTS[symbol.upper()]
    cost = engine.Economics.from_parameters(spec["parameters"])
    name = spec["name"]
    user, secret = load_tq_credentials(Path(".runtime/tqsdk.toml"))
    # Include a successor solely to close the last requested minute, including Friday -> Monday.
    after = last + timedelta(days=3 if last.weekday() == 4 else 1)
    api = TqApi(TqSim(), auth=TqAuth(user, secret), backtest=TqBacktest(first, after), debug=False, disable_print=True)
    try:
        calendar = api.get_trading_calendar(date(2026, 6, 1), date.fromisoformat(PLAN["sample"][1]))
        cal = [r.date.date() for r in calendar.itertuples() if r.trading]
        write_once(folder / "calendar.json", [d.isoformat() for d in cal])
        dates = [(d, a) for a, d in zip(cal, cal[1:]) if first <= d <= last]
        daily = api.get_kline_serial(symbol, 86400, data_length=20)
        minute = api.get_kline_serial(symbol, 60, data_length=3)
        for frame in (daily, minute):
            if list(frame.columns[:7]) != ["datetime", "id", "open", "high", "low", "close", "volume"]:
                raise ValueError("UNSUPPORTED_SERIAL_COLUMNS")
        wall_start, cpu_start = time.monotonic(), time.process_time()
        used = calls = 0
        last_read = None
        for day, previous in dates:
            lo = datetime.combine(previous, wall(20, 50), LOCAL)
            hi = datetime.combine(day, wall(15, 1), LOCAL)
            candles = {}
            hasher = sha256()
            first_id = last_id = None
            gaps = backwards = 0
            prior = context_sha = None
            captured = False
            while True:
                if calls and calls % 64 == 0:
                    excess = (time.process_time() - cpu_start) / CPU_SHARE - (time.monotonic() - wall_start)
                    if excess > 0:
                        time.sleep(min(excess, 0.5))
                if not api.wait_update(deadline=time.time() + 45):
                    raise TimeoutError("KLINE_SOURCE_TIMEOUT")
                calls += 1
                if not api.is_changing(minute):
                    continue
                stamp = parse_time(minute.iat[-1, 0])
                if lo <= stamp < hi and not captured and not candles:
                    prior, context_sha = prior_context(daily, cal, day, cost.tick)
                    captured = prior is not None
                raw = minute.iat[-2, 0]
                if math.isfinite(raw) and raw > 0 and raw != last_read:
                    last_read = raw
                    at = parse_time(raw)
                    if at >= stamp:
                        raise ValueError("UNFINISHED_KLINE")
                    if lo <= at < hi:
                        seq = int(minute.iat[-2, 1])
                        if first_id is None:
                            first_id = seq
                        if last_id is not None:
                            gaps += abs(seq - last_id - 1)
                            backwards += int(at <= next(reversed(candles)))
                        last_id = seq
                        c = read_candle((minute.iat[-2, k] for k in range(2, 7)), cost.tick)
                        if at in candles:
                            raise ValueError("DUPLICATE_MINUTE")
                        candles[at] = c
                        hasher.update(repr((seq, at.isoformat(), c)).encode())
                if stamp >= hi:
                    break
            receipt = screen_day(name, day, previous, cost, Decimal(spec["cap"]), spec["source_rule"], candles, prior)
            receipt.update(
                minute_sha256=hasher.hexdigest(),
                prior_sha256=context_sha,
                first_id=first_id,
                last_id=last_id,
                missing_ids=gaps,
                backwards=backwards,
            )
            write_once(folder / name / (day.isoformat() + ".json"), receipt)
            used += len(candles)
            log(name, day, "1m", len(candles), "higher", int(captured), "gaps", gaps, "reverse", backwards)
            if not audit and day.isoformat() == PLAN["train_end"]:
                from screen import partial

                partial(name, "freeze")
                log(name, "training fixed before holdout")
        log(
            name,
            "complete",
            used,
            "minutes",
            calls,
            "callbacks",
            round(time.monotonic() - wall_start, 2),
            "elapsed_s",
            round(time.process_time() - cpu_start, 2),
            "cpu_s",
        )
    except BacktestFinished:
        raise ValueError("MISSING_SUCCESSOR_BAR") from None
    finally:
        api.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("symbols", nargs="+", choices=SOURCE["symbols"] + ["all"])
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    folder = OUT / ("audit" if args.audit else "days")
    folder.mkdir(parents=True, exist_ok=True)
    write_once(
        folder / "identity.json",
        dict(
            protocol=PROTOCOL,
            algorithm=digest(engine.__file__),
            historical=digest(HERE / "historical.py"),
            stream=digest(__file__),
            sdk=SOURCE["sdk"],
        ),
    )
    first, last = map(date.fromisoformat, PLAN["sample"])
    if args.audit:
        first = last = date(2026, 12, 17)
    for symbol in SOURCE["symbols"] if "all" in args.symbols else args.symbols:
        name = symbol.upper()
        (folder / name).mkdir(exist_ok=True)
        begin = first
        if (folder / "calendar.json").exists():
            dates = [date.fromisoformat(d) for d in json.loads((folder / "calendar.json").read_text())]
            begin = next(
                (d for d in dates if first <= d <= last and not (folder / name / (d.isoformat() + ".json")).exists()),
                None,
            )
            if begin is None:
                continue
        if not args.audit and begin.isoformat() > PLAN["train_end"]:
            from screen import partial

            partial(name, "freeze")
        log(name, begin, last, "native 1m and daily")
        run(symbol, begin, last, folder, audit=args.audit)
    log("finished")


if __name__ == "__main__":
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    with open(os.devnull, "w") as sink, contextlib.redirect_stderr(sink), contextlib.redirect_stdout(sink):
        try:
            main()
        except Exception as exc:
            frames = []
            tb = exc.__traceback__
            while tb:
                if Path(tb.tb_frame.f_code.co_filename).parent.resolve() == HERE:
                    frames.append((Path(tb.tb_frame.f_code.co_filename).name, tb.tb_lineno))
                tb = tb.tb_next
            denial = any(x in str(exc) for x in ("权限", "专业版", "permission", "quota", "配额"))
            log("stopped", type(exc).__name__, "permission_or_quota", denial, "at", frames)
            raise SystemExit(2) from None
