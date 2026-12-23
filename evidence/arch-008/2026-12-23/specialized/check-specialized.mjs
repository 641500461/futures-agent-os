// No market connection. Execute every shipped page including click and resize callbacks in a minimal DOM.
import assert from "node:assert/strict"
import fs from "node:fs"
import path from "node:path"
import vm from "node:vm"
import {fileURLToPath} from "node:url"
const dir=path.dirname(fileURLToPath(import.meta.url))
const files=["report.html", ...fs.readdirSync(path.join(dir,"products")).filter(f=>f.endsWith(".html")).sort().map(v=>"products/"+v)]
assert.equal(files.length,11)
const reference=new Map()
let selected=0, lines=0, fills=0
for(const file of files){
 const html=fs.readFileSync(path.join(dir,file),"utf-8")
 assert(html.trimEnd().endsWith("</html>"))
 const ids=Array.from(html.matchAll(/ id="([a-z-]+)"/g),match=>match[1])
 assert.equal(ids.length,new Set(ids).size)
 assert(!/https?:\/\/|@@|<script src/.test(html))
 const entries={}
 const callbacks={}
 for(const id of ids){
  entries[id]={clientWidth:840,clientHeight:216,textContent:"",hidden:false,innerHTML:"",
    addEventListener(type,f){callbacks[id+"."+type]=f},
    setAttribute(k,v){this[k]=v},scrollIntoView(){this.scrolled=true}}
 }
 const payload=html.split('id="report-data">')[1].split('</script>')[0]
 entries["report-data"].textContent=payload
 const data=JSON.parse(payload)
 const raw=html.split("<script>")[1].split("</script>")[0]
 const context=vm.createContext({document:{getElementById(id){assert(entries[id],"no id "+id);return entries[id]}},
   window:{addEventListener(name,fn){callbacks[name]=fn}}})
 vm.runInContext(raw,context,{timeout:5000})
 const number=Object.keys(data.products).length
 assert.equal(number,file==="report.html"?10:1)
 assert.equal(entries.overview.hidden,number===1)
 assert.equal(data.days.length,1446)
 for(const [code,product] of Object.entries(data.products)){
  if(number>1)reference.set(code,product)
  else assert.deepEqual(reference.get(code),product)
  callbacks["comparison.click"]({target:{closest:()=>({dataset:{market:code}})}})
  assert(entries.instrument.scrolled)
  assert(entries["product-title"].textContent.includes(product.name))
  assert.equal((entries.strategies.innerHTML.match(/data-rule=/g)||[]).length,7)
  for(const [id,record] of Object.entries(product.rules)){
   callbacks["strategies.click"]({target:{closest:()=>({dataset:{rule:id}})}})
   selected++
   assert(entries.focus.scrolled)
   assert.equal(entries.grade.textContent,record.grade)
   assert.equal(entries["rule-title"].textContent,record.title)
   assert(entries.strategies.innerHTML.includes('data-rule="'+id+'" aria-pressed="true"'))
   assert.equal((entries.log.innerHTML.match(/<tr/g)||[]).length,1+record.trades)
   fills+=record.ledger.length
   assert.equal(entries.ticket.hidden,!record.trades)
   assert.equal((entries.log.innerHTML.match(/data-trade=/g)||[]).length,record.trades)
   record.ledger.forEach((ticket,i)=>{
      callbacks["log.click"]({target:{closest:()=>({dataset:{trade:String(i)}})}})
      assert(entries.ticket.scrolled)
      assert(entries["ticket-name"].textContent.startsWith(data.days[ticket[0]]+" "+ticket[1]))
      assert(entries["ticket-name"].textContent.includes(ticket[2]))
      const detail=entries["ticket-legs"].innerHTML
      const daily=entries["ticket-days"].innerHTML
      assert.equal((detail.match(/<tr/g)||[]).length,1+ticket[4].length)
      assert.equal((daily.match(/<tr/g)||[]).length,1+ticket[10].length)
      ticket[4].forEach(v=>assert(detail.includes(v)))
      ticket[10].forEach((_,j)=>assert(daily.includes(data.days[ticket[0]+j])))
      const gross=ticket[12].reduce((s,c)=>s+c[0],0)
      const fees=ticket[12].reduce((s,c)=>s+c[1]+c[2],0)
      const slip=ticket[12].reduce((s,c)=>s+c[3]+c[4],0)
      assert.equal(ticket[7],fees)
      assert.equal(ticket[8],slip)
      assert.equal(gross-fees-slip,ticket[10].reduce((s,n)=>s+n,0))
      const message=entries["ticket-check"].textContent
      assert(!/NaN|undefined|Infinity/.test(message+detail+daily))
      assert(Array.isArray(ticket[13])?message.includes(ticket[13][0]):message.includes("未记录"))
   })
   const all=Object.values(entries).map(n=>n.innerHTML+" "+n.textContent).join("")
   assert(!/NaN|undefined|\[object Object\]/.test(all))
   assert.equal(record.ledger.flatMap(r=>r[10]).reduce((sum,v)=>sum+v,0),record.net)
   assert.equal(record.net,record.gross-record.fee-record.slip)
   assert.equal(Object.values(record.annual).reduce((sum,v)=>sum+v,0),record.net)
   for(const size of [256,584,996]){
     entries.track.clientWidth=size
     callbacks.resize()
     assert(!/NaN|Infinity/.test(entries.track.innerHTML))
     if(record.trades){
        assert(entries.track.innerHTML.includes("<path"))
        assert(entries.track["aria-label"].includes((record.net/100).toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:2})))
        lines++
     }
   }
   assert.equal((entries.scenarios.innerHTML.match(/<tr/g)||[]).length,11)
   assert.equal((entries.selected.innerHTML.match(/<tr/g)||[]).length,5)
  }
 }
 for(const match of html.matchAll(/href="([^"]+)"/g)){
  const url=match[1]
  if(url.includes(".runtime/"))continue
  assert(fs.existsSync(path.resolve(dir,path.dirname(file),url)),url)
 }
}
assert.equal(selected,140)
console.log(JSON.stringify({pages:files.length,selected,lines,uniqueBaseFills:fills/2,mode:"offline DOM and events"}))
