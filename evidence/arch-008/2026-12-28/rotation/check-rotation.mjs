// Test local outputs in a minimal DOM and reconcile all cash movements in integer fen.
import {strict as assert} from "node:assert";
import {readFileSync,existsSync} from "node:fs";
import {fileURLToPath} from "node:url";
import path from "node:path";
import vm from "node:vm";

const root = path.dirname(fileURLToPath(import.meta.url));
const read = s => readFileSync(path.resolve(root,s),"utf8");
const stats={reports:0,views:0,positions:0,inspected:0,linked:0};
const checks=process.argv.includes("--partial");
const money=(x,d=2)=>Math.abs(x/100).toLocaleString("zh-CN",{minimumFractionDigits:d,maximumFractionDigits:d});
const sum=a=>a.reduce((u,v)=>u+v,0);
const markets=["SHFE.cu","DCE.lh","DCE.pp","CZCE.CF","DCE.c","SHFE.fu","SHFE.au","DCE.i","DCE.m","DCE.y"];
const name=p=>p?"products/"+p+"-report.html":"report.html";
const file=p=>p?"products/"+p+"-result.json":"overview-result.json";
function validate(p) {
  const text=read(name(p)), js=read(file(p)).trim();
  assert(text.endsWith("</html>\n") && text.includes('<script type="application/json" id="data">'+js+'</script>'));
  assert(!/https?:\/\/|\bfetch\(|\bsrc=|XMLHttpRequest|@@/.test(text));
  const d=JSON.parse(js);
  assert.equal(d.symbol,p);assert.equal(d.decision,"pure_script");assert.equal(d.promotion,false);
  assert.equal(d.dates[0],"2021-01-04");assert.equal(d.dates.at(-1),"2026-12-21");
  assert.equal(d.dates.length,1446);assert.deepEqual([...d.products].sort(),[...markets].sort());
  const nodes={},listeners={},hrefs=new Set();
  const parse=s=>{
    for(const [,href] of s.matchAll(/href="([^"]+)"/g))hrefs.add(href);
    for(const [tag,id] of s.matchAll(/<\w+[^>]*?\bid="([^"]+)"[^>]*>/g)){
      nodes[id]={
        id,html:"",clientWidth:748,value:"",textContent:"",disabled:tag.includes("disabled"),
        set innerHTML(content){
          assert(!/\b(?:undefined|NaN|Infinity)\b/.test(content),name(p)+" "+id);
          this.html=content;
          if(/id=|href=/.test(content))parse(content);
        },
        get innerHTML(){return this.html},
        getBoundingClientRect(){return {left:0}},
        scrollIntoView(){}
      };
    }
  };
  parse(text.split('<script type="application/json"')[0]);
  nodes.data.textContent=js;
  const doc={getElementById:id=>nodes[id],addEventListener:(event,fn)=>{listeners[event]=fn}};
  const ctx=vm.createContext({
    document:doc,window:{addEventListener:(event,fn)=>{listeners[event]=fn}},
    requestAnimationFrame:fn=>fn(),location:{search:""},URLSearchParams
  });
  const src=text.split("<script>\n")[1].split("</script>")[0];
  const run=cmd=>vm.runInContext(cmd,ctx);
  run(src);
  stats.reports++;
  assert.equal(run("state.key"),p?d.focus:"fixed");
  const click=(k,v)=>listeners.click({target:{closest:()=>({dataset:{[k]:v}})}});
  const choose=(id,value)=>nodes[id].onchange({target:{value:String(value)}});
  function checkChart(){
    assert(nodes.chart.innerHTML.includes("<svg"));
    const from=run("plot.from");
    for(const i of [from,d.dates.length-1]){
      nodes.date.oninput({target:{value:String(i)}});
      assert(nodes.reading.innerHTML.includes(d.dates[i]));
    }
    nodes.chart.onpointermove({clientX:100});
    assert(nodes.cursor.innerHTML.includes("<circle"));
    stats.views++;
  }
  for(const w of [208,280,480,990]){
    nodes.chart.clientWidth=w;
    listeners.resize();
    assert(nodes.chart.innerHTML.includes("0 0 "+w+" "));
  }
  if(!p){
    assert.equal(d.summary.n,113);
    assert.equal(d.order.length,6);
    assert.deepEqual(d.custom,["fixed","recent","walk"]);
    for(const key of d.custom){
      click("rule",key);
      assert.equal(run("state.key"),key);
      for(const c of ["base","stress"]){
        click("cost",c);
        for(const r of ["small","large"]){
          choose("priority",r);
          const o=d.pooled[key][r],b=d.changes[key][r][c];
          assert.equal(o.all[c].net-o.focus[c].net,b.extra+b.subsequent_focus-b.displaced);
          assert.equal(o.all[c].net-o.focus[c].net,b.delta);
          const from=run("plot.from");
          assert.equal(from,key==="fixed"?0:d.dates.findIndex(day=>day.startsWith("2023-")));
          for(const [j,g] of ["all","focus","other"].entries()){
            const q=o[g][c];
            assert.equal(sum(q.daily.map(x=>x[1])),q.net);
            assert(q.daily.every(x=>x[0]>=from));
            assert.equal(sum(Object.values(q.contributions)),q.net);
            assert.equal(sum(Object.values(q.count)),q.trades);
            assert.equal(run("plot.lines["+j+"].values.at(-1)"),q.net);
          }
          assert(!nodes.detail.innerHTML.includes("1,023"));
          checkChart();
        }
      }
    }
    for(const key of d.order){
      choose("rule",key);
      for(const c of ["base","stress"]){
        click("cost",c);
        const size=d.enumeration[key][c].sizes;
        assert.equal(size.length,10);assert.equal(sum(size.map(r=>r.n)),1023);
        assert.equal(size[2].n,120);
        for(const priority of ["small","large"]){
          choose("priority",priority);
          const u=d.pooled[key][priority];
          assert.equal(u.all[c].net-u.focus[c].net,d.changes[key][priority][c].delta);
          for(const [j,g]of ["all","focus","other"].entries()){
            const a=u[g][c];
            assert.equal(sum(a.daily.map(v=>v[1])),a.net);
            assert.equal(sum(Object.values(a.contributions)),a.net);
            assert.equal(sum(Object.values(a.count)),a.trades);
            assert.equal(run("plot.lines["+j+"].values.at(-1)"),a.net);
          }
          assert.equal(nodes.detail.innerHTML.includes("1,023"),priority==="small");
          for(const option of ["common","walk","peers","primary"]){
            choose("scope",option);
            assert.equal(nodes.marketTable.innerHTML.match(/<tr\b/g).length,11);
          }
          checkChart();
        }
      }
    }
  }else{
    for(const key of d.order){
      choose("rule",key);
      for(const c of ["base","stress"]){
        click("cost",c);
        for(const h of ["whole","later"]){
          click("horizon",h);
          const m=d.views[key].views[(h==="later"?"recent_":"")+c]||d.views[key].views[c];
          assert.equal(run("state.key"),key);assert.equal(run("plot.from"),m.start);
          assert.equal(m.net,m.gross-m.fee-m.slip);
          assert.equal(m.net,sum(Object.values(m.annual)));
          assert.equal(m.trades,m.tradesList.length);
          assert(nodes.keyNumbers.innerHTML.includes(money(m.net)));
          assert.equal(m.signals,m.held+m.trades+sum(["capital","budget","empty","band"].map(k=>m.stages[k]||0)));
          const path=run("plot.lines[0].values");
          assert.equal(path.at(-1),m.net);
          let peak=0,dd=0;
          for(const n of path){peak=Math.max(peak,n);dd=Math.max(dd,peak-n)}
          assert.equal(dd,m.dd);
          let equity=d.capital;
          if(!m.trades)assert(nodes.detail.innerHTML.includes("没有模拟成交"));
          for(const [j,[id,rule,cap,before,v]] of m.tradesList.entries()){
            const t=d.ledger[id],fee=t.costs[c];
            assert.equal(equity,before);
            assert(t.risk<=cap&&t.reserve<=before&&d.definitions[rule]);
            assert(t.start%1440>=t.cut+15 && t.end>=t.start && t.day>=m.start);
            assert.equal(v,t.trace.at(-1)[5]-sum(fee));
            for(const [z,q]of t.trace.entries()){
              assert(q[1]<=q[5]&&q[5]<=q[3]);
              assert.equal(path[t.day+z]+d.capital,before+q[5]-fee[0]-fee[2]-(z+1===t.trace.length?fee[1]+fee[3]:0));
            }
            equity+=v;stats.positions++;
            if(j===0||j===m.trades-1||j===Math.floor(m.trades/2)){
              choose("which",j);
              assert(nodes.detail.innerHTML.includes(money(v))&&nodes.detail.innerHTML.includes(t.contract));
              assert(nodes.detail.innerHTML.includes(money(equity)));
              assert.equal(nodes.detail.innerHTML.match(/<tr\b/g).length,1+t.trace.length);
              assert.equal(nodes.prev.disabled,j===0);
              assert.equal(nodes.next.disabled,j===m.trades-1);
              stats.inspected++;
            }
          }
          assert.equal(equity-d.capital,m.net);
          if(m.trades>1){nodes.prev.onclick();nodes.next.onclick();assert(nodes.next.disabled)}
          checkChart();
        }
      }
    }
  }
  for(const href of hrefs){
    const [rel,args]=href.split("?");
    const dest=path.resolve(root,path.dirname(name(p)),rel);
    assert(dest.startsWith(root+path.sep));
    if(!checks||!/(?:md|verification\.json)$/.test(dest))assert(existsSync(dest),dest);
    if(args){
      const key=new URLSearchParams(args).get("arm");
      const prod=markets.find(k=>dest.endsWith(name(k)));
      assert(prod&&JSON.parse(read(file(prod))).order.includes(key),href);
    }
    stats.linked++;
  }
}
for(const p of [null,...markets])validate(p);
console.log("Reports verified",JSON.stringify(stats));
