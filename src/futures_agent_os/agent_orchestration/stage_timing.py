"""Bounded monotonic diagnostic evidence; never a deadline or trading authority."""

from contextlib import contextmanager
from threading import Lock
from typing import Callable, Iterator, cast

STAGES = frozenset(
    {
        "compaction",
        "role_resolve",
        "cap_discovery",
        "request_prepare",
        "journal_get",
        "journal_put",
        "invoke",
        "provider_transport",
        "worker_prepare",
        "fanin_prepare",
        "fanin_wait",
        "synthesis_prepare",
        "final_validation",
    }
)
ROLES = frozenset(
    {
        "graph",
        "main_select",
        "main_synthesize",
        "market_regime",
        "research",
        "strategy",
        "pre_trade_critic",
        "portfolio",
        "risk_analyst",
        "execution_advisor",
    }
)
MAX_SPANS = 128


class StageTiming:
    def __init__(self, clock: Callable[[], float], started: float) -> None:
        self.clock, self.started = clock, started
        self._lock = Lock()
        self._spans: list[dict[str, object]] = []
        self._sealed = False
        self._dropped = 0

    def _millis(self) -> int:
        return min(86_400_000, max(0, round((self.clock() - self.started) * 1000)))

    @contextmanager
    def span(self, stage: str, role: str = "graph") -> Iterator[None]:
        # Labels are fixed implementation vocabulary, never caller/model text.
        if stage not in STAGES or role not in ROLES:
            raise ValueError("UNKNOWN_DIAGNOSTIC_STAGE")
        row: dict[str, object] | None = None
        with self._lock:
            if not self._sealed:
                if len(self._spans) < MAX_SPANS:
                    row = {"stage": stage, "role": role, "start_millis": self._millis(), "status": "IN_FLIGHT"}
                    self._spans.append(row)
                else:
                    self._dropped += 1
        status = "RETURNED"
        try:
            yield
        except BaseException:
            status = "RAISED"
            raise
        finally:
            with self._lock:
                if row is not None and not self._sealed:
                    end = self._millis()
                    row.update(
                        end_millis=end, duration_millis=max(0, end - cast(int, row["start_millis"])), status=status
                    )

    def freeze(self) -> dict[str, object]:
        with self._lock:
            self._sealed = True
            elapsed = self._millis()
            return {
                "version": "arch008.monotonic-stages/1",
                "clock": "MONOTONIC",
                "elapsed_millis": elapsed,
                "spans": [dict(row) for row in self._spans],
                "dropped_spans": self._dropped,
            }
