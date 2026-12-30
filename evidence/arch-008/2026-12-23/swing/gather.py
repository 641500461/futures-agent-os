"""Read the covered contracts one batch at a time. Save derived research projections only."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, UTC
from time import monotonic

from swing_base import HERE, WORK, read, require, src, publish, scope, INTRADAY
from native import batches
from swing_paths import file

FILES = ("plan.json", "native.py", "swing_base.py", "swing_features.py", "swing_rules.py", "swing_paths.py")


def lineage():
    return {
        **{name: src.digest(HERE / name) for name in FILES},
        "calendar": src.digest(INTRADAY / "known.events.json.gz"),
        "costs": src.digest(src.RULES),
        "sdk": src.USE["sdk"],
    }


def run():
    os.umask(0o077)
    days = scope()
    folder = WORK / "batches"
    folder.mkdir(parents=True, exist_ok=True)
    stable = lineage()
    publish(folder / "source.json", stable)
    for n, (lo, hi, _, _) in enumerate(batches()):
        summary = folder / f"{n:03}.run.json"
        if summary.exists():
            require(
                file(n).exists() and read(summary)["first"] == days[lo] and read(summary)["last"] == days[hi - 1],
                "NO_RESUME",
            )
            continue
        start = monotonic()
        start_utc = datetime.now(UTC).isoformat()
        require(stable == lineage(), "REVIEW_SOURCE")
        for attempt in (1, 2):
            try:
                r = subprocess.run(
                    [sys.executable, "-B", str(HERE / "native.py"), str(n)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=600,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                src.log("timeout", n, attempt)
                if attempt == 2:
                    raise
                continue
            # native.py redirects SDK output and emits counts and sanitized errors only.
            for line in r.stdout.splitlines():
                src.log("batch", n, line)
            if r.returncode == 0:
                break
            temporary = any(word in r.stdout for word in ("Timeout", "ConnectionReset", "ConnectionClosed"))
            if not temporary or "denial_or_quota True" in r.stdout or attempt == 2:
                raise ValueError("COLLECTION_STOPPED")
        require(stable == lineage(), "REVIEW_SOURCE")
        q = read(file(n))
        require(q["first"] == days[lo] and q["last"] == days[hi - 1], "WRONG_BATCH")
        rec = dict(
            index=n,
            first=q["first"],
            last=q["last"],
            coverage=q["coverage"],
            attempts=attempt,
            started=start_utc,
            elapsed=round(monotonic() - start, 2),
            projection_bytes=file(n).stat().st_size,
        )
        publish(summary, rec)
        src.log("saved", n + 1, "of", len(batches()), days[lo], days[hi - 1])
    src.log("gather_done", len(batches()))


if __name__ == "__main__":
    src.scoped(run)
