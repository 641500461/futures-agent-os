// Rebuild daily cash and headline outcomes from the standalone, offline HTML payloads.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';

const text=n=>readFileSync(new URL(n,import.meta.url),'utf8');
const read=n=>JSON.parse(text(n));
const sum=a=>a.reduce((m,n)=>m+n,0);
const daysAt=t=>new Date(60000*t).toISOString().slice(0,10);
const ref=read('overview-result.json');
const counts={pages:0,accounts:0,views:0,tickets:0,executions:0,marks:0,unfilled:0,scenarios:0,rolls:0};
const dates=new Set();
for(const p of ['pool','CZCE.CF','SHFE.cu','DCE.pp']){
 const file=p==='pool'?'portfolio-result.json':'products/'+p+'-result.json';
 const html=text(p==='pool'?'compare.html':'products/'+p+'-report.html');
 const body=read(file);
 const data=JSON.parse(html.split('<script type="application/json" id="payload">')[1].split('</script>')[0]);
 assert.deepEqual(data,body);
 assert.equal(data.page,p);
 assert.equal(data.decision,'pure_script');
 assert.equal(data.promotion_eligible,false);
 assert.ok(!/<script\s+src=|<link\s+rel=|https?:\/\//.test(html));
 if(p==='pool'){
   const years=data.year_checks, csv=text('year-checks.csv').replace(/^\uFEFF/,'').trim().split(/\r?\n/);
   const columns=csv.shift().split(',');
   assert.equal(csv.length,1196);
   assert.equal(Object.keys(years).length,46);
   const seen=new Set();
   for(const row of csv){
     const cells=row.split(',');
     const source=Object.fromEntries(columns.map((f,i)=>[f,cells[i]]));
     const {account,anchor,cost,period,year}=source;
     const block=years[account],z=block[cost][period][year||'full'],u=years[anchor][cost][period][year||'full'];
     assert.equal(block.anchor,anchor);
     for(const field of ['net','dd','trades','nights','ex3','exposed_sessions'])assert.equal(Number(source[field]),z[field]);
     for(const field of ['net','dd','nights'])assert.equal(z[field]-u[field],Number(source['delta_'+field]));
     seen.add([account,cost,period,year].join('/'));
   }
   assert.equal(seen.size,1196);
   counts.year_checks=seen.size;
 }
 counts.pages++;
 const {records,days,tickets}=data;
 assert.equal(days.length,1446);
 assert.equal(days[0],'2021-01-04');
 assert.equal(days.at(-1),'2026-12-21');
 assert.equal(Object.keys(records).length,p==='pool'?1:p==='SHFE.cu'?13:9);
 if(p!=='pool')counts.rolls+=data.venues[p].rolls.length;
 counts.tickets+=tickets.length;
 const used=new Set();
 for(const [key,a] of Object.entries(records)){
   counts.accounts++;
   const raw=ref.accounts[key]||data.diagnostic[key];
   if(a.kind==='calendar'){
      assert.equal(a.product,'SHFE.cu');assert.ok(!a.qualified&&!a.screened);
      assert.ok(!ref.accounts[key]&&['audit-H','audit-F','audit-B'].includes(key));
      for(const y in a.baseline)for(const c in a.baseline[y]){
        const info=data.closures[y][c][key.at(-1)],m=a.baseline[y][c];
        for(const name of ['net','trades','dd','ex3'])assert.equal(m[name],info[name]);
        assert.equal(a.rolling[y][c].positive,data.calendar_summary[key.at(-1)].starts[y][c].positive);
      }
   }
   for(const f in raw)assert.deepEqual(a[f],raw[f]);
   for(const [y,entry] of Object.entries(a.periods)){
     assert.equal(Object.keys(a.scenarios[y]).length,20);
     for(const z of Object.values(a.scenarios[y])){
       assert.equal(z.net,z.gross-z.fee-z.slip-z.penalty);
       counts.scenarios++;
     }
     for(const [cost,b] of Object.entries(entry)){
       counts.views++;
       const m=a.baseline[y][cost],profits=[],net=days.map(()=>0);
       let fee=0,slip=0,gross=0,hs=0,hsNet=0,lots=0,prior=-1,cash=100000000;
       for(const [id,before,cap] of b.orders){
         const t=tickets[id];
         used.add(id);
         assert.equal(before,cash);
         assert.ok(t.i>prior && t.date.slice(0,4)>=y && days[t.i]===t.date);
         if(p!=='pool'){assert.equal(t.p,p);assert.equal(t.n,1);}
         if(t.p==='DCE.lh'){hs++;hsNet+=t.net;}
         if(t.n>1)assert.ok(p==='pool'&&t.p==='DCE.pp');
         assert.ok(t.start<=t.end && t.used<=cap && t.funded<=cash);
         assert.equal(daysAt(t.start),t.date);
         assert.ok(t.start%1440>t.cut);
         assert.equal(t.trace.length,t.marks.length);
         assert.equal(t.trace.at(-1)[4],t.end);
         assert.equal(sum(t.marks),t.net);
         assert.equal(t.gross-sum(t.cost),t.net);
         assert.equal(t.delays.length,3);
         assert.equal(t.carry.length,t.marks.length-1);
         if(/^CF\d/.test(key)){
           assert.equal(t.carry.length,0);
           assert.ok(t.cut===645||t.cut===690);
           assert.equal(t.start%1440,t.cut===645?660:825);
         }
         if(/^PP\d/.test(key))assert.equal(t.side,1);
         if(/^CU\d/.test(key))assert.equal(t.cut,600);
         for(const [time,profit,room,jump,yes] of t.review){
           assert.equal(time%1440,870);
           assert.ok(t.start<time&&time<=t.end&&Number.isSafeInteger(profit));
           if(t.k==='CA'){
             assert.ok(room==='shield'||room==='');
             assert.equal(jump,undefined);
             if(room)assert.ok(t.end<=time+15);
             continue;
           }
           assert.ok(['CU4','CU5','CU7'].includes(t.k)&&room>=0&&jump>=0);
           if(yes)assert.ok(t.end<=time+15);
         }
         for(const [j,mark] of t.marks.entries()){
           const [lt,lo,ht,hi,end]=t.trace[j];
           assert.ok(lt>=t.start&&ht>=t.start&&lo<=hi&&lt<=end&&ht<=end&&end<=t.end);
           net[t.i+j]+=mark;
           counts.marks++;
         }
         prior=t.i+t.marks.length-1;
         assert.equal(days[prior].slice(0,4),t.date.slice(0,4));
         cash+=t.net;lots+=t.n;
         fee+=t.cost[0]+t.cost[1];slip+=t.cost[2]+t.cost[3];gross+=t.gross;
         profits.push(t.net);
         counts.executions++;
       }
       if(p==='pool'){
         assert.equal(hs,m.hs.count);assert.equal(hsNet,m.hs.net);assert.ok(m.hs.identical);
       }
       assert.equal(profits.length,m.trades);
       assert.equal(lots,m.lots);
       assert.equal(fee,m.fee);assert.equal(slip,m.slip);assert.equal(gross,m.gross);
       assert.equal(sum(net),m.net);assert.equal(sum(profits),m.net);
       const winners=profits.filter(x=>x>0).sort((u,v)=>v-u);
       assert.equal(winners.length,m.wins);
       assert.equal(m.net-sum(winners.slice(0,3)),m.ex3);
       assert.equal(m.net-sum(winners.slice(0,1)),m.ex1);
       const losses=-sum(profits.filter(x=>x<0));
       if(losses)assert.ok(Math.abs(sum(winners)/losses-m.factor)<=0.000000501);
       else assert.equal(m.factor,null);
       const sparse=net.map((n,i)=>[i,n]).filter(v=>v[1]!==0);
       assert.deepEqual(b.net,sparse);
       assert.equal(b.orders.length+b.rejected.length,m.flow.signals||0);
       counts.unfilled+=b.rejected.length;
       let high=0,dd=0,value=0;
       for(const n of net){value+=n;high=Math.max(high,value);dd=Math.max(dd,high-value);}
       assert.equal(dd,m.dd);
       for(const r of b.annual){
         const annual=sum(net.filter((n,i)=>days[i].startsWith(r.year)));
         assert.equal(annual,r.net);assert.equal(m.annual[r.year],annual);
         assert.equal(r.gross-r.slip-r.fee,annual);
         assert.equal(m.counts[r.year],r.count);
         dates.add(r.year);
       }
       if(p!=='pool'){
         const q=a.attribution[y][cost];
         assert.equal(q.net,m.net);
         assert.equal(q.switch_net,q.pre_switch_net+q.switch_open);
         assert.equal(q.intraday_gross+q.gap_net-q.cost,m.net);
         assert.equal(q.missed.attempts,m.trades);
         assert.equal(q.double_adverse,m.net+q.unfavorable);
         if(a.kind==='new'){
           const z=data.comparison[key][y][cost];
           assert.equal(z.before.net,ref.accounts[z.ref].baseline[y][cost].net);
           assert.equal(z.after.net-z.before.net,z.delta);
           assert.equal(sum(Object.values(z.increment)),z.delta);
           assert.equal(sum(z.effect.changes.map(v=>v.delta)),z.delta);
           for(const v of z.effect.changes)assert.equal(v.delta,v.after-v.before);
           if(p==='SHFE.cu'){
             assert.equal(z.after.net,m.net);
             const d=data.copper[cost].fixed[key];
             if(y==='2021')assert.equal(d.delta+d.reentry,z.delta);
           }
         }
       }
     }
   }
 }
 assert.equal(used.size,tickets.length);
}
assert.equal(counts.pages,4);
assert.equal(counts.accounts,32);
assert.equal(counts.views,192);
assert.equal(counts.rolls,106);
assert.equal(counts.scenarios,1920);
assert.equal(dates.size,6);
console.log(JSON.stringify(counts));
