"""A local pilot identity fallback never manufactures metadata or prices."""

from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from futures_agent_os.adapters.pilot_startup_registry import pilot_startup_registry
from futures_agent_os.adapters.pilot_startup_registry import read_pilot_identity, IdentityQueryTimeout
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError, normalize_tq_quote
from futures_agent_os.shared_kernel import RecordedAt, Failure

PILOT_SYMBOLS = ("DCE.lh2701", "DCE.i2701")

NOW = datetime(2026, 11, 12, 1, tzinfo=UTC)


def inputs(tmp_path):
    # Synthetic local snapshots reproduce the reviewed LH/I input shape.
    cache, rule_items = {}, []
    for symbol, tick, multiplier, lower, upper in (
        ("DCE.lh2701", 5, 16, 8930, 10060),
        ("DCE.i2701", 0.5, 100, 645, 727),
    ):
        cache[symbol] = {
            "instrument_id": symbol,
            "datetime": "2026-11-11 11:13:19.541000",
            "expire_datetime": datetime(2027, 1, 20, tzinfo=UTC).timestamp(),
            "delivery_year": 2027,
            "delivery_month": 1,
            "price_tick": tick,
            "volume_multiple": multiplier,
            "min_limit_order_volume": 1,
            "lower_limit": lower,
            "upper_limit": upper,
        }
        rule_items.append(
            {
                "actual_contract": symbol,
                "last_trading_date": "2027-01-20",
                "provenance": {
                    "acquired_at": "2026-11-11T03:14:16+00:00",
                    "source_ref": "synthetic-reviewed-pilot-source",
                },
                "tick_size": {"amount": str(tick)},
                "multiplier": {"amount": str(multiplier)},
                "minimum_order_quantity": {"amount": "1"},
                "price_limits": {"lower": {"amount": str(lower)}, "upper": {"amount": str(upper)}},
            }
        )
    rules = {"schema_version": "tqsdk-contract-rule-release-v1", "release_version": 1, "rules": rule_items}
    (tmp_path / "live-metadata.json").write_text(json.dumps(cache))
    (tmp_path / "rules.json").write_text(json.dumps(rules))
    return cache, rules


def timed_out(symbol):
    raise IdentityQueryTimeout("identity query timed out")


def test_cached_exact_identity_has_explicit_provenance_and_no_quote(tmp_path):
    inputs(tmp_path)
    registry, sources = pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=timed_out)
    for symbol, source in zip(PILOT_SYMBOLS, sources):
        resolved = registry.resolve(symbol, RecordedAt.from_datetime(NOW))
        assert not isinstance(resolved, Failure)
        assert resolved.target.reference_id == symbol.upper()
        assert source["kind"] == "CACHED_IDENTITY_ONLY"
        assert source["execution_quote"] is False and source["daily_limits_restored"] is False
        assert len(source["cache_sha256"]) == 64
    encoded = str(registry)
    assert "local-cache:maint003:identity-only" in encoded
    assert "last_price" not in encoded and "lower_limit" not in encoded
    assert isinstance(registry.resolve("KQ.m@DCE.lh", RecordedAt.from_datetime(NOW)), Failure)
    with pytest.raises(TqQuoteError):
        normalize_tq_quote("DCE.lh2701", {}, acquired_at=NOW)


def test_fresh_i_and_cached_lh_are_combined(tmp_path):
    cache, _ = inputs(tmp_path)

    def read(symbol):
        if symbol == "DCE.lh2701":
            return timed_out(symbol)
        return static_row(cache[symbol], symbol)

    registry, sources = pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=read)
    assert [source["kind"] for source in sources] == ["CACHED_IDENTITY_ONLY", "SOURCE_STATIC_IDENTITY_ONLY"]
    assert len(registry.aliases) == 4


def static_row(item, symbol):
    return {
        **item,
        "exchange_id": symbol.split(".")[0],
        "product_id": "".join(ch for ch in symbol.split(".")[1] if ch.isalpha()),
        "expired": False,
        "ins_class": "FUTURE",
    }


def test_closed_lh_and_trading_i_boot_with_expired_cache_no_execution_prices(tmp_path):
    cache, _ = inputs(tmp_path)
    later = NOW + timedelta(days=2)

    # A real static info result need not contain quote time, a price, or any bid or ask.
    def read(symbol):
        row = static_row(cache[symbol], symbol)
        for key in ("datetime", "upper_limit", "lower_limit"):
            del row[key]
        return row

    registry, sources = pilot_startup_registry(tmp_path, clock=lambda: later, read_identity=read)
    for symbol, source in zip(PILOT_SYMBOLS, sources, strict=True):
        assert source["kind"] == "SOURCE_STATIC_IDENTITY_ONLY"
        assert source["execution_quote"] is source["daily_limits_restored"] is source["execution_authority"] is False
        assert source["source_published_at"] is None
        assert registry.resolve(symbol, RecordedAt.from_datetime(later)).target.reference_id == symbol.upper()
        assert isinstance(registry.resolve(symbol, RecordedAt.from_datetime(NOW)), Failure)


@pytest.mark.parametrize(
    "field,value",
    [
        ("instrument_id", "DCE.lh2705"),
        ("product_id", "i"),
        ("exchange_id", "SHFE"),
        ("ins_class", "CONT"),
        ("expired", True),
        ("delivery_year", 2028),
        ("delivery_month", 3),
        ("price_tick", 0.5),
        ("price_tick", None),
        ("delivery_month", True),
        ("volume_multiple", 100),
        ("min_limit_order_volume", 2),
        ("expire_datetime", 1801011600),
        ("expire_datetime", float("nan")),
        ("expire_datetime", 0),
    ],
)
def test_live_identity_conflict_never_uses_valid_cache(tmp_path, field, value):
    cache, _ = inputs(tmp_path)

    def read(symbol):
        return {**static_row(cache[symbol], symbol), field: value}

    with pytest.raises(ValueError):
        pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=read)


def test_static_reader_only_queries_exact_contract_and_closes():
    calls = []

    class Table:
        def to_dict(self, orient):
            assert orient == "records"
            return [{"instrument_id": PILOT_SYMBOLS[0]}]

    def query(symbol):
        calls.append(symbol)
        return Table()

    api = SimpleNamespace(query_symbol_info=query, close=lambda: calls.append("closed"))
    assert (
        read_pilot_identity(PILOT_SYMBOLS[0], account="a", password="b", api_factory=lambda *_: api)["instrument_id"]
        == PILOT_SYMBOLS[0]
    )
    assert calls == [PILOT_SYMBOLS[0], "closed"]


@pytest.mark.parametrize(
    "bad", ("schema", "contract", "expiry", "stale", "future", "tick", "multiplier", "bounds", "ruleversion")
)
def test_cache_fails_closed(tmp_path, bad):
    cache, rules = inputs(tmp_path)
    item = cache["DCE.lh2701"]
    if bad == "schema":
        cache.pop("DCE.i2701")
    elif bad == "contract":
        item["instrument_id"] = "DCE.lh2703"
    elif bad == "expiry":
        item["expire_datetime"] = (NOW - timedelta(seconds=1)).timestamp()
    elif bad == "stale":
        item["datetime"] = "2026-11-10 11:00:00"
    elif bad == "future":
        item["datetime"] = "2026-11-13 11:00:00"
    elif bad == "tick":
        item["price_tick"] = 10
    elif bad == "multiplier":
        item["volume_multiple"] = 100
    elif bad == "bounds":
        item["lower_limit"] = 8900
    else:
        rules["release_version"] = 0
    (tmp_path / "live-metadata.json").write_text(json.dumps(cache))
    (tmp_path / "rules.json").write_text(json.dumps(rules))
    with pytest.raises(ValueError):
        pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=timed_out)


def test_conflicting_fresh_metadata_never_falls_back(tmp_path):
    inputs(tmp_path)

    def invalid(symbol):
        raise TqQuoteError("metadata instrument_id differs from actual contract")

    with pytest.raises(TqQuoteError, match="instrument_id"):
        pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=invalid)


def test_configured_successor_validates_contract_expiry_and_visibility(tmp_path):
    cache, release = inputs(tmp_path)
    release["release_version"] = 3
    release["rules"][1]["last_trading_date"] = "2027-01-21"
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(release))

    def read(symbol):
        return static_row(cache[symbol], symbol)

    with pytest.raises(ValueError, match="expiry differs"):
        pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=read)
    cache[PILOT_SYMBOLS[1]]["expire_datetime"] += 86400
    _, sources = pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=read)
    assert all(not item["execution_authority"] for item in sources)
    with pytest.raises(ValueError, match="not yet visible"):
        pilot_startup_registry(tmp_path, clock=lambda: NOW - timedelta(days=2), read_identity=read)


@pytest.mark.parametrize("numeric", [int, float])
def test_third_configured_contract_different_exchange_and_delivery(tmp_path, numeric):
    cache, release = inputs(tmp_path)
    symbol = "SHFE.cu2703"
    row = {
        **cache[PILOT_SYMBOLS[0]],
        "instrument_id": symbol,
        "delivery_year": numeric(2027),
        "delivery_month": numeric(3),
        "exchange_id": "SHFE",
        "product_id": "cu",
        "expired": False,
        "ins_class": "FUTURE",
        "expire_datetime": datetime(2027, 3, 15, tzinfo=UTC).timestamp(),
    }
    rule = {**release["rules"][0], "actual_contract": symbol, "last_trading_date": "2027-03-15"}
    release["rules"] = [rule]
    (tmp_path / "rules.json").write_text(json.dumps(release))
    registry, sources = pilot_startup_registry(
        tmp_path, symbols=(symbol,), read_identity=lambda _: row, clock=lambda: NOW
    )
    assert registry.resolve(symbol, RecordedAt.from_datetime(NOW)).target.reference_id == "SHFE.CU2703"
    assert len(sources) == 1 and sources[0]["execution_authority"] is False
    (tmp_path / "live-metadata.json").write_text(json.dumps({symbol: row}))
    cached, observations = pilot_startup_registry(
        tmp_path, symbols=(symbol,), read_identity=timed_out, clock=lambda: NOW
    )
    assert cached.resolve(symbol, RecordedAt.from_datetime(NOW)).target.reference_id == "SHFE.CU2703"
    assert observations[0]["kind"] == "CACHED_IDENTITY_ONLY"
    assert observations[0]["daily_limits_restored"] is False
    with pytest.raises(ValueError):
        pilot_startup_registry(
            tmp_path, symbols=(symbol,), read_identity=lambda _: {**row, "delivery_month": 1}, clock=lambda: NOW
        )


@pytest.mark.parametrize("symbol", PILOT_SYMBOLS)
def test_sdk_integral_float_delivery_catalog_boots_exact_contract(tmp_path, symbol):
    cache, _ = inputs(tmp_path)
    row = static_row(cache[symbol], symbol)
    row.update(delivery_year=2027.0, delivery_month=1.0)
    registry, sources = pilot_startup_registry(
        tmp_path, symbols=(symbol,), read_identity=lambda _: row, clock=lambda: NOW
    )
    assert registry.resolve(symbol, RecordedAt.from_datetime(NOW)).target.reference_id == symbol.upper()
    assert sources[0]["kind"] == "SOURCE_STATIC_IDENTITY_ONLY"
    assert sources[0]["execution_quote"] is sources[0]["execution_authority"] is False
    # The exact same shape is accepted by the bounded identity-only cache path.
    (tmp_path / "live-metadata.json").write_text(json.dumps({symbol: row}))
    cached, observations = pilot_startup_registry(
        tmp_path, symbols=(symbol,), read_identity=timed_out, clock=lambda: NOW
    )
    assert cached.resolve(symbol, RecordedAt.from_datetime(NOW)).target.reference_id == symbol.upper()
    assert observations[0]["kind"] == "CACHED_IDENTITY_ONLY"
    assert observations[0]["execution_authority"] is False


@pytest.mark.parametrize("field", ["delivery_year", "delivery_month"])
@pytest.mark.parametrize(
    "bad", [True, False, None, "2027", "1", 2027.5, 1.5, float("nan"), float("inf"), -float("inf"), 0, -1]
)
def test_delivery_numeric_normalization_never_coerces_invalid_or_missing_values(tmp_path, field, bad):
    cache, _ = inputs(tmp_path)
    row = {**static_row(cache[PILOT_SYMBOLS[0]], PILOT_SYMBOLS[0]), field: bad}
    with pytest.raises(ValueError, match="exact listed contract differs"):
        pilot_startup_registry(tmp_path, symbols=(PILOT_SYMBOLS[0],), read_identity=lambda _: row, clock=lambda: NOW)
    del row[field]
    with pytest.raises(ValueError, match="exact listed contract differs"):
        pilot_startup_registry(tmp_path, symbols=(PILOT_SYMBOLS[0],), read_identity=lambda _: row, clock=lambda: NOW)


@pytest.mark.parametrize("field,value", [("delivery_year", 2028.0), ("delivery_month", 2.0), ("delivery_month", 13.0)])
def test_integral_float_wrong_delivery_still_rejects_without_cache_fallback(tmp_path, field, value):
    cache, _ = inputs(tmp_path)
    row = {**static_row(cache[PILOT_SYMBOLS[0]], PILOT_SYMBOLS[0]), field: value}
    with pytest.raises(ValueError, match="exact listed contract differs"):
        pilot_startup_registry(tmp_path, symbols=(PILOT_SYMBOLS[0],), read_identity=lambda _: row, clock=lambda: NOW)


def _cf_dates(tmp_path):
    cache, release = inputs(tmp_path)
    symbol = "CZCE.CF701"
    expiry = datetime(2027, 1, 15, tzinfo=UTC)
    cache = {symbol: {**cache[PILOT_SYMBOLS[0]], "instrument_id": symbol, "expire_datetime": expiry.timestamp()}}
    rule = {**release["rules"][0], "actual_contract": symbol, "last_trading_date": "2027-01-14"}
    release["rules"] = [rule]
    (tmp_path / "live-metadata.json").write_text(json.dumps(cache))
    (tmp_path / "rules.json").write_text(json.dumps(release))
    review = {
        "actual_contract": symbol,
        "provider_expiry_date": "2027-01-15",
        "last_trading_date": "2027-01-14",
        "rule_source_ref": rule["provenance"]["source_ref"],
        "evidence_ref": "official-and-provider:synthetic-CF-dates",
        "reviewed_at": NOW.isoformat(),
    }
    (tmp_path / "identity-date-relations.json").write_text(
        json.dumps({"schema": "pilot-identity-date-relations/1", "entries": [review]})
    )
    return symbol, cache, rule, review, expiry


@pytest.mark.parametrize("cached", [False, True])
def test_reviewed_earlier_last_trade_keeps_provider_expiry_as_identity_only(tmp_path, cached):
    symbol, cache, rule, review, expiry = _cf_dates(tmp_path)
    read = timed_out if cached else lambda value: static_row(cache[value], value)
    registry, observed = pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=read)
    assert observed[0]["identity_valid_until"] == expiry.isoformat()
    assert observed[0]["provider_expiry_date"] == "2027-01-15"
    assert observed[0]["rule_last_trading_date"] == "2027-01-14"
    assert observed[0]["identity_date_relation_evidence_ref"] == review["evidence_ref"]
    # The earlier official date remains in the rule release; the SDK expiry is not substituted.
    assert json.loads((tmp_path / "rules.json").read_text())["rules"][0]["last_trading_date"] == "2027-01-14"
    result = registry.resolve(symbol, RecordedAt.from_datetime(NOW))
    assert not isinstance(result, Failure)
    assert result.target.reference_id == symbol


@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize(
    "field,value",
    [
        ("actual_contract", "CZCE.CF705"),
        ("provider_expiry_date", "2027-01-16"),
        ("last_trading_date", "2027-01-15"),
        ("rule_source_ref", "other-source"),
        ("evidence_ref", ""),
        ("reviewed_at", "2026-11-13T00:00:00+00:00"),
    ],
)
def test_date_difference_requires_exact_review_for_both_startup_paths(tmp_path, cached, field, value):
    symbol, cache, rule, review, expiry = _cf_dates(tmp_path)
    review[field] = value
    (tmp_path / "identity-date-relations.json").write_text(
        json.dumps({"schema": "pilot-identity-date-relations/1", "entries": [review]})
    )
    read = timed_out if cached else lambda value: static_row(cache[value], value)
    with pytest.raises(ValueError):
        pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=read)


@pytest.mark.parametrize("cached", [False, True])
def test_later_rule_last_trade_is_rejected_even_with_matching_review(tmp_path, cached):
    symbol, cache, rule, review, expiry = _cf_dates(tmp_path)
    rule["last_trading_date"] = review["last_trading_date"] = "2027-01-16"
    release = json.loads((tmp_path / "rules.json").read_text())
    release["rules"] = [rule]
    (tmp_path / "rules.json").write_text(json.dumps(release))
    (tmp_path / "identity-date-relations.json").write_text(
        json.dumps({"schema": "pilot-identity-date-relations/1", "entries": [review]})
    )
    read = timed_out if cached else lambda value: static_row(cache[value], value)
    with pytest.raises(ValueError, match="expands last trade"):
        pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=read)


@pytest.mark.parametrize("fault", [None, "duplicate", "missing", "wrong_symbol"])
def test_bulk_identity_requires_exact_complete_rows_and_closes(fault):
    from futures_agent_os.adapters.pilot_startup_registry import read_pilot_identities

    symbols = (*PILOT_SYMBOLS, "CZCE.CF701")
    events = []

    class Api:
        def query_symbol_info(self, requested):
            events.append(tuple(requested))
            rows = [{"instrument_id": value, "price_tick": 5, "unneeded": True} for value in requested]
            if fault == "duplicate":
                rows.append(rows[0])
            elif fault == "missing":
                rows.pop()
            elif fault == "wrong_symbol":
                rows[-1] = {"instrument_id": "CZCE.CF703"}
            return SimpleNamespace(to_dict=lambda _: rows)

        def close(self):
            events.append("closed")

    def reader():
        return read_pilot_identities(symbols, account="fixture", password="fixture", api_factory=lambda *_: Api())

    if fault:
        with pytest.raises(ValueError, match="one exact row"):
            reader()
    else:
        values = reader()
        assert set(values) == set(symbols)
        assert all(record["price_tick"] == 5 and "unneeded" not in record for record in values.values())
    assert events == [symbols, "closed"]
