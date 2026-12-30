"""Read the isolated live simulation experiment in plain Chinese."""

from __future__ import annotations
import argparse
from datetime import datetime
from zoneinfo import ZoneInfo
from sqlalchemy import create_engine, text

URL = "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"


def render(event):
    product = event["actual_contract"]
    when = datetime.fromisoformat(event["event_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
    lines = [f"{when:%m-%d %H:%M:%S}　{product}", event["explanation"]]
    if event.get("mode") == "LIVE_SOURCE_POST_TRADE_REVIEW":
        for review in event["closed_reviews"]:
            lines.extend(review["findings"][:3])
        return "\n".join(lines)
    if event["reason"]:
        reasons = {
            "contract protection lacks approved next-session exact rule": "当时还没有接齐下一交易日的持仓保护资料，所以没有下单。",
            "contract protection lacks a visible next trading session": "当时还没有取得下一交易日的开市日期，所以没有下单。",
        }
        lines.append(reasons.get(event["reason"], "风险检查未通过，详细原因保留在判断记录里。"))
    window = event["quote_window"]
    if window["quotes"]:
        values = window["quotes"][-1]["values"]
        lines.append(
            f"当时买一 {values.get('bid_price')} 元、{values.get('bid_size')} 手，卖一 {values.get('ask_price')} 元、{values.get('ask_size')} 手。"
        )
    for fill in event["fills"]:
        lines.append(f"模拟成交价 {fill['price']}，数量 {fill['quantity']} 手。")
    state = event["account_after"]
    lines.append(f"累计已实现盈亏 {state['realized_pnl']} 元，手续费 {state['fees']} 元。")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    if not 1 <= args.limit <= 1000:
        parser.error("limit must be between 1 and 1000")
    engine = create_engine(URL)
    try:
        with engine.connect() as connection:
            events = (
                connection.execute(
                    text(
                        "SELECT payload FROM fao.maint003_event_evidence ORDER BY event_at DESC,event_id DESC LIMIT :n"
                    ),
                    {"n": args.limit},
                )
                .scalars()
                .all()
            )
        if not events:
            print("目前还没有可复盘的重点判断或模拟成交。")
        for event in reversed(events):
            print(render(event), end="\n\n")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
