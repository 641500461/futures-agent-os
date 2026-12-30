from pathlib import Path
from datetime import datetime, UTC
from decimal import Decimal, ROUND_CEILING
import time
import json
from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials, _sdk_api, _quote_payload
from futures_agent_os.adapters.tqsdk_contract_metadata import normalize_tq_contract_metadata

out = Path("evidence/arch-008/2026-12-09/ten-economics")
contracts = [
    "SHFE.au2702",
    "SHFE.cu2701",
    "SHFE.fu2701",
    "DCE.pp2701",
    "DCE.m2701",
    "DCE.y2705",
    "DCE.c2701",
    "CZCE.CF701",
]
a, p = load_tq_credentials(Path(".runtime/tqsdk.toml"))
api = _sdk_api(a, p)
try:
    refs = {s: api.get_quote(s) for s in contracts}
    deadline = time.time() + 20
    while any(not q.datetime for q in refs.values()):
        if not api.wait_update(deadline=deadline):
            break
    # Allow SDK channel population and future-event wall-clock lead to resolve.
    deadline = time.time() + 3
    while time.time() < deadline:
        if not api.wait_update(deadline=deadline):
            break
    records = []
    for s, q in refs.items():
        at = datetime.now(UTC)
        raw = _quote_payload(q, include_daily_limits=True)
        for k in (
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
            "expire_datetime",
            "delivery_year",
            "delivery_month",
            "position_limit",
            "open_limit",
            "max_limit_order_volume",
        ):
            raw[k] = getattr(q, k, None)
        raw["trading_time"] = {kind: list(q.trading_time.get(kind, [])) for kind in ("day", "night")}
        m = normalize_tq_contract_metadata(s, s, raw, acquired_at=at).to_dict()
        price = Decimal(str(q.last_price))
        mult = Decimal(q.volume_multiple)
        cash = Decimal(str(q.margin))
        commission = Decimal(str(q.commission))
        assert price > 0 and cash > 0 and commission >= 0
        ratio = (cash / (price * mult)).quantize(Decimal(".000001"), rounding=ROUND_CEILING)
        m["provider_simulator_commission_cash_per_lot"] = str(commission)
        m["provider_simulator_margin_cash_per_lot"] = str(cash)
        m["derived_margin_ratio_ceil_6dp"] = str(ratio)
        m["local_model_margin_ratio"] = str(max(Decimal(".20"), ratio))
        m["exact_source_time"] = q.datetime
        # No last/bid/ask/volume/OI retained; only daily rule limit inputs and economic metadata.
        records.append(m)
    (out / "economic-source-probe.json").write_text(
        json.dumps(
            {
                "acquired_at": datetime.now(UTC).isoformat(),
                "source": "authenticated TqSdk exact quote metadata; simulator commission/margin candidates, not exchange tariff authority",
                "records": records,
            },
            indent=2,
        )
        + "\n"
    )
    print(
        [
            (
                r["actual_contract"],
                r["provider_simulator_commission_cash_per_lot"],
                r["derived_margin_ratio_ceil_6dp"],
                r["expire_at"],
            )
            for r in records
        ]
    )
finally:
    api.close()
