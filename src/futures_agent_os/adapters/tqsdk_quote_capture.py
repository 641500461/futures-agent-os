"""Grant-gated, bounded TqSdk quote-window capture.

This adapter is the bridge between a read-only TqSdk subscription and the
immutable Q2/Q4 local data path.  It deliberately requires the operator
source-use grant and a complete rule for every actual contract *before* it
opens the TqSdk session.  It never calls an order API and never creates an
execution authority.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
import time
from collections.abc import Callable, Mapping
from zoneinfo import ZoneInfo

from futures_agent_os.reference_market_data import (
    ContractRuleVersion,
    DynamicPriceLimitContext,
    InstrumentRegistry,
    SnapshotPurpose,
)
from futures_agent_os.reference_market_data.dynamic_price_limits import DailyQuoteLineage
from futures_agent_os.shared_kernel import Failure, RecordedAt, canonical_json_text

from .tqsdk_pit_dataset import TqQuoteDataset, store_tq_quote_dataset
from .tqsdk_quote_quality import TqCertifiedQuoteWindow, certify_tq_quote_window
from .tqsdk_quotes import (
    TqQuoteError,
    TqQuoteFact,
    _MAIN,
    _QuoteApi,
    _QuoteRef,
    _credentials,
    _identity,
    _quote_payload,
    _sdk_api,
    _quote_values,
    load_tq_credentials,
    normalize_tq_quote,
)
from .tqsdk_use_admission import TqAdmittedQuote, TqSourceUseGrant, TqUse, admit_tq_quote


_SHANGHAI = ZoneInfo("Asia/Shanghai")
_MAX_FUTURE_SOURCE_SKEW_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class CapturedTqQuoteWindow:
    """One immutable, actual-contract-bound window per requested symbol."""

    requested_symbol: str
    actual_contract: str
    datasets: tuple[TqQuoteDataset, ...]
    certified: TqCertifiedQuoteWindow
    dynamic_price_limit_context: DynamicPriceLimitContext | None = None

    @property
    def sample_count(self) -> int:
        return len(self.datasets)

    def to_dict(self) -> dict[str, object]:
        return {
            "requested_symbol": self.requested_symbol,
            "actual_contract": self.actual_contract,
            "sample_count": self.sample_count,
            "quality": self.certified.manifest.quality.level.value,
            "manifest_id": str(self.certified.manifest.dataset_id),
            "manifest_sha256": self.certified.manifest.content_hash,
        }


@dataclass(frozen=True, slots=True)
class DatedRuleSelection:
    rule: ContractRuleVersion
    dynamic_price_limit_context: DynamicPriceLimitContext | None = None


@dataclass(frozen=True, slots=True)
class TqQuoteCaptureResult:
    """Capture result.  A result is always local simulation data only."""

    windows: tuple[CapturedTqQuoteWindow, ...]
    accepted_updates: int

    def to_dict(self) -> dict[str, object]:
        return {
            "status": "TQSDK_QUOTE_WINDOWS_CAPTURED",
            "quality_scope": "Q4_LOCAL_SIMULATION_QUOTE_WINDOW_ONLY",
            "execution_authority": False,
            "decision_eligible": False,
            "simulation_ready": False,
            "accepted_updates": self.accepted_updates,
            "windows": [window.to_dict() for window in self.windows],
        }


def capture_tq_quote_windows(
    symbols: tuple[str, ...],
    *,
    registry: InstrumentRegistry,
    grants: tuple[TqSourceUseGrant, ...],
    rules: Mapping[str, ContractRuleVersion],
    root: Path,
    duration_seconds: int = 30,
    min_samples: int = 3,
    max_samples: int = 100,
    max_age_seconds: int = 120,
    account: str | None = None,
    password: str | None = None,
    api_factory: Callable[[str, str], _QuoteApi] = _sdk_api,
    on_poll: Callable[[], None] | None = None,
    rule_resolver: Callable[[TqQuoteFact], ContractRuleVersion | DatedRuleSelection] | None = None,
    require_exact_quote_limits: bool = False,
) -> TqQuoteCaptureResult:
    """Capture bounded windows, write Q2 lineage, and certify their Q4 quality.

    The preflight checks source-use rights for every requested variety before
    opening the network session.  Actual contract identity is then fixed on
    the first source update; a main contract rollover or any timestamp/quote
    inconsistency aborts the capture.  Q4 here is the existing local
    quote-quality level; it does not replace the dated trading-calendar gate.
    Q2 objects are written only after all samples have passed admission and
    rule checks.  If the post-write immutable Q4 audit fails, the Q2 objects
    remain available for research/replay and no Q4 manifest is returned.
    """

    if not symbols or len(symbols) != len(set(symbols)):
        raise TqQuoteError("capture requires unique symbols")
    if not isinstance(registry, InstrumentRegistry) or not isinstance(root, Path):
        raise TypeError("capture requires an InstrumentRegistry and Path")
    if not isinstance(grants, tuple) or any(not isinstance(item, TqSourceUseGrant) for item in grants):
        raise TypeError("capture grants must be a typed tuple")
    if not grants:
        raise TqQuoteError("capture requires an explicit source-use grant")
    if not 1 <= duration_seconds <= 300 or not 3 <= min_samples <= max_samples <= 10000:
        raise TqQuoteError("capture limits are outside the bounded policy")
    if max_age_seconds < 1:
        raise TqQuoteError("capture max_age_seconds must be positive")
    for symbol in symbols:
        exchange, variety, _ = _identity(symbol)
        scope = f"{exchange.value}.{variety}"
        matching = tuple(
            grant
            for grant in grants
            if scope in grant.varieties
            and TqUse.SIMULATION_DECISION in grant.allowed_uses
            and TqUse.SIMULATION_EXECUTION in grant.allowed_uses
            and TqUse.LOCAL_RAW_RETENTION in grant.allowed_uses
        )
        if len(matching) != 1:
            raise TqQuoteError("capture requires exactly one execution and retention grant per variety")
    if any(not isinstance(key, str) or not isinstance(value, ContractRuleVersion) for key, value in rules.items()):
        raise TypeError("capture rules must map exact contract text to ContractRuleVersion")
    account, password = _credentials(account, password)
    # All grant/rule shape checks above intentionally happen before api_factory.
    try:
        api = api_factory(account, password)
    except Exception:
        raise TqQuoteError("TqSdk initialization failed") from None

    try:
        references = {symbol: api.get_quote(symbol) for symbol in symbols}
        exact_references: dict[str, tuple[str, _QuoteRef]] = {}
        deadline = time.monotonic() + duration_seconds
        samples: dict[str, list[TqQuoteFact]] = {symbol: [] for symbol in symbols}
        latest: dict[str, TqQuoteFact] = {}
        rejected_future_source_times: dict[str, datetime] = {}
        accepted_updates = 0
        while True:
            acquired_at = datetime.now(UTC)
            for symbol, reference in references.items():
                if not reference.datetime or (_MAIN.fullmatch(symbol) and not reference.underlying_symbol):
                    continue
                quote_reference = reference
                if require_exact_quote_limits:
                    actual_contract = reference.underlying_symbol if _MAIN.fullmatch(symbol) else symbol
                    if not actual_contract:
                        continue
                    previous_exact = exact_references.get(symbol)
                    if previous_exact is not None and previous_exact[0] != actual_contract:
                        raise TqQuoteError("actual contract changed during exact-limit capture")
                    if previous_exact is None:
                        previous_exact = (actual_contract, api.get_quote(actual_contract))
                        exact_references[symbol] = previous_exact
                    quote_reference = previous_exact[1]
                    if not quote_reference.datetime:
                        continue
                    direct_identity = getattr(quote_reference, "instrument_id", None)
                    if direct_identity is not None and direct_identity != actual_contract:
                        raise TqQuoteError("exact quote identity differs from subscribed actual contract")
                payload = _quote_payload(quote_reference, include_daily_limits=require_exact_quote_limits)
                if require_exact_quote_limits:
                    payload["underlying_symbol"] = actual_contract
                try:
                    fact = normalize_tq_quote(
                        symbol,
                        payload,
                        acquired_at=acquired_at,
                        max_age_seconds=max_age_seconds,
                        require_daily_limits=require_exact_quote_limits,
                    )
                except TqQuoteError as error:
                    if str(error) == "quote is future-dated or stale":
                        source_time = datetime.fromisoformat(str(payload["datetime"]))
                        if source_time.tzinfo is None:
                            source_time = source_time.replace(tzinfo=_SHANGHAI)
                        source_time = source_time.astimezone(UTC)
                        future_seconds = (source_time - acquired_at).total_seconds()
                        rejected_at = rejected_future_source_times.get(symbol)
                        if rejected_at is not None and source_time <= rejected_at:
                            continue
                        if 0 < future_seconds <= _MAX_FUTURE_SOURCE_SKEW_SECONDS:
                            # TqSdk may publish a half-second exchange timestamp
                            # before the local clock reaches it. Keep the received
                            # payload, but admit it only after wall time catches up.
                            wait_seconds = future_seconds + 0.01
                            if time.monotonic() + wait_seconds >= deadline:
                                raise TqQuoteError("TqSdk quote capture timed out before minimum samples") from None
                            time.sleep(wait_seconds)
                            fact = normalize_tq_quote(
                                symbol,
                                payload,
                                acquired_at=datetime.now(UTC),
                                max_age_seconds=max_age_seconds,
                                require_daily_limits=require_exact_quote_limits,
                            )
                        elif not samples[symbol]:
                            if future_seconds > _MAX_FUTURE_SOURCE_SKEW_SECONDS:
                                # Never admit this already-received future quote
                                # merely because wall time catches up later.
                                rejected_future_source_times[symbol] = source_time
                            continue
                        else:
                            raise
                    else:
                        raise
                rejected_at = rejected_future_source_times.get(symbol)
                if rejected_at is not None and fact.source_time <= rejected_at:
                    continue
                previous = latest.get(symbol)
                if previous is not None:
                    if fact.actual_contract != previous.actual_contract:
                        raise TqQuoteError("actual contract changed during capture")
                    if fact.source_time < previous.source_time:
                        raise TqQuoteError("source timestamp moved backward")
                    if fact.source_time == previous.source_time:
                        if _quote_values(fact) != _quote_values(previous):
                            raise TqQuoteError("quote changed without a new source timestamp")
                        continue
                    accepted_updates += 1
                latest[symbol] = fact
                if len(samples[symbol]) < max_samples:
                    samples[symbol].append(fact)
            if all(len(items) >= min_samples for items in samples.values()):
                if on_poll is not None:
                    on_poll()
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TqQuoteError("TqSdk quote capture timed out before minimum samples")
            if on_poll is not None:
                on_poll()
            if not api.wait_update(deadline=time.time() + min(remaining, 1.0 if on_poll is not None else remaining)):
                if on_poll is None or time.monotonic() >= deadline:
                    raise TqQuoteError("TqSdk quote capture timed out before minimum samples")
        # Validate/admit every fact before the first write, so a bad late sample
        # cannot create a partially accepted quote window.
        admitted_by_symbol: dict[str, list[tuple[TqAdmittedQuote, DatedRuleSelection]]] = {
            symbol: [] for symbol in symbols
        }
        for symbol in symbols:
            for fact in samples[symbol]:
                exchange, variety, _ = _identity(fact.actual_contract)
                scope = f"{exchange.value}.{variety}"
                grant = next(
                    item
                    for item in grants
                    if scope in item.varieties
                    and TqUse.SIMULATION_DECISION in item.allowed_uses
                    and TqUse.SIMULATION_EXECUTION in item.allowed_uses
                    and TqUse.LOCAL_RAW_RETENTION in item.allowed_uses
                )
                as_of = RecordedAt.from_datetime(fact.acquired_at)
                admitted = admit_tq_quote(
                    fact,
                    registry=registry,
                    grant=grant,
                    purpose=SnapshotPurpose.EXECUTION,
                    as_of=as_of,
                    retain_raw=True,
                )
                if isinstance(admitted, Failure):
                    raise TqQuoteError(f"quote admission failed: {admitted.message or admitted.reason_code.value}")
                selected = rule_resolver(fact) if rule_resolver is not None else rules.get(fact.actual_contract.upper())
                if selected is None:
                    raise TqQuoteError("capture requires a complete rule for every actual contract")
                selection = selected if isinstance(selected, DatedRuleSelection) else DatedRuleSelection(selected)
                rule = selection.rule
                if rule.instrument != admitted.instrument:
                    raise TqQuoteError("quote rule does not bind the admitted actual contract")
                if require_exact_quote_limits and (
                    fact.lower_limit is None or fact.upper_limit is None or fact.price_tick is None
                ):
                    raise TqQuoteError("exact-contract quote lacks same-batch daily limits")
                if admitted_by_symbol[symbol] and admitted_by_symbol[symbol][-1][1] != selection:
                    raise TqQuoteError("contract rule changed during capture")
                admitted_by_symbol[symbol].append((admitted, selection))
        captured: list[CapturedTqQuoteWindow] = []
        for symbol in symbols:
            datasets = tuple(
                store_tq_quote_dataset(
                    admitted,
                    grant=next(
                        item
                        for item in grants
                        if f"{admitted.instrument.variety.exchange.value}.{admitted.instrument.variety.code}"
                        in item.varieties
                        and TqUse.LOCAL_RAW_RETENTION in item.allowed_uses
                    ),
                    rule=selection.rule,
                    root=root,
                    ingested_at=RecordedAt.from_datetime(admitted.fact.acquired_at),
                )
                for admitted, selection in admitted_by_symbol[symbol]
            )
            as_of = RecordedAt.from_datetime(datasets[-1].observation.ingested_at.value)
            certified = certify_tq_quote_window(datasets, root=root, as_of=as_of)
            context = admitted_by_symbol[symbol][-1][1].dynamic_price_limit_context
            if context is not None:
                context = replace(
                    context,
                    quote_lineage=DailyQuoteLineage(
                        datasets[0].raw_manifest,
                        datasets[0].normalized_manifest,
                        canonical_json_text(admitted_by_symbol[symbol][0][0].fact.to_dict()),
                        datasets[0].observation.reference_id,
                    ),
                )
            captured.append(
                CapturedTqQuoteWindow(
                    symbol,
                    datasets[-1].observation.reference_id,
                    datasets,
                    certified,
                    context,
                )
            )
        return TqQuoteCaptureResult(tuple(captured), accepted_updates)
    except TqQuoteError:
        raise
    except Exception as error:
        # Keep provider text out of the boundary while retaining a chained
        # traceback for local diagnostics and contract-test failures.
        raise TqQuoteError("TqSdk quote capture failed") from error
    finally:
        try:
            api.close()
        except Exception:
            raise TqQuoteError("TqSdk close failed") from None


__all__ = ["CapturedTqQuoteWindow", "TqQuoteCaptureResult", "capture_tq_quote_windows", "load_tq_credentials"]
