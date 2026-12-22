"""A local pilot identity fallback never manufactures metadata or prices."""

from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from futures_agent_os.adapters.pilot_startup_registry import pilot_startup_registry, PILOT_SYMBOLS
from futures_agent_os.adapters.pilot_startup_registry import read_pilot_identity, IdentityQueryTimeout
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError, normalize_tq_quote
from futures_agent_os.shared_kernel import RecordedAt, Failure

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
    return {**item, "exchange_id": "DCE", "product_id": symbol[4:-4], "expired": False, "ins_class": "FUTURE"}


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
        rules["release_version"] = 2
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


def test_reviewed_successor_keeps_expiry_and_visibility_checks(tmp_path, monkeypatch):
    import hashlib
    from futures_agent_os.adapters import pilot_startup_registry as startup

    cache, release = inputs(tmp_path)
    release["release_version"] = 2
    release["rules"][1]["last_trading_date"] = "2027-01-21"
    for rule, version in zip(release["rules"], (1, 2), strict=True):
        rule["version"] = version
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(release))
    monkeypatch.setattr(startup, "PILOT_RULE_RELEASE_2_SHA256", hashlib.sha256(path.read_bytes()).hexdigest())

    def read(symbol):
        return static_row(cache[symbol], symbol)

    with pytest.raises(ValueError, match="expiry differs"):
        pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=read)
    cache[PILOT_SYMBOLS[1]]["expire_datetime"] += 86400
    _, sources = pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=read)
    assert all(not item["execution_authority"] for item in sources)
    with pytest.raises(ValueError, match="not yet visible"):
        pilot_startup_registry(tmp_path, clock=lambda: NOW - timedelta(days=2), read_identity=read)
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="pinned rule release differs"):
        pilot_startup_registry(tmp_path, clock=lambda: NOW, read_identity=read)
