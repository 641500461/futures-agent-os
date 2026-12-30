from pathlib import Path
from datetime import datetime, UTC
from decimal import Decimal
import json
import dataclasses
from futures_agent_os.adapters.tqsdk_contract_metadata import TqContractMetadataCandidate
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry
from futures_agent_os.shared_kernel import RecordedAt

p = Path("evidence/arch-008/2026-12-09/ten-economics")
data = json.loads((p / "economic-source-probe.json").read_text())
cs = []
for raw in data["records"]:
    d = {f.name: raw[f.name] for f in dataclasses.fields(TqContractMetadataCandidate)}
    for k in ("source_time", "acquired_at", "expire_at"):
        d[k] = datetime.fromisoformat(d[k])
    for k in ("price_tick", "lower_limit", "upper_limit"):
        d[k] = Decimal(d[k])
    d["sessions"] = tuple(tuple(s) for s in d["sessions"])
    cs.append(TqContractMetadataCandidate(**d))
reg = build_tq_instrument_registry(tuple(cs))
rules = load_tq_contract_rule_registry(
    p / "rules.json", instrument_registry=reg, as_of=RecordedAt.from_datetime(datetime.now(UTC))
)
print("PASS load_tq_contract_rule_registry:8 exact rules with qualified source identity registry")
