// Local desktop smoke and interaction test. Use the operator's installed Playwright and browser.
'use strict';
const assert=require('node:assert/strict');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {chromium}=require(process.env.PW?path.dirname(process.env.PW):'playwright');
const files=['compare','report',...['DCE.pp','SHFE.cu','DCE.lh','CZCE.CF','DCE.y'].map(p=>'products/'+p+'-report')];
const stats={pages:0,views:0,details:0,filters:0,charts:0};
async function check(){
 const browser=await chromium.launch({headless:true,...(process.env.CHROME?{executablePath:process.env.CHROME}:{})});
 try{
  const context=await browser.newContext({offline:true,locale:'zh-CN',viewport:{width:1440,height:920}});
  const errors=[];
  const page=await context.newPage();
  page.on('pageerror',e=>errors.push(e.message));
  page.on('request',r=>{if(!r.url().startsWith('file:'))errors.push('network')});
  for(const file of files){
   await page.goto(pathToFileURL(path.resolve(__dirname,file+'.html')).href);
   assert.equal(await page.locator('h1').count(),1);
   for(const w of [1280,1440]){
    await page.setViewportSize({width:w,height:900});
    const fit=await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth&&
     [...document.querySelectorAll('.cards>div,.controls>div,header>div')].every(v=>v.clientWidth>=v.scrollWidth-1));
    assert(fit,file+' desktop fit '+w)
   }
   const n=await page.locator('#policy option').count();
   assert.equal(n,file.includes('/')?16:90);
   if(file==='compare'){
    await page.selectOption('#group','near');
    const atTarget=await page.locator('#compare-table tbody tr').evaluateAll(rows=>rows.map(row=>Number(row.cells[1].innerText)));
    assert(atTarget.length&&atTarget.every(a=>a>=45&&a<=55));
    await page.selectOption('#group','all');
    await page.locator('#compare-table tr[data-act="pick|end.two"] button').click();
    assert.equal(await page.locator('#policy').inputValue(),'end.two');
    await page.selectOption('#year','2023');await page.selectOption('#fee','base');
    await page.locator('#jump').click();
    await page.waitForURL(/report\.html#n=end\.two/);
    assert.deepEqual(await page.evaluate(()=>['policy','year','fee'].map(k=>document.getElementById(k).value)),['end.two','2023','base']);
    await page.goBack();await page.waitForURL(/compare\.html/);
   }
   for(let start=0;start<n;start+=10){
    const r=await page.evaluate(([lo,hi])=>{
      let checks=0,details=0,filters=0,charts=0;
      const ok=(b,k)=>{if(!b)throw Error(k+' '+document.querySelector('#policy').value)};
      const choose=(id,i)=>{
        const node=document.getElementById(id);node.selectedIndex=i;node.dispatchEvent(new Event('change',{bubbles:true}));
      };
      for(let i=lo;i<hi;i++){
        choose('policy',i);
        for(const y of [0,1]){
          choose('year',y);
          for(const c of [0,1]){
            choose('fee',c);
            const title=document.querySelector('h1').textContent;
            ok(title.length>=3&&document.querySelectorAll('#annual tbody tr').length===(y?4:6),'YEARS');
            ok(document.querySelectorAll('.plot polyline').length>=1,'CHART');
            charts++;
            ok(!/NaN|undefined|Infinity/.test(document.querySelector('main').textContent),'NUMERIC');
            if(document.body.dataset.mode==='report'){
              const rows=document.querySelectorAll('#records tbody tr');
              if(rows.length){
                rows[rows.length-1].querySelector('button').click();
                ok(!document.querySelector('#inspect').hidden&&document.querySelector('#marks td'),'INSPECT');
                details++;
              }
              choose('show',5);
              ok(document.querySelector('#inspect').hidden,'REJECTS');
              filters++;
            }else if(document.getElementById('baseline')){
              choose('baseline',0);ok(document.querySelector('#effect table'),'INTERACTION');filters++;
            }
            checks++;
          }
        }
      }
      return {views:checks,details,filters,charts};
    },[start,Math.min(n,start+10)]);
    for(const [k,v] of Object.entries(r))stats[k]+=v;
   }
   if(file==='report'){
    await page.selectOption('#policy','end.dynamic');await page.selectOption('#year','2021');
    await page.selectOption('#fee','stress');
    await page.locator('#annual button').filter({hasText:'2024'}).click();
    assert.equal(await page.locator('#records tbody tr').count(),50);
    await page.click('#reset');await page.selectOption('#show','over');
    assert.equal(await page.locator('#records tbody tr').count(),10);
    await page.fill('#search','2023-03-20');
    assert.equal(await page.locator('#records tbody tr').count(),1);
    assert((await page.locator('#inspect').innerText()).includes('4,167.28'));
    await page.click('#reset');await page.selectOption('#role','swing');
    assert.equal(await page.locator('#records tbody tr').count(),41);
    await page.selectOption('#show','rejects');
    assert.equal(await page.locator('#records tbody tr').count(),50);
   }
   stats.pages++;
   assert.deepEqual(errors,[]);
   console.log(file,n,'verified');
  }
  assert.equal(stats.views,1040);
  console.log('Offline desktop',JSON.stringify(stats));
 }finally{await browser.close()}
}
check().catch(e=>{console.error(e.message);process.exitCode=1});
