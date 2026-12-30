"""One sequential read of native 5m and daily K lines. Keep no raw candles or absolute prices."""

from __future__ import annotations
import argparse
from collections import Counter, defaultdict
from datetime import datetime, UTC
import fcntl
import gc
from importlib.metadata import version
from math import log
import resource
import signal
import subprocess
import sys
import time

from medium_source import (
    HERE,
    STAGE,
    SWING,
    SPECIAL,
    DAYS,
    LABELS,
    PRODUCTS,
    STOPS,
    USE,
    YEARS,
    INDEX,
    WARM,
    LAST,
    binding,
    start,
    span,
    variants,
    month,
    src,
    read,
    publish,
    require,
    grid,
    outpath,
)
from medium_execution import terms, replay
from swing_paths import parameters, run_path
from fine_collect import contracts
from native import idx, schedule, batches
from fine_ledger import aggregate, thresholds


def provenance():
    files = [
        HERE / s for s in ("strategy.json", "use.json", "medium_source.py", "medium_collect.py", "medium_execution.py")
    ]
    files += [SWING / f for f in ("swing_paths.py", "native.py", "swing_base.py", "fine_collect.py", "fine_ledger.py")]
    files += [SPECIAL / "market_scope.py", SPECIAL / "use.json", src.RULES]
    files += [SWING / "tapes" / (p + ".json.gz") for p in PRODUCTS]
    return {path.relative_to(HERE.parents[3]).as_posix(): src.digest(path) for path in files}


def check():
    require(
        USE["task"] == "ARCH-008" and USE["use"] == ["RESEARCH", "BACKTEST"] and USE["durations"] == [300, 86400],
        "PURPOSE",
    )
    require(
        USE["local_only"]
        and not any(USE[k] for k in ("raw_persistence", "redistribution", "order_authority", "simulation_promotion")),
        "POLICY",
    )
    require(
        version("tqsdk") == USE["sdk"] == "3.10.2" and datetime.fromisoformat(USE["recorded"]) <= datetime.now(UTC),
        "SDK",
    )
    require(not any((STAGE / t).exists() for t in ("BLOCKED", "PAUSE")), "PAUSED")
    binding.check_use(DAYS[-1], "CLOSED_ARCHIVE", datetime.now(UTC))


def plan(p, i, full, previous):
    d = DAYS[i]
    require(len(full) == 15 and [b[0] for b in full] == [idx(x) for x in DAYS[i - 15 : i]], "PRIOR_DATES")
    require([q[0] for q in previous] == [idx(DAYS[i - 1], 14, k) for k in range(0, 60, 5)], "PRIOR_HOUR")
    require(any(b[6] for b in previous) and previous[-1][5] == full[-1][5], "PRIOR_CLOSE")
    liquid = [b for b in previous if b[6]]
    prior_range = max(b[3] for b in liquid) - min(b[4] for b in liquid)
    total = sum(max(b[3], a[5]) - min(b[4], a[5]) for a, b in zip(full, full[1:]))
    ref = full[-1][5]
    short = terms(p, d, total, ref, prior_range)
    classic = parameters(p, "rider", d, total, ref)
    alt = thresholds(p, d, full, "rider")
    require(classic == tuple(alt)[1:] and alt.ref == ref and ref > 0, "WIDE_RULE")
    return ref, short, classic


def same_return(i, p, daily, j):
    if i == start(p):
        return None
    require(j > 0 and daily[j - 1, 0] == idx(DAYS[i - 1]), "PREVIOUS_CLOSE")
    return round(1e6 * log(int(daily[j, 5]) / int(daily[j - 1, 5])))


def load_window(lo, hi, prices, plans, returns, counts, pace):
    check()
    names = contracts(DAYS, lo, hi)
    end = DAYS[hi - 1]
    upper = idx(end, 15, 1)
    with binding.history(end, "CLOSED_ARCHIVE") as api:
        src.specs(api, {s: p for p, s in names})
        pace.pace()
        for (p, s), active in sorted(names.items()):
            a = active[0]
            length = (hi - a + 6) * 3 * {"SHFE.au": 37, "SHFE.cu": 31, "DCE.lh": 15}.get(p, 23)
            require(length <= 10000, "BATCH_SIZE")
            data = src.bars(api.get_kline_serial(s, 300, data_length=length), idx(DAYS[max(0, a - 1)]), upper, 300)
            daily = src.bars(
                api.get_kline_serial(s, 86400, data_length=hi - a + 22), idx(DAYS[max(0, a - 15)]), upper, 86400
            )
            stat = counts[p]
            stat["subscriptions"] += 2
            for i in active:
                d = DAYS[i]
                current, width = LABELS[p][d]
                wanted = [x + n for x in schedule(DAYS, i, width) for n in (0, 5, 10)]
                k = int(data[:, 0].searchsorted(wanted[0]))
                rows = data[k : k + len(wanted)]
                require(rows[:, 0].tolist() == wanted and (rows[:, 2:6] % grid(p, d) == 0).all(), "COVERAGE")
                require((i, s) not in prices[p], "DUPLICATE")
                raw = prices[p][i, s] = rows.tolist()
                if current != s:
                    stat["old_dates"] += 1
                    stat["old_bars"] += len(raw)
                    continue
                j = int(daily[:, 0].searchsorted(idx(d)))
                liquid = [b for b in raw if b[6]]
                facts = [
                    liquid[0][2],
                    max(b[3] for b in liquid),
                    min(b[4] for b in liquid),
                    liquid[-1][5],
                    sum(b[6] for b in liquid),
                    raw[-1][7],
                ]
                require(j < len(daily) and daily[j, 0] == idx(d) and facts == daily[j, 2:].tolist(), "DAILY")
                returns[p][i] = same_return(i, p, daily, j)
                stat.update(days=1, five=len(raw), zero=len(raw) - len(liquid))
                if i >= start(p) + WARM and month(p, i - 1) == s and i not in LAST.values():
                    m = int(data[:, 0].searchsorted(idx(DAYS[i - 1], 14)))
                    require(j >= 15, "SHORT_HISTORY")
                    plans[p][i] = plan(p, i, daily[j - 15 : j].tolist(), data[m : m + 12].tolist())
            pace.pace()


def project(p, y, prices, plans, returns, counts, pace):
    rows = read(SWING / "tapes" / (p + ".json.gz"))
    end = LAST[y]
    coarse = {(i, p, s): [aggregate(raw[k : k + 3]) for k in range(0, len(raw), 3)] for (i, s), raw in prices.items()}
    output = []
    for d, s, f, old, expected in rows:
        if not d.startswith(str(y)):
            continue
        i = INDEX[d]
        require(s == month(p, i) and i in returns, "DATES")
        normal = returns[i]
        if i < start(p) + WARM or not f:
            output.append([d, s, normal, [], {}])
            continue
        require(i in plans, "ELIGIBLE")
        ref, hour, wide = plans[i]
        require(old["rider"] == [wide.risk, wide.reserved], "RISK_MISMATCH")
        counts["ready"] += 1
        paths = {}
        for b, limits in enumerate((hour, wide)):
            for side in (1, -1):
                prefix = STOPS[b][0] + ("+" if side > 0 else "-")

                def quarter(k, i=i, s=s, side=side, limits=limits, ref=ref):
                    return run_path(p, s, DAYS, i, end, side, limits, ref, span(k), 0, coarse)

                for k in variants(i):
                    value = quarter(k) if k.startswith("coarse") else replay(p, s, i, end, side, limits, ref, k, prices)
                    # Reuse the old continuous-date expense record when checking the 32-day control.
                    if k == "main" and b == 1:
                        reference = expected["r" + prefix[-1] + "base"]
                        c = quarter(k)
                        require(reference == (c if isinstance(c, str) else list(c)), "CONTROL")
                        counts["reference"] += 1
                    counts["paths"] += 1
                    paths[prefix + k] = value
        output.append([d, s, normal, [[q.risk, q.reserved] for q in (hour, wide)], paths])
        if i % 6 == 0:
            pace.pace()
    require(len(returns) == counts["days"] == len(output), "UNBALANCED")
    return output


def worker(y):
    signal.alarm(1200)
    check()
    require(read(STAGE / "inputs.json") == provenance(), "INPUT_CHANGED")
    pace = src.Pacer()
    bars, plans, returns, counts = defaultdict(dict), defaultdict(dict), defaultdict(dict), defaultdict(Counter)
    for lo, hi, *_ in batches():
        if DAYS[lo].startswith(str(y)):
            require(DAYS[hi - 1].startswith(str(y)), "SPLIT")
            src.log("window", DAYS[lo], DAYS[hi - 1])
            load_window(lo, hi, bars, plans, returns, counts, pace)
            gc.collect()
            pace.pace()
            src.log("covered", y, sum(c["days"] for c in counts.values()))
    series = {}
    for p in PRODUCTS:
        series[p] = project(p, y, bars.pop(p), plans.pop(p), returns.pop(p), counts[p], pace)
        pace.pace()
        src.log("reconciled", p, counts[p]["paths"])
    publish(outpath(y, STAGE), dict(year=y, coverage=counts, series=series))
    src.log("year", y, "peak_mib", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1048576)


def collect(last):
    STAGE.mkdir(parents=True, exist_ok=True)
    with (STAGE / "source.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check()
        inputs = provenance()
        publish(STAGE / "inputs.json", inputs)
        for y in YEARS:
            if y > last:
                return
            check()
            path = outpath(y, STAGE)
            meta = path.with_suffix(".done.json")
            if meta.exists():
                require(path.exists() and read(meta)["year"] == y, "INCOMPLETE")
                continue
            require(not path.exists(), "UNSEALED")
            started = datetime.now(UTC)
            start_time = time.monotonic()
            for attempt in (1, 2):
                require(provenance() == inputs, "INPUT_CHANGED")
                cmd = [sys.executable, "-B", str(HERE / "medium_collect.py"), "--year", str(y)]
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True
                )
                try:
                    lines = []
                    for line in proc.stdout:
                        if any(
                            tag in line for tag in (" STOP ", " window ", " covered ", " reconciled ", " peak_mib ")
                        ):
                            src.log("read", line.strip())
                        lines.append(line)
                    code = proc.wait(timeout=1200)
                except BaseException:
                    if proc.poll() is None:
                        proc.terminate()
                        proc.wait()
                    raise
                if not code:
                    break
                txt = "".join(lines)
                if "denial_or_quota True" in txt:
                    publish(STAGE / "BLOCKED", b"History provider unavailable or quota denied. Paused.\n")
                    raise ValueError("PERMISSION")
                if (
                    path.exists()
                    or attempt > 1
                    or not any(k in txt for k in ("Timeout", "ConnectionReset", "ConnectionClosed"))
                ):
                    raise ValueError("PROVIDER_STOP")
                time.sleep(8)
            check()
            require(provenance() == inputs and path.is_file(), "SOURCE_CHANGED")
            publish(
                meta,
                dict(
                    year=y,
                    started=started.isoformat(timespec="seconds"),
                    attempts=attempt,
                    seconds=round(time.monotonic() - start_time, 2),
                    coverage=read(path)["coverage"],
                ),
            )
            src.log("saved", y)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    opt = arg.add_mutually_exclusive_group(required=True)
    opt.add_argument("--through", type=int, choices=YEARS)
    opt.add_argument("--year", type=int, choices=YEARS)
    cfg = arg.parse_args()
    src.scoped(lambda: worker(cfg.year) if cfg.year else collect(cfg.through))
