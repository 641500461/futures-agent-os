// Exercise the local report with its real embedded receipts. Never contacts the network.
import { readFileSync } from "node:fs";
import { strict as assert } from "node:assert";
import { runInNewContext } from "node:vm";

const html = readFileSync(process.argv[2] || new URL("./report.html", import.meta.url), "utf8");
const el = new Map();
const buttons = [];
for (const mo of html.matchAll(/ id="([^"]+)"/g)){
  const id=mo[1];
  assert(!el.has(id),id);
  el.set(id,{
    clientWidth:760,clientHeight:270,value:"",innerHTML:"",textContent:"",events:{},
    addEventListener(k,f){this.events[k]=f},
    getBoundingClientRect(){return {left:18}},
    querySelectorAll(k){assert.equal(k,"button");return buttons},
    setAttribute(k,v){this[k]=v},
  });
}
const get = id=>{assert(el.has(id),"Missing "+id);return el.get(id)};
const payload=html.split('id="payload">')[1].split("</script>")[0];
const report=JSON.parse(payload);
assert.equal(report.instruments.length,10);
assert.equal(report.calendar.test.length,359);
assert.equal(report.calendar.seen.length,118);
assert.equal(Object.keys(report.scenario).length,6);
get("payload").textContent=payload;
get("stage").value="test";
let redraw=()=>{};
for(let i=0;i<10;i++)buttons.push({
  dataset:{row:String(i)},selected:false,
  setAttribute(k,v){assert.equal(k,"aria-pressed");this.selected=v==="true"},
  closest(s){assert.equal(s,"button[data-row]");return this}
});
const script=html.split("<script>")[1].split("</script>")[0];
assert(!/\b(?:fetch|WebSocket|XMLHttpRequest)\b/.test(script));
runInNewContext(script,{
  document:{getElementById:get},
  Intl,
  ResizeObserver:class {constructor(f){redraw=f}observe(o){assert.equal(o,get("equity"))}},
},{timeout:2500});
const money=new Intl.NumberFormat("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2});
const n=v=>money.format(v/100).replace("-","−");
let states=0;
for(const stage of ["test","seen"]){
 get("stage").value=stage;
 get("stage").events.change();
 for(const [k,title] of Object.entries(report.scenario)){
  get("scenario").value=k;
  get("scenario").events.change();
  assert(get("cost").textContent.includes(report.hints[k]));
  assert.equal(get("rows").innerHTML.split("data-row=").length-1,10);
  assert.equal(get("rows").innerHTML.split('aria-pressed="true"').length-1,1);
  const strips=get("rows").innerHTML.split('class="track">').slice(1);
  assert.equal(strips.length,10);
  for(const [i,item] of report.instruments.entries()){
   get("rows").events.click({target:buttons[i]});
   assert.equal(buttons.filter(b=>b.selected).length,1);
   assert(buttons[i].selected);
   const v=item[stage].options[k],a=v.m;
   const cellText=strips[i].split('</button>')[0];
   const signs=[...cellText.matchAll(/class="qcell [^"]*" aria-label="[^"]+">([^<]+)</g)].map(m=>m[1]);
   assert.deepEqual(signs,a.valid?Object.values(a.quarter).map(v=>v>0?"＋":v<0?"−":"0"):[]);
   const b=item[stage].budget;
   if(b&&b.net!==null){
    const result=get("resilience").textContent;
    assert(result.includes("按预算重新回放主情景"));
    if(b.trades)assert(result.includes(n(b.net)));
    else assert(result.includes("没有可开仓的样本"));
   }
   assert(get("productTitle").textContent.includes(item.label));
   assert(get("productTitle").textContent.includes(item.policy));
   assert(get("costs").innerHTML.includes(title));
   assert.equal(get("costs").innerHTML.split('class="emphasis"').length-1,1);
   assert.equal(get("pool").innerHTML.split('class="emphasis"').length-1,1);
   assert.equal(get("trades").innerHTML.split("<tr>").length-1,Math.max(1,v.deals.length));
   if(a.valid){
    assert(!get("chart").hidden);
    assert.equal(v.daily.reduce((x,y)=>x+y,0),a.net);
    assert.equal(v.deals.reduce((s,t)=>s+t[7],0),a.net);
    assert.equal(a.gross-a.fees-a.slip,a.net);
    assert(get("totals").innerHTML.includes(n(a.net)));
    assert.equal(get("quarter").innerHTML.split("<tr>").length-1,Object.keys(a.quarter).length);
    for(const w of [256,365,1000]){
     get("equity").clientWidth=w;
     redraw();
     assert(!/(?:undefined|NaN|Infinity|null)/.test(get("equity").innerHTML+get("rows").innerHTML+get("totals").innerHTML));
     for(const j of [0,Math.floor(v.daily.length/2),v.daily.length-1]){
      get("day").value=String(j);
      get("day").events.input({target:get("day")});
      assert(get("cursor").textContent.includes(report.calendar[stage][j]));
      assert(get("cursor").textContent.includes(n(v.daily.slice(0,j+1).reduce((s,x)=>s+x,0))));
     }
     get("equity").events.pointermove({pointerType:"mouse",clientX:0});
     assert(get("cursor").textContent.includes(report.calendar[stage][0]));
    }
   } else {
    assert(get("chart").hidden);
    assert(get("totals").innerHTML.includes("中断"));
   }
   states++;
  }
 }
}
console.log("OK",states,"report states, three plot widths per available path");
