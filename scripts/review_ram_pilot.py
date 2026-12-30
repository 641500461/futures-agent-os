"""Read selected pilot decisions and simulation evidence in operator language."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from futures_agent_os.reference_market_data.event_quote_retention import EventQuoteJournal


def describe(event: dict) -> str:
    basis = event["reasoning_basis"]
    contract = event["actual_contract"]
    local = datetime.fromisoformat(event["event_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
    window = event["quote_window"]
    quotes = window["quotes"]
    lines = [f"{local:%m-%d %H:%M:%S}　{contract}"]
    if basis.get("mode") == "LIVE_SOURCE_RESEARCH_ONLY":
        source = basis["source_quote"]
        lines.append(f"当时买一挂了 {source['bid_size']} 手，卖一挂了 {source['ask_size']} 手。")
        if basis["outcome"] == "DEFER":
            lines.append("买卖挂单量已有明显差异。试点还缺下单所需的策略和当天交易时段，因此只观察。")
        else:
            lines.append("买卖挂单量的差异没有达到试看的门槛，因此没有下单。")
    elif basis.get("mode") == "CONTROLLED_SYNTHETIC_SCENARIO_ONLY":
        facts = basis["owner_fact_copies"]
        plan = facts["plan"]
        lines.append("模拟演练，使用预设行情。")
        if plan and "quote imbalance" in plan["thesis"] and facts["risk"]["outcome"] == "APPROVE":
            direction = {"LONG": "做多", "SHORT": "做空"}.get(plan["direction"], plan["direction"])
            lines.append(f"买卖挂单量差异达到条件，风险检查通过，允许{direction} {plan['quantity']} 手。")
        else:
            lines.append(basis["explanation"])
        fills = facts["fills"]
        if len(fills) == 2 and facts["protection"]:
            lines.append(f"模拟入场价 {fills[0]['price']}，触发保护后退出，成交价 {fills[1]['price']}。")
    else:
        lines.append(str(basis.get("explanation") or basis.get("reason") or event["event_kind"]))
    lines.append(f"已留存 {len(quotes)} 次相关报价。" + ("这段时间的行情有缺口。" if window["gaps"] else ""))
    for kind, name in (("order", "模拟委托"), ("fill", "模拟成交")):
        count = len({link["reference"] for link in event["links"] if link["kind"] == kind})
        if count:
            lines.append(f"可核对 {count} 条{name}记录。")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--journal", type=Path, default=Path(__file__).resolve().parents[1] / ".runtime/maint003/events.sqlite3"
    )
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--event-id")
    args = parser.parse_args()
    journal = EventQuoteJournal(args.journal)
    events = (journal.get(args.event_id),) if args.event_id else journal.list_events(limit=args.limit)
    if not events:
        print("尚无可复盘的重点判断或模拟交易记录。")
    for event in events:
        print(describe(event), end="\n\n")


if __name__ == "__main__":
    main()
