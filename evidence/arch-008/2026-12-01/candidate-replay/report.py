"""Render the offline diagnostic as a standalone, filterable HTML report."""

from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import re

HERE = Path(__file__).resolve().parent
SH = ZoneInfo("Asia/Shanghai")
NAMES = {"DCE.LH2701": "生猪", "DCE.I2701": "铁矿石"}
STAGES = {
    "data_pass_no_trade": "资料合格，研究选择不交易",
    "data_pass_defer": "资料合格，研究暂缓",
    "data_gate": "行情门槛拦截",
    "model_failure": "模型调用失败",
    "runtime_error_without_receipt": "运行错误，无模型回执",
}
GAPS = {
    "too_few_samples": "样本数不足",
    "nonconsecutive_sample_minutes": "最后两个采样分钟不相邻",
    "latest_event_outside_sample_minute": "报价事件与采样分钟不一致",
}
ROLES = {"main_select": "Main 初筛", "strategy": "Strategy", "research": "研究", "main_synthesize": "Main 汇总"}
OUTCOMES = {
    "NO_TRADE": "不交易",
    "DEFER": "暂缓",
    "LocalProviderDeadlineExceeded": "本地等待超时",
    "ValueError": "服务商回执失败",
}


def local(stamp, fmt="%m-%d %H:%M:%S"):
    return datetime.fromisoformat(stamp).astimezone(SH).strftime(fmt)


def draw(replay, economy):
    inputs = {r["run_id"]: r for r in economy["per_run"]}
    rows = []
    for r in replay["rows"]:
        a = r["assessment"]
        decision = (
            "；".join(f"{ROLES[c['role']]} {OUTCOMES[c['decision'] or c['failure_code']]}" for c in r["calls"])
            or "无已保存回执"
        )
        market = f"{a['sample_count']} 个报价样本"
        if a["failure"]:
            market += " · " + GAPS[a["failure"]]
        extra = ""
        if a["older_still_fresh_pair"]:
            pair = " / ".join(local(x, "%H:%M") for x in a["older_still_fresh_pair"])
            event = local(a["last_quote_clock"]["event_time"], "%H:%M:%S.%f")[:-3]
            available = local(a["last_quote_clock"]["as_of"], "%H:%M:%S.%f")[:-3]
            extra = f"最新报价事件 {event}，可用 {available}。保存窗口内仍合格的相邻样本 {pair}。"
        m = inputs[r["run_id"]]["scenarios"]["LONG"]["close_today"]
        price = f"{float(m['spread_plus_fees_cny']):.2f} / {float(m['stressed_flat_price_loss_cny']):.2f}"
        original = re.sub(r"simulation_account_[0-9a-f-]{36}", "[账户标识省略]", r["model_decision_context"])
        details = (
            f"<details><summary>逐轮依据</summary><p>{escape(extra)}</p>"
            f"<p lang='en'>{escape(original)}</p><code>{escape(r['run_id'])}</code></details>"
        )
        rows.append(
            f"<tr data-contract='{r['instrument']}' data-stage='{r['stage']}'>"
            f"<td>{local(r['updated_at'])}</td><td>{NAMES[r['instrument']]}</td>"
            f"<td>{STAGES[r['stage']]}</td><td>{escape(market)}</td><td>{escape(decision)}</td>"
            f"<td>{price} 元/手</td><td>{details}</td></tr>"
        )
    options = "".join(f"<option value='{key}'>{value}</option>" for key, value in STAGES.items())
    return f"""<!doctype html><html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Main 58 轮候选诊断</title>
<style>
:root{{color-scheme:light;--ink:#19282c;--muted:#4c6064;--line:#cddad7;--card:#fff;--accent:#186759}}
body{{margin:0;background:#f1f6f4;color:var(--ink);font:16px/1.6 system-ui,sans-serif}}
main{{max-width:1220px;margin:auto;padding:clamp(16px,4vw,45px)}}
h1{{line-height:1.15;margin:0 0 .45em;font-size:clamp(30px,5vw,53px)}}h2{{margin-top:0}}
header p,small{{color:var(--muted)}}section{{background:var(--card);border:1px solid var(--line);border-radius:16px;margin:20px 0;padding:20px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px}}.grid section{{margin:0}}
strong{{color:var(--accent)}}.scroll{{overflow:auto}}table{{border-collapse:collapse;width:100%;min-width:900px}}
td,th{{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:top}}td:first-child,td:nth-child(6){{white-space:nowrap}}
th{{background:#ecf4f2}}summary,select{{cursor:pointer}}select{{font:inherit;padding:4px 8px;margin:.2em .65em .6em .25em}}
details p{{font-size:.9em;min-width:210px}}code{{font-size:.78em;overflow-wrap:anywhere}}
</style></head><body><main><header>
<h1>58 轮为什么没有形成候选</h1>
<p>生猪 LH2701 与铁矿石 I2701 · {local(replay["summary"]["start"])} 至 {local(replay["summary"]["cutoff"])} 北京时间</p>
<p><strong>58 轮 · 0 可推进候选 · 0 送审意图 · 0 新模拟订单</strong></p></header>
<div class="grid">
<section><h2>策略判断</h2><p>37 轮资料合格且没有已记录的模型故障。21 轮选择不交易，16 轮暂缓。全批有 16 份完成的 Strategy 回执，全部为不交易，其中 2 轮随后在汇总阶段超时。</p></section>
<section><h2>行情门槛</h2><p>逐轮复算有 12 轮行情不合格。7 轮样本太少、3 轮最新样本分钟不连续、2 轮跨分钟归属不一致。其中 3 轮同时有模型或运行错误，按主要停点计入行情的是 9 轮。</p></section>
<section><h2>模型与运行</h2><p>90 条归档调用结果都可复现。80 条通过原输出校验，7 条本地等待期限到期，3 条服务商返回失败。另有 2 轮只留有运行错误，无模型回执。</p></section>
</div>
<section><h2>门槛敏感性</h2>
<ul><li><strong>只改要求的样本数</strong>。从相邻两分钟变为一个，原先卡在行情的 12 份输入里有 10 份可通过。</li>
<li><strong>只延长可接受的样本年龄</strong>。从 90 秒改成 180 秒，恢复 0 份。</li>
<li><strong>坚持原两样本和 90 秒要求</strong>。两次跨分钟案件的冻结记录中，各有一对已经存在且仍合格的旧样本可供使用。详情可展开。</li></ul>
<p>这些是数据输入能否通过的对照。模型判断继续使用历史回执，本次没有重新询问模型。</p></section>
<section><h2>策略经济性</h2>
<p>按原快照的点差和规则费用，铁矿石约 <strong>63 元/手</strong>，生猪约 <strong>143–144 元/手</strong>。进出各额外承受一跳时，分别约 <strong>163</strong> 与 <strong>303–304 元/手</strong>。逐条表格右侧是该轮基准成本和压力成本。</p>
<p>生猪 12/01 10:51 的假设交易，9955 买、按先前见过的 9965 买价卖，扣费用后约 +96.26 元/手，各腿一跳后约 −63.74 元/手。另有 3 个历史价目标在同样压力下账面仍为正；其目标属于早先报价或成交价，后续触达和模拟成交顺序没有得到验证。</p>
<p>当前规则允许模型判断盘面，但没有固定进出场、止损和持有期。58 个重叠时点和分钟级冻结样本足以复核这些判断及算术，策略净收益和胜率仍无证据。</p>
</section>
<section><h2>逐轮回放</h2>
<label>品种 <select id="contract"><option value="">全部</option><option value="DCE.LH2701">生猪</option><option value="DCE.I2701">铁矿石</option></select></label>
<label>主要停点 <select id="stage"><option value="">全部</option>{options}</select></label>
<span id="count" aria-live="polite">58 轮</span>
<div class="scroll"><table><thead><tr>
<th>结束时间</th><th>品种</th><th>主要停点</th><th>当轮行情</th><th>归档模型结果</th><th>成本／压力</th><th>详情</th>
</tr></thead><tbody>{"".join(rows)}</tbody></table></div></section>
<footer><small>源数据为此前同范围的已提交快照、策略合同、模型回执和订单记录。使用本仓的确定性校验器和 Decimal 成本公式离线重放。无模型服务调用或生产写入。</small></footer>
</main><script>
const rows=[...document.querySelectorAll('tbody tr')];
const contract=document.getElementById('contract'),stage=document.getElementById('stage');
function filter() {{
 const visible=rows.filter(r=>{{r.hidden=Boolean((contract.value&&r.dataset.contract!==contract.value)||(stage.value&&r.dataset.stage!==stage.value));return !r.hidden;}});
 document.getElementById('count').textContent=visible.length+' 轮';
}}
contract.addEventListener('change',filter); stage.addEventListener('change',filter);
</script></body></html>"""


if __name__ == "__main__":
    replay = json.loads((HERE / "replay.json").read_text())
    economy = json.loads((HERE / "economics.json").read_text())
    (HERE / "report.html").write_text(draw(replay, economy))
