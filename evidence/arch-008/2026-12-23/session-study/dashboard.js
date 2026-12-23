"use strict";
(function(){
const id=s=>document.getElementById(s)
const data=JSON.parse(id("payload").textContent)
const types={fixed:"固定",ridge:"逐年估计",annual:"年度对照"}
const escape=v=>String(v).replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;")
const f=new Intl.NumberFormat("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2})
const amount=v=>v==null?"—":(v>0?"+":"")+f.format(v/100)
const cost=v=>f.format(v/100)
const money=v=>v==null?"—":'<span class="'+(v>0?"plus":v<0?"minus":"")+'">'+amount(v)+'</span>'
const ratio=(n,k=2)=>n==null?"—":n.toFixed(k)
const count=(arr,cond)=>arr.filter(cond).length
const opts=(rows)=>rows.map((v,i)=>'<option value="'+i+'">'+escape(v)+'</option>').join("")
function table(head,body){
  return "<table><thead><tr>"+head.map(v=>'<th scope="col">'+escape(v)+'</th>').join("")+"</tr></thead><tbody>"+
    body.map(r=>'<tr>'+r.map(v=>'<td>'+v+'</td>').join("")+'</tr>').join("")+"</tbody></table>"
}
let market,rule,days,regular,pressure,cash,ix=0,chartBounds
const records=data.flatMap(p=>p.offers)
const fixed=records.filter(r=>r.kind==="fixed")
const rolling=records.filter(r=>r.kind==="ridge")
function wins(rows){return count(rows,r=>r.base.net>0)}
function passed(rows){return count(rows,r=>r.status.startsWith("历史通过"))}
id("overview").textContent="固定规则中 "+wins(fixed)+" / "+fixed.length+" 条扣费后盈利，"+count(fixed,r=>r.base.net>0&&r.stress>0)+" 条提高成本后仍为正。逐年估计中 "+wins(rolling)+" / "+rolling.length+" 条盈利。两组共 "+passed([...fixed,...rolling])+" 条达到本轮完整历史条件。"
id("market").innerHTML=opts(data.map(p=>p.name+"　"+p.code))
id("market").disabled=data.length===1
id("comparison").hidden=data.length===1
id("compare").innerHTML=table(["品种","扣费后盈利","成本加压仍盈利","去前三笔仍盈利","历史通过","单品种"],data.map((p,i)=>{
  const set=p.offers.filter(r=>r.kind==="fixed")
  return ['<button type="button" data-market="'+i+'">'+escape(p.name)+'</button>',wins(set)+" / 10",count(set,r=>r.base.net>0&&r.stress>0),count(set,r=>r.base.ex3>0),passed(set),'<a href="'+(data.length===1?"":"products/")+escape(p.code)+'.html">查看</a>']
}))
function series(seq){
  const values=Array(days.length).fill(0)
  seq.forEach(([k,n])=>{values[k]=n})
  let sum=0
  return [values,values.map(v=>(sum+=v))]
}
function chart(){
  const width=Math.max(176,id("chart").clientWidth||760)
  const left=width<400?65:82, right=width-10,top=15,bottom=196
  const max=Math.max(0,...regular,...pressure),min=Math.min(0,...regular,...pressure)
  const padding=max===min?100:(max-min)*0.08
  const high=max+padding,low=min-padding
  const x=i=>left+(right-left)*i/Math.max(1,days.length-1)
  const y=n=>top+(bottom-top)*(high-n)/(high-low)
  chartBounds={left,right}
  function line(x1,y1,x2,y2,color,extra=""){
    return '<line x1="'+x1+'" y1="'+y1+'" x2="'+x2+'" y2="'+y2+'" stroke="'+color+'" '+extra+'/>'
  }
  function text(x,y,s,align){
    return '<text x="'+x+'" y="'+y+'" text-anchor="'+align+'">'+escape(s)+'</text>'
  }
  const step=Math.max(100,Math.ceil((high-low)/400)*100)
  let svg='<svg width="'+width+'" height="227" aria-hidden="true">'
  for(let value=Math.ceil(low/step)*step;value<=high;value+=step){
    svg+=line(left,y(value),right,y(value),value===0?"var(--mid)":"var(--rule)")
    svg+=text(left-7,y(value)+4,(value/100).toLocaleString("zh-CN"),"end")
  }
  const ticks=width<425?2:width<720?4:6
  for(let i=0;i<ticks;i++){
    const n=Math.round(i*(days.length-1)/(ticks-1))
    svg+=text(x(n),218,days[n].slice(0,7),i===0?"start":i===ticks-1?"end":"middle")
  }
  function draw(seq,color,dash){
    let d="M"+x(0).toFixed(1)+" "+y(0).toFixed(2),old=0
    for(let i=0;i<seq.length;i++){
      if(old===seq[i])continue
      d+=" H"+x(i).toFixed(1)+" V"+y(seq[i]).toFixed(2)
      old=seq[i]
    }
    d+=" H"+right
    return '<path d="'+d+'" stroke-width="2" stroke="'+color+'" fill="none" '+dash+'/>'
  }
  svg+=draw(pressure,"var(--other)",'stroke-dasharray="5 3"')
  svg+=draw(regular,"var(--teal)","")
  svg+=line(x(ix),top,x(ix),bottom,"var(--mid)",'stroke-dasharray="2 3"')
  for(const [arr,color] of [[pressure,"var(--other)"],[regular,"var(--teal)"]]){
    svg+='<circle cx="'+x(ix)+'" cy="'+y(arr[ix])+'" r="3.5" fill="'+color+'"/>'
  }
  id("chart").innerHTML=svg+"</svg>"
  id("chart").setAttribute("aria-label",market.name+"，"+rule.name+"，基础累计净额 "+amount(rule.base.net)+" 元，成本加压 "+amount(rule.stress)+" 元")
}
function inspect(i){
  ix=Math.min(days.length-1,Math.max(0,i))
  id("cursor").value=String(ix)
  id("point").innerHTML=days[ix]+"　当日 "+money(cash[ix])+"　累计 "+money(regular[ix])+"　加压累计 "+money(pressure[ix])+" 元"
  chart()
}
function detail(position,link){
  const r=rule.fills[position]
  id("fill").disabled=!r
  id("fill").value=r?String(position):""
  if(!r){
    id("detail").innerHTML="该方案在此期间没有成交，没有可供判断的交易收益。"
    id("marks").innerHTML=""
    return
  }
  const [key,symbol,direction,start,end,date,reason,hold,cap,risk,gross,fo,fc,so,sc,net,gap,tie,thin,a,b,after]=r
  const flags=[gap?"跳空越过止损":"",tie?"同根双触，止损优先":"",thin?"薄量":"",-net>cap?"超出预算":""].filter(Boolean)
  id("detail").innerHTML='<b>'+escape(symbol+" · "+direction+"　"+reason)+'</b>　'+escape(start+" → "+end)+
      "<br>毛额 "+money(gross)+"　手续费 "+cost(fo+fc)+"　滑点 "+cost(so+sc)+"　净额 "+money(net)+
      "<br>事前风险 "+cost(risk)+" / "+cost(cap)+" 元　持仓跨 "+hold+" 个交易日　退出交易日 "+escape(date)+
      "<br>平仓后权益 "+cost(after)+" 元　"+escape(key)+(flags.length?"　"+flags.join("、"):"")
  const rows=[]
  for(let k=a;k<=b;k++){
    const fee=(k===a?fo:0)+(k===b?fc:0)
    const slip=(k===a?so:0)+(k===b?sc:0)
    rows.push([days[k],money(cash[k]+fee+slip),cost(fee),cost(slip),money(cash[k]),money(regular[k])])
  }
  id("marks").innerHTML=table(["交易日","毛变化","手续费","滑点","净变化","账户累计净额"],rows)
  if(link)inspect(b)
}
function renderRule(i){
  id("rule").value=String(i)
  rule=market.offers[i]
  const a=rule.base
  days=market.dates.slice(market.dates.indexOf(rule.first))
  const s=series(rule.path)
  cash=s[0]
  regular=s[1]
  pressure=series(rule.stressPath)[1]
  id("dates").textContent=rule.first+" 至 "+rule.last+"　·　"+days.length+" 个交易日"
  id("title").textContent=market.name+"　"+rule.name+"　"+rule.style
  id("decision").textContent=rule.status
  id("reason").textContent=rule.why
  const cols=[
     ["累计净额（元）",money(a.net)],["累计收益率",ratio(a.pct,4)+"%"],["日末最大回撤（元）",cost(a.dd)],
     ["成交 / 其中跨日",a.trades+" / "+a.overnight_trades],["成本加压（元）",money(rule.stress)],["去前三笔（元）",money(a.ex3)],
     ["胜率",a.winrate==null?"—":ratio(a.winrate)+"%"],["盈利因子",ratio(a.factor)]]
  id("measures").innerHTML=cols.map(([label,val])=>"<div><span>"+escape(label)+"</span><b>"+val+"</b></div>").join("")
  id("charges").innerHTML=["毛额 "+money(a.gross),"减手续费 "+cost(a.fee),"减滑点 "+cost(a.slip),"净额 "+money(a.net)+" 元"].map(v=>"<span>"+v+"</span>").join("")
  id("cursor").max=String(days.length-1)
  inspect(days.length-1)
  id("check").textContent=rule.reason?"未通过的条件包括"+rule.reason+"。":"本轮历史条件通过，仍需新增行情验证。"
  const twin=market.comparison[rule.key.replace("_day","_swing")]
  id("same").hidden=!twin
  if(twin)id("same").innerHTML="固定波段规则的 "+twin.trades+" 笔入场，改为当天离场合计 "+money(twin.flat)+" 元，原波段合计 "+money(twin.wave)+" 元，差额 "+money(twin.diff)+" 元。独立日内账户可能在其他日期再次开仓。"
  id("annual").innerHTML=table(["年份","笔数","基础净额","成本加压"],Object.keys(a.annual).map(y=>[y==="2026"?y+"¹":y,a.counts[y],money(a.annual[y]),money(rule.annualStress[y])]))
  id("period").textContent="¹ 2026 年截至 12 月 21 日。"+(rule.kind==="fixed"?"每个品种首 62 个交易日预热。":"仅用往年资料，2023 年起计分。")+"剔除最佳年份后净额 "+amount(rule.withoutYear)+" 元。"
  id("cases").innerHTML=table(["单独情景","累计净额（元）"],Object.entries(rule.cases).map(([k,v])=>[escape(k),money(v)]))
  id("exposure").textContent="成本加压再去前三笔 "+amount(rule.stressEx)+" 元。"+(rule.bounds[1]===null?"":"150 项多重检验调整后的下界 "+amount(rule.bounds[1])+" 元。")
  const z=a.stages
  id("flow").textContent=rule.signals+" 个信号，已占仓 "+rule.occupied+"，预算拦截 "+(z.budget||0)+"，保证金不足 "+(z.capital||0)+"，价格偏离 "+(z.band||0)+"，时段无量 "+(z.empty||0)+"，成交 "+a.trades+"。平仓亏损超限 "+a.breach+" 笔。"
  const list=rule.fills.map((t,j)=>(j+1)+"　"+t[3]+"　"+t[1]+"　"+t[2]+"　"+amount(t[15])+" 元")
  id("fill").innerHTML=opts(list.length?list:["无成交"])
  detail(0,false)
  id("catalog").innerHTML=table(["规则","方式","时段","笔数","净额","加压","延迟并加压","去前三笔","回撤","盈利年份","判断"],market.offers.map((o,j)=>[
   '<button type="button" data-rule="'+j+'" aria-pressed="'+(i===j)+'">'+(i===j?"● ":"")+escape(o.name)+'</button>',
   escape(o.style),escape(o.slot),o.base.trades,money(o.base.net),money(o.stress),money(o.combined),money(o.base.ex3),
   cost(o.base.dd),o.positiveYears+" / "+Object.keys(o.base.annual).length,escape(o.status)]))
}
function renderMarket(i){
  market=data[i]
  id("market").value=String(i)
  id("rule").innerHTML=opts(market.offers.map(r=>types[r.kind]+" · "+r.slot+" · "+r.name+" · "+r.style))
  id("group").textContent=market.name+"全部方案"
  id("rolls").innerHTML=table(["交易日","原合约","新合约"],market.coverage.rolls.map(row=>row.map(escape)))
  id("choices").innerHTML=table(["年份","选择","方式"],Object.entries(market.choice).map(([y,key])=>{
    const pick=market.offers.find(o=>o.key===key)
    return [y,pick?escape(pick.name):"空仓",pick?escape(pick.style):"—"]
  }))
  renderRule(0)
}
id("market").addEventListener("change",e=>renderMarket(Number(e.target.value)))
id("rule").addEventListener("change",e=>renderRule(Number(e.target.value)))
id("cursor").addEventListener("input",e=>inspect(Number(e.target.value)))
id("fill").addEventListener("change",e=>detail(Number(e.target.value),true))
id("compare").addEventListener("click",e=>{if(e.target.dataset.market!==undefined){renderMarket(Number(e.target.dataset.market));id("study").scrollIntoView()}})
id("catalog").addEventListener("click",e=>{if(e.target.dataset.rule!==undefined){renderRule(Number(e.target.dataset.rule));id("study").scrollIntoView()}})
id("chart").addEventListener("click",e=>{
  const pos=e.clientX-id("chart").getBoundingClientRect().left
  inspect(Math.round((pos-chartBounds.left)/(chartBounds.right-chartBounds.left)*(days.length-1)))
})
window.addEventListener("resize",chart)
renderMarket(0)
})()
