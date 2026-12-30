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

 const extra=JSON.parse(html.split('<script type="application/json" id="timing">')[1].split('</script>')[0]);
 if(p==='pool')assert.deepEqual(extra,{});
 else {
   for(const v of extra.delivery){
     assert.equal(v.contracts,v.positive+v.negative+v.unchanged);
     assert.equal(v.net,ref.accounts[v.after].baseline[v.restart][v.cost].net-(v.before?ref.accounts[v.before].baseline[v.restart][v.cost].net:0));
     assert.equal(v.less_best,v.net-v.largest_gain);
     assert.equal(v.less_worst,v.net-v.largest_loss);
     if(v.kind==='difference'){
       const month=extra.months.filter(m=>m.rule===v.rule&&m.restart===v.restart&&m.cost===v.cost);
       assert.equal(month.length,3);
       assert.equal(sum(month.map(m=>m.change)),v.net);
       assert.equal(sum(month.map(m=>m.months)),12*(2027-v.restart));
       for(const r of month){
         assert.equal(r.months,r.improved+r.same+r.worse);
         assert.equal(r.net-r.prior_net,r.change);
       }
     }
   }
   for(const u of [...extra.cross,...extra.moves]){
     assert.equal(u.delta,u.friday_net-u.c05_net);
     assert.equal(u.delta,u.friday_tail+u.next_open+u.later_move+u.friction+u.extra_net+u.removed_net);
   }
   for(const g of extra.cross){
     const rows=extra.moves.filter(u=>u.cost===g.cost&&u.restart===g.restart&&(g.level==='all'||g.level===u.level)&&(g.expansion==='all'||g.expansion===u.expansion));
     assert.equal(rows.length,g.signals);
     assert.equal(sum(rows.map(u=>u.delta)),g.delta);
   }
   for(const f of ['cross','moves','months','delivery'])counts[f]=(counts[f]||0)+extra[f].length;
 }
 const yearly=data.years;
 if(p==='pool'){
    assert.equal(Object.keys(data.nomination).length,40);
    assert.equal(data.funnel.length,480);
    assert.deepEqual(data.summary.selected,['PL2']);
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
    if(p==='SHFE.cu'){
      for(const [y,years] of Object.entries(data.states)){
        for(const c of ['base','stress']){
          const states=years[c];
          for(const field of ['low mid high','contract normal expand']){
            const groups=field.split(' ').map(k=>states[k]);
            for(const f of ['proposals','delta','same_entry','released_net','lost_net'])assert.equal(sum(groups.map(g=>g[f])),states.all[f]);
            assert.equal(states.all.c05.net,ref.accounts.C05.baseline[y][c].net);
            assert.equal(states.all.friday.net,ref.accounts['audit-F'].baseline[y][c].net);
          }
        }
      }
    }else{
      assert.equal(Object.keys(data.nomination).length,p==='CZCE.CF'?32:8);
      for(const row of data.families) {
        assert.equal(row.gross-row.fee-row.slip,row.net);
        if(row.delta!=null)assert.equal(row.delta,row.new_net+row.old_impact);
      }
    }
    if(p==='DCE.pp'){
      for(const row of data.pp){
        if(row.method==='unit')assert.equal(ref.accounts[row.account].baseline[row.restart][row.cost].net,row.net);
        if(row.restart===2021){
          const lots=data.legs.filter(v=>v.account===row.account&&v.method===row.method&&v.cost===row.cost);
          assert.equal(lots.length,row.lots);
          assert.equal(new Set(lots.map(t=>t.date)).size,row.trades);
          assert.equal(sum(lots.map(v=>v.net)),row.net);
          for(const t of lots){
            assert.ok(t.quantity===1||t.quantity===2);
            assert.ok(t.lot<=t.quantity&&t.order_risk<=t.order_cap&&t.order_cap<=150000);
            assert.equal(t.net,t.gross-t.fee_in-t.fee_out-t.slip_in-t.slip_out);
          }
          counts.pp_lots=(counts.pp_lots||0)+lots.length;
        }
      }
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
         if(['exit','exit_if_veto'].includes(kind))assert.equal(d.delta,d.same_entries+d.queue);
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
 assert.equal(Object.keys(records).length,p==='pool'?1:p==='SHFE.cu'?14:p==='CZCE.CF'?65:17);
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

         if(/^(CS[1-8]V?X?|PL[1-8])$/.test(t.k)){
           const cotton=t.k.startsWith('CS');
           assert.equal(t.cut,600);assert.equal(t.start%1440,630);
           assert.equal(t.side,cotton?-1:1);
           assert.ok(t.marks.length-1<=(cotton?20:Number(t.k.slice(2))%2?4:8));
           assert.ok(t.used<=(cotton?500000:150000));
           const tick=cotton?2500:500;
           const tariff=cotton?430:100;
           const f=cost==='stress'?2:1;
           assert.deepEqual(t.cost,[tariff*f,tariff*f,tick*f,tick*f]);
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
 [4,97,582,106,5820,2496,522,6]);
assert.equal(counts.pp_lots,text('pp-fills.csv').trim().split('\n').length-1);
assert.equal(counts.executions,text('orders.csv').trim().split('\n').length-1);
assert.deepEqual([counts.delivery,counts.moves,counts.cross,counts.months],[822,236,96,738]);
console.log(JSON.stringify(counts));
