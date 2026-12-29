// Rebuild each embedded ledger from displayed amounts, quantities, marks and timestamps.
import {readFileSync} from 'node:fs';
import assert from 'node:assert/strict';
const read=file=>readFileSync(new URL(file,import.meta.url),'utf8');
const parse=file=>JSON.parse(read(file).split('<script type="application/json" id="raw">')[1].split('</script>')[0]);
const products=['DCE.pp','SHFE.cu','DCE.lh','CZCE.CF','DCE.y'];
const count={pages:1,books:0,views:0,fills:0,marks:0,rejections:0,curves:0,pairs:0};
const sum=xs=>xs.reduce((a,b)=>a+b,0);
const calendar=t=>new Date(t*60000).toISOString().slice(0,10);
const compare=parse('compare.html');
for(const p of ['pool',...products]){
 const prefix=p==='pool'?'':'products/'+p+'-';
 const d=parse(prefix+'report.html');
 assert.deepEqual(d,JSON.parse(read(p==='pool'?'overview-result.json':prefix+'result.json')));
 assert.equal(d.mode,'pure_script');assert.equal(d.promotion,false);assert.equal(d.authority,'research_only');
 assert.equal(d.days.length,1446);assert.equal(d.schedule_change,false);assert.equal(d.funds,100000000);
 assert.equal(Object.keys(d.accounts).length,p==='pool'?88:10);count.pages++;
 const seen=new Set();
 for(const [name,book] of Object.entries(d.accounts)){
   count.books++;
   assert(d.accounts[name].mode in d.modes);
   assert.equal(book.pass_all,!book.failed.length);
   assert.equal(Object.keys(book.periods).length,4);
   for(const [key,m] of Object.entries(book.periods)){
     const [y,caseName]=key.split('_');
     assert.equal(m.first.slice(0,4),y);assert.equal(d.days[m.start],m.first);
     assert.equal(m.n,d.days.length-m.start);
     assert.equal(m.trades,m.fills.length);assert.equal(m.signals,m.fills.length+m.rejects.length);
     assert.equal(m.cases[caseName][0],m.net);assert.equal(Object.keys(m.cases).length,20);
     assert.equal(sum(Object.values(m.flow)),2*m.signals);
     if(p==='pool'){
       const {fills,rejects,...flat}=m;
       assert.deepEqual(flat,compare.accounts[name].periods[key]);
     }
     const entries=Object.fromEntries(Object.keys(m.annual).map(k=>[k,0]));
     const years={...entries},months=Object.fromEntries(Object.keys(m.monthly).map(k=>[k,0]));
     const daily=Array.from({length:d.days.length},()=>({v:0,active:[]}));
     const closedBySymbol={};
     let lots=0,fees=0,slip=0,gross=0,breaches=0,over=0,wins=0;
     for(const [index,before,cap,target,prior] of m.fills){
       const t=d.tickets[index],s=d.products[t.p],n=t.n;
       assert(s && s.rules[t.k]);seen.add(index);
       assert.equal(prior,closedBySymbol[t.p]||0);
       closedBySymbol[t.p]=prior+t.net;
       if(book.mode==='local'&&n>1)assert(t.used-t.risk<=prior);
       if(book.mode==='trend'&&n>1)assert(t.facts[3]===t.side&&t.facts[4]===t.side);
       if(n>1)assert(10*t.funded<=Math.min(before,d.funds));
       assert.equal(t.delays.length,3);
       for(const row of t.delays){
         if(typeof row==='string'){assert(['band','empty'].includes(row));continue}
         assert(row[0]>=t.start&&row[1]>=row[0]&&row[2] in d.reasons&&Number.isInteger(row[3]));
       }
       assert.equal(t.used,t.risk*n+2*(n-1)*t.tick);
       assert.equal(t.funded,t.reserve*n+2*(n-1)*t.tick);
       assert.equal(cap,Math.floor(Math.min(before,d.funds)*s.risk/1000000));
       assert(t.used<=cap && t.funded<=before && n>0 && target>=n && target<=5);
       if(book.mode==='one')assert.equal(n,1);
       assert.equal(t.role,'core');
       if(book.secondary&&t.p!=='DCE.pp')assert.equal(n,1);
       assert(t.i>=m.start && t.i+t.marks.length<=d.days.length);
       assert.equal(calendar(t.start),d.days[t.i]);assert(t.start%1440>t.cut && t.start<=t.end);
       if(t.role==='day')assert.equal(t.marks.length,1);
       if(t.role!=='core')assert.equal(t.start%1440,t.cut+5);
       else assert(t.start%1440>=t.cut+15);
       assert.equal(t.trace.length,t.role==='core'?t.marks.length:0);
       const ticks=(caseName==='base'?1:2)*n+n-1;
       assert.equal(t.cost[2],ticks*t.tick);
       const nextTick=t.p==='DCE.y'&&d.days[t.i+t.marks.length-1]>='2026-04-10'?1000:t.tick;
       assert.equal(t.cost[3],ticks*nextTick);
       assert.equal(sum(t.marks),t.net);
       assert.equal(t.net,t.gross-sum(t.cost));
       assert(t.why in d.reasons);assert(t.role in d.roles);
       lots+=n;fees+=t.cost[0]+t.cost[1];slip+=t.cost[2]+t.cost[3];gross+=t.gross;
       wins+=Number(t.net>0);breaches+=Number(t.net < -cap);over+=Number(t.net < -t.used);
       entries[d.days[t.i].slice(0,4)]++;
       let cumulative=0;
       for(const [j,v] of t.marks.entries()){
         const day=t.i+j;
         daily[day].v+=v;daily[day].active.push({t,before});
         years[d.days[day].slice(0,4)]+=v;months[d.days[day].slice(0,7)]+=v;
         cumulative+=v;
         if(t.trace.length){
           const [lo,a,hi,b,last]=t.trace[j];
           assert(lo>=t.start && hi>=t.start && lo<=last && hi<=last && last<=t.end);
           const value=cumulative+t.cost[0]+t.cost[2]+(j===t.marks.length-1?t.cost[1]+t.cost[3]:0);
           assert(a<=value&&value<=b);
           if(j===t.marks.length-1)assert.equal(last,t.end);
           count.curves++;
         }
         count.marks++;
       }
       count.fills++;
     }
     let cash=d.funds,high=cash,dd=0,maxMargin=0,maxRisk=0;
     for(let i=m.start;i<d.days.length;i++){
       const {active,v}=daily[i],r=sum(active.map(({t})=>t.used)),capital=sum(active.map(({t})=>t.funded));
       assert(active.length<=book.slots&&new Set(active.map(({t})=>t.p)).size===active.length);
       if(active.some(({t})=>t.i===i)){
         for(const a of active)if(a.t.i===i)assert.equal(a.before,cash);
         assert(r<=Math.floor(Math.min(cash,d.funds)/200) && capital<=cash);
         if(book.secondary && active.length===2)assert(active.some(({t})=>t.p==='DCE.pp'));
         if(book.group==='solo')assert(!active.some(({t})=>t.p==='DCE.pp'));
       }
       maxRisk=Math.max(maxRisk,r);
       maxMargin=Math.max(maxMargin,sum(active.map(({t})=>t.margin)));
       cash+=v;high=Math.max(high,cash);dd=Math.max(dd,high-cash);
     }
     assert.deepEqual([cash-d.funds,dd,fees,slip,lots,gross,wins,breaches,over,maxRisk,maxMargin],
        [m.net,m.dd,m.fee,m.slip,m.lots,m.gross,m.wins,m.breach,m.exceeded_plan,m.peak_risk,m.peak_margin_bound]);
     assert.deepEqual(years,m.annual);
     assert.equal(sum(Object.values(m.by_year)),lots);
     assert.equal(m.risk_profile.plan,sum(m.fills.map(([token])=>d.tickets[token].used)));
     if(m.daily){
        assert.equal(m.daily.net.n, m.n-251);
        assert.equal(m.daily.cash.n, m.n-251);
        if(m.shocks)assert.equal(m.daily.red,m.shocks.stress.negative);
     }
     if(m.shocks)assert.equal(m.shocks.stress.n,m.n-251);
     if(m.mixed)assert.equal(m.mixed.net.n,1024);assert.deepEqual(months,m.monthly);assert.deepEqual(entries,m.counts);
     for(const [day,symbol,k,cut,side,target,n,risk,cap,reserve,why,role,contract] of m.rejects){
       assert(day>=m.start&&d.days[day]&&d.products[symbol].rules[k]&&cut>0&&Math.abs(side)===1&&target>=n);
       assert(risk>0&&cap>0&&reserve>0&&why in d.why&&role in d.roles&&contract);
       assert.equal(n>0,['band','empty'].includes(why));
       count.rejections++;
     }
     count.views++;
   }
 }
 assert.equal(seen.size,d.tickets.length);
 for(const [link,versions] of Object.entries(d.pairs)){
   const [a,b]=link.split('>');
   for(const [key,res] of Object.entries(versions)){
     assert.equal(res.net,d.accounts[b].periods[key].net-d.accounts[a].periods[key].net);
     assert.equal(res.net,res.change.extra-res.change.lost+res.change.repriced);
     assert.equal(sum(Object.values(res.info.markets)),res.net);
     count.pairs++;
   }
 }
}
assert.equal(count.views,552);assert.equal(count.pairs,1244);
console.log('Reconciled',JSON.stringify(count));
