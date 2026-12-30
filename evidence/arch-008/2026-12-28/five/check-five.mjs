// Exercise the shipped offline UI, including all ledger paths, without network, a provider or a web server.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const read=file=>readFileSync(new URL(file,import.meta.url),'utf8');
const products=['DCE.pp','SHFE.cu','DCE.lh','CZCE.CF','DCE.y'];
const counts={pages:0,accounts:0,views:0,fills:0,marks:0,drill:0,paths:0};
const sum=list=>list.reduce((a,b)=>a+b,0);
const decimal=new Intl.NumberFormat('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
const yuan=n=>decimal.format(n/100);
const stamp=n=>new Date(n*60000).toISOString().slice(0,16).replace('T',' ');

function reconcile(d,h,m,c){
  let cash=d.funds,high=cash,drawdown=0,fees=0,slippage=0,expired=-1,breach=0;
  const byyear=Object.fromEntries(Object.keys(m.annual).map(k=>[k,0]));
  assert.equal(m.fills.length,m.trades);
  assert.equal(m.signals,sum(Object.entries(m.flow).filter(([k])=>k!=='signals').map(([,n])=>n)));
  for(const [id,rule,cap,before,net] of m.fills){
    const f=h.ledger[id],start=d.days[f.day],charges=f.costs[c];
    assert(rule && start && f.day>=m.start && f.day>expired);
    assert(f.risk<=cap && f.reserve<=before && f.risk>f.distance+f.buffer);
    assert.equal(cash,before);
    assert.equal(stamp(f.start).slice(0,10),start);
    assert(f.start%1440>=f.cut+15);
    assert.equal(f.trace.at(-1)[4],f.end);
    assert.equal(f.trace.at(-1)[5]-sum(charges),net);
    assert(f.trace.length>0 && f.trace.length<=21);
    fees+=charges[0]+charges[1];slippage+=charges[2]+charges[3];
    if(net < -cap)breach++;
    let previous=0,priorStamp=-1;
    for(const [j,[lo,u,hi,v,end,value]] of f.trace.entries()){
      assert(lo>=f.start && hi>=f.start && lo<=end && hi<=end && end<=f.end);
      assert(u<=value && value<=v && priorStamp<end && end%5===0);
      const flow=value-previous-(j?0:charges[0]+charges[2])-(j===f.trace.length-1?charges[1]+charges[3]:0);
      byyear[d.days[f.day+j].slice(0,4)]+=flow;
      cash+=flow;high=Math.max(high,cash);drawdown=Math.max(drawdown,high-cash);
      previous=value;priorStamp=end;counts.marks++;
    }
    assert.equal(cash,before+net);expired=f.day+f.trace.length-1;counts.fills++;
  }
  assert.deepEqual(byyear,m.annual);
  assert.equal(m.dd,drawdown);assert.equal(cash,d.funds+m.net);assert.equal(m.breach,breach);
  assert.equal(fees,m.fee);assert.equal(slippage,m.slip);assert.equal(m.net,m.gross-fees-slippage);
}

function check(product,overview){
  const prefix=product?'products/'+product:'overview';
  const html=read(product?prefix+'-report.html':'report.html');
  const json=read(prefix+'-result.json').trim();
  assert(html.includes('<script type="application/json" id="source">'+json+'</script>'));
  assert(!/@@|https?:\/\/|<script[^>]+src=|fetch\(|XMLHttpRequest|WebSocket\(/.test(html));
  const d=JSON.parse(json);
  assert.equal(d.mode,'pure_script');assert.equal(d.authority,'research_only');
  assert.equal(d.promotion,false);assert.equal(d.schedule_change,false);
  assert.equal(d.funds,100000000);
  assert.equal(d.days[0],'2021-01-04');assert.equal(d.days.at(-1),'2026-12-21');
  assert.equal(d.days.length,1446);assert.equal(new Set(d.days).size,1446);
  assert.deepEqual(d.groups,product?[product]:[...products,'first2','five']);
  if(product)assert.deepEqual(d.data[product],overview.data[product]);
  const elements={},listeners={};
  for(const [,id] of html.split(json)[0].matchAll(/\bid="([^"]+)"/g)){
    assert(!elements[id]);
    elements[id]={id,value:'',html:'',textContent:'',scrollIntoView(){},
      set innerHTML(content){
        assert(!/\b(?:undefined|NaN|Infinity)\b/.test(content),id);
        this.html=content;
      },get innerHTML(){return this.html}};
  }
  elements.source.textContent=json;
  elements.period.value='all';elements.cost.value='base';elements.slot.value='five';
  const document={getElementById:id=>elements[id],addEventListener:(event,fn)=>{listeners[event]=fn},
                  documentElement:{dataset:{}}};
  const context=vm.createContext({document});
  const run=cmd=>vm.runInContext(cmd,context);
  run(html.split('<script>\n')[1].split('</script>')[0]);
  assert.equal(document.documentElement.dataset.loaded,'yes');
  const change=(id,v)=>{elements[id].value=String(v);elements[id].onchange({target:elements[id]})};
  const click=dataset=>listeners.click({target:{closest:()=>({dataset})}});
  if(!product){
    change('slot','first2');
    assert(elements.factorial.html.includes('PT-1500 / CA-5000'));
    change('slot','five');
    assert(elements.standout.html.includes("PT-5000"));
  }
  for(const p of d.groups){
    change('group',p);
    const h=d.data[p];
    assert.equal(elements.rule.value,h.primary);
    assert.equal(h.order.length,Object.keys(h.views).length);
    for(const [y,w] of Object.entries(h.choices)){
      assert(w.through.slice(0,4)===String(Number(y)-1));
      assert.equal(d.days[w.days-1],w.through);
      for(const s of Object.values(w.selection))assert.equal(s.key===null,s.eligible===0);
    }
    const unique=new Set();
    for(const [index,tag] of h.order.entries()){
      if(index%2===0)click({group:p,tag});else change('rule',tag);
      const v=h.views[tag];
      assert.equal(elements.rule.value,tag);
      assert.equal(v.full,!v.failed.length);
      assert.equal(Object.keys(v.cases).length,11);
      assert.equal(v.periods.base.start,tag==='rolling'?485:0);
      for(const [period,c] of [['all','base'],['all','stress'],['recent','base'],['recent','stress']]){
        elements.period.value=period;
        change("cost",c);
        const key=(period==='recent' && tag!=='rolling'?'recent_':'')+c;
        const m=v.periods[key];
        assert(elements.totals.html.includes(yuan(m.net)));
        assert(elements.curve.html.includes('<svg'));
        assert(elements.years.html.includes("2026 *") && elements.missed.html.includes("漏单"));
        assert.equal(run('current().net'),m.net);
        assert.equal(run('current().start'),period==='recent'||tag==='rolling'?485:0);
        assert.equal(elements.entry.disabled,!m.trades);
        if(m.trades){
          elements.best.onclick();assert(elements.drill.html.includes(yuan(m.best)));
          elements.worst.onclick();assert(elements.drill.html.includes(yuan(m.worst)));
          elements.prev.onclick();elements.next.onclick();
          click({fill:String(m.trades-1)});assert.equal(Number(elements.entry.value),m.trades-1);
          change('entry',0);
        }
        if(period==='recent' && tag==='rolling')continue;
        if(!product){
          reconcile(d,h,m,c);counts.views++;
          for(const [j,[id,key,cap,equity,net]] of m.fills.entries()){
            assert.equal(typeof key,'string');
            assert(cap>0 && equity>0);
            if(!unique.has(id)){
              unique.add(id);
              change('entry',j);
              const view=elements.drill.html,f=h.ledger[id];
              assert(view.includes(f.contract) && view.includes(yuan(net)) && view.includes(stamp(f.start)));
              for(const [lo,u,hi,w,last,gross] of f.trace){
                for(const t of [lo,hi,last])assert(view.includes(stamp(t)));
                for(const n of [u,w,gross])assert(view.includes(yuan(n)));
              }
              if(f.checks.length)assert(view.includes("14:30 退出判断"));
              counts.drill++;
            }
          }
        }
      }
      if(!product)counts.accounts++;
    }
    if(!product){assert.equal(unique.size,h.ledger.length);counts.paths+=unique.size;}
  }
  counts.pages++;return d;
}

const overview=check(null,null);
for(const product of products)check(product,overview);
assert.equal(counts.accounts,71);
assert.equal(counts.views,270);
assert.equal(counts.drill,counts.paths);
console.log(JSON.stringify(counts));
