from pathlib import Path
from datetime import datetime, UTC
import time
import json
import math
from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials, _sdk_api, _quote_payload, normalize_tq_quote
from futures_agent_os.adapters.tqsdk_contract_metadata import normalize_tq_contract_metadata

out = Path("evidence/arch-008/2026-12-09/diversified-universe")
varieties = ["SHFE.au", "SHFE.cu", "SHFE.fu", "DCE.pp", "DCE.m", "DCE.y", "DCE.c", "CZCE.CF"]
account, password = load_tq_credentials(Path(".runtime/tqsdk.toml"))
api = _sdk_api(account, password)
fields = [
    "instrument_id",
    "exchange_id",
    "product_id",
    "ins_class",
    "expired",
    "price_tick",
    "price_decs",
    "volume_multiple",
    "lower_limit",
    "upper_limit",
    "min_limit_order_volume",
    "max_limit_order_volume",
    "expire_datetime",
    "delivery_year",
    "delivery_month",
    "position_limit",
    "open_limit",
    "volume",
    "open_interest",
    "pre_open_interest",
    "commission",
    "margin",
    "last_price",
    "bid_price1",
    "ask_price1",
    "bid_volume1",
    "ask_volume1",
    "datetime",
]


def clean(v):
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, dict):
        return {str(k): clean(x) for k, x in v.items()}
    if isinstance(v, (tuple, list)):
        return [clean(x) for x in v]
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)


try:
    refs = {v: api.get_quote("KQ.m@" + v) for v in varieties}
    deadline = time.time() + 20
    while any(not r.datetime or not r.underlying_symbol for r in refs.values()):
        if not api.wait_update(deadline=deadline):
            break
    exact = {v: api.get_quote(r.underlying_symbol) for v, r in refs.items() if r.underlying_symbol}
    deadline = time.time() + 20
    while any(not r.datetime for r in exact.values()):
        if not api.wait_update(deadline=deadline):
            break
    # Capture independent exact quotes for a short wall-clock span; never bars/replay/orders.
    observed = {v: set() for v in exact}
    samples = {v: 0 for v in exact}
    start = datetime.now(UTC)
    deadline = time.time() + 12
    while time.time() < deadline:
        for v, r in exact.items():
            observed[v].add(r.datetime)
            samples[v] += 1
        if not api.wait_update(deadline=deadline):
            break
    results = []
    for v, r in exact.items():
        acquired = datetime.now(UTC)
        raw = _quote_payload(r, include_daily_limits=True)
        raw.update({key: getattr(r, key, None) for key in fields})
        raw["trading_time"] = {kind: list(getattr(r, "trading_time").get(kind, [])) for kind in ("day", "night")}
        record = {
            "requested_symbol": "KQ.m@" + v,
            "actual_contract": refs[v].underlying_symbol,
            "acquired_at": acquired.isoformat(),
            "raw": clean(raw),
            "distinct_quote_timestamps": len(observed[v]),
            "observed_source_timestamps": sorted(observed[v]),
        }
        try:
            record["quote_fact"] = normalize_tq_quote(record["actual_contract"], raw, acquired_at=acquired).to_dict()
            record["metadata_candidate"] = normalize_tq_contract_metadata(
                record["requested_symbol"], record["actual_contract"], raw, acquired_at=acquired
            ).to_dict()
            record["normalization"] = "PASS"
        except Exception as e:
            record["normalization"] = "REJECTED"
            record["failure"] = str(e)
        record.pop("raw", None)
        record.pop("quote_fact", None)
        for key in ("lower_limit", "upper_limit", "content_sha256"):
            record.get("metadata_candidate", {}).pop(key, None)
        results.append(record)
    payload = {
        "recorded_at": datetime.now(UTC).isoformat(),
        "observation_start": start.isoformat(),
        "source": "tqsdk authenticated read-only quote subscriptions",
        "source_terms_urls": [
            "https://www.shinnytech.com/products/tqsdk",
            "https://doc.shinnytech.com/tqsdk2/master/usage/mddatas.html",
        ],
        "execution_authority": False,
        "order_calls": 0,
        "replays": 0,
        "records": results,
    }
    (out / "provider-probe.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    print(
        json.dumps(
            [
                {k: r.get(k) for k in ("actual_contract", "normalization", "failure", "distinct_quote_timestamps")}
                for r in results
            ]
        )
    )
finally:
    api.close()
