// Exercise the same standalone pages as the reader. No script packages or network connection.
import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import vm from "node:vm"
import {fileURLToPath} from "node:url"
const dir=path.dirname(fileURLToPath(import.meta.url))
const read=name=>fs.readFileSync(path.resolve(dir,name),"utf8")
const codes=JSON.parse(read("use.json")).products
const names=["report.html",...codes.map(p=>"products/"+p+".html")]
const fmt=n=>(n/100).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2})
const sum=x=>x.reduce((i,j)=>i+j,0)
const value=x=>({target:{value:String(x)}})
let scenarios=0, positions=0, graphs=0, selectable=0
for(const file of names){
  const body=read(file), overview=file===names[0]
  assert(body.trimEnd().endsWith("</html>"))
  assert(!/https?:\/\/|src=|\bfetch\(|XMLHttpRequest|@@/.test(body))
  const [markup,rest]=body.split('<script id="payload" type="application/json">')
  const [embedded,code]=rest.split("</script>\n<script>")
  const data=JSON.parse(embedded)
  assert.equal(data.markets.length,overview?11:1)
  assert.equal(data.days.length,1446)
  assert.equal(data.capital,100000000)
  const ids=[...markup.matchAll(/ id="([-a-z]+)"/g)].map(m=>m[1])
  assert.equal(ids.length,new Set(ids).size)
  const actions={}, nodes={payload:{textContent:embedded}}
  for(const id of [...ids,"marker"]){
    nodes[id]={value:"",innerHTML:"",textContent:"",dataset:{},clientWidth:877,clientHeight:248,
      addEventListener(evt,fn){actions[id+"."+evt]=fn},setAttribute(key,v){this[key]=v},
      scrollIntoView(){this.scrolled=true},getBoundingClientRect(){return {left:10}}}
  }
  const document={getElementById(id){assert(nodes[id],id);return nodes[id]}}
  const ctx=vm.createContext({document,window:{addEventListener(evt,fn){actions[evt]=fn}}})
  new vm.Script(code.split("</script>")[0]).runInContext(ctx,{timeout:5000})
  assert.equal(nodes.paired.hidden,!overview)
  assert.equal(nodes["choose-market"].hidden,!overview)
  if(overview){
    assert.equal(data.extra.totals.tested,220)
    assert.equal(data.extra.pairs.length,8)
    assert.equal(data.extra.watches.length,4)
    assert.equal(nodes.pairs.innerHTML.split("<tr").length,10)
    assert.equal(nodes.watches.innerHTML.split("<tr").length,6)
    assert.equal(nodes.markets.innerHTML.split("href=").length,11)
  }
  for(const [,link] of (markup+nodes.markets.innerHTML).matchAll(/href="([^"]+)"/g)){
    if(link.startsWith("#"))assert(ids.includes(link.slice(1)))
    else assert(fs.statSync(path.join(dir,path.dirname(file),link)).isFile(),link)
  }
  for(const [mi,m] of data.markets.entries()){
    assert.deepEqual(JSON.parse(read("products/"+m.p+"-result.json")),m)
    assert.equal(m.items.length,m.p==="all"?20:m.p==="DCE.pp"?22:21)
    assert.equal(m.totals.active,m.items.filter(q=>!["annual","post"].includes(q.k)&&q.fills.length).length)
    if(m.p==="DCE.pp"){
      actions["focus-combo.click"]()
      assert.equal(nodes.rule.value,"post")
      assert(!nodes["combo-note"].hidden&&!nodes.phase.hidden)
      assert(nodes["combo-note"].textContent.includes("6,150.07"))
      actions["focus-pp.click"]()
      assert.equal(nodes.rule.value,"fade")
      assert.equal(nodes.stop.value,"hour")
    }
    actions["market.change"](value(mi))
    assert.equal(nodes.rule.value,m.idea)
    assert.equal(nodes.stop.value,m.stop)
    for(const [ix,b] of m.items.entries()){
      selectable++
      actions["rule.change"](value(b.k))
      actions["stop.change"](value(b.h))
      assert.equal(nodes.stop.disabled,["annual","post"].includes(b.k))
      assert.equal(nodes["combo-note"].hidden,b.k!=="post")
      assert.equal(nodes.idea.textContent,b.text)
      assert(nodes.numbers.innerHTML.includes(fmt(b.summary.net)))
      assert(nodes.grid.innerHTML.includes("✓ "+b.label))
      assert(nodes.paid.innerHTML.includes(fmt(b.summary.gross)))
      assert.equal(b.sensitivity.length,10)
      assert.equal(b.summary.trades,b.fills.length)
      assert.equal(b.summary.net,sum(b.years.map(row=>row.net)))
      if(b.k==="annual")assert(b.years.every(y=>y.selected.length>0&&Number(y.year)>=2023))
      for(const [title,net] of b.sensitivity){
        assert(nodes.tests.innerHTML.includes(title)&&nodes.tests.innerHTML.includes(fmt(net)))
        scenarios++
      }
      for(const [key,series] of Object.entries(b.series)){
        if(key==="base")continue
        if(key==="original"||key==="fade")assert.equal(sum(series.map(q=>q[1])),b.references[key])
        else if(key==="daily"||key==="quick")assert.equal(sum(series.map(q=>q[1])),b.clocks.find(y=>y[0]===key)[1].net)
        else assert.equal(sum(series.map(q=>q[1])),b.sensitivity[key==="stress"?2:3][1])
        actions["other.change"](value(key))
        actions["day.input"](value(1445))
        assert(nodes.contrast.textContent.includes(fmt(sum(series.map(q=>q[1])))))
        assert(nodes.base.textContent.includes(fmt(b.summary.net)))
        actions["chart.pointermove"]({clientX:-15})
        assert.equal(nodes.position.textContent,data.days[b.start])
        actions["chart.click"]({clientX:2100})
        assert.equal(nodes.position.textContent,data.days.at(-1))
        assert.equal(nodes.chart.innerHTML.split("<path").length,3)
        assert(!/NaN|undefined|Infinity/.test(nodes.chart.innerHTML+nodes.marker.transform))
        graphs++
      }
      const daily=Array(data.days.length).fill(0)
      let cash=data.capital,end=-1
      assert.equal(nodes.empty.hidden,!!b.fills.length)
      for(const [i,t] of b.fills.entries()){
        actions["fill.change"](value(i))
        const [p,side,inTime,outTime,,,,,gross,fee,slip,begin,flow,,before]=t
        const s=nodes.ticket.innerHTML
        assert(s.includes(p)&&s.includes(inTime)&&s.includes(outTime))
        assert(s.includes(side===1?"做多":"做空"))
        assert(s.includes(fmt(gross-fee-slip)))
        assert.equal(cash,before)
        assert(begin>end)
        end=begin+flow.length-1
        assert(inTime<=outTime)
        assert.equal(gross-fee-slip,sum(flow))
        for(const [j,d] of flow.entries()){
          cash+=d
          daily[begin+j]=d
          assert(nodes.ledger.innerHTML.includes(data.days[begin+j]))
          assert(nodes.ledger.innerHTML.includes(fmt(cash)))
        }
        positions++
      }
      assert.equal(cash-data.capital,b.summary.net)
      assert.deepEqual(daily.map((v,i)=>[i,v]).filter(r=>r[1]),b.series.base)
      nodes.chart.clientWidth=ix%2?265:705
      nodes.chart.clientHeight=ix%2?205:248
      actions.resize()
      actions["grid.click"]({target:{dataset:{row:String(ix)}}})
      assert(nodes.focus.scrolled&&nodes.stop.value===b.h&&nodes.rule.value===b.k)
      for(const id of ids)assert(!/NaN|undefined|Infinity/.test(nodes[id].innerHTML+" "+nodes[id].textContent),id)
    }
  }
}
console.log({pages:names.length,selectable,scenarios,graphs,positions})
