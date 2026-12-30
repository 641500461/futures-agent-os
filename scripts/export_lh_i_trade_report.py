"""Export the six legacy LH/I rounds from read-only owner facts and reviews."""

from __future__ import annotations

import argparse
from datetime import datetime
from decimal import Decimal
from html import escape
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text

from futures_agent_os.learning_review.live_trade_reviews import read_live_trade_reviews

ACCOUNT = "simulation_account_00000000-0000-7636-a58b-971d39e5c4f2"
SCOPE = "main-lh-i-simulation"
CONTRACTS = ("DCE.LH2701", "DCE.I2701")


def round_metrics(entry, exits, ledger):
    """Attribute recorded outcomes; this is not a counterfactual execution."""
    quantity = sum((row["quantity"] for row in exits), Decimal(0))
    if quantity != entry["quantity"] or not exits:
        raise ValueError("closed report requires fully matched exit quantity")
    if any(row["instrument"] != entry["instrument"] or row["direction"] == entry["direction"] for row in exits):
        raise ValueError("exit instrument/direction differs from entry")
    sign = Decimal(1) if entry["direction"] == "LONG" else Decimal(-1)
    gross = sum(
        ((row["price"] - entry["price"]) * row["quantity"] * entry["multiplier"] * sign for row in exits), Decimal(0)
    )
    ledger_gross = sum((row["amount"] for row in ledger if row["entry_type"] == "REALIZED_PNL"), Decimal(0))
    fees = -sum((row["amount"] for row in ledger if row["entry_type"] == "FEE"), Decimal(0))
    fills = [entry, *exits]
    for fill in fills:
        if [row["amount"] for row in ledger if row["fill_id"] == fill["fill_id"] and row["entry_type"] == "FEE"] != [
            -fill["fee"]
        ]:
            raise ValueError("fee ledger missing or duplicated")
    if gross != ledger_gross:
        raise ValueError("gross price calculation differs from owner ledger")
    stop = entry["stop_price"]
    stop_level_gross = None if stop is None else (stop - entry["price"]) * quantity * entry["multiplier"] * sign
    return {
        "gross_pnl": gross,
        "fees": fees,
        "net_pnl": gross - fees,
        "exit_average_price": sum((row["price"] * row["quantity"] for row in exits), Decimal(0)) / quantity,
        "recorded_stop_price": stop,
        "stop_level_arithmetic_pnl": stop_level_gross,
        "pnl_difference_from_recorded_stop_level": None if stop_level_gross is None else gross - stop_level_gross,
    }


def collect(engine):
    with engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        now = connection.execute(text("SELECT now()")).scalar_one()
        account = dict(
            connection.execute(
                text("SELECT account_id,initial_cash,cash,realized_pnl,fees FROM fao.grok_simulation_account")
            )
            .mappings()
            .one()
        )
        if ACCOUNT.removeprefix("simulation_account_") != str(account["account_id"]):
            raise ValueError("report requires exact pilot account")
        fills = [
            dict(row)
            for row in connection.execute(
                text("""SELECT f.*,o.plan_id,o.request_key,o.account_id,o.multiplier,o.stop_price,
            o.accepted_at,o.producer_claim,o.source_ref AS order_source_ref
            FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id)
            WHERE o.account_id=:account AND f.instrument=ANY(:contracts) ORDER BY filled_at,fill_id"""),
                {"account": account["account_id"], "contracts": list(CONTRACTS)},
            ).mappings()
        ]
        ledger = [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT * FROM fao.grok_simulation_ledger WHERE account_id=:account ORDER BY recorded_at,entry_id"
                ),
                {"account": account["account_id"]},
            ).mappings()
        ]
        events = [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT event_id,actual_contract,event_at,payload FROM fao.maint003_event_evidence WHERE actual_contract=ANY(:contracts) ORDER BY event_at,event_id"
                ),
                {"contracts": list(CONTRACTS)},
            ).mappings()
        ]
        retained = [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT event_id,instrument,event_at,payload FROM fao.maint004_market_evidence WHERE instrument=ANY(:contracts) ORDER BY event_at,event_id"
                ),
                {"contracts": list(CONTRACTS)},
            ).mappings()
        ]
        reviews = []
        for instrument in CONTRACTS:
            reviews += read_live_trade_reviews(
                connection, account_id=ACCOUNT, instrument=instrument, decision_scope=SCOPE, as_of=now, limit=20
            )
        reviews_by_episode = {row["source_episode_key"]: row for row in reviews}
        rounds = []
        for entry in fills:
            if entry["source_ref"] == "local-simulation:protection":
                continue
            if not entry["request_key"].startswith("maint003:") or entry["producer_claim"] is not None:
                raise ValueError("report only covers declared legacy pilot rounds")
            exits = [
                row
                for row in fills
                if row["plan_id"] == entry["plan_id"] and row["source_ref"] == "local-simulation:protection"
            ]
            ids = {row["fill_id"] for row in [entry, *exits]}
            rows = [row for row in ledger if row["fill_id"] in ids]
            source = next((row for row in events if row["event_id"] == entry["request_key"]), None)
            if source is None:
                raise ValueError("legacy decision evidence missing")
            episode = f"maint003:{entry['plan_id']}"
            review = reviews_by_episode.get(episode)
            rounds.append(
                {
                    "episode": episode,
                    "instrument": entry["instrument"],
                    "entry": entry,
                    "exits": exits,
                    "ledger": rows,
                    "decision_event": source,
                    "review": review,
                    "review_status": "RECORDED" if review else "PENDING",
                    **round_metrics(entry, exits, rows),
                }
            )
        if len(rounds) != 6 or len(fills) != 12:
            raise ValueError("this dated report requires exactly six rounds / twelve fills")
        if any(row["entry"]["quantity"] != 1 or row["net_pnl"] >= 0 for row in rounds):
            raise ValueError("dated narrative requires six losing one-contract rounds")
        differences = [row["pnl_difference_from_recorded_stop_level"] for row in rounds]
        if differences.count(Decimal(0)) != 5 or differences[-1] != Decimal(-250):
            raise ValueError("dated narrative requires five exact-stop exits and final -250 price difference")
        totals = {key: sum((row[key] for row in rounds), Decimal(0)) for key in ("gross_pnl", "fees", "net_pnl")}
        if (
            totals["gross_pnl"] != account["realized_pnl"]
            or totals["fees"] != account["fees"]
            or account["cash"] != account["initial_cash"] + totals["net_pnl"]
        ):
            raise ValueError("round totals differ from full owner account")
        main = [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT run_id,recorded_at,content->'output' output FROM agent_shadow.expert_trace WHERE task_key='post_trade_main' AND content#>>'{input,snapshot,decision_scope}'=:scope AND content#>>'{input,snapshot,account_id}'=:account AND content#>>'{input,snapshot,instrument}'=ANY(:contracts) ORDER BY recorded_at"
                ),
                {"scope": SCOPE, "account": ACCOUNT, "contracts": list(CONTRACTS)},
            ).mappings()
        ]
        result = {
            "schema": "lh-i-six-round-report/1",
            "snapshot_at": now,
            "read_only": True,
            "account": account,
            "decision_scope": SCOPE,
            "source_decision_scope": "maint003-live-pilot",
            "rounds": rounds,
            "totals": totals,
            "retained_main_events": retained,
            "main_reviews": main,
            "limits": [
                "Only six selected closed simulation rounds; not all market opportunities or independent evaluation samples.",
                "Stop-level arithmetic is a price comparison, not proof an alternative fill was available.",
                "Sparse retained observations cannot establish first stop crossing, full market path, latency cause, MFE/MAE or strategy expectancy.",
                "Original simulated fee and margin assumptions remain assumptions, not asserted exchange tariffs.",
                "No strategy qualification, activation, trading authority or memory publication.",
            ],
        }
        transaction.rollback()
        return result


def local_time(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%m-%d %H:%M:%S")


def render(data):
    rows = []
    details = []
    research_by_contract = {}
    for i, row in enumerate(data["rounds"], 1):
        entry, exits = row["entry"], row["exits"]
        name = "生猪" if row["instrument"].startswith("DCE.LH") else "铁矿石"
        direction = "做多" if entry["direction"] == "LONG" else "做空"
        rows.append(
            f"<tr><td>{i}</td><td>{name}</td><td>{direction} · {entry['quantity']}手</td><td>{local_time(entry['filled_at'])}<br>{entry['price']}</td><td>{local_time(exits[-1]['filled_at'])}<br>{row['exit_average_price']}</td><td>{row['recorded_stop_price']}</td><td>{row['gross_pnl']}</td><td>{row['fees']}</td><td class='loss'>{row['net_pnl']}</td><td>{'已记录' if row['review'] else '待补齐'}</td></tr>"
        )
        review = row["review"]
        if review is not None and "later_research" in review["facts"]:
            research_by_contract[row["instrument"]] = review["facts"]["later_research"]
        findings = [] if review is None else review["facts"].get("review", {}).get("findings", [])
        text_findings = "".join(f"<li>{escape(line)}</li>" for line in findings)
        proposal = row["decision_event"]["payload"].get("proposal", {})
        candidate = proposal.get("candidate") or {}
        thesis = candidate.get("thesis", "原始提案详见JSON来源记录")
        quote_window = row["decision_event"]["payload"].get("quote_window", {})
        details.append(
            f"<details><summary>第{i}轮 · {name} · {direction} · 来源与复盘</summary><p>{escape(str(thesis))}</p><p>来源范围：旧盘口试验 maint003-live-pilot。原决策事件：{escape(row['decision_event']['event_id'])}</p><ul>{text_findings}</ul><p>决策事件附近保留报价 {len(quote_window.get('quotes', []))} 条；这不代表完整持仓行情。</p><p>按记录止损价计算的毛盈亏为 {row['stop_level_arithmetic_pnl']} 元，实际与该价差额为 {row['pnl_difference_from_recorded_stop_level']} 元。这只是价格算术对照，不证明该止损价当时可成交。</p></details>"
        )
    main_sections = "".join(
        f"<article><b>{local_time(row['recorded_at'])} · Main实际输出</b><p>{escape((row['output'] or {}).get('summary', '无成功输出'))}</p></article>"
        for row in data["main_reviews"]
    )
    research_sections = "".join(
        f"<article><b>{'生猪' if contract.startswith('DCE.LH') else '铁矿石'} · 已冻结研究请求</b>"
        f"<p>冻结时间：{local_time(item['freeze']['frozen_at'])}；数据检查时间：{local_time(item['result']['assessed_at'])}。</p>"
        "<p>假设：连续两次、间隔60秒的同向盘口量差达到20%，是否比单次达到20%的条件产生更好的扣费后结果？候选与对照分别研究，采用冻结的原始保护规则和两倍手续费压力检查；六轮已知交易仅作为研究动机。</p>"
        f"<p><b>当前结论：{escape(item['result']['verdict'])}（资料不足）</b>。缺少完整的下单及未下单观察序列、持仓期间合格退出报价、冻结后的独立样本，以及对应的日内回放执行器。未运行策略收益回测。</p>"
        "<p>未来设计：冻结后首个完整交易日起至少20个交易日，机会不足时最多延至60日，要求每品种至少30个基线机会；这只是研究设计，尚未启动收集或新增行情落盘。</p></article>"
        for contract, item in sorted(research_by_contract.items())
    )
    totals = data["totals"]
    return f"""<!doctype html><html lang='zh-CN'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>生猪与铁矿石 · 六轮模拟交易复盘</title><style>body{{font:16px/1.65 system-ui,sans-serif;background:#f4f5f7;color:#202b37;margin:0}}main{{max-width:1220px;margin:auto;padding:32px 20px}}h1{{font-size:30px}}.muted{{color:#586779}}.cards{{display:flex;gap:14px;flex-wrap:wrap}}.cards div,article,details,.note{{background:white;border:1px solid #dde2e7;border-radius:12px;padding:18px;margin:12px 0}}.cards strong{{display:block;font-size:25px}}.table{{overflow:auto;background:white;border-radius:12px}}table{{border-collapse:collapse;width:100%;white-space:nowrap}}td,th{{padding:12px;text-align:left;border-bottom:1px solid #e2e7ed}}th{{background:#eaf0f4}}.loss{{color:#b52d36;font-weight:600}}summary{{cursor:pointer;font-weight:650}}h2{{margin-top:32px}}a{{color:#155b9b}}code{{word-break:break-all}}</style><main><p class='muted'>本机研究与模拟 · 交易发生于2026年11月11日 · 报告快照 {local_time(data["snapshot_at"])}（上海时间）</p><h1>生猪与铁矿石：六轮交易，逐轮核对</h1><p>共6轮开平仓、12次成交，每次1手。全部由接管前的盘口量差试验开仓；最后一轮在Main接管后由确定性程序保护退出。</p><div class='cards'><div>毛盈亏<strong>{totals["gross_pnl"]} 元</strong></div><div>手续费<strong>{totals["fees"]} 元</strong></div><div>扣费后结果<strong class='loss'>{totals["net_pnl"]} 元</strong></div><div>复盘可读<strong>{sum(row["review"] is not None for row in data["rounds"])} / 6</strong></div></div><h2>成交与账本</h2><div class='table'><table><thead><tr><th>轮次</th><th>品种</th><th>方向/手数</th><th>开仓时间/价格</th><th>平仓时间/价格</th><th>记录止损价</th><th>毛盈亏</th><th>手续费</th><th>净结果</th><th>复盘</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div><h2>已证实与尚未知</h2><div class='note'><p>六轮均亏损。费用使毛亏损进一步扩大；最后一轮铁矿石记录止损681，实际退出678.5，较该止损价的算术结果多亏250元。五轮此前交易退出价与记录止损价一致。</p><p>无法仅凭这些记录确定最后一轮的价格差来自跳价、开市初段观察缺口、程序延迟或其他原因。现有资料没有完整持仓行情和首个触发时点；不填造有利/不利波动、执行质量评分或因果结论。</p><p>六轮是开发期已知样本，不能当作未来检验或策略有效性证明。手续费按生猪成交额万分之二、铁矿石万分之一的本轮模拟假设计算。</p></div><h2>逐轮来源与复盘</h2>{"".join(details)}<h2>Main实际读取后的判断</h2><p>以下保留实际模型原文及时间。中文概述：已有样本扣费后均亏损，支持谨慎；但样本太少、行情路径不全，不能确定长期效果和亏损原因。下一步需要明确假设、验证成交与成本假设，再用独立样本检验。</p>{main_sections}<h2>研究后续</h2><p>以独立冻结的研究设计和数据完整性结果为准。资料不足时保持NEED_MORE_DATA；不得将本报告的记账和价格对照改称策略回测。当前研究不启用策略或改变模拟交易权限。</p>{research_sections}<p><a href='six-round-source.json'>查看完整成交、账本、原始决策与复盘JSON</a></p></main></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp")
    try:
        data = collect(engine)
    finally:
        engine.dispose()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "six-round-source.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    (args.output / "six-round-review.html").write_text(render(data))
    print(
        json.dumps(
            {
                "rounds": len(data["rounds"]),
                "reviews": sum(row["review"] is not None for row in data["rounds"]),
                "totals": data["totals"],
                "report": str((args.output / "six-round-review.html").resolve()),
            },
            ensure_ascii=False,
            default=str,
        )
    )


if __name__ == "__main__":
    main()
