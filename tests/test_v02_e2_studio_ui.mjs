import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {runInNewContext} from "node:vm";
const script = readFileSync(new URL("../src/relay_v02/console_assets/studio.js", import.meta.url),"utf8");
const html = readFileSync(new URL("../src/relay_v02/console_assets/studio.html", import.meta.url),"utf8");
const css = readFileSync(new URL("../src/relay_v02/console_assets/studio.css", import.meta.url),"utf8");
assert.ok(html.includes('name="viewport"') && css.includes("@media(max-width:700px)"));
assert.ok(!script.includes("innerHTML"));
function fixture() {
  const nodes = new Map(), calls=[], replies=[], handlers={}, timers = new Map();
  let timerId=0;
  function node(id) {
    if (!nodes.has(id)) nodes.set(id,{
      textContent:"", value:"", hidden:false, disabled:false, elements:[], children:[],
      append(...children){this.children.push(...children);},
      replaceChildren(...children){this.children=children;this.textContent="";this.value=children[0]?.value || "";},
    });
    return nodes.get(id);
  }
  const context={
    document:{getElementById:node,createElement:()=>node(Symbol()),createTextNode:text=>({textContent:text})},
    window:{addEventListener:(kind,fn)=>{handlers[kind]=fn;}},
    AbortSignal,
    setInterval(fn){timers.set(++timerId,fn);return timerId;},
    clearInterval(id){timers.delete(id);},
    confirm:()=>true,
    fetch:async(path,options)=>{
      calls.push({path,options});
      let entry=await replies.shift();
      assert.notEqual(entry,undefined,"unexpected request "+path);
      const status=typeof entry === "number" ? entry : 200;
      return {status,ok:status>=200&&status<300,json:async()=>entry};
    }
  };
  runInNewContext(script,context);
  return {node,calls,replies,handlers,timers};
}
const settle=()=>new Promise(resolve=>setImmediate(resolve));
const test=fixture();
const old={session_id:"session-one",connected:true,accepting:true,viewers:[{handle:"a",display_name:"same"},{handle:"b",display_name:"same"}],comments:[],outputs:[{request_id:"r",text:"<script>no</script>",expression:"happy"}]};
test.replies.push(old);
test.handlers.pageshow();await settle();
assert.equal(test.node("caption").textContent,"<script>no</script>");
assert.equal(test.node("expression").textContent,"表情：喜び");
assert.equal(test.node("viewer").children.length,2);
assert.equal(test.node("viewer").children[0].value,"a");
assert.equal(test.node("viewer").children[1].value,"b");
test.node("comment").value="hello";
test.node("viewer").value="b";
test.replies.push({status:"ACCEPTED",sequence:1},old);
test.node("comment-form").onsubmit({preventDefault(){}});
await settle();await settle();
const comment=test.calls.find(c=>c.path==="/api/studio/comment");
assert.deepEqual(JSON.parse(comment.options.body),{handle:"b",text:"hello",session_id:"session-one"});
assert.equal(comment.options.headers["X-Relay-Console"],"manage");
test.replies.push({status:"ACCEPTED",sequence:3},{...old,floor_open:true});
test.node("floor-open").onclick();await settle();await settle();
const opened=test.calls.find(c=>c.path==="/api/studio/floor/open");
assert.deepEqual(JSON.parse(opened.options.body),{session_id:"session-one"});
assert.equal(test.node("floor-open").disabled,true);
test.replies.push({status:"STOPPING"},{...old,accepting:false});
test.node("stop").onclick();await settle();await settle();
assert.equal(test.node("stop").disabled,true);
assert.equal(test.node("status").textContent,"終了処理中");
assert.equal(test.calls.filter(c=>c.path==="/api/studio/stop").length,1);
test.replies.push(401);
await [...test.timers.values()][0]();
assert.equal(test.node("content").hidden,true);
assert.equal(test.node("caption").textContent,"まだ発話はありません。");
assert.equal(test.node("viewer").children.length,0);
assert.equal(test.node("history").children.length,0);
test.node("stop").onclick();
await settle();
assert.equal(test.calls.filter(c=>c.path==="/api/studio/stop").length,1);
test.handlers.pagehide();
assert.equal(test.timers.size,0);
console.log("PASS Studio UI: responsive shell, text-only caption, same-name handles, scoped send, STOPPING, auth purge");
