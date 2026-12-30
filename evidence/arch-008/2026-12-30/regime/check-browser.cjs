'use strict';
// Local, offline, desktop-only verification. The module is supplied by the operator's existing Playwright installation.
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const assert=require('node:assert/strict');
const {chromium}=require(process.env.PW?path.dirname(process.env.PW):'playwright');

const markets=['CZCE.CF','SHFE.cu','DCE.pp'];
const names=['compare',...markets.map(p=>'products/'+p+'-report')];
const stats={pages:0,views:0,rows:0,drilldowns:0,charts:0,links:0,filters:0,empty:0,jumps:0};
function url(file){return pathToFileURL(path.join(__dirname,file+'.html')).href}

async function verify(){
 const browser=await chromium.launch({headless:true,...(process.env.CHROME?{executablePath:process.env.CHROME}:{})});
 try{
   const page=await browser.newPage({locale:'zh-CN',offline:true,viewport:{width:1440,height:920}});
   const errors=[];
   page.setDefaultTimeout(8000);
   page.on('pageerror',e=>errors.push(e.message));
   page.on('request',r=>{if(!r.url().startsWith('file:'))errors.push('external request')});
   for(const name of names){
     await page.goto(url(name));
     assert.deepEqual(errors,[]);
     stats.pages++;
     const home=name==='compare';
     if(home){
       for(const [j,market] of ['all','CZCE.CF','DCE.pp','all'].entries()){
         await page.locator('[data-market="'+market+'"]').click();
         assert.equal(await page.locator('#screen tbody tr').count(),market==='all'?40:market==='CZCE.CF'?32:8);
         stats.filters++;
       }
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
     }
     const slug=home?'home':name.split('/')[1];
      if(process.env.SHOTS)await page.screenshot({path:path.join(process.env.SHOTS,slug+'.png')});
      if(!home){
        const symbol=name.includes('SHFE')?'audit-F':name.includes('CZCE')?'FL+CS1VX':'AV+PL2';
        if(name.includes('SHFE')){
          await page.locator('#states [data-choose="audit-F"]').click();
          assert.match(await page.locator('#top h1').innerText(),/周五/);
        }else{
          const ids=await page.locator('#report section:last-of-type [data-choose]').count();
          assert.equal(ids,name.includes('CZCE')?32:8);
          await page.selectOption('#account',symbol);
          if(name.includes('CZCE')){
            assert.ok(await page.locator('#filters tbody tr').count()>=8);
          }else{
            await page.locator('#two-lots summary').click();
            assert.ok(await page.locator('#two-lots tbody tr').count()>0);
          }
          assert.equal(await page.locator('#funnel tbody tr').first().locator('td').first().innerText(),'2021');
        }
        assert.equal(await page.inputValue('#account'),symbol);
        await page.reload();
        assert.equal(await page.inputValue('#account'),symbol);
        for(const id of [...(name.includes('SHFE')?['friday-moves']:[]),'delivery','effects','partitions','top']){
          await page.locator('[data-jump="'+id+'"]').click();
          if(id==='top')assert.equal(await page.evaluate(()=>window.scrollY),0);
          else {
            const box=await page.locator('#'+id).boundingBox();
            const toolbar=await page.locator('#controls').boundingBox();
            assert.ok(box.y>=toolbar.y+toolbar.height-1 && box.y<600,JSON.stringify({id,box,toolbar}));
            if(id==='friday-moves'){
              await page.locator('#joint-states summary').click();
              assert.equal(await page.locator('#joint-states tbody tr').count(),9);
              assert.equal(await page.locator('#earlier-exits tbody tr').count(),22);
            }
            if(id==='delivery')assert.equal(await page.locator('#delivery tbody tr').count(),5);
            if(id==='partitions'){
              await page.locator('#partitions details summary').first().click();
              assert.equal(await page.locator('#partitions details[open] tbody tr').count(),10);
            }
            if(process.env.SHOTS)await page.screenshot({path:path.join(process.env.SHOTS,slug+'-'+id+'.png')});
          }
          stats.jumps++;
        }
        await page.locator('#years summary').click();
        assert.equal(await page.locator('#years tbody tr').count(),6);
        if(name.includes('SHFE')){
          await page.locator('#copper-signals summary').click();
          assert.equal(await page.locator('#copper-signals tbody tr').count(),55);
        }else{
          await page.locator('#seat-changes summary').click();
          assert.ok(await page.locator('#seat-changes tbody tr').count()>0);
        }
      }
      await page.locator('#methods > summary').click();
      await page.locator('#rolls summary').click();
      assert.equal(await page.locator('#rolls tbody tr').count(),home?106:name.includes('SHFE')?71:name.includes('CZCE')?18:17);

     const codes=home?['original']:await page.locator('#account option').evaluateAll(z=>z.map(o=>o.value));
     assert.equal(codes.length,home?1:name.includes('SHFE')?14:name.includes('CZCE')?65:17);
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
             const cu=payload.page==='SHFE.cu';
             const extra=home?all('#screen tbody tr').length===40:
                 all('#years tbody tr').length===6 && amount(pick('#delivery tbody tr').cells[3].textContent)===m.net &&
                 (!cu||all('#joint-states tbody tr').length===9);
             const annual=all('#primary section:nth-of-type(2) tbody tr');
             const count=annual.reduce((n,r)=>n+Number(r.cells[1].textContent),0);
             const net=annual.reduce((n,r)=>n+amount(r.cells[8].textContent),0);
             const cash=amount(pick('#primary .totals b').textContent);
             const ids=all('[id]').map(z=>z.id);
             const agreed=home?Boolean(pick('#states')&&pick('#filters')&&pick('#stages')):cu?Boolean(pick('#states')):
                Boolean(pick(payload.page==='CZCE.CF'?'#filters':'#stages'));
             return {
              count,net,cash,match:extra&&agreed&&m.trades===count&&net===cash&&m.net===net,
              selected:(home||pick('#account').value===k)&&pick('[data-start][aria-pressed=true]').dataset.start===y&&pick('[data-cost][aria-pressed=true]').dataset.cost===c,
              inline:all('#intraday tbody tr').length===(cu?(k==='audit-F'||k==='C05'?2:3):1)&&all('[data-fill]').length===count&&annual.length===2027-Number(y)&&all('#cases tbody tr').length===20,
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
             if(process.env.SHOTS&&y==='2021'&&c==='stress'&&['CS1','PL2','audit-F'].includes(k))
               await page.screenshot({path:path.join(process.env.SHOTS,k+'-trade.png')});
             await page.keyboard.press('Escape');stats.drilldowns++;
           }else stats.empty++;
           if(y==='2021'&&c==='stress'){
             await page.selectOption('#byyear','2025');
             const n=Number(await page.locator('#primary section:nth-of-type(2) tbody tr').nth(4).locator('td').nth(1).textContent());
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
   assert.equal(stats.views,582);
   const csv=require('node:fs').readFileSync(path.join(__dirname,'orders.csv'),'utf8').trim().split('\n');
   assert.equal(stats.rows,csv.length-1);
   assert.equal(stats.drilldowns+stats.empty,stats.views);
   console.log(JSON.stringify(stats));
 }finally{await browser.close()}
}
verify().catch(e=>{console.error(e);process.exitCode=1});
