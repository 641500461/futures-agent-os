// No network, account, or host browser dependencies. Exercise the generated reports as local documents.
import {strict as assert} from "node:assert";
import {readFileSync,existsSync} from "node:fs";
import {fileURLToPath} from "node:url";
import path from "node:path";
import vm from "node:vm";

const root=path.dirname(fileURLToPath(import.meta.url));
const preview=process.argv.includes("--preview");
const dir=preview?path.resolve(root,"../../../../.runtime/arch008-20261227-focus/preview"):root;
const read=name=>readFileSync(path.join(dir,name),"utf8");
const currency=n=>(n/100).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2});
let views=0,positions=0,clocks=0,linked=0;
for(const p of [null,"DCE.lh","DCE.pp","SHFE.cu"]){
 const name=p?"products/"+p+"-report.html":"report.html";
 const html=read(name);
 assert(!/https?:\/\/|\bfetch\(|src=|XMLHttpRequest|@@/.test(html));
 assert(Buffer.byteLength(html)<1000000);
 const parts=html.split('<script type="application/json" id="payload">');
 const [json,body]=parts[1].split("</script>\n<script>");
 const d=JSON.parse(json);
 assert.equal(p,d.symbol);
 assert.equal(d.promotion,false);
 if(p)assert.equal(json,read("products/"+p+"-result.json").trim());
 const nodes={},listeners={};
 function discover(content){
   for(const [,tag,id] of content.matchAll(/<(\w+)[^>]*?\bid="([^"]+)"/g)){
     nodes[id]={id,tag,html:"",clientWidth:720,disabled:false,events:{},
       set innerHTML(s){
         assert(!/\b(?:undefined|NaN|Infinity)\b/.test(s),id);
         this.html=s;
         if(/id=|href=/.test(s))discover(s);
       },
       get innerHTML(){return this.html},
       getBoundingClientRect(){return {left:0}},
       addEventListener(k,cb){this.events[k]=cb}
     };
   }
   for(const [,id,options] of content.matchAll(/<select id="([^"]+)">([\s\S]*?)<\/select>/g)){
     nodes[id].value=options.match(/<option value="([^"]+)" selected>/)?.[1]??options.match(/<option value="([^"]+)"/)?.[1]??"";
   }
   if(!preview)for(const [,link] of content.matchAll(/href="([^"]+)"/g)){
     const target=path.resolve(root,path.dirname(name),link);
     assert(target.startsWith(root+path.sep)&&existsSync(target),target);linked++;
   }
 }
 discover(parts[0]);nodes.payload={textContent:json};
 const document={getElementById:id=>nodes[id]||null};
 const window={addEventListener(k,fn){listeners[k]=fn}};
 const ctx=vm.createContext({document,window,requestAnimationFrame:fn=>fn(),cancelAnimationFrame:()=>{}});
 vm.runInContext(body.split("</script>")[0],ctx,{timeout:5000});
 const change=(id,v)=>{nodes[id].value=String(v);nodes[id].events.change()};
 if(p){
   assert.equal(d.dates.length,1446);
   assert.equal(Object.keys(d.accounts).length,43);
   for(const [tag,q] of Object.entries(d.accounts)){
     const walk=tag==="walk";
     nodes.key.value=q.key;
     for(const period of walk?["metrics"]:["metrics","recent"])for(const c of ["base","stress"]){
       nodes.period.value=period==="metrics"?"2021":"2023";
       nodes.tier.value=String(q.tier);
       change("cost",c);
       const m=q[period][c];
       views++;
       if(!walk){
          const changes=d.differences[q.key+"-"+c];
          assert.equal(changes.length,5);
          for(const [i,r] of changes.entries()){
            const lo=d.accounts[q.key+"-"+d.tiers[i]].metrics[c];
            const hi=d.accounts[q.key+"-"+d.tiers[i+1]].metrics[c];
            assert.equal(r[4],hi.net-lo.net);
            assert.equal(r[5]+r[6],r[4]);
            assert.equal(r[8],hi.dd-lo.dd);
            assert(nodes.funding.innerHTML.includes(currency(r[4])));
          }
       }
       assert.equal(nodes.tier.disabled,walk);
       assert.equal(nodes.period.disabled,walk);
       assert(nodes.activeRule.innerHTML.includes(currency(m.net)),tag);
       assert.equal(m.gross-m.slip-m.fee,m.net);
       assert.equal(m.trades,m.fills.length);
       assert.equal(Object.values(m.annual).reduce((a,b)=>a+b,0),m.net);
       assert(nodes.equity.innerHTML.includes("<svg"));
       nodes.equity.onpointermove({clientX:120});
       nodes.equity.onpointerleave();
       let equity=d.initial;
       if(!m.fills.length)assert(!nodes.trade.innerHTML);
       for(const [i,[j,cap]] of m.fills.entries()){
         const entry=d.ledger[j],fees=entry.costs[c];
         assert(cap>=entry.risk&&entry.reserve<=equity);
         const value=entry.trace.at(-1).at(-1)-fees.reduce((a,b)=>a+b,0);
         change("receipt",i);
         const text=nodes.trade.innerHTML;
         assert(text.includes(currency(value))&&text.includes(currency(equity))&&text.includes(entry.contract));
         assert.equal(text.match(/<tr\b/g).length,entry.trace.length+1);
         assert.equal(nodes.prev.disabled,i===0);
         assert.equal(nodes.next.disabled,i===m.fills.length-1);
         equity+=value;
         assert(text.includes(currency(equity)));
         positions++;
       }
       assert.equal(equity-d.initial,m.net);
       if(m.fills.length>1){nodes.prev.onclick();nodes.next.onclick();assert(nodes.next.disabled)}
     }
   }
 }else{
   for(const mode of ["stress","base"]){
     change("cost",mode);change("sharedCost",mode);
     for(const scope of ["full","recent","walk","anchor"]){
       change("scope",scope);
       assert.equal(nodes.overview.innerHTML.match(/<tr\b/g).length,4);
       for(const q of d.board){
         const tag=scope==="anchor"?q.anchor:scope==="walk"?"walk":q.focus;
         assert(nodes.overview.innerHTML.includes(currency(q.accounts[tag][scope==="recent"?"recent":"metrics"][mode].net)));
       }
     }
     for(const id of Object.keys(d.shared.ranges)){
       change("policy",id);
       assert(nodes.joint.innerHTML.includes(currency(d.shared.ranges[id][mode][0])));
     }
   }
 }
 if(d.minute){
   for(const [tier,g] of Object.entries(d.minute))for(const [c,row] of Object.entries(g)){
      change("clockTier",tier);change("clockCost",c);
      for(const [i,r] of row.points.entries()){
        change("minute",i);
        assert(nodes.clockGraphHint.innerHTML.includes(currency(r.net)));
        assert(nodes.clockImpact.innerHTML.includes(currency(r.effects.delta)));
        assert.equal(nodes.clockImpact.innerHTML.match(/<tr\b/g).length,17);
        clocks++;
      }
      nodes.clockGraph.onclick({clientX:0});
      assert.equal(nodes.minute.value,"0");
   }
 }
 for(const width of [268,960]){
   for(const id of ["clockGraph","equity"])if(nodes[id])nodes[id].clientWidth=width;
   listeners.resize();
 }
}
assert.equal(views,510);assert.equal(clocks,128);
console.log("Reports OK",{views,positions,clocks,linked});
