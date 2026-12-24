// Reproduce offline interactions over every account and every base receipt.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import {fileURLToPath} from "node:url";

const root=path.dirname(fileURLToPath(import.meta.url));
const read=p=>fs.readFileSync(path.resolve(root,p),"utf8");
const products=JSON.parse(read("rules.json")).peers;
const pages=["report.html",...Object.keys(products).map(p=>"products/"+p+".html")];
let profiles=0,positions=0,weekly=0,comparisons=0,charts=0,supplement=0;
const sum=a=>a.reduce((s,v)=>s+v,0);
const cash=v=>(v/100).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2});
function links(body,file,ids){
  for(const [,url] of body.matchAll(/href="([^"]+)"/g)){
    if(url.startsWith("#")){assert(ids.includes(url.slice(1)),url);continue}
    const target=url.split(/[?#]/)[0];
    const full=path.resolve(root,path.dirname(file),target);
    assert(full.startsWith(root+path.sep)&&fs.existsSync(full),target);
  }
}
function shape(el,n){
  const rows=[...el.innerHTML.matchAll(/<tr\b[^>]*>(.*?)<\/tr>/g)];
  assert.equal(rows.length,n+1,el.id);
  const cols=rows[0][1].match(/<th\b/g).length;
  for(const row of rows)assert.equal(row[1].match(/<t[hd]\b/g).length,cols,el.id);
}
function testChart(chart,slider,end,info,amount){
  assert(!/undefined|NaN|Infinity/.test(chart.innerHTML));
  chart.onpointerdown({clientX:119});
  slider.value=String(end);slider.oninput();
  assert(info.innerHTML.includes(cash(amount)),chart.id);
  charts++;
}
for(const file of pages){
  const html=read(file);
  assert(!/https?:\/\/|src=|\bfetch\(|XMLHttpRequest|@@/.test(html));
  const [markup,body]=html.split('<script id="payload" type="application/json">');
  const [embedded,program]=body.split("</script>\n<script>");
  const data=JSON.parse(embedded);
  assert.equal(data.order.length,10);
  const ids=[...markup.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
  assert.equal(ids.length,new Set(ids).size);
  const nodes={payload:{textContent:embedded}},events={};
  for(const id of [...ids,"move","diary"]){
    nodes[id]={id,clientWidth:920,clientHeight:245,textContent:"",innerHTML:"",value:"",hidden:false,
      classList:{add(){}},lastElementChild:{},scrollIntoView(){this.scrolled=true},
      setAttribute(k,v){this[k]=v},getBoundingClientRect(){return {left:0}}};
  }
  Object.assign(nodes.measure,{value:"fit"});
  nodes.pick.value="ref";nodes.family.value="all";nodes.ppScope.value="仅聚丙烯";nodes.ppCost.value="基础";
  const document={getElementById(id){assert(nodes[id],id);return nodes[id]}};
  const window={addEventListener(k,fn){events[k]=fn},location:{search:"?book=__invalid__"},history:{replaceState(a,b,url){window.url=url}}};
  const ctx=vm.createContext({document,window,URLSearchParams});
  vm.runInContext(program.split("</script>")[0],ctx,{timeout:5000});
  assert(nodes.coverage.textContent.includes(String(data.p?data.coverage[data.p].rolls:275)));
  links(markup+nodes.navigation.innerHTML+nodes.links.innerHTML,file,ids);
  if(!data.p){
    for(const code of ["all",...data.order])for(const stop of ["前一小时","日波幅"]){
      nodes.oldMarket.value=code;nodes.oldStop.value=stop;nodes.oldStop.onchange();
      shape(nodes.oldTable,6);
      const counts=data.old.summary[code+"|"+stop];
      assert.equal(counts.length,6);
      assert(counts.every(q=>q.候选===q.持仓冲突+q.风险预算拦截+q.价带拦截+q.成交));
      assert(nodes.oldMessage.textContent.includes(stop));
      assert(!/undefined|NaN/.test(nodes.oldTable.innerHTML));
      supplement++;
    }
    shape(nodes.oldSurvivors,data.old.selected.length);
    for(const year of ["2021","2023"])for(const cost of ["base","stress"]){
      nodes.hogYear.value=year;nodes.hogCost.value=cost;nodes.hogCost.onchange();
      shape(nodes.hogTable,year==="2021"?3:5);
      for(const r of data.hog.rows[year+"|"+cost]){
        assert.equal(r.gross-r.fee-r.slip,r.net);
        assert(nodes.hogTable.innerHTML.includes(cash(r.net)));
      }
      assert(!/undefined|NaN/.test(nodes.hogTable.innerHTML+nodes.hogMessage.textContent));
      supplement++;
    }
    for(const f of ["all","P","T","Q"]){
      for(const m of ["fit","blocked","fills","both","ex3","breach"]){
        nodes.family.value=f;nodes.measure.value=m;nodes.measure.onchange();
        shape(nodes.matrix,10);
        links(nodes.matrix.innerHTML,file,ids);
        assert(!/undefined|NaN/.test(nodes.matrix.innerHTML));
        comparisons++;
      }
    }
    for(const mode of ["ref","high","walk","confirmed"]){
      nodes.pick.value=mode;nodes.pick.onchange();
      shape(nodes.comparison,10);links(nodes.comparison.innerHTML,file,ids);
      if(mode==="confirmed"){
        assert.equal(nodes.comparison.innerHTML.match(/book=walk&amp;confirm=1/g).length,10);
        for(const row of Object.values(data.markets)){
          assert(nodes.comparison.innerHTML.includes(cash(row.confirmed.base.net)));
        }
      }
    }
    for(const scope of ["仅聚丙烯","三条共用"])for(const cost of ["基础","加压"]){
      nodes.ppScope.value=scope;nodes.ppCost.value=cost;nodes.ppCost.onchange();
      const series=data.pp.series[scope+"|"+cost+"|0.15%"];
      shape(nodes.ppMetrics,2);
      testChart(nodes.ppChart,nodes.ppRange,311,nodes.ppRead,series.net);
      weekly++;
    }
  }else{
    const official=JSON.parse(read("products/"+data.p+"-result.json"));
    assert.equal(official.promotion_eligible,false);
    assert.equal(Object.keys(data.books).length,73);
    assert.equal(nodes.rule.value,data.books[data.selection.ref].key);
    for(const which of ["original","confirmed"]){
      const suffix=which==="confirmed"?"&confirm=1":"";
      const view=suffix?data.confirmation:data;
      const output=suffix?official.confirmation:official;
      assert.equal(output.promotion_eligible,false);
      assert.equal(Object.keys(view.books).length,73);
      nodes.edition.value=which;nodes.edition.onchange();
      for(const [id,b] of Object.entries(view.books)){
        const walking=id==="walk";
        nodes.rule.value=b.key;nodes.tier.value=String(b.tier);nodes.rule.onchange();
        assert.equal(window.url,"?book="+id+suffix);
        assert.equal(nodes.tiers.hidden,walking);
        assert.deepEqual(output.results[id].base,b.base);
        assert.deepEqual(output.results[id].stress,b.stress);
        assert.equal(nodes.difference.hidden,!suffix);
        if(suffix){
          for(const key of ["base","stress"]){
            const v=b.change[key];
            assert.equal(v.delta,b[key].net-data.books[id][key].net);
            assert.equal(v.delta,v.added_net-v.displaced_net);
            assert.equal(v.kept+v.added,b[key].trades);
            assert.equal(v.kept+v.displaced,data.books[id][key].trades);
            assert(nodes.difference.innerHTML.includes(cash(v.delta)));
          }
          assert(!/undefined|NaN/.test(nodes.difference.innerHTML));
          assert(nodes.legend.innerHTML.includes("原规则"));
        }
        if(b.blocks.length)assert(nodes.reason.innerHTML.includes(suffix?"1,460":"730"));
        assert.equal(sum(b.curve.map(v=>v[1])),b.base.net);
        assert.equal(sum(b.pressure.map(v=>v[1])),b.stress.net);
        assert.equal(sum(b.calendar.map(v=>v[2])),b.base.net);
        assert.equal(sum(b.orders.map(v=>data.shots[v[0]].net)),b.base.net);
        assert.equal(b.orders.length,b.base.trades);
        assert(nodes.activeStats.innerHTML.includes(cash(b.base.net)));
        assert(!/undefined|NaN/.test(nodes.description.textContent+nodes.reason.innerHTML+nodes.activeStats.innerHTML));
        if(!walking)shape(nodes.tierTable,6);
        shape(nodes.ruleTable,12);shape(nodes.years,walking?4:6);shape(nodes.windows,2);shape(nodes.scenarios,11);
        assert.equal(nodes.picker.hidden,!b.orders.length);
        if(b.blocks.length)shape(nodes.confidenceTable,3);
        testChart(nodes.curve,nodes.day,data.days.length-1-b.offset,nodes.reading,b.base.net);
        let prior=data.capital;
        for(const [index,[key,before,cap]] of b.orders.entries()){
          const rec=data.shots[key];
          assert.equal(before,prior);prior+=rec.net;
          assert(rec.risk<=cap&&rec.reserve<=before);
          assert.equal(sum(rec.legs),rec.net);assert.equal(sum(rec.daily),rec.net);
          assert.equal(rec.trace.length,rec.toDay-rec.fromDay+1);
          nodes.tradeChooser.value=String(index);nodes.tradeChooser.onchange();
          shape(nodes.diary,rec.trace.length);
          assert(nodes.position.innerHTML.includes(rec.start)&&nodes.position.innerHTML.includes(rec.end));
          assert(nodes.position.innerHTML.includes(cash(rec.net)));
          assert(nodes.diary.innerHTML.includes(cash(rec.net)));
          assert(!/undefined|NaN/.test(nodes.diary.innerHTML+nodes.position.innerHTML));
          assert.equal(nodes.previous.disabled,index===0);
          assert.equal(nodes.next.disabled,index===b.orders.length-1);
          positions++;
        }
        if(b.orders.length>1){
          nodes.previous.onclick();assert.equal(nodes.tradeChooser.value,String(b.orders.length-2));
          nodes.next.onclick();assert.equal(nodes.tradeChooser.value,String(b.orders.length-1));
        }
        profiles++;
      }
    }
    nodes.edition.value="original";nodes.edition.onchange();
    nodes.detail.onclick({target:{closest:()=>({getAttribute:()=>data.selection.ref})}});
    assert(nodes.focus.scrolled);
    nodes.curve.clientWidth=270;events.resize();
    assert.equal(nodes.curve.viewBox,"0 0 270 245");
    assert(!/NaN|undefined/.test(nodes.curve.innerHTML));
  }
}
assert.equal(profiles,1460);assert.equal(positions,64068);assert.equal(weekly,4);
assert.equal(supplement,26);assert.equal(charts,1464);
console.log(JSON.stringify({pages:pages.length,profiles,positions,weekly,comparisons,charts,supplement}));
