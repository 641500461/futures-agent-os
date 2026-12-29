'use strict';
// Local, offline, desktop-only verification. The module is supplied by the operator's existing Playwright installation.
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const assert=require('node:assert/strict');
const {chromium}=require(process.env.PW?path.dirname(process.env.PW):'playwright');

const markets=['CZCE.CF','SHFE.cu','DCE.pp'];
const names=['compare',...markets.map(p=>'products/'+p+'-report')];
const stats={pages:0,views:0,rows:0,drilldowns:0,charts:0,links:0,filters:0,empty:0};
function url(file){return pathToFileURL(path.join(__dirname,file+'.html')).href}

async function verify(){
 const browser=await chromium.launch({headless:true,...(process.env.CHROME?{executablePath:process.env.CHROME}:{})});
 try{
   const page=await browser.newPage({locale:'zh-CN',offline:true,viewport:{width:1440,height:920}});
   const errors=[];
   page.setDefaultTimeout(4500);
   page.on('pageerror',e=>errors.push(e.message));
   page.on('request',r=>{if(!r.url().startsWith('file:'))errors.push('external request')});
   for(const name of names){
     await page.goto(url(name));
     assert.deepEqual(errors,[]);
     stats.pages++;
     const home=name==='compare';
     if(home){
       for(const [j,market] of ['all',...markets,'all'].entries()){
         await page.locator('[data-market="'+market+'"]').click();
         assert.equal(await page.locator('#screen tbody tr').count(),market==='all'?24:8);
         stats.filters++;
       }
       await page.selectOption('#year-account','AV+PP4');
       await page.locator('[data-period="skip"]').click();
       assert.match(await page.locator('#year-result tbody tr').last().innerText(),/-4,236/);
       await page.locator('[data-tariff="base"]').click();
       await page.locator('#year-result a').click();
       assert.equal(await page.inputValue('#account'),'PP4');
       assert.ok(page.url().endsWith('#PP4/2021/base'));
       await page.locator('nav a').first().click();
       stats.links+=2;
       const yearly=await page.evaluate(()=>{
        const get=s=>document.querySelector(s);
        const books=JSON.parse(get('#payload').textContent).year_checks;
        const parse=cell=>Math.round(Number(cell.textContent.replaceAll(',',''))*100);
        let count=0;
        const selector=get('#year-account');
        for(const option of selector.options){
          selector.value=option.value;
          selector.dispatchEvent(new Event('change',{bubbles:true}));
          const account=books[option.value];
          for(const rate of ['base','stress']){
            get('[data-tariff="'+rate+'"]').click();
            for(const mode of ['skip','only']){
              get('[data-period="'+mode+'"]').click();
              const rows=document.querySelectorAll('#year-result tbody tr');
              if(rows.length!==6)throw Error('year coverage');
              for(const [j,row] of Array.from(rows).entries()){
                const r=account[rate][mode][2021+j],u=books[account.anchor][rate][mode][2021+j];
                const cash=[r.net,r.net-u.net,r.dd,u.dd-r.dd,r.ex3];
                if(!row.cells[0].textContent.includes(String(2021+j))||!cash.every((v,z)=>parse(row.cells[z+3])===v))throw Error('year result');
              }
              count++;
            }
          }
        }
        return count;
       });
       assert.equal(yearly,172);
       stats.year_views=yearly;
       const all=await page.locator('a').evaluateAll(z=>z.map(a=>a.href));
       assert.equal(all.filter(u=>!u.startsWith('file:')).length,0);
       for(const m of markets){
         const l=page.locator('.grid a[href*="'+m+'"]').last();
         await l.click();assert.ok(page.url().includes(m+'-report.html#'));
         assert.ok(await page.locator('#account').inputValue());
         await page.locator('nav a').first().click();
         assert.equal(page.url(),url('compare'));
         stats.links+=2;
       }
     }else{
       assert.equal(await page.locator('#report section:last-of-type [data-choose]').count(),8);
       const last=page.locator('[data-choose]').last();
       const key=await last.getAttribute('data-choose');
       await last.click();assert.equal(await page.inputValue('#account'),key);
     }
     if(name.includes('SHFE')){
       await page.locator('#calendar [data-choose="audit-F"]').click();
       assert.equal(await page.inputValue('#account'),'audit-F');
       assert.match(await page.locator('#top h1').innerText(),/周五/);
     }
     const codes=home?['original']:await page.locator('#account option').evaluateAll(z=>z.map(o=>o.value));
     assert.equal(codes.length,home?1:name.includes('SHFE')?13:9);
     for(const k of codes){
       if(!home)await page.selectOption('#account',k);
       for(const y of ['2021','2023','2025']){
         await page.locator('[data-start="'+y+'"]').click();
         for(const c of ['base','stress']){
           await page.locator('[data-cost="'+c+'"]').click();
           const result=await page.evaluate(({k,y,c,home})=>{
             const pick=s=>document.querySelector(s),all=s=>[...document.querySelectorAll(s)];
             const amount=s=>Math.round(Number(s.replaceAll(',',''))*100);
             const payload=JSON.parse(pick('#payload').textContent);
             const m=payload.records[k].baseline[y][c];
             const newRow=payload.records[k].kind==='new';
             const extra=newRow?amount(all('#pair .totals b').at(-1).textContent)===payload.comparison[k][y][c].delta:!pick('#pair');
             const annual=all('#report section:nth-of-type(2) tbody tr');
             const count=annual.reduce((n,r)=>n+Number(r.cells[1].textContent),0);
             const net=annual.reduce((n,r)=>n+amount(r.cells[8].textContent),0);
             const cash=amount(pick('#report .totals b').textContent);
             const ids=all('[id]').map(z=>z.id);
             return {
              count,net,cash,match:extra&&m.trades===count&&net===cash&&m.net===net,
              selected:(home||pick('#account').value===k)&&pick('[data-start][aria-pressed=true]').dataset.start===y&&pick('[data-cost][aria-pressed=true]').dataset.cost===c,
              inline:all('[data-fill]').length===count&&annual.length===2027-Number(y)&&all('#cases tbody tr').length===20,
              unique:new Set(ids).size===ids.length,
              missing:document.body.innerText.match(/NaN|undefined|Infinity|\[object Object\]/g),
              wide:document.documentElement.scrollWidth>innerWidth
             }
           },{k,y,c,home});
           assert.deepEqual(errors,[]);
           assert.ok(result.selected&&result.inline&&result.unique&&result.match&&!result.missing&&!result.wide,JSON.stringify({k,y,c,result}));
           stats.views++;stats.rows+=result.count;
           await page.locator('#daily-chart').hover({position:{x:255,y:80}});
           assert.match(await page.locator('#chart-tip').innerText(),/当日/);
           stats.charts++;
           if(result.count){
             const cell=page.locator('[data-fill]').last();
             const parent=cell.locator('xpath=ancestor::tr');
             const entry=await parent.locator('td').nth(1).innerText();
             await cell.click();
             assert.ok((await page.locator('dialog[open] h2').innerText()).includes(entry));
             assert.ok(await page.locator('dialog table').count()>=2);
             assert.equal(await page.locator('dialog table').last().locator('tbody tr').count(),3);
             assert.ok(await page.locator('dialog table').first().locator('tbody tr').count());
             await page.keyboard.press('Escape');stats.drilldowns++;
           }else stats.empty++;
           if(y==='2021'&&c==='stress'){
             await page.selectOption('#byyear','2025');
             const n=Number(await page.locator('#report section:nth-of-type(2) tbody tr').nth(4).locator('td').nth(1).textContent());
             assert.equal(await page.locator('[data-fill]').count(),n);
             stats.filters++;
           }
         }
       }
     }
     await page.setViewportSize({width:1120,height:800});
     assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
     await page.setViewportSize({width:1440,height:920});
     assert.deepEqual(errors,[]);
     console.log('Verified',name,stats.views);
   }
   assert.equal(stats.views,192);
   const csv=require('node:fs').readFileSync(path.join(__dirname,'orders.csv'),'utf8').trim().split('\n');
   const extra=require('node:fs').readFileSync(path.join(__dirname,'diagnostic-orders.csv'),'utf8').trim().split('\n');
   assert.equal(stats.rows,csv.length+extra.length-2);
   assert.equal(stats.drilldowns+stats.empty,stats.views);
   console.log(JSON.stringify(stats));
 }finally{await browser.close()}
}
verify().catch(e=>{console.error(e);process.exitCode=1});
