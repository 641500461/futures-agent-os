// Reconstruct the browser records using only the files handed to the reader.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
const text=k=>readFileSync(new URL(k,import.meta.url),'utf8');
const names=['DCE.pp','SHFE.cu','DCE.lh','CZCE.CF','DCE.y'];
const sum=a=>a.reduce((m,n)=>m+n,0);
const totals={accounts:0,views:0,tickets:0,executions:0,marks:0,rejected:0,signalDays:0,rolls:0,pairs:0};
const minute=q=>new Date(q*60000).toISOString().slice(0,10);
const byMarket={};
for(const p of ['pool',...names]){
 const root=p==='pool'?'':'products/'+p+'-';
 const body=JSON.parse(text(p==='pool'?'overview-result.json':root+'result.json'));
 assert.equal(body.market,p);
 assert.equal(body.promotion,false);
 assert.equal(body.authority,'RESEARCH_ONLY');
 assert.equal(body.schedule_change,false);
 assert.equal(body.days.length,1446);
 const used=new Set();
 for(const file of (p==='pool'?['compare.html','report.html']:[root+'report.html'])){
  const html=text(file);
  assert.ok(!html.includes('@@')&&!html.includes(' src='));
  const raw=JSON.parse(html.match(/<script id="raw" type="application\/json">([\s\S]*?)<\/script>/)[1]);
  const original=structuredClone(body);
  if(file==='compare.html'){
   original.tickets=[];
   for(const account of Object.values(original.accounts)){
    for(const z of Object.values(account.periods)){delete z.fills;delete z.rejected}
   }
  }
  assert.deepEqual(raw,original);
 }
 if(p==='pool'){
  for(const a of Object.values(body.products)){
   totals.rolls+=a.rolls.length;
   assert.equal(a.bars,3*a.bars15);
   assert.ok(a.rolls.every(([day,old,now])=>old!==now&&body.days.includes(day)));
  }
 }
 for(const [n,a] of Object.entries(body.accounts)){
  totals.accounts++;
  assert.ok(!a.gate.full);
  assert.equal(Object.keys(a.periods).length,4);
  for(const [key,z] of Object.entries(a.periods)){
   const [yr,c]=key.split('/'),start=body.from_day[yr],m=z.m;
   totals.views++;
   const daily=new Array(body.days.length-start).fill(0);
   const exposures=new Set();
   const equity=[body.seed];
   for(const cash of z.journal)equity.push(equity.at(-1)+cash);
   const tickets=z.fills.map(([idx,before,limit])=>{
    const t=body.tickets[idx];
    used.add(idx);
    const i=t.i-start;
    const s=body.products[t.p];
    assert.ok(i>=0&&i+t.marks.length<=daily.length);
    assert.equal(before,equity[i]);
    assert.equal(limit,Math.floor(Math.min(body.seed,before)*s.budget/1e6));
    assert.ok(t.n>0&&t.n<=(t.p==='DCE.pp'?5:1));
    assert.equal(t.used,t.risk*t.n+(t.n-1)*t.tick*2);
    assert.equal(t.funded,t.reserve*t.n+(t.n-1)*t.tick*2);
    assert.ok(t.used<=limit&&t.funded<=before);
    assert.equal(t.date,body.days[t.i]);
    assert.equal(minute(t.start),t.date);
    assert.ok(t.start%1440>t.cut&&t.start<=t.end);
    assert.equal(t.trace.length,t.marks.length);
    assert.equal(t.trace.at(-1)[4],t.end);
    assert.equal(t.net,sum(t.marks));
    assert.equal(t.gross-t.net,sum(t.cost));
    assert.equal(t.delays.length,3);
    if(t.k in body.late){
     assert.equal(t.cut,810);
     assert.equal(t.start%1440,825);
     assert.ok(t.used<=(body.late[t.k][2]?250000:150000));
     if(!body.late[t.k][2])assert.equal(t.marks.length,1);
    }
    for(const [j,v] of t.marks.entries()){
     assert.ok(!exposures.has(i+j));
     exposures.add(i+j);
     daily[i+j]+=v;
     const [lo,min,hi,max,last]=t.trace[j];
     assert.ok(lo>=t.start&&hi>=t.start&&lo<=last&&hi<=last&&min<=max&&last<=t.end);
     totals.marks++;
    }
    return t;
   });
   assert.deepEqual(daily,z.journal);
   assert.equal(sum(daily),m.net);
   assert.equal(tickets.length,m.trades);
   assert.equal(sum(tickets.map(t=>t.n)),m.lots);
   assert.equal(sum(tickets.map(t=>t.gross)),m.gross);
   assert.equal(sum(tickets.map(t=>t.cost[0]+t.cost[1])),m.fee);
   assert.equal(sum(tickets.map(t=>t.cost[2]+t.cost[3])),m.slip);
   assert.equal(exposures.size,m.active_dates);
   assert.equal(z.rejected.length+m.trades,m.signals);
   let high=body.seed,dd=0,rate=0;
   for(const v of equity){high=Math.max(high,v);dd=Math.max(dd,high-v);rate=Math.max(rate,(high-v)/high)}
   assert.equal(dd,m.dd);
   assert.ok(Math.abs(rate*100-m.dd_pct)<0.000001);
   assert.equal(Object.keys(z.scenarios).length,20);
   assert.equal(z.scenarios[c].net,m.net);
   for(const [year,stats] of Object.entries(z.annual)){
    const sub=tickets.filter(t=>t.date.startsWith(year));
    assert.equal(stats.trades,sub.length);
    assert.equal(stats.net,sum(sub.map(t=>t.net)));
    assert.equal(stats.hog,sum(sub.filter(t=>t.p==='DCE.lh').map(t=>t.net)));
    assert.equal(stats.late,sum(sub.filter(t=>t.k in body.late).map(t=>t.net)));
   }
   for(const [q,r] of Object.entries(z.market)){
    const sub=tickets.filter(t=>t.p===q);
    assert.equal(sub.length,r.trades);
    assert.equal(sum(sub.map(t=>t.net)),r.net);
   }
   totals.signalDays+=daily.length;
   totals.executions+=tickets.length;
   totals.rejected+=z.rejected.length;
   byMarket[p]=(byMarket[p]||0)+tickets.length;
  }
 }
 assert.equal(used.size,body.tickets.length);
 totals.tickets+=used.size;
 for(const [key,periods] of Object.entries(body.pairs)){
  const [i,j]=key.split('>');
  for(const [time,v] of Object.entries(periods)){
   const x=body.accounts[i].periods[time],y=body.accounts[j].periods[time];
   assert.equal(y.m.net-x.m.net,v.delta);
   assert.equal(v.extra-v.lost+v.repriced,v.delta);
   totals.pairs++;
  }
 }
}
assert.equal(totals.accounts,46);
assert.equal(totals.rolls,152);
assert.equal(totals.views,184);
assert.equal(totals.pairs,296);
assert.equal(totals.executions,25710);
console.log(JSON.stringify({totals,byMarket}));
