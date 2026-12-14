import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/relay_v02/console_assets/console.js", import.meta.url), "utf8");

function fixture(authRequired, coarse = false) {
  const elements = new Map(), timers = new Map(), responses = [], calls = [];
  let serial = 0;
  function get(id) {
    if (!elements.has(id)) elements.set(id, {
      value: "", textContent:"", dataset:{}, children:[], disabled:false,
      hidden:["logout","login","auth-message"].includes(id),
      replaceChildren() { this.children = []; this.textContent = ""; },
      setAttribute() {},
    });
    return elements.get(id);
  }
  get("save").dataset.op = "save";
  const document = {
    hidden:false, body:{dataset:{authRequired:String(authRequired)}},
    querySelectorAll:(selector) => selector === "[data-op]" ? [get("save")] : [], addEventListener() {}, getElementById:get,
  };
  const context = {
    document, AbortController, AbortSignal,
    matchMedia: () => ({matches:coarse}),
    setTimeout(fn, delay) { timers.set(++serial, {fn, delay}); return serial; },
    clearTimeout(id) { timers.delete(id); },
    fetch: async (path, options) => {
      calls.push({path, options});
      const entry = responses.shift();
      assert.notEqual(entry, undefined, "unexpected fetch " + path);
      const status = typeof entry === "number" ? entry : 200;
      return {status, ok: status >= 200 && status < 300,
        json:async () => typeof entry === "number" ? {status:"STOPPED"} : entry};
    },
  };
  return {
    get, timers, responses, calls,
    start() { runInNewContext(source, context); },
    async advancePoll(name = "poll") {
      const item = [...timers.entries()].find(([, timer]) => timer.fn.name === name);
      assert.ok(item, "expected a scheduled poll");
      timers.delete(item[0]); await item[1].fn();
    },
  };
}

const settle = () => new Promise(resolve => setImmediate(resolve));

// An enforced 401 purges both visible details and receipt, and is not retried.
const authed = fixture(true);
authed.responses.push(200);
authed.start();
await settle();
authed.get("report").textContent = "private report";
authed.get("extra").textContent = "private prompt";
authed.get("receipt").textContent = "private receipt";
authed.responses.push(401);
await authed.advancePoll();
assert.equal(authed.get("report").textContent, "");
assert.equal(authed.get("extra").textContent, "");
assert.equal(authed.get("receipt").textContent, "");
assert.equal(authed.get("login").hidden, false);
assert.equal(authed.timers.size, 0);
const before = authed.calls.length;
await authed.get("refresh").onclick();
assert.equal(authed.calls.length, before);

// Wrong login retains the lock; explicit success starts one new status read.
authed.responses.push(401);
authed.get("password").value = "wrong";
await authed.get("login").onsubmit({preventDefault() {}});
assert.equal(authed.get("password").value, "");
assert.equal(authed.timers.size, 0);
authed.responses.push(200, 200);
authed.get("password").value = "fixture";
await authed.get("login").onsubmit({preventDefault() {}});
await settle();
assert.deepEqual(authed.calls.slice(-2).map(x => x.path), ["/api/auth/login","/api/self/inspect/overview"]);
assert.equal(authed.get("logout").hidden, false);
assert.equal(authed.get("login").hidden, true);

// A management call that loses auth is not retried or shown as success.
authed.responses.push(401);
await authed.get("save").onclick();
assert.equal(authed.calls.filter(call => call.path === "/api/self/save").length, 1);
assert.equal(authed.get("receipt").textContent, "");
assert.equal(authed.timers.size, 0);
authed.responses.push(200, 200);
authed.get("password").value = "fixture";
await authed.get("login").onsubmit({preventDefault() {}});
await settle();

// Failure does not claim success or resume polling; a person can retry logout.
authed.responses.push(503);
await authed.get("logout").onclick();
assert.match(authed.get("auth-message").textContent, /確認できません/);
assert.equal(authed.timers.size, 0);
authed.responses.push(200);
await authed.get("logout").onclick();
assert.equal(authed.get("login").hidden, false);
assert.equal(authed.get("logout").hidden, true);
assert.equal(authed.timers.size, 0);

// Default local mode keeps ordinary polling and does not show auth controls.
const local = fixture(false);
local.responses.push(200);
local.start();
await settle();
assert.equal(local.get("login").hidden, true);
assert.equal(local.get("logout").hidden, true);
assert.equal(local.timers.size, 1);
assert.deepEqual(local.calls.map(x => x.path), ["/api/self/inspect/overview"]);

// The Paper panel is independent of Self status. A response never implies a
// player read it. Losing authentication clears messages and unsent text.
const panel = fixture(true);
panel.responses.push(200);
panel.start();
await settle();
assert.equal(panel.calls.length, 1);
const view = {read:"OK", can_send:true, messages:[{speaker:"A", text:"<b>public text</b>"}]};
panel.responses.push(view);
await panel.get("chat-toggle").onclick();
assert.equal(panel.get("chat-log").textContent, "A　<b>public text</b>");
assert.equal(panel.get("chat-send").disabled, false);
const send = async text => {
  panel.get("chat-text").value = text;
  await panel.get("chat-send").onclick();
};
await send(" /stop");
assert.equal(panel.calls.length, 2);
panel.responses.push({status:"UNKNOWN"});
await send("はじめよう！");
assert.match(panel.get("chat-result").textContent, /自動再送はしません/);
const post = panel.calls.at(-1);
assert.equal(post.path, "/api/paper/chat");
assert.equal(post.options.method, "POST");
assert.deepEqual(JSON.parse(post.options.body), {text:"はじめよう！"});
assert.equal(panel.get("chat-text").value, "");
panel.responses.push(401);
await send("次の質問");
assert.equal(panel.get("paper-chat").hidden, true);
assert.equal(panel.get("chat-log").textContent, "");
assert.equal(panel.get("chat-text").value, "");
assert.equal(panel.get("chat-result").textContent, "");
assert.equal(panel.timers.size, 0);
assert.equal(panel.calls.filter(item => item.options.method === "POST").length, 2);

local.responses.push({read:"UNAVAILABLE", can_send:false, messages:[]});
await local.get("chat-toggle").onclick();
assert.equal(local.get("chat-send").disabled, true);
assert.equal(local.get("chat-text").disabled, true);
assert.match(local.get("chat-source").textContent, /未接続/);
local.get("chat-close").onclick();
assert.equal(local.get("paper-chat").hidden, true);
assert.equal(local.timers.size, 1);

// IME confirmation, form submission and soft-keyboard Enter are NOT send gestures.
const desktop = fixture(true);
desktop.responses.push(200, view);
desktop.start();
await settle();
await desktop.get("chat-toggle").onclick();
const draft = desktop.get("chat-text"), form = desktop.get("chat-form"), button = desktop.get("chat-send");
const enter = {key:"Enter", preventDefault() {}};
draft.value = "こんにちは";
draft.oncompositionstart();
assert.equal(button.disabled, true);
await draft.onkeydown(enter);
await draft.onkeydown({...enter, isComposing:true});
await form.onsubmit(enter);
await button.onclick();
draft.oncompositionend();
await draft.onkeydown({...enter, keyCode:229});
await draft.onkeydown({...enter, isComposing:true});
await draft.onkeydown({...enter, repeat:true});
await form.onsubmit(enter);
assert.equal(desktop.calls.length, 2);
assert.equal(draft.value, "こんにちは");
desktop.get("chat-close").onclick();
desktop.responses.push(view);
await desktop.get("chat-toggle").onclick();
assert.equal(draft.value, "こんにちは");
desktop.responses.push({status:"ACCEPTED"});
await draft.onkeydown(enter);
assert.equal(desktop.calls.filter(item => item.options.method === "POST").length, 1);
assert.equal(draft.value, "");
draft.value = "消えてほしい下書き";
desktop.get("chat-close").onclick();
desktop.responses.push(401);
await desktop.advancePoll();
assert.equal(draft.value, "");

const phone = fixture(true, true);
phone.responses.push(200, {...view, first:"a"});
phone.start();
await settle();
await phone.get("chat-toggle").onclick();
phone.get("chat-text").value = "一緒に行く？";
await phone.get("chat-text").onkeydown(enter);
await phone.get("chat-form").onsubmit(enter);
assert.equal(phone.calls.length, 2);
phone.responses.push({status:"ACCEPTED"});
await phone.get("chat-send").onclick();
assert.equal(phone.calls.filter(item => item.options.method === "POST").length, 1);

// While the reader is above the bottom, do not replace or reposition the log.
const log = phone.get("chat-log");
Object.assign(log, {scrollTop:20, scrollHeight:400, clientHeight:200});
const newer = {...view, first:"b", messages:[{speaker:"B", text:"newer"}]};
phone.responses.push(newer);
await phone.advancePoll("readChat");
assert.equal(phone.calls.at(-1).path, "/api/paper/chat?first=a");
assert.equal(log.textContent, "A　<b>public text</b>");
assert.equal(log.scrollTop, 20);
assert.match(phone.get("chat-source").textContent, /過去を表示中/);
log.scrollTop = 200;
phone.responses.push({...newer, gap:true});
await phone.advancePoll("readChat");
assert.equal(phone.calls.at(-1).path, "/api/paper/chat?first=a");
assert.equal(log.textContent, "B　newer");
assert.equal(log.scrollTop, 400);
assert.match(phone.get("chat-source").textContent, /保持範囲外/);
phone.responses.push({...newer, messages:Array(205).fill({speaker:"B", text:"same"})});
await phone.advancePoll("readChat");
assert.equal(phone.calls.at(-1).path, "/api/paper/chat?first=b");
assert.equal(log.textContent.split("\n").length, 200);
