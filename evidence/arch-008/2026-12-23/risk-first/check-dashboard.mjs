// Run the generated standalone page in memory without opening the browser or making a connection.
import { readFileSync } from 'node:fs';
import { strict as assert } from 'node:assert';
import { gunzipSync } from 'node:zlib';
import { runInNewContext } from 'node:vm';

const file = process.argv[2] || new URL('./report.html', import.meta.url);
const html = readFileSync(file, 'utf8');
const ui = new Map();
const get = id => {
  assert(ui.has(id), 'missing element '+id);
  return ui.get(id);
};
function buttons(content) {
  return Array.from(content.matchAll(/<button data-name="([^"]+)"/g), match => ({
    dataset:{ name:match[1] },
    setAttribute(n,v) { assert.equal(n,'aria-pressed'); this.on=v==='true' },
    closest(name) {
      if (name==='tr') {
        return { classList:{toggle:(type,on)=>{ assert.equal(type,'chosen');assert.equal(this.on,on) }} };
      }
      assert.equal(name,'button[data-name]');
      return this;
    }
  }));
}
for (const m of html.split('<script>')[0].matchAll(/ id="([^"]+)"/g)) {
  const id=m[1];
  assert(!ui.has(id));
  ui.set(id,{
    clientWidth: 782, value: '', hidden:false, textContent:'', _html:'',
    get innerHTML(){ return this._html },
    set innerHTML(v){ this._html=v; if(id==='list')this.buttons=buttons(v) },
    querySelectorAll(q){ assert.equal(q,'button');return this.buttons },
    getBoundingClientRect(){ return {left:18} },
    setAttribute(n,v){ this[n]=v }
  });
}
assert.match(html,/default-src 'none'/);
assert(!/\bhttps?:\/\//.test(html));
const contents = html.split('id="compressed">')[1].split('</script>')[0];
get('compressed').textContent = contents;
const m = JSON.parse(gunzipSync(Buffer.from(contents,'base64')).toString());
const script = html.split('<script>')[1].split('</script>')[0];
assert(!/\b(?:fetch|XMLHttpRequest|WebSocket|localStorage|sessionStorage|eval|Worker)\b/.test(script));
const full = !process.argv.includes('--preview');
if(full){
  assert.deepEqual(Object.keys(m.charts),['known','recent','walk']);
  assert.deepEqual(Object.values(m.charts).map(q=>Object.keys(q).length),[11,11,10]);
  assert.equal(m.choice.model_calls,0);
  assert.deepEqual(m.choice.model_ready,[]);
  assert.deepEqual(m.choice.simulation_activations,[]);
  assert.equal(m.choice.trading_authority,false);
}
let resize;
class ResizeObserver {
  constructor(f){ resize=f }
  observe(target){ assert.equal(target,get('plot')) }
}
await runInNewContext(script,{
  document:{getElementById:get},atob,Blob,Response,DecompressionStream,ResizeObserver
});
assert.equal(get('result').hidden,false);
assert.equal(get('loading').hidden,true,get('loading').textContent);
const choose = (id,v) => {
  assert(get(id).innerHTML.includes('value="'+v+'"'));
  get(id).value = v;
  get(id).onchange();
};
let checks=0, cash=0, selections=0;
const money=n=>(n<0?'−':n>0?'+':'')+(Math.abs(n)/100).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
const selected=()=>get('list').buttons.filter(b=>b.on).map(b=>b.dataset.name);
for (const [period,books] of Object.entries(m.charts)) {
  choose('period',period);
  const cases=Object.keys(Object.values(books)[0].cases);
  if(full)assert.equal(cases.length,period==='walk'?3:12);
  for(const k of cases){
    choose('scenario',k);
    for(const [p,r] of Object.entries(books)){
      if(checks%2)choose('product',p);
      else get('list').onclick({target:get('list').buttons.find(b=>b.dataset.name===p)});
      assert.deepEqual(selected(),[p]);
      assert.equal(get('product').value,p);
      assert(get('title').textContent.includes(m.products[p]));
      assert(get('title').textContent.includes(m.cases[k]));
      const state = r.cases[k];
      assert.equal(get('net').textContent,money(state.net)+' 元');
      assert.equal(state.trades,state.legs.length);
      assert.equal(state.stages.filled||0,state.trades);
      assert.equal(state.gross - state.slip - state.fee - state.adjustment,state.net);
      const tape = state.legs.map(i=>m.rows[i]);
      let total=0, prev='';
      for(const t of tape){
        assert(t[0]>=prev && t[0]>=r.first && t[0]<=r.last);
        assert(p==='portfolio'||p===t[1]);
        assert.equal(t[8]-t[9]-t[10]-t[11],t[12]);
        assert(t[13]>=t[14]&&t[14]>=t[22]);
        total+=t[12]; prev=t[0];
      }
      assert.equal(total,state.net);
      get('plot').clientWidth=[286,490,888][checks%3];
      resize();
      assert.equal((get('plot').innerHTML.match(/<svg /g)||[]).length,1);
      assert.equal(get('scrub').hidden,!state.trades);
      if(tape.length) {
        function check(i){
          const t=tape[i];
          const shown=get('detail').textContent;
          assert.equal(get('index').value,String(i+1));
          assert(shown.includes(t[2])&&shown.includes(t[5])&&shown.includes(t[6]));
          assert(shown.includes(money(t[12])+' 元'));
          assert(get('ordinal').textContent.includes(t[0]));
          assert(get('risk').textContent.includes(money(t[13]).replace('+','')));
          selections++;
        }
        check(tape.length-1);
        assert.equal(get('next').disabled,true);
        get('index').value='1'; get('index').oninput(); check(0);
        assert.equal(get('back').disabled,true);
        if(tape.length>1){
          get('next').onclick(); check(1);
          get('back').onclick(); check(0);
        }
        get('plot').onclick({clientX:2000}); check(tape.length-1);
      } else {
        assert.equal(get('detail').textContent,'');
        assert.equal(get('cost').textContent,'');
        assert.equal(get('risk').textContent,'');
        cash++;
      }
      for(const [id,u] of ui) {
        if(id==='compressed') continue;
        assert(!/undefined|NaN|Infinity|\[object Object\]/.test(u.innerHTML+' '+u.textContent),id);
      }
      checks++;
    }
  }
}
if(full)assert.equal(checks,294);
console.log(JSON.stringify({views:checks,cash,trade_selections:selections,distinct_rows:m.rows.length}));
