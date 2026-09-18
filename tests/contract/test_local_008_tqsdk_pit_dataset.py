"""Admitted live-source facts become replayable Q2 data, never Q3/Q4 by fiat."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from futures_agent_os.adapters.tqsdk_contract_metadata import TqContractMetadataCandidate
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_pit_dataset import store_tq_quote_dataset
from futures_agent_os.adapters.tqsdk_quote_capture import capture_tq_quote_windows
from futures_agent_os.adapters.tqsdk_quote_quality import certify_tq_quote_window
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteFact
from futures_agent_os.adapters.tqsdk_use_admission import TqAdmittedQuote, TqSourceUseGrant, TqUse, admit_tq_quote
from futures_agent_os.reference_market_data import (
    ContractFee,
    ContractRuleVersion,
    DataQualityLevel,
    DatasetLayer,
    DeliveryRestrictions,
    FeeBasis,
    FeeSchedule,
    LocalFileDataStore,
    MarginRequirements,
    OffsetRules,
    PositionTradingLimits,
    PriceLimitRange,
    QualityReport,
    Rate,
    ReferenceProvenance,
    RuleEffectiveInterval,
    SnapshotPurpose,
    TradingSession,
)
from futures_agent_os.shared_kernel import EntityId, Money, Price, Quantity, RecordedAt, TradingDate


_AT = datetime(2026, 9, 18, 7, 0, tzinfo=UTC)
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _fixture(offset_seconds: int = 0) -> tuple[TqAdmittedQuote, TqSourceUseGrant, ContractRuleVersion]:
    source_time = _AT + timedelta(seconds=offset_seconds)
    candidate = TqContractMetadataCandidate(
        "KQ.m@DCE.i",
        "DCE.i2701",
        _AT - timedelta(milliseconds=100),
        _AT,
        Decimal("0.5"),
        1,
        100,
        Decimal("650"),
        Decimal("750"),
        1,
        _AT + timedelta(days=120),
        (("day", "09:00:00", "15:00:00"),),
    )
    registry = build_tq_instrument_registry((candidate,))
    fact = TqQuoteFact(
        "KQ.m@DCE.i",
        "DCE.i2701",
        "I",
        source_time,
        source_time + timedelta(seconds=1),
        Decimal("710.5"),
        Decimal("710"),
        Decimal("711"),
        Decimal("20"),
        Decimal("30"),
    )
    grant = TqSourceUseGrant(
        "tqsdk:quote:v1",
        frozenset(("DCE.I",)),
        frozenset((TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION, TqUse.LOCAL_RAW_RETENTION)),
        "evidence://synthetic-test-only/terms",
        "a" * 64,
        RecordedAt.from_datetime(_AT),
        RecordedAt.from_datetime(_AT + timedelta(days=1)),
        False,
        "LOCAL_ONLY",
    )
    admitted = admit_tq_quote(
        fact,
        registry=registry,
        grant=grant,
        purpose=SnapshotPurpose.EXECUTION,
        as_of=RecordedAt.from_datetime(source_time + timedelta(seconds=2)),
        retain_raw=True,
    )
    assert isinstance(admitted, TqAdmittedQuote)
    rule = ContractRuleVersion(
        EntityId.deterministic("contract_rule", "synthetic-dce-i2701"),
        admitted.instrument,
        RuleEffectiveInterval(TradingDate.parse("2026-09-01"), TradingDate.parse("2027-02-01")),
        1,
        ReferenceProvenance("synthetic://test-rule", RecordedAt.from_datetime(_AT)),
        Quantity("100", "tonne/lot", 0),
        Price("0.5", "CNY", "CNY/tonne", 1),
        Quantity("1", "lot", 0),
        MarginRequirements(Rate("0.20", 2), Rate("0.15", 2)),
        FeeSchedule(
            ContractFee(FeeBasis.PER_LOT, Money("10.00", "CNY", 2)),
            ContractFee(FeeBasis.PER_LOT, Money("10.00", "CNY", 2)),
            ContractFee(FeeBasis.PER_LOT, Money("10.00", "CNY", 2)),
        ),
        PriceLimitRange(Price("650.0", "CNY", "CNY/tonne", 1), Price("750.0", "CNY", "CNY/tonne", 1)),
        (TradingSession("DAY", time(9), time(15)),),
        TradingDate.parse("2027-01-14"),
        DeliveryRestrictions(TradingDate.parse("2027-01-10"), TradingDate.parse("2027-01-14")),
        PositionTradingLimits(Quantity("100", "lot", 0), Quantity("50", "lot", 0), Quantity("100", "lot", 0)),
        OffsetRules(True, True, False),
    )
    return admitted, grant, rule


def _stored_window(root, offsets: tuple[int, ...] = (0, 1, 2)):
    stored = []
    for offset in offsets:
        admitted, grant, rule = _fixture(offset)
        stored.append(
            store_tq_quote_dataset(
                admitted,
                grant=grant,
                rule=rule,
                root=root,
                ingested_at=RecordedAt.from_datetime(_AT + timedelta(seconds=offset + 3)),
            )
        )
    return tuple(stored)


def test_admitted_quote_is_stored_in_two_immutable_layers_with_pit_lineage(tmp_path) -> None:
    admitted, grant, rule = _fixture()
    ingested = RecordedAt.from_datetime(_AT + timedelta(seconds=3))
    frozen = store_tq_quote_dataset(admitted, grant=grant, rule=rule, root=tmp_path, ingested_at=ingested)
    assert frozen.raw_manifest.layer is DatasetLayer.RAW
    assert frozen.normalized_manifest.layer is DatasetLayer.NORMALIZED_PIT
    assert frozen.normalized_manifest.upstream_manifest_ids == (frozen.raw_manifest.dataset_id,)
    assert frozen.normalized_manifest.quality.level is DataQualityLevel.Q2_RESEARCH
    assert frozen.observation.reference.reference_id == "DCE.I2701"
    assert frozen.observation.event_time == RecordedAt.from_datetime(_AT)
    assert frozen.observation.available_time == RecordedAt.from_datetime(_AT + timedelta(seconds=1))
    assert frozen.observation.ingested_at == ingested
    assert frozen.observation.dataset_record_ref is not None
    assert frozen.observation.dataset_record_ref.manifest_id == frozen.normalized_manifest.dataset_id
    assert (
        LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(frozen.raw_manifest.dataset_id).manifest
        == frozen.raw_manifest
    )
    assert (
        LocalFileDataStore(tmp_path, DatasetLayer.NORMALIZED_PIT).get(frozen.normalized_manifest.dataset_id).manifest
        == frozen.normalized_manifest
    )
    repeated = store_tq_quote_dataset(admitted, grant=grant, rule=rule, root=tmp_path, ingested_at=ingested)
    assert repeated == frozen


def test_storage_denials_do_not_write_quote_files(tmp_path) -> None:
    admitted, grant, rule = _fixture()
    ingested = RecordedAt.from_datetime(_AT + timedelta(seconds=3))
    without_retention = replace(grant, allowed_uses=grant.allowed_uses - {TqUse.LOCAL_RAW_RETENTION})
    with pytest.raises(ValueError, match="grant differs"):
        store_tq_quote_dataset(admitted, grant=without_retention, rule=rule, root=tmp_path, ingested_at=ingested)
    with pytest.raises(ValueError, match="raw quote retention"):
        store_tq_quote_dataset(
            replace(admitted, grant_content_sha256=without_retention.content_sha256),
            grant=without_retention,
            rule=rule,
            root=tmp_path,
            ingested_at=ingested,
        )
    with pytest.raises(ValueError, match="tick or limits"):
        store_tq_quote_dataset(
            replace(admitted, fact=replace(admitted.fact, last_price=Decimal("710.3"))),
            grant=grant,
            rule=rule,
            root=tmp_path,
            ingested_at=ingested,
        )
    with pytest.raises(ValueError, match="source or actual contract"):
        store_tq_quote_dataset(
            replace(admitted, fact=replace(admitted.fact, source_ref="different-source")),
            grant=grant,
            rule=rule,
            root=tmp_path,
            ingested_at=ingested,
        )
    with pytest.raises(ValueError, match="unavailable"):
        store_tq_quote_dataset(
            admitted,
            grant=grant,
            rule=replace(
                rule,
                provenance=ReferenceProvenance(
                    "synthetic://late", RecordedAt.from_datetime(_AT + timedelta(seconds=4))
                ),
            ),
            root=tmp_path,
            ingested_at=ingested,
        )
    assert not (tmp_path / "objects").exists()


def test_immutable_quote_window_is_certified_for_local_simulation_q4(tmp_path) -> None:
    stored = _stored_window(tmp_path)
    as_of = RecordedAt.from_datetime(_AT + timedelta(seconds=6))

    certified = certify_tq_quote_window(stored, root=tmp_path, as_of=as_of)

    assert certified.manifest.quality.level is DataQualityLevel.Q4_EXECUTION
    assert certified.manifest.upstream_manifest_ids == tuple(item.normalized_manifest.dataset_id for item in stored)
    assert certified.latest_observation.event_time == RecordedAt.from_datetime(_AT + timedelta(seconds=2))
    assert certified.latest_observation.dataset_record_ref is not None
    assert certified.latest_observation.dataset_record_ref.manifest_id == certified.manifest.dataset_id
    assert certified.sample_count == 3
    assert certified.maximum_source_gap_seconds == 1
    assert certified.maximum_source_to_available_seconds == 1
    assert certified.maximum_available_to_ingested_seconds == 2
    assert certified.latest_age_seconds == 4
    assert LocalFileDataStore(tmp_path, DatasetLayer.NORMALIZED_PIT).get(certified.manifest.dataset_id).manifest == (
        certified.manifest
    )


def test_q4_certification_fails_before_writing_for_incomplete_or_bad_windows(tmp_path) -> None:
    stored = _stored_window(tmp_path)
    manifest_count = len(tuple((tmp_path / "manifests" / DatasetLayer.NORMALIZED_PIT.value).iterdir()))
    as_of = RecordedAt.from_datetime(_AT + timedelta(seconds=6))

    with pytest.raises(ValueError, match="too few samples"):
        certify_tq_quote_window(stored[:2], root=tmp_path, as_of=as_of)
    with pytest.raises(ValueError, match="strictly increasing"):
        certify_tq_quote_window((stored[0], stored[0], stored[1]), root=tmp_path, as_of=as_of)
    with pytest.raises(ValueError, match="freshness"):
        certify_tq_quote_window(
            stored,
            root=tmp_path,
            as_of=RecordedAt.from_datetime(_AT + timedelta(seconds=8)),
        )
    tampered = replace(
        stored[1],
        normalized_manifest=replace(
            stored[1].normalized_manifest,
            quality=QualityReport(DataQualityLevel.Q3_DECISION, "tampered", as_of),
        ),
    )
    with pytest.raises(ValueError, match="storage differs"):
        certify_tq_quote_window((stored[0], tampered, stored[2]), root=tmp_path, as_of=as_of)

    assert len(tuple((tmp_path / "manifests" / DatasetLayer.NORMALIZED_PIT.value).iterdir())) == manifest_count


class _StreamingQuoteApi:
    def __init__(self) -> None:
        self._now = datetime.now(UTC) - timedelta(seconds=1)
        self._refs = {
            "KQ.m@DCE.i": SimpleNamespace(
                datetime=self._stamp(0),
                underlying_symbol="DCE.i2701",
                last_price=Decimal("710.0"),
                bid_price1=Decimal("710.0"),
                ask_price1=Decimal("710.5"),
                bid_volume1=20,
                ask_volume1=30,
            )
        }
        self.waits = 0
        self.closed = False

    def _stamp(self, seconds: int) -> str:
        return (self._now + timedelta(seconds=seconds)).astimezone(_SHANGHAI).isoformat()

    def get_quote(self, symbol: str):
        return self._refs[symbol]

    def wait_update(self, deadline: float) -> bool:
        self.waits += 1
        self._now += timedelta(milliseconds=100)
        ref = self._refs["KQ.m@DCE.i"]
        ref.datetime = self._stamp(0)
        ref.last_price = Decimal("710.0") + Decimal(self.waits) * Decimal("0.5")
        ref.bid_price1 = ref.last_price
        ref.ask_price1 = ref.last_price + Decimal("0.5")
        return True

    def close(self) -> None:
        self.closed = True


def test_grant_gated_capture_writes_and_certifies_a_realistic_stream(tmp_path) -> None:
    admitted, grant, rule = _fixture()
    candidate = TqContractMetadataCandidate(
        "KQ.m@DCE.i",
        "DCE.i2701",
        _AT - timedelta(milliseconds=100),
        _AT,
        Decimal("0.5"),
        1,
        100,
        Decimal("650"),
        Decimal("750"),
        1,
        _AT + timedelta(days=120),
        (("day", "09:00:00", "15:00:00"),),
    )
    registry = build_tq_instrument_registry((candidate,))
    api = _StreamingQuoteApi()
    fixture_account = "acct"
    fixture_password = "".join(("p", "w"))
    result = capture_tq_quote_windows(
        ("KQ.m@DCE.i",),
        registry=registry,
        grants=(grant,),
        rules={"DCE.I2701": rule},
        root=tmp_path,
        min_samples=3,
        max_samples=3,
        account=fixture_account,
        password=fixture_password,
        api_factory=lambda account, password: api,
    )
    assert result.accepted_updates == 2
    assert result.windows[0].sample_count == 3
    assert result.windows[0].certified.manifest.quality.level is DataQualityLevel.Q4_EXECUTION
    assert api.closed


def test_capture_rejects_missing_rights_before_opening_tqsdk(tmp_path) -> None:
    _, grant, rule = _fixture()
    candidate = TqContractMetadataCandidate(
        "KQ.m@DCE.i",
        "DCE.i2701",
        _AT - timedelta(milliseconds=100),
        _AT,
        Decimal("0.5"),
        1,
        100,
        Decimal("650"),
        Decimal("750"),
        1,
        _AT + timedelta(days=120),
        (("day", "09:00:00", "15:00:00"),),
    )
    registry = build_tq_instrument_registry((candidate,))
    opened = False
    fixture_account = "acct"
    fixture_password = "".join(("p", "w"))

    def api_factory(account: str, password: str):
        nonlocal opened
        opened = True
        raise AssertionError("network must not open without a grant")

    denied = grant.__class__(
        grant.source_ref,
        grant.varieties,
        frozenset((TqUse.RESEARCH,)),
        grant.evidence_ref,
        grant.evidence_sha256,
        grant.recorded_at,
        grant.effective_until,
        grant.redistribution_allowed,
        grant.environment,
    )
    with pytest.raises(ValueError, match="grant"):
        capture_tq_quote_windows(
            ("KQ.m@DCE.i",),
            registry=registry,
            grants=(denied,),
            rules={"DCE.I2701": rule},
            root=tmp_path,
            account=fixture_account,
            password=fixture_password,
            api_factory=api_factory,
        )
    assert not opened
