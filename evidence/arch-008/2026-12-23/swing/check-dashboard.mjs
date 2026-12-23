// Offline DOM and event checks. This validates the delivered page logic, not a browser pixel snapshot.
import { strict as assert } from 'node:assert';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { gunzipSync } from 'node:zlib';

const root = new URL('.', import.meta.url);
const load = name => readFileSync(new URL(name,root), 'utf8');
const modes = ['budget','one'];
const money = v => (v < 0 ? '−' : v > 0 ? '+' : '') + (Math.abs(v)/100).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
const textOf = element => (element.innerHTML || element.textContent).replace(/<[^>]+>/g,'');
const count = (s,re)=>Array.from(s.matchAll(re)).length;
let active = 0, checks = 0, fills = 0, pages = 0, charts=0;
const duration=new Map();
for(const row of load("duration.csv").trim().split(/\r?\n/).slice(1)){
  assert(!row.includes('"'));
  const cols=row.split(',');
  assert.equal(cols.length,23);
  duration.set([cols[1],cols[4],cols[5]].join('/'),cols);
}
assert.equal(duration.size,760);
const validated=new Set();
function checkWindow(p,k,scenario,line,attribution){
 const key=[p,k,scenario].join('/');
 const cols=duration.get(key);
 assert(cols,key);
 const moneyAt=i=>money(Math.round(Number(cols[i])*100));
 const actual=Array.from(line.matchAll(/<td>(.*?)<\/td>/g),m=>m[1].replace(/<[^>]*>/g,''));
 assert.deepEqual(actual,[scenario,cols[13]+' / '+cols[12],cols[14]+' / '+cols[12],cols[16]+' 至 '+cols[17],moneyAt(18),cols[19]+' 个交易日'],key);
 if(scenario==='主情景'&&Number(cols[6])>0){
   for(const part of [moneyAt(9),moneyAt(10),'其中 '+cols[7]+' 笔跨交易日']) assert(attribution.includes(part),key+' '+part);
 }
 validated.add(key);
}

async function open(name,hash) {
 const html=load(name);
 const code=html.split('<script>')[1].split('</script>')[0];
 assert(!/https?:\/\/|\b(?:localStorage|requestAnimationFrame|fetch|Worker|WebSocket|XMLHttpRequest|eval)\b|@@\w+@@/.test(code));
 assert(!/https?:\/\/|<iframe|<script[^>]+src=|<link /i.test(html));
 assert(html.includes("connect-src 'none'") && html.includes("default-src 'none'"));
 const dom=new Map();
 for (const m of html.split('<script>')[0].matchAll(/\sid="([^"]+)"/g)){
   const id=m[1];
   assert(!dom.has(id),id);
   dom.set(id,{
     textContent:'',innerHTML:'',hidden:false,value:'',disabled:false,clientWidth:820,
     scrollIntoView(){this.called=true},getBoundingClientRect(){return {left:22}},
     setAttribute(n,v){this[n]=v}
   });
 }
 const el=id=>{assert(dom.has(id),'unknown id '+id);return dom.get(id)};
 const data=html.split('id="data">')[1].split('</script>')[0];
 el('data').textContent=data;
 const db=JSON.parse(gunzipSync(Buffer.from(data,'base64')).toString('utf8'));
 const script=html.indexOf('<script>');
 assert(script>0);
 el('report').hidden=true;
 let resize;
 class ResizeObserver{
    constructor(fn){resize=fn}
    observe(target){assert.equal(target,el('chart'))}
 }
 await runInNewContext(code,{Blob,Response,atob,DecompressionStream,document:{getElementById:el},location:{hash},ResizeObserver});
 assert(!el('report').hidden && el('load').hidden);
 const select=(id,k)=>{
   assert(el(id).innerHTML.includes('value="'+k+'"'),id+' missing '+k);
   el(id).value=String(k);el(id).onchange();
 };
 const click=(id,k)=>{
   assert(el(id).innerHTML.includes('data-key="'+k+'"'),id+' missing '+k);
   el(id).onclick({target:{closest(q){assert.equal(q,'button[data-key]');return {dataset:{key:k}}}}});
 };
 const checkPlot=(a,c)=>{
   const svg=el('chart').innerHTML;
   assert(!/NaN|undefined|Infinity/.test(svg));
   assert.equal(count(svg,/<path d=/g),2);
   assert.equal(count(svg,/<circle /g),2);
   assert.equal(count(svg,/[ML][\d.]+ [\d.]+/g),a.path.base.length*2);
   assert(el('dayValue').innerHTML.includes(money(a.net)));
   assert(el('dayValue').innerHTML.includes(money(a.compare[c][0])));
   charts++;
 };
 const verify=(p,q,k)=>{
   const a=db.products[p].accounts[q].rows[k];
   assert.equal(el('method').value,k);
   assert.equal(el('product').value,p);
   assert.equal(el('account').value,q);
   assert.equal(el('title').textContent,db.products[p].name+' · '+db.info[k][0]);
   assert(textOf(el('kpis')).includes(money(a.net)));
   assert(textOf(el('conditions')).includes(money(a.compare.stress[0])));
   assert.equal(count(el('conditions').innerHTML,/<tr/g),a.local?10:9);
   assert.equal(count(el('years').innerHTML,/<tr/g),a.years.length);
   assert.equal(count(el('ideas').innerHTML,/<tr/g),13);
   assert.equal(count(el('intraday').innerHTML,/<tr/g),3);
   assert.equal(count(el('markets').innerHTML,/<tr/g),db.order.length);
   assert.equal(a.trades,a.path.orders.length);
   assert.equal(a.net,a.gross-a.slip-a.fee);
   assert.equal(a.net,a.years.reduce((sum,y)=>sum+y[2],0));
   assert.equal(a.net,a.path.orders.reduce((sum,t)=>sum+t[9],0));
   if(a.local)assert.equal((a.paired.flat_net||0)+(a.paired.increment||0),a.net);
   else assert.equal(a.fine.net-a.fine.delta,a.net);
   const days=db.calendar.filter(d=>d>=a.first&&d<=a.last);
   assert.equal(days.length,a.path.base.length);
   for (const k of ['base','stress','delay','combined']) {
     assert.equal(a.path[k].length,days.length);
     assert.equal(a.path[k].reduce((s,n)=>s+n,0),a.compare[k][0]);
   }
   assert(!['kpis','years','conditions','ideas','markets','dayValue','risk','filters','uncertainty'].some(id=>/NaN|undefined|Infinity|\[object/.test(textOf(el(id)))));
   return a;
 };
 pages++;
 return {el,db,select,click,verify,resize,checkPlot};
}
const main=await open('report.html','#bad-selector');
const {el,db,select,click,verify,resize,checkPlot}=main;
assert.equal(db.order.length,10);
assert.equal(Object.keys(db.products).length,10);
assert.equal(db.calendar.length,1446);
for(const q of modes) {
  select('account',q);
  for(const type of ['head','own','stage','external','consensus']) {
    select('policy',type);
    for(const p of db.order) {
      click('markets',p);
      const account=db.products[p].accounts[q];
      const k=type==='head'?(account.head||db.products[p].methods[0]):type;
      assert.equal(el('method').value,k);
      assert.equal(count(el('markets').innerHTML,/aria-pressed="true"/g),1);
      if(type!=='head' && q==='budget')assert(textOf(el('singleCapital')).includes(money(db.shared[type].project.base.net)));
    }
  }
  for(const p of db.order){
    select('product',p);
    const account=db.products[p].accounts[q];
    assert.equal(Object.keys(account.rows).length,q==='one'?16:19);
    for(const k of Object.keys(account.rows)){
      select('method',k);
      const a=verify(p,q,k);
      const days=db.calendar.filter(d=>d>=a.first&&d<=a.last);
      for (const [j,s] of ['stress','delay','combined'].entries()) {
        el('chart').clientWidth=[250,636,996][j];
        resize();
        select('contrast',s);
        checkPlot(a,s);
        const spans=el('windows').innerHTML.split('</tr>').filter(Boolean);
        assert.equal(spans.length,2);
        assert(!/NaN|undefined|Infinity/.test(spans.join('')));
        if(q==='budget'){
          checkWindow(p,k,db.conditions.base,spans[0],el('attribution').textContent);
          checkWindow(p,k,db.conditions[s],spans[1],el('attribution').textContent);
        }
      }
      el('chart').onclick({clientX:0});
      assert(el('dayValue').innerHTML.includes(a.first));
      el('cursor').value=String(days.length-1);
      el('cursor').oninput();
      assert(el('dayValue').innerHTML.includes(a.last));
      for (const t of a.path.orders) {
        assert.equal(t[6]-t[7]-t[8],t[9]);
        assert.equal(a.path.base.slice(t[0],t[1]+1).reduce((sum,x)=>sum+x,0),t[9]);
        assert(t[4]<=t[5] && t[1]<days.length);
        assert(el('fills').innerHTML.includes(days[t[0]]));
        fills++;
      }
      if(a.trades){
        active++;
        for(const n of new Set([0,Math.floor(a.trades/2),a.trades-1])){
          select('fills',n);
          const t=a.path.orders[n];
          for(const detail of [t[3],t[4],t[5],money(t[9]),t[10]])assert(el('ticket').innerHTML.includes(detail),detail);
          assert(el('dayValue').innerHTML.includes(days[t[1]]));
          assert.equal(el('previous').disabled,n===0);
          assert.equal(el('next').disabled,n===a.trades-1);
        }
        if(a.trades>=2){
          el('previous').onclick();assert.equal(el('fills').value,String(a.trades-2));
          el('next').onclick();assert.equal(el('fills').value,String(a.trades-1));
        }
      }else assert(el('fills').disabled&&el('ticket').textContent.includes('没有完成交易'));
      checks++;
    }
    click('ideas','ribbon');
    assert.equal(el('method').value,'ribbon');
  }
}
for(const p of db.order){
 select('product',p);
 click('intraday','crossing');
 verify(p,'budget','crossing');
 select('account','one');
 assert(!db.structure.includes(el('method').value));
 for (const k of Object.keys(db.products[p].focus)){
   click('focus',p+'/'+k);verify(p,'budget',k);
 }
 const view=await open('products/'+p+'.html','#'+p+'/budget/reclaim');
 assert.deepEqual(Object.keys(view.db.products),[p]);
 assert.deepEqual(view.db.products[p],db.products[p]);
 view.verify(p,'budget','reclaim');
 view.select('account','one');
 view.select('policy','stage');
 view.verify(p,'one','stage');
 assert(view.el('single').href.includes('../report.html#'+p));
 assert(view.el('product').disabled);
}
assert.equal(checks,350);
assert.equal(pages,11);
assert.equal(charts,1050);
assert.equal(validated.size,760);
console.log(JSON.stringify({pages,checks,active,fills,charts,time_checks:validated.size}));
