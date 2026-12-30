// Optional client check. Execute the local report script against the actual
// result payload, including every contract, delay and cost combination.
import { readFileSync } from "node:fs";
import { strict as assert } from "node:assert";
import { runInNewContext } from "node:vm";

const html = readFileSync(new URL("./report.html", import.meta.url), "utf8");
const elements = new Map();
const ids = [...html.matchAll(/ id="([^"]+)"/g)].map(x => x[1]);
for (const id of ids) {
  assert(!elements.has(id));
  elements.set(id, {
    clientWidth: 730, style: {},
    events: {},
    addEventListener(event, callback) { this.events[event] = callback; },
  });
}
function get(id) {
  assert(elements.has(id), "Unknown element " + id);
  return elements.get(id);
}
function set(id, value) {
  const field = get(id);
  field.value = String(value);
  field.events.change({target: field});
}
const json = html.split('id="data">')[1].split("</script>")[0];
const input = JSON.parse(json);
get("data").textContent = json;
get("delay").value = "180";
get("stress").value = "1";
let resize;
const context = {
  document: {getElementById: get},
  window: {addEventListener(event, fn) { if (event === "resize") resize = fn; }},
};
runInNewContext(html.split("<script>")[1].split("</script>")[0], context, {timeout:3000});
assert.equal(input.series.length, 10);
assert.equal(input.dates.length, 53);
assert.equal(input.dates[0], "2026-10-08");
assert.equal(input.dates.at(-1), "2026-12-21");
const money = new Intl.NumberFormat("zh-CN", {minimumFractionDigits:2,maximumFractionDigits:2});
const fmt = n => money.format(Number(n)).replace("-", "−");
let checks=0;
for (const d of [60, 180, 240]) {
  set("delay", d);
  for (const k of [0, 1, 2]) {
    set("stress", k);
    for (const [index, item] of input.series.entries()) {
      set("instrument", index);
      const path = item.paths[d];
      const rows = get("rows").innerHTML;
      assert.equal(rows.split("data-row=").length-1, 10);
      assert.equal(rows.split('aria-pressed="true"').length-1, 1);
      assert(rows.includes('data-row="'+index+'" class="current"'));
      assert(get("detailTitle").textContent.includes(item.symbol));
      assert(get("curveNote").innerHTML.includes(path.interrupted?"中断":path.closed?fmt(path.net[k]):"—"));
      assert(get("scenario").textContent.includes(d/60+" 分钟"));
      assert.equal(get("trades").innerHTML.split("<tr>").length-1, Math.max(path.closed, 1));
      assert.equal(get("periods").innerHTML.split("<tr>").length-1, 6);
      for (const width of [258, 380, 1000]) {
        get("curve").clientWidth = width;
        resize();
        assert(!/undefined|NaN|Infinity/.test(get("curve").innerHTML + get("flow").innerHTML + rows));
      }
      checks++;
    }
  }
}
console.log("OK", checks, "contract/scenario selections, 3 curve widths each.");
