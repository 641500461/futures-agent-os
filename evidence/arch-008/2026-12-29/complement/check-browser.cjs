'use strict';
// Local, offline, desktop-only verification. The module is supplied by the operator's existing Playwright installation.
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const assert=require('node:assert/strict');
const {chromium}=require(process.env.PW?path.dirname(process.env.PW):'playwright');
const names=['compare','report',...['DCE.pp','SHFE.cu','DCE.lh','CZCE.CF','DCE.y'].map(p=>'products/'+p+'-report')];
const stats={pages:0,views:0,rows:0,drilldowns:0,charts:0,links:0};
function url(file){return pathToFileURL(path.join(__dirname,file+'.html')).href}
async function verify(){
 const browser=await chromium.launch({headless:true,...(process.env.CHROME?{executablePath:process.env.CHROME}:{})});
 try{
  const context=await browser.newContext({offline:true,locale:'zh-CN',viewport:{width:1440,height:920}});
  const page=await context.newPage();
  page.setDefaultTimeout(4000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',r=>{if(!r.url().startsWith('file:'))errors.push('external request')});
  for(const name of names){
   const compare=name==='compare';
   await page.goto(url(name));
   assert.deepEqual(errors,[]);
   stats.pages++;
   const controls=await page.locator('#account option').evaluateAll(z=>z.map(o=>o.value));
   assert.ok(controls.length);
   for(const k of controls){
    await page.selectOption('#account',k);
    for(const y of ['2021','2023']){
     await page.selectOption('#year',y);
     for(const c of ['stress','base']){
      await page.selectOption('#cost',c);
      const result=await page.evaluate(({k,y,c,compare})=>{
       const $=id=>document.getElementById(id);
       const amount=s=>Math.round(Number(s.replaceAll(',',''))*100);
       const a=[...$('annual').tBodies[0].rows];
       const net=a.reduce((m,t)=>m+amount(t.cells[8].textContent),0);
       const count=a.reduce((m,t)=>m+Number(t.cells[1].textContent),0);
       const empty=[...document.querySelectorAll('[id]')].map(z=>z.id);
       const flag=document.body.innerText.match(/NaN|undefined|Infinity|\[object Object\]/g);
       const detailed=compare||($('fills').tBodies[0].rows.length===count&&$('marks').tBodies[0].rows.length>0);
       const summary=amount(document.querySelector('.summary strong').textContent);
       const clipped=document.documentElement.scrollWidth>window.innerWidth;
       const sel=$('account').value===k&&$('cost').value===c&&$('year').value===y;
       return {sel,net,count,summary,detailed,clipped,flag,repeated:empty.length-new Set(empty).size,scenarios:$('scenarios').tBodies[0].rows.length,years:a.length};
      },{k,y,c,compare});
      assert.deepEqual(errors,[]);
      assert.ok(result.net===result.summary&&result.sel&&result.detailed&&!result.clipped&&!result.flag&&!result.repeated&&
        result.scenarios===20&&result.years===(y==='2021'?6:4),JSON.stringify({k,y,c,result}));
      stats.views++;
      stats.rows+=result.count;
      await page.locator('#chart').hover({position:{x:220,y:65}});
      assert.ok((await page.locator('#tip').innerText()).includes('当日'));
      stats.charts++;
      if(!compare){
       await page.locator('#fills tbody tr').last().click();
       const chosen=await page.locator('#fills tr.selected').getAttribute('data-id');
       assert.ok((await page.locator('#pick > h3').first().innerText()).includes(chosen));
       assert.equal(await page.locator('#delays tbody tr').count(),3);
       stats.drilldowns++;
      }
     }
    }
   }
   assert.ok((await page.locator('#rolls tbody tr').count())>0);
   await page.locator('#contracts summary').click();
   assert.ok(await page.locator('#rolls').isVisible());
  }
  await page.setViewportSize({width:1200,height:820});
  await page.goto(url('compare'));
  await page.locator('#drop').evaluate(t=>{t.closest('details').open=true});
  await page.locator('#drop a').filter({hasText:'2023-04-24'}).click();
  await page.waitForURL('**/report.html#*');
  assert.match(await page.locator('#pick > h3').first().innerText(),/2023-04-24.*生猪/);
  assert.equal(await page.locator('#marks tbody tr').count(),20);
  stats.links++;
  await page.goto(url('compare'));
  await page.getByText('查看生猪成交',{exact:false}).first().click();
  await page.waitForURL('**/report.html#*');
  assert.equal(await page.locator('#fills tbody tr').count(),17);
  assert.equal(await page.locator('#product').inputValue(),'DCE.lh');
  stats.links++;
  await page.fill('#date','2023-04-24');
  assert.equal(await page.locator('#fills tbody tr').count(),1);
  await page.selectOption('#kind','loss');
  assert.equal(await page.locator('#fills tbody tr').count(),0);
  await page.click('#reset');
  assert.equal(await page.locator('#fills tbody tr').count(),172);
  await page.goto(url('compare'));
  await page.locator('#comparison tr[data-id="FB"]').click();
  assert.equal(await page.locator('#account').inputValue(),'FB');
  assert.equal(await page.locator('#hog').count(),0);
  await page.locator('#switch a').click();
  await page.waitForURL('**/report.html#*');
  await page.selectOption('#kind','late');
  assert.equal(await page.locator('#fills tbody tr').count(),29);
  stats.links++;
  assert.deepEqual(errors,[]);
  assert.equal(stats.pages,7);
  assert.equal(stats.views,292);
  assert.equal(stats.drilldowns,184);
  console.log(JSON.stringify(stats));
 }finally{await browser.close()}
}
verify().catch(e=>{console.error(e);process.exitCode=1});
