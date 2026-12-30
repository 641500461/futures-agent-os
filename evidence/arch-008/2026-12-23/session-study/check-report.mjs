// Exercise project-local presentation, including dated drills. No network or outside script.
import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import vm from "node:vm"
import {fileURLToPath} from "node:url"
const dir=path.dirname(fileURLToPath(import.meta.url))
const names=JSON.parse(fs.readFileSync(path.join(dir,"use.json"),"utf-8")).products
const files=["report.html",...names.map(s=>"products/"+s+".html")]
let pages=0,groups=0,offers=0,trades=0,plots=0
const yen=v=>(v/100).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2})
for(const filename of files){
 const source=path.join(dir,filename)
 const text=fs.readFileSync(source,"utf-8")
 assert(text.trimEnd().endsWith("</html>"))
 assert(!/https?:\/\/|<script src|@@/.test(text))
 const ids=[...text.matchAll(/ id="([a-z-]+)"/g)].map(m=>m[1])
 assert.equal(ids.length,new Set(ids).size)
 const el={},actions={}
 for(const key of ids){
   el[key]={textContent:"",innerHTML:"",hidden:false,clientWidth:820,value:"",dataset:{},
    addEventListener(type,callback){actions[key+"."+type]=callback},setAttribute(k,v){this[k]=v},
    scrollIntoView(){this.scrolled=true},getBoundingClientRect(){return {left:0}}}
 }
 const payload=text.split('id="payload" type="application/json">')[1].split("</script>")[0]
 el.payload.textContent=payload
 const entries=JSON.parse(payload)
 assert.equal(entries.length,filename==="report.html"?10:1)
 const code=text.split("<script>")[1].split("</script>")[0]
 const env=vm.createContext({document:{getElementById(x){assert(el[x]);return el[x]}},window:{addEventListener(key,call){actions[key]=call}}})
 new vm.Script(code).runInContext(env,{timeout:10000})
 assert.equal(el.comparison.hidden,entries.length===1)
 const rendered=text.split('<script id="payload"')[0]+el.compare.innerHTML
 assert.equal((el.compare.innerHTML.match(/href="/g)||[]).length,entries.length)
 assert.equal(rendered.includes('id="baseline"'),entries.length>1)
 if(entries.length>1)assert(rendered.includes("18,567.55")&&rendered.includes("15,455.16"))
 for(const match of rendered.matchAll(/href="([^"]+)"/g)){
  const url=match[1]
  if(url.startsWith("#"))assert(el[url.slice(1)])
  else assert(fs.existsSync(path.resolve(path.dirname(source),url)),url)
 }
 for(const [mi,market] of entries.entries()){
  const record=JSON.parse(fs.readFileSync(path.join(dir,"products",market.code+"-result.json"),"utf8"))
  assert.deepEqual(record,market)
  actions["market.change"]({target:{value:mi}})
  assert(el.title.textContent.includes(market.name))
  assert.equal(market.preferred,market.offers[0].key)
  assert.equal(market.offers.length,16)
  assert.equal((el.rolls.innerHTML.match(/<tr>/g)||[]).length,market.coverage.rolls.length+1)
  assert.equal((el.choices.innerHTML.match(/<tr>/g)||[]).length,5)
  assert.equal((el.catalog.innerHTML.match(/data-rule=/g)||[]).length,16)
  for(const [ri,item] of market.offers.entries()){
   actions["rule.change"]({target:{value:ri}})
   assert(el.title.textContent.includes(item.name))
   assert(el.chart["aria-label"].includes(yen(item.base.net)))
   assert(el.chart["aria-label"].includes(yen(item.stress)))
   for(const field of ["fee","gross","slip","net"])assert(el.charges.innerHTML.includes(yen(item.base[field])))
   assert.equal((el.cases.innerHTML.match(/<tr>/g)||[]).length,10)
   assert.equal((el.annual.innerHTML.match(/<tr>/g)||[]).length,Object.keys(item.base.annual).length+1)
   assert.equal(item.path.reduce((n,v)=>n+v[1],0),item.base.net)
   assert.equal(item.stressPath.reduce((n,v)=>n+v[1],0),item.stress)
   const delta=Array(item.days).fill(0)
   item.path.forEach(([idx,value])=>{delta[idx]=value})
   const dates=market.dates.slice(market.dates.indexOf(item.first))
   assert.equal(dates.length,item.days)
   assert.equal(el.fill.disabled,!item.fills.length)
   for(const width of [239,584,982]){
     el.chart.clientWidth=width
     actions.resize()
     assert.equal((el.chart.innerHTML.match(/<path /g)||[]).length,2)
     assert(!/undefined|NaN|Infinity/.test(el.chart.innerHTML))
     actions["chart.click"]({clientX:width/2})
     assert(el.point.innerHTML.includes(dates[Number(el.cursor.value)]))
     plots++
   }
   actions["cursor.input"]({target:{value:0}})
   assert(el.point.innerHTML.includes(item.first))
   actions["cursor.input"]({target:{value:item.days-1}})
   assert(el.point.innerHTML.includes(item.last))
   assert(el.point.innerHTML.includes(yen(item.base.net)))
   let balance=100000000,previous=-1
   assert.equal(item.fills.length,item.base.trades)
   for(const [index,t] of item.fills.entries()){
     actions["fill.change"]({target:{value:index}})
     const [key,symbol,side,start,end,exit,reason,age,cap,risk,gross,fo,fc,so,sc,net,gap,tie,thin,a,b,after]=t
     assert(risk<=cap && a>previous && b-a===age && dates[b]===exit)
     assert([start,end,key,symbol,side,reason,yen(net),yen(after)].every(v=>el.detail.innerHTML.includes(v)))
     assert(el.point.innerHTML.includes(dates[b]))
     assert.equal(gross-fo-fc-so-sc,net)
     assert.equal(delta.slice(a,b+1).reduce((s,n)=>s+n,0),net)
     assert.equal((el.marks.innerHTML.match(/<tr>/g)||[]).length,age+2)
     assert(dates.slice(a,b+1).every(v=>el.marks.innerHTML.includes(v)))
     if(gap)assert(el.detail.innerHTML.includes("跳空"))
     if(tie)assert(el.detail.innerHTML.includes("同根"))
     if(thin)assert(el.detail.innerHTML.includes("薄量"))
     if(-net>cap)assert(el.detail.innerHTML.includes("超出预算"))
     balance+=net
     assert.equal(balance,after)
     previous=b
     trades++
   }
   assert.equal(balance-100000000,item.base.net)
   for(const k of ["decision","check","flow","marks","detail","measures","point","chart","catalog","same","exposure"]){
     assert(!/\[object Object\]|NaN|undefined|Infinity/.test(el[k].textContent+el[k].innerHTML),k)
   }
   offers++
  }
  actions["catalog.click"]({target:{dataset:{rule:"0"}}})
  assert(el.study.scrolled && el.title.textContent.includes(market.offers[0].name))
  actions["compare.click"]({target:{dataset:{market:String(mi)}}})
  assert(el.title.textContent.includes(market.name))
  groups++
 }
 pages++
}
const expected=JSON.parse(fs.readFileSync(path.join(dir,"exports.json"),"utf-8")).counts
assert.equal(trades,expected.trades*2)
assert.equal(offers,expected.summary*2)
assert.equal(pages,11)
console.log(JSON.stringify({pages,groups,offers,plots,distinctTrades:trades/2,mode:"offline script and DOM events"}))
