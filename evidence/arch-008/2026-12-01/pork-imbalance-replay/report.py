"""Render a standalone historical candidate and quote coverage report."""

from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo
import json

HERE = Path(__file__).resolve().parent
TZ = ZoneInfo("Asia/Shanghai")


def local(raw):
    return datetime.fromisoformat(raw).astimezone(TZ).strftime("%m-%d %H:%M:%S")


def render(out):
    arm_labels = {"one_minute": "单次达阈值", "two_consecutive_minutes": "连续两分钟同向"}
    directions = {"LONG": "做多", "SHORT": "做空"}
    summary = []
    detail = []
    for arm, sides in out["by_arm"].items():
        for side, fact in sides.items():
            summary.append(
                f"<tr><td>{arm_labels[arm]}</td><td>{directions[side]}</td>"
                f"<td>{fact['observable_signals']}</td><td>{fact['with_preserved_entry_quote']}</td>"
                f"<td>{fact['opposite_quote_at_or_past_stop_on_preserved_entry']}</td>"
                f"<td>{fact['with_later_sampled_stop_crossing_same_phase']}</td></tr>"
            )
    for row in out["candidates"]:
        entry = row["first_preserved_entry_in_window"]
        crossing = row["first_preserved_stop_crossing_same_phase"]
        entry_status = f"{local(entry['as_of'])} / {entry['side_price']}" if entry else "无保留报价"
        if entry and entry["opposite_quote_at_or_past_stop"]:
            entry_status += " · 对手报价已触止损线"
        crossing_status = f"{local(crossing['as_of'])} / {crossing['side_price']}" if crossing else "无后续触线记录"
        two = len(row["arms"]) == 2
        detail.append(
            f"<tr data-side='{row['direction']}' data-two='{int(two)}' data-entry='{int(bool(entry))}'>"
            f"<td>{local(row['decision_at'])}</td><td>{directions[row['direction']]}</td>"
            f"<td>{float(row['imbalance']):+.1%}</td><td>{'是' if two else '否'}</td>"
            f"<td>{escape(row['stop'])}</td><td>{entry_status}</td><td>{crossing_status}</td></tr>"
        )
    cov = out["coverage"]
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>生猪多空候选回放</title>
<style>
body{{margin:0;background:#f2f6f4;color:#1b292b;font:16px/1.6 system-ui,sans-serif}}
main{{max-width:1150px;margin:auto;padding:clamp(16px,4vw,46px)}}h1{{font-size:clamp(30px,5vw,48px);line-height:1.2}}
section{{padding:20px;margin:18px 0;background:white;border:1px solid #ccdad6;border-radius:16px}}
.scroll{{overflow:auto}}table{{width:100%;border-collapse:collapse;min-width:700px}}th,td{{padding:8px 10px;border-bottom:1px solid #ccdad6;text-align:left}}th{{background:#e8f1ee}}
label{{margin-right:12px}}select,input{{font:inherit}}strong{{color:#155e52}}
</style></head><body><main>
<h1>生猪 LH2701 多空候选回放</h1>
<p>原研究于 {local(out["frozen_at"])} 冻结，回看至 {local(out["cutoff"])}。所有时间均为北京时间。</p>
<section><h2>冻结规则</h2>
<p>每分钟读取当时已经可用且不超过 30 秒的最新盘口。买卖挂量差除以总挂量，绝对值达到 20% 给出方向。对照组单次触发，试验组在第二个连续同向分钟触发。数据缺口重置计数。</p>
<p>原规则要求 30 秒内用后续对手报价入场。做多止损为信号卖一减两跳，做空为信号买一加两跳；LH 一跳 5 元/吨。多头看买价是否触线，空头看卖价。原规则没有固定止盈或时间退出。</p>
</section><section><h2>观察到的结果</h2>
<div class="scroll"><table id="summary"><thead><tr><th>规则</th><th>方向</th><th>观察到的信号</th><th>30 秒内有保留入场报价</th><th>该报价另一侧已触止损线</th><th>同一时段后来有保留触线</th></tr></thead>
<tbody>{"".join(summary)}</tbody></table></div>
<p>两组信号可以重叠。后两列也可以重叠。表中是按各时点单独检查的报价证据，完整持仓序列尚未验证。</p>
</section><section><h2>数据覆盖</h2>
<p>663 轮归档中有 412 轮快照过期或不合格。在档案有资料的 10 个交易日、27 个连续时段内，原时钟应检查 {cov["total_minute_boundaries_in_observed_phases"]} 次，能找到合格报价 {cov["observed_eligible_minute_boundaries"]} 次。历史逐笔档案缺少生猪连续行情，冻结研究要求至少 20 个完整交易日。</p>
<p>“首个保留报价”可能晚于真实首个报价，也可能已经越过止损。现有材料无法核验首个可成交进出场、持仓是否已被中途止损、实际盈亏或两分钟规则的优势。</p>
</section><section><h2>逐分钟明细</h2>
<label>方向 <select id="side"><option value="">全部</option><option value="LONG">做多</option><option value="SHORT">做空</option></select></label>
<label><input type="checkbox" id="two"> 仅连续两分钟</label>
<label><input type="checkbox" id="entry"> 仅有保留入场报价</label>
<span id="count" aria-live="polite">{len(detail)} 条</span>
<div class="scroll"><table id="rows"><thead><tr><th>决策时钟</th><th>方向</th><th>盘口挂量差</th><th>第二分钟</th><th>原止损</th><th>首个入场报价记录</th><th>后来首个止损触线记录</th></tr></thead>
<tbody>{"".join(detail)}</tbody></table></div></section>
</main><script>
const rows=[...document.querySelectorAll('#rows tbody tr')];
const side=document.querySelector('#side'),two=document.querySelector('#two'),entry=document.querySelector('#entry');
function filter(){{
 let n=0;
 for(const r of rows){{
  r.hidden=Boolean((side.value && r.dataset.side!==side.value)||(two.checked && r.dataset.two!=='1')||(entry.checked && r.dataset.entry!=='1'));
  if(!r.hidden)n++;
 }}
 document.querySelector('#count').textContent=n+' 条';
}}
[side,two,entry].forEach(e=>e.addEventListener('change',filter));
</script></body></html>"""


if __name__ == "__main__":
    out = json.loads((HERE / "replay.json").read_text())
    (HERE / "report.html").write_text(render(out))
