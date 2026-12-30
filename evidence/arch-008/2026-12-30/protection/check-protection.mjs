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
  for(const yr of [2021,2023,2025])for(const cost of ['base','stress']){
   const z=data.original.filter(v=>v.restart===yr&&v.cost===cost);
   assert.equal(z.length,5);
   const a=ref.accounts.original.baseline[yr][cost];
   for(const k of ['net','trades','lots'])assert.equal(sum(z.map(v=>v[k])),a[k]);
   if(yr===2021&&cost==='stress'){
    for(const [code,n,amount] of [['DCE.lh',17,12455720],['DCE.y',24,695000]]){
     const o=z.find(r=>r.product===code);assert.deepEqual([o.trades,o.lots,o.net],[n,n,amount]);
    }
   }
  }
 }else{
  for(const v of data.deliveries){
   assert.equal(v.contracts,v.positive+v.negative+v.unchanged);
   assert.equal(v.net,ref.accounts[v.after].baseline[v.restart][v.cost].net-(v.before?ref.accounts[v.before].baseline[v.restart][v.cost].net:0));
   assert.equal(v.less_best,v.net-v.largest_gain);
   assert.equal(v.less_worst,v.net-v.largest_loss);
   assert.equal(v.paths,v.contracts);
   assert.ok(v.positive_paths<=v.paths);
   if(v.kind!=='account'){
     const month=data.slices.filter(m=>m.kind===v.kind&&m.rule===v.rule&&m.restart===v.restart&&m.cost===v.cost);
     assert.equal(month.length,3);
     assert.equal(sum(month.map(m=>m.change)),v.net);
     assert.equal(sum(month.map(m=>m.months)),12*(2027-v.restart));
     for(const r of month){
       assert.equal(r.months,r.improved+r.same+r.worse);
       assert.equal(r.net-r.prior_net,r.change);
     }
   }
  }
  counts.deliveries=(counts.deliveries||0)+data.deliveries.length;
  counts.months=(counts.months||0)+data.slices.length;
  assert.equal(Object.keys(data.nomination).length,p==='CZCE.CF'?24:p==='SHFE.cu'?14:13);
 }
 if(p==='SHFE.cu'){
   assert.equal(data.friday.length,96);assert.equal(data.seams.length,182);
   for(const v of data.friday){
    assert.equal(v.hold_minus_friday,v.to_night+v.first_hour+v.late_night+v.remaining);
    assert.equal(v.hold_minus_friday,v.c05_net-v.f_net);
    assert.equal(v.to_night,v.n21_net-v.f_net);
    assert.equal(v.first_hour,v.n22_net-v.n21_net);
    assert.equal(v.late_night,v.n00_net-v.n22_net);
    assert.equal(v.to_night,v.tail_gross+v.open_gap_gross+v.after_open_gross-v.first_cost_delta);
   }
   for(const z of data.copper){
    assert.equal(z.delta,z.same_entries+z.queue);
    assert.equal(z.net,z.low_net+z.mid_net+z.high_net);
    assert.equal(z.net,z.long_net+z.short_net);
   }
   for(const v of data.waits){
    const z=data.minute_years.filter(o=>o.cost===v.cost&&o.account===v.account&&o.restart===v.restart&&o.lag===v.lag);
    assert.equal(v.net,sum(z.map(r=>r.net)));
    assert.equal(v.extra_close_tick,sum(z.map(r=>r.extra_close_tick)));
    assert.equal(v.trades,sum(z.map(r=>r.trades)));
    assert.equal(v.worst_year,Math.min(...z.map(r=>r.net)));
    assert.equal(v.prior_net,ref.accounts[v.account].baseline[v.restart][v.cost].net);
    if(!v.lag)assert.equal(v.net,v.prior_net);
   }
   counts.delay=data.waits.length;
   counts.delay_years=data.minute_years.length;
 }

 for(const a of data.winners){
  const m=ref.accounts[a.account].baseline[a.restart][a.cost];
  assert.deepEqual([a.net,a.trades,a.ex1,a.ex3],[m.net,m.trades,m.ex1,m.ex3]);
  assert.ok(a.ex1>=a.ex2&&a.ex2>=a.ex3&&a.ex3>=a.extra_ex3);
 }
 if(p==='SHFE.cu'||p==='pool'){
   for(const a of data.limit){
     const given=(v)=>v.cost===a.cost&&v.restart===a.restart&&v.account===a.account;
     const years=data.adverse.filter(given);
     const base=data.waits.filter(given);
     assert.equal(a.worst_fixed,Math.min(...base.map(x=>x.net)));
     assert.equal(a.net,sum(years.map(x=>x.net)));
     assert.equal(a.all_sides_tick,sum(years.map(x=>x.all_sides_tick)));
     assert.ok(a.net<=a.worst_fixed && a.worst_fixed<=a.prior_net);
     assert.ok(!a.lost&&!a.released);
     const t=data.finalists[a.restart][a.cost];
     assert.equal(t.net,ref.accounts.FN21.baseline[a.restart][a.cost].net-ref.accounts.FN22.baseline[a.restart][a.cost].net);
     assert.equal(t.net,sum(Object.values(t.changes).map(x=>x.early-x.late)));
     assert.equal(t.net,sum(Object.values(t.by_year)));
     assert.equal(t.matched+t.queue,t.net);
     assert.equal(t.shared,t.better+t.worse+t.tied);
   }
   assert.equal(data.limit.length,18);
   assert.equal(data.adverse.length,72);
 }

 for(const r of data.erosion){
  assert.equal(r.net,r.gross-r.fee-r.slip);
  assert.equal(r.one_more_per_side,r.net-r.adverse_per_round);
  if(r.period==='all')assert.equal(r.one_more_per_side,ref.accounts[r.account].baseline[r.restart][r.cost].extra_tick_fixed);
 }

 const yearly=data.years;
 if(p==='pool'){
    assert.equal(Object.keys(data.nomination).length,51);
    assert.equal(data.funnel.length,612);
    assert.deepEqual(data.summary.selected,['CW1','FN21','FN22']);
    assert.deepEqual(data.placement.passed,[]);
 }else{
    assert.equal(yearly.length,Object.keys(data.records).length*26);
    counts.year_checks=(counts.year_checks||0)+yearly.length;
    for (const r of yearly){
     const m=ref.accounts[r.account].baseline['2021'][r.cost];
     if(r.period==='only'){
       assert.equal(r.net,m.annual[r.year]);
       assert.equal(r.trades,m.counts[r.year]);
     }else if(r.period==='all')assert.equal(r.net,m.net);
     assert.equal(r.gross-r.fee-r.slip,r.net);
    }
    for(const [code,periods] of Object.entries(data.pairs)){
      for(const [y,scenarios] of Object.entries(periods)){
       for(const [c,pairs] of Object.entries(scenarios)){
        for(const [kind,d] of Object.entries(pairs)){
         const v=d.windows,g=d.partition;
         assert.equal(d.rule,code);
         assert.equal(ref.accounts[d.before].baseline[y][c].net,d.prior_net);
         assert.equal(ref.accounts[d.after].baseline[y][c].net,d.net);
         assert.equal(d.delta,d.net-d.prior_net);
         assert.equal(d.delta,d.exit_or_new_net+d.rescheduled);
         assert.equal(d.delta,sum(Object.values(d.annual)));
         assert.equal(d.delta,sum(d.effects.map(x=>x.delta)));
         for(const r of d.effects)assert.equal(r.after-r.before,r.delta);
         assert.equal(d.delta_dd,d.dd-d.prior_dd);
         assert.equal(v.better+v.worse+v.tied,v.count);
         if(['failure','pp_exit','c05','friday','baseline','add_friday'].includes(kind))assert.equal(d.delta,d.same_entries+d.queue);
         const days=data.days,lo=days.findIndex(x=>x.startsWith(y));
         assert.equal(v.count,days.length-lo-251);
         assert.equal(g.summary.length,Math.floor((days.length-lo)/252));
         assert.equal(g.summary.offsets,1+(days.length-lo)%252);
         assert.equal(g.early[0].first,days[lo]);assert.equal(g.late.at(-1).last,days.at(-1));
         for(const part of [g.early,g.late]){
           assert.equal(part.length,g.summary.length);
           let last=null;
           for(const w of part){
             const i=days.indexOf(w.first);
             assert.equal(days[i+251],w.last);
             if(last!==null)assert.equal(i,last+252);
             last=i;
             assert.equal(w.after-w.before,w.delta);
             assert.equal(w.after_dd-w.before_dd,w.delta_dd);
           }
         }
         counts.pairs=(counts.pairs||0)+1;
        }
       }
      }
    }
 }
 counts.pages++;
 const {records,days,tickets}=data;
 assert.equal(days.length,1446);
 assert.equal(days[0],'2021-01-04');
 assert.equal(days.at(-1),'2026-12-21');
 assert.equal(Object.keys(records).length,p==='pool'?1:p==='SHFE.cu'?16:p==='CZCE.CF'?49:27);
 if(p!=='pool')counts.rolls+=data.venues[p].rolls.length;
 counts.tickets+=tickets.length;
 const used=new Set();
 for(const [key,a] of Object.entries(records)){
   counts.accounts++;
   const raw=ref.accounts[key];
   assert.ok(raw);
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

         if(ref.accounts[t.k]?.kind==='hypothesis' && p!=='pool'){
           assert.equal(t.cut,600);assert.equal(t.start%1440,630);
           let f=cost==='stress'?2:1;
           assert.ok(t.used<=(p==='DCE.pp'?150000:500000));
           if(p==='SHFE.cu'){
             assert.ok(t.marks.length<=13);
             const log=data.protections[t.k+'.'+t.i];
             assert.ok(log);
             for(const [time,kind,prev,next] of log.updates){
               assert.ok(next>prev && time>t.start && time<=t.end);
               if(kind==='quarter')assert.ok(time%15===0);
             }
             assert.equal(t.cost[2],f*5000);
             assert.equal(t.cost[3],f*5000);
           }else{
             const cotton=p==='CZCE.CF';
             assert.equal(t.side,cotton?-1:1);
             assert.ok(t.marks.length-1<=(cotton?20:4));
             const tick=cotton?2500:500, tariff=cotton?430:100;
             assert.deepEqual(t.cost,[tariff*f,tariff*f,tick*f,tick*f]);
           }
         }

         if(key==='audit-F'&&t.why==='calendar'){
          assert.equal(t.end%1440,885);
          assert.equal(new Date(60000*t.end).getUTCDay(),5);
         }
         for(const [time,profit,room,jump,yes] of t.review){
           assert.equal(time%1440,870);
           assert.ok(t.start<time&&time<=t.end&&Number.isSafeInteger(profit));
           if(t.k==='CA'){
             assert.ok(room==='shield'||room==='');
             assert.equal(jump,undefined);
             if(room)assert.ok(t.end<=time+15);
             continue;
           }
           assert.fail('Unexpected review '+t.k);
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
       const bounds=b.intraday;
       let realized=0,ceiling=0,floor=0,range=0,num=0;
       const sample=x=>{ceiling=Math.max(ceiling,x);floor=Math.max(floor,ceiling-x)};
       for(const [id] of b.orders){
         const t=tickets[id],initial=realized-t.cost[0]-t.cost[2];
         sample(initial);
         for(const [j,[lt,low,ht,high]] of t.trace.entries()){
           // If high is recorded first, the full move to the low is known.
           floor=Math.max(floor,ceiling-(initial+low),ht<=lt?high-low:0);
           range=Math.max(range,high-low);
           ceiling=Math.max(ceiling,initial+high);
           realized+=t.marks[j];num++;
           sample(realized);
         }
       }
       assert.deepEqual([bounds.day_close,bounds.net,bounds.sessions,bounds.lower,bounds.upper],[dd,m.net,num,floor,Math.max(floor,range)]);
       assert.ok(dd<=floor);
       counts.bounds=(counts.bounds||0)+1;
       if(bounds.lower<bounds.upper)counts.intervals=(counts.intervals||0)+1;

       for(const r of b.annual){
         const annual=sum(net.filter((n,i)=>days[i].startsWith(r.year)));
         assert.equal(annual,r.net);assert.equal(m.annual[r.year],annual);
         assert.equal(r.gross-r.slip-r.fee,annual);
         assert.equal(m.counts[r.year],r.count);
         dates.add(r.year);
       }
       if(a.attribution){
         const q=a.attribution[y][cost];
         assert.equal(q.net,m.net);
         assert.equal(q.switch_net,q.pre_switch_net+q.switch_open);
         assert.equal(q.intraday_gross+q.gap_net-q.cost,m.net);
         assert.equal(q.missed.attempts,m.trades);
         assert.equal(q.extra_adverse,m.net+q.unfavorable);

         assert.equal(sum(Object.values(q.duration.buckets).map(u=>u.count)),m.trades);
         assert.equal(sum(Object.values(q.duration.buckets).map(u=>u.net)),m.net);
       }
       if(a.kind==='hypothesis'&&y==='2021'){
         const rows=data.funnel.filter(r=>r.account===key&&r.cost===cost);
         assert.equal(rows.length,6);
         for(const row of rows){
           assert.equal(row.net,m.annual[row.year]);
           assert.equal(row.raw,row.cooldown+row.veto+row.submitted);
           assert.equal(row.trades,m.counts[row.year]);
           assert.equal(row.trades+row.held+row.band+row.budget+row.empty+row.competing+row.joint+row.capital,row.submitted);
         }
       }
     }
   }
 }
 assert.equal(used.size,tickets.length);
}
assert.deepEqual([counts.pages,counts.accounts,counts.views,counts.rolls,counts.scenarios,counts.year_checks,counts.pairs,dates.size],
 [4,93,558,106,5580,2392,624,6]);
assert.equal(counts.executions,text('orders.csv').trim().split('\n').length-1);
assert.deepEqual([counts.deliveries,counts.months,counts.delay,counts.delay_years],[1176,1872,102,408]);
console.log(JSON.stringify(counts));
