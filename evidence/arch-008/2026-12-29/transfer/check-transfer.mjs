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

function reconcile(d,h,m,c,policy){
  let cash=d.funds,high=cash,drawdown=0,fees=0,slippage=0,breach=0;
  const grid=Array.from({length:m.n},()=>({positions:[],delta:0}));
  const dates=d.days.slice(m.start);
  const byyear=Object.fromEntries(Object.keys(m.annual).map(k=>[k,0]));
  assert.equal(m.fills.length,m.trades);
  assert.equal(m.signals,sum(Object.entries(m.flow).filter(([k])=>k!=='signals').map(([,n])=>n)));
  for(const [id,rule,cap,before,net] of m.fills){
    const f=h.ledger[id],start=d.days[f.day],charges=f.costs[c];
    assert(rule && start && f.day>=m.start && f.day<d.days.length);
    assert(f.risk<=cap && f.reserve<=before && f.risk===f.distance+f.band+f.friction+f.buffer);
    assert.equal(f.buffer,rule==='CB'?f.gap95:rule==='CX'?Math.max(0,f.gap95-f.distance):0);
    assert(f.r>0 && Math.abs(f.r-f.distance)<=f.band);
    assert.equal(f.carry.length,f.trace.length-1);
    const limit=policy.rules.find(([q,k])=>q===f.symbol && k===rule);
    assert(limit);
    assert.equal(cap,Math.floor(limit[2]*Math.min(d.funds,before)/1e6));
    const ticket={f,before,net};
    for(const [i,t] of f.carry.entries()){
      assert(t.time>f.trace[i][4] && t.time<=f.trace[i+1][4]);
      assert(t.booked<=t.opening && t.room>0);
      assert.equal(t.over,Math.max(0,-t.room-t.opening));
    }
    for(const t of f.checks)assert(t[0]%1440===870 && t[0]<=f.end);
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
      const item=grid[f.day+j-m.start];
      item.delta+=flow;
      item.positions.push(ticket);
      previous=value;priorStamp=end;counts.marks++;
    }
    counts.fills++;
  }
  let peak=0,simultaneous=0,excess=0,maxslots=0;
  for(const [i,{positions,delta}] of grid.entries()){
    assert.equal(positions.length,new Set(positions.map(t=>t.f.symbol)).size);
    assert(positions.length<=policy.slots);
    if(policy.opposite)assert.equal(positions.length,new Set(positions.map(t=>t.f.side)).size);
    const booked=sum(positions.map(t=>t.f.risk));
    peak=Math.max(peak,booked);
    maxslots=Math.max(maxslots,positions.length);
    if(positions.length>1)simultaneous++;
    const entries=positions.filter(t=>t.f.day===i+m.start);
    if(entries.length){
      const limit=Math.floor(policy.tier*Math.min(d.funds,cash)/1e6);
      for(const t of entries)assert.equal(t.before,cash);
      assert(booked<=limit && sum(positions.map(t=>t.f.reserve))<=cash);
      if(sum(positions.map(t=>Math.max(0,-t.net)))>limit)excess++;
    }
    assert(dates[i]);
    cash+=delta;high=Math.max(high,cash);drawdown=Math.max(drawdown,high-cash);
  }
  assert.equal(peak,m.peak_risk);assert.equal(maxslots,m.peak_slots);
  assert.equal(simultaneous,m.concurrent_dates);assert.equal(excess,m.cohort_over);
  assert.equal(m.diag.overall.jump+m.diag.overall.other,m.gross);
  if(m.diag.components)assert.equal(sum(Object.values(m.diag.components).map(row=>row.net)),m.net);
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
  assert.deepEqual(d.groups,product?[product]:['four','three','hog','five','metal',...products]);
  if(product)assert.deepEqual(d.data[product],overview.data[product]);
  const elements={},listeners={};
  for(const [,id] of html.split('<script>\n')[0].replace(json,'').matchAll(/\bid="([^"]+)"/g)){
    assert(!elements[id]);
    elements[id]={id,value:'',html:'',textContent:'',scrollIntoView(){},
      set innerHTML(content){
        assert(!/\b(?:undefined|NaN|Infinity)\b/.test(content),id);
        this.html=content;
      },get innerHTML(){return this.html}};
  }
  elements.source.textContent=json;
  elements.period.value='2021';elements.cost.value='base';
  const document={getElementById:id=>elements[id],addEventListener:(event,fn)=>{listeners[event]=fn},
                  documentElement:{dataset:{}}};
  const context=vm.createContext({document});
  const run=cmd=>vm.runInContext(cmd,context);
  run(html.split('<script>\n')[1].split('</script>')[0]);
  assert.equal(document.documentElement.dataset.loaded,'yes');
  const change=(id,v)=>{elements[id].value=String(v);elements[id].onchange({target:elements[id]})};
  const click=dataset=>listeners.click({target:{closest:()=>({dataset})}});
  if(!product)assert(elements.quick.html.includes('four') && elements.quick.html.includes('five') && elements.quick.html.includes('three'));
  assert(elements.rolls.html.includes('2021-'));
  for(const p of d.groups){
    change('group',p);
    const h=d.data[p];
    assert.equal(elements.rule.value,h.primary);
    assert.equal(h.order.length,Object.keys(h.views).length);
    const unique=new Set();
    for(const [index,tag] of h.order.entries()){
      if(index%2===0)click({group:p,tag});else change('rule',tag);
      const v=h.views[tag];
      assert.equal(elements.rule.value,tag);
      assert.equal(v.full,!v.failed.length);
      assert.equal(Object.keys(v.periods).length,4);
      for(const [period,c] of [['2021','base'],['2021','stress'],['2023','base'],['2023','stress']]){
        elements.period.value=period;
        change("cost",c);
        const key=period+'_'+c;
        const m=v.periods[key];
        assert.equal(Object.keys(m.cases).length,17);
        assert(elements.numbers.html.includes(yuan(m.net)));
        assert(elements.challenge.html.includes(yuan(m.after_both)));
        if(m.diag.miss)assert(elements.fragility.html.includes(yuan(m.diag.miss.worst_tail)));
        if(m.diag.pair)assert(elements.complement.html.includes(yuan(m.diag.pair.funded.months.change)));
        if(v.rules.length>1){
          assert.equal(Object.keys(m.diag.without).length,v.rules.length);
          for(const x of Object.values(m.diag.without))assert(elements.components.html.includes(yuan(x.actual)));
        }
        assert(elements.curve.html.includes('<svg') && elements.annual.html.includes('2026'));
        assert(elements.cursor.textContent.includes('2026-12-21'));
        elements.curve.onkeydown({key:'ArrowLeft',preventDefault(){}});
        assert(elements.cursor.textContent.includes(d.days.at(-2)));
        elements.curve.onpointermove({clientX:0,currentTarget:{getBoundingClientRect:()=>({left:0,width:1020})}});
        assert(elements.cursor.textContent.includes(d.days[m.start]));
        assert(elements.overnight.html.includes(yuan(m.diag.overall.jump)));
        assert(elements.challenge.html.includes('止盈需穿过一跳') && elements.allCases.html.includes('反向对照'));
        assert.equal(run('current().net'),m.net);
        assert.equal(run('current().start'),period==='2023'?485:0);
        if(m.trades){
          elements.best.onclick();assert(elements.drill.html.includes(yuan(m.best)));
          elements.worst.onclick();assert(elements.drill.html.includes(yuan(m.worst)));
          elements.prev.onclick();elements.next.onclick();
          click({fill:String(m.trades-1)});assert.equal(Number(elements.entry.value),m.trades-1);
          change('entry',0);
        }
        if(!product){
          reconcile(d,h,m,c,v);counts.views++;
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
              if(f.checks.length)assert(view.includes("隔夜判断"));
              for(const z of f.carry)assert(view.includes(stamp(z.time)) && view.includes(yuan(z.booked)));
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
assert.equal(counts.accounts,143);
assert.equal(counts.views,572);
assert.equal(counts.drill,counts.paths);
assert.equal(counts.pages,6);
for(const year of ['2021','2023']){
  assert.equal(sum(Object.values(overview.data).map(x=>Object.keys(x.contrasts[year]).length)),331);
}
assert.equal(overview.families.accounts,800);
assert.equal(overview.families.comparisons,1030);
assert.equal(overview.default,'four');


console.log("Verified ledgers",JSON.stringify(counts));

// Check every visible combination of parent, year, cost and calendar mode independently of the ledger rendering.
function comparison(){
  const html=read('compare.html'), json=read('compare-result.json').trim();
  assert(html.includes('<script id="data" type="application/json">'+json+'</script>'));
  assert(!/@@|https?:\/\/|<script[^>]+src=|fetch\(|XMLHttpRequest|WebSocket\(/.test(html));
  const d=JSON.parse(json), nodes={};
  assert.equal(d.mode,'pure_script');
  assert.equal(d.promotion,false);
  assert.equal(d.schedule_change,false);
  assert.deepEqual(d.dates,overview.days);
  assert.equal(d.count,counts.accounts);
  assert.equal(d.authority,'research_only');
  for(const [,id] of html.split('<script>\n')[0].replace(json,'').matchAll(/\bid="([^"]+)"/g)){
    assert(!nodes[id]);
    nodes[id]={value:'',html:'',txt:'',clientWidth:1100,
      set innerHTML(v){assert(!/undefined|NaN|Infinity/.test(v),id);this.html=v;},get innerHTML(){return this.html;},
      set textContent(v){assert(!/undefined|NaN|Infinity/.test(v),id);this.txt=v;},get textContent(){return this.txt;}};
  }
  nodes.data.txt=json;
  const document={getElementById:id=>nodes[id],documentElement:{dataset:{}}};
  const ctx=vm.createContext({document});
  vm.runInContext(html.split('<script>\n')[1].split('</script>')[0],ctx);
  assert.equal(document.documentElement.dataset.loaded,'yes');
  let states=0,links=0;
  for(const y of ['2021','2023'])for(const c of ['base','stress']){
    const a=d.epoch[y][c];
    nodes.year.value=y;nodes.cost.value=c;
    for(const [n,m] of Object.entries(a.books)){
      const quote=overview.data[d.groups[n]].views[n].periods[y+'_'+c];
      for(const k of ['net','fee','slip','trades','dd']){
         assert.equal(quote[k],m[k],n+' '+k);
      }
      if(m.daily)assert.equal(sum(m.daily),m.net);
    }
    for(const n of d.oil){
      nodes.focus.value=n;nodes.focus.onchange();
      const t=a.books[n],z=a.oil[n];
      assert(nodes.cards.html.includes(yuan(t.net)));
      assert(nodes.chart.html.includes('<svg') && nodes.chart.html.includes('path fill'));
      assert(nodes.oilFacts.html.includes(yuan(z.fixed)));
      assert.equal(z.total,z.fixed+z.allocated);
      assert.equal(z.total,t.net-a.books[z.before].net);
      const check=new URLSearchParams(nodes.detail.href.split('#')[1]);
      for(const [k,v] of Object.entries({group:d.groups[n],rule:n,year:y,cost:c}))assert.equal(check.get(k),v);
      for(const p of d.parents){
        nodes.parent.value=p;nodes.parent.onchange();
        for(const k of d.allCu){
          const id=p.replace('AV.','AV.'+k+'.'),v=a.copper[id];
          assert.equal(v.actual,a.books[id].net-a.books[p].net);
          assert(nodes.copper.html.includes(d.filters[k]));
          assert(nodes.copper.html.includes(yuan(v.actual)));
          if(v.miss.low!==null)assert(nodes.cuDetail.html.includes(yuan(v.miss.low)));
          assert(nodes.copper.html.includes('rule='+id+'&year='+y+'&cost='+c));
          links++;
        }
        for(const mode of Object.keys(d.mixed[y])){
          nodes.mode.value=mode;nodes.mode.onchange();
          const change=d.mixed[y][mode].changes[z.before+'>'+n];
          assert(nodes.mixedNote.txt.includes(yuan(change.net.margins[1])));
          assert(nodes.mixed.html.includes(yuan(d.mixed[y][mode].summary[n].net[1])));
          states++;
        }
        for(const caseName of ['base',...d.times]){
          nodes.nextcase.value=caseName;nodes.nextcase.onchange();
          for(const [year,f] of Object.entries(d.calendar)){
            const entry=f.items['SHFE.cu:'+p];
            assert(nodes.future.html.includes(year+' · 沪铜'));
            assert(nodes.future.html.includes(yuan(entry.values[caseName])));
          }
        }
      }
    }
  }
  assert.equal(states,128);assert.equal(links,960);
  console.log('Verified comparison',states,'states and',links,'copper links');
}
comparison();
