import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";
const asset = name=>readFileSync(new URL("../src/relay_v02/console_assets/"+name,import.meta.url),"utf8");
const script = asset("stage.js"), html = asset("stage.html"), css=asset("stage.css");
assert.ok(html.includes("PRIVATE PREVIEW") && html.includes("ゲーム映像：未接続"));
assert.ok(html.includes('name="viewport"') && css.includes("@media(max-width:700px)"));
assert.ok(!script.includes("innerHTML") && !html.includes("<audio"));
const elements=new Map(), handlers={}, replies=[], portraits=[], calls=[], timers=new Map(), revoked=[];
let timerId=0, blobID=0;
function node(id) {
  if (!elements.has(id)) elements.set(id,{
    textContent:"", hidden:false, children:[], attrs:{}, complete:true, naturalWidth:10,
    append(...v){this.children.push(...v);},
    replaceChildren(...v){this.children=v;},
    setAttribute(k,v){this.attrs[k]=v;},
    getAttribute(k){return this.attrs[k] ?? null;},
    removeAttribute(k){delete this.attrs[k];},
  });
  return elements.get(id);
}
const context={
  document:{getElementById:node,createElement:()=>node(Symbol()),createTextNode:text=>({textContent:text})},
  window:{addEventListener:(kind,fn)=>{handlers[kind]=fn;}},
  AbortSignal,
  URL:{createObjectURL:()=>("blob:fixture-"+(++blobID)),revokeObjectURL:value=>revoked.push(value)},
  setInterval(fn){timers.set(++timerId,fn);return timerId;},
  clearInterval(id){timers.delete(id);},
  fetch:async(path,options)=>{
    calls.push({path,options});
    const entry=await (path==="/api/studio/portrait"?portraits:replies).shift();
    if (entry instanceof Error) throw entry;
    assert.notEqual(entry,undefined,"unexpected request");
    const status=typeof entry === "number" ? entry : 200;
    return {
      status,ok:status>=200&&status<300,json:async()=>entry,
      headers:{get:k=>k==="Content-Type"?"image/png":entry.version},
      blob:async()=>({fixture:true})
    };
  }
};
runInNewContext(script,context);
const settle=()=>new Promise(resolve=>setImmediate(resolve));
const tick=async entry=>{replies.push(entry); await [...timers.values()][0]();await settle();};
const A="a".repeat(64), B="b".repeat(64), C="c".repeat(64);
const old={active:true,name:"リルム",portrait_version:A,comments:[{display_name:"<script>",text:"<b>not HTML</b>"}],
  latest:{text:"<script>caption</script>",expression:"happy"}};
replies.push(old);portraits.push({version:A});
handlers.pageshow();await settle();
assert.equal(node("stage").hidden,false);
assert.equal(node("name").textContent,"リルム");
assert.equal(node("comments").children[0].children[0].textContent,"<script>");
assert.equal(node("comments").children[0].children[1].textContent,"<b>not HTML</b>");
assert.equal(node("speech").textContent,"<script>caption</script>");
assert.equal(node("expression").textContent,"表情：喜び");
assert.equal(node("portrait").getAttribute("src"),"blob:fixture-1");
node("portrait").onload();assert.equal(node("portrait").hidden,false);
await tick(old);assert.equal(blobID,1); // no unnecessary asset replay
// Restart at the same port without observing an inactive poll. Old asset
// must be removed immediately, and the new version must be correlated.
let newer;
portraits.push(new Promise(resolve=>{newer=resolve;}));
await tick({...old,portrait_version:B,comments:[],latest:null});
assert.equal(node("portrait").hidden,true);
assert.equal(node("portrait").getAttribute("src"),null);
assert.deepEqual(revoked,["blob:fixture-1"]);
newer({version:B});await settle();
assert.equal(node("portrait").getAttribute("src"),"blob:fixture-2");
node("portrait").onload();assert.equal(node("portrait").hidden,false);
// Late older request must not recreate an image after STOP.
let delayed;portraits.push(new Promise(resolve=>{delayed=resolve;}));
await tick({...old,portrait_version:C});
await tick({active:false,name:null,portrait_version:null,comments:[],latest:null});
delayed({version:C});await settle();
assert.equal(blobID,2);
assert.equal(node("stage").hidden,true);
assert.equal(node("portrait").getAttribute("src"),null);
node("portrait").onload();assert.equal(node("portrait").hidden,true);
assert.equal(node("comments").children.length,0);
assert.equal(node("speech").textContent,"まだ発話はありません。");
// Wrong version is rejected even when returned with HTTP200.
portraits.push({version:B});await tick(old);
assert.equal(node("portrait").getAttribute("src"),null);
assert.equal(blobID,2);
await tick({...old,portrait_version:null,comments:[],latest:null});
assert.equal(node("stage").hidden,false);assert.equal(node("portrait").hidden,true);
assert.equal(node("speech").textContent,"まだ発話はありません。");
await tick(401);
assert.equal(node("stage").hidden,true);assert.equal(node("name").textContent,"Private Stage");
portraits.push(401);await tick(old);
assert.equal(node("stage").hidden,true); // auth lost after status but before portrait
portraits.push({version:A});await tick(old);await tick(new Error("offline"));
assert.equal(node("stage").hidden,true);assert.equal(node("comments").children.length,0);
let complete;
replies.push(new Promise(resolve=>{complete=resolve;}));
const inflight=[...timers.values()][0]();
handlers.pagehide();
complete(old);await inflight;
assert.equal(node("stage").hidden,true);assert.equal(node("comments").children.length,0);
assert.equal(timers.size,0);
replies.push({...old,portrait_version:null,comments:[],latest:null});handlers.pageshow();await settle();
assert.equal(node("stage").hidden,false);assert.equal(node("speech").textContent,"まだ発話はありません。");
assert.ok(calls.every(call=>["/api/studio/presentation","/api/studio/portrait"].includes(call.path)
  && !call.options.method && call.options.cache==="no-store"));
handlers.pagehide();assert.equal(timers.size,0);
assert.deepEqual(revoked,["blob:fixture-1","blob:fixture-2","blob:fixture-3"]);
console.log("PASS E3 owner-only stage projection, current versioned portrait, STOP/revoke/offline/stale response clear, no commands or audio");
