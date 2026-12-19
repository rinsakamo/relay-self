import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

const source = readFileSync(new URL("../src/relay_v02/console_assets/console.js", import.meta.url), "utf8");

function fixture(authRequired, coarse = false, paperManagement = false) {
  const elements = new Map(), timers = new Map(), responses = [], calls = [];
  const prompts = [], approvals = [];
  let serial = 0;
  function get(id) {
    if (!elements.has(id)) elements.set(id, {
      value: "", textContent:"", dataset:{}, children:[], disabled:false,
      hidden:["logout","login","auth-message"].includes(id),
      replaceChildren() { this.children = []; this.textContent = ""; },
      append(...items) { this.children.push(...items); this.lastChild = items.at(-1); },
      setAttribute() {}, removeAttribute() {},
    });
    return elements.get(id);
  }
  get("save").dataset.op = "save";
  get("nav-runtime").dataset.target = "runtime";
  get("nav-overview").dataset.target = "overview";
  const document = {
    hidden:false, body:{dataset:{authRequired:String(authRequired), paperManagement:String(paperManagement)}},
    createElement:name => get(Symbol(name)),
    querySelectorAll:(selector) => selector === "[data-op]" ? [get("save")] :
      selector === "nav button" ? [get("nav-runtime"), get("nav-overview")] : [],
    addEventListener() {}, getElementById:get,
  };
  const context = {
    document, AbortController, AbortSignal,
    confirm(message) { prompts.push(message); return approvals.shift() ?? false; },
    matchMedia: () => ({matches:coarse}),
    setTimeout(fn, delay) { timers.set(++serial, {fn, delay}); return serial; },
    clearTimeout(id) { timers.delete(id); },
    fetch: async (path, options) => {
      calls.push({path, options});
      const entry = await responses.shift();
      assert.notEqual(entry, undefined, "unexpected fetch " + path);
      const status = typeof entry === "number" ? entry : 200;
      return {status, ok: status >= 200 && status < 300,
        json:async () => typeof entry === "number" ? {status:"STOPPED"} : entry};
    },
  };
  return {
    get, timers, responses, calls, prompts, approvals,
    start() { runInNewContext(source + '\n;globalThis.renderCognition = v => { active = "cognition"; render(v); };', context); },
    render(value) { context.renderCognition(value); },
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
panel.responses.push({status:"BUSY"});
await send("あとで送る下書き");
assert.match(panel.get("chat-result").textContent, /送信していません/);
assert.equal(panel.get("chat-text").value, "あとで送る下書き");
panel.responses.push(view);
await panel.advancePoll("readChat");
assert.equal(panel.calls.filter(item => item.options.method === "POST").length, 2);
assert.equal(panel.get("chat-text").value, "あとで送る下書き");
panel.responses.push({status:"ACCEPTED"});
await panel.get("chat-send").onclick();
assert.equal(panel.get("chat-text").value, "");
assert.deepEqual(JSON.parse(panel.calls.at(-1).options.body), {text:"あとで送る下書き"});
panel.responses.push(401);
await send("次の質問");
assert.equal(panel.get("paper-chat").hidden, true);
assert.equal(panel.get("chat-log").textContent, "");
assert.equal(panel.get("chat-text").value, "");
assert.equal(panel.get("chat-result").textContent, "");
assert.equal(panel.timers.size, 0);
assert.equal(panel.calls.filter(item => item.options.method === "POST").length, 4);

// A delayed definite BUSY cannot restore a previous authentication's draft.
const expiredChat = fixture(true);
expiredChat.responses.push(200, view);
expiredChat.start();
await settle();
await expiredChat.get("chat-toggle").onclick();
let releaseBusy;
expiredChat.responses.push(new Promise(resolve => { releaseBusy = resolve; }));
expiredChat.get("chat-text").value = "以前の認証の下書き";
const pendingSend = expiredChat.get("chat-send").onclick();
expiredChat.responses.push(401);
await expiredChat.advancePoll();
releaseBusy({status:"BUSY"});
await pendingSend;
assert.equal(expiredChat.get("chat-text").value, "");
assert.equal(expiredChat.get("chat-result").textContent, "");
assert.equal(expiredChat.calls.filter(item => item.options.method === "POST").length, 1);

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

// RC10: no prompt polling, wrong/superseded IDs and responses never shown.
const decisions = fixture(false);
decisions.responses.push(200);
decisions.start();
await settle();
const one = "1".repeat(32), two = "2".repeat(32), three = "3".repeat(32);
const record = (a = one, b = two, enabled = true) => ({
  status:"OK", session_id:"session",
  data:{
    latest:{decision_id:a, has_input:enabled, profile:"PICK", usage:{input_tokens:12, output_tokens:1},
      candidates:[{},{}], presented:{A:{}, B:{}, C:"DEFER"}, run_id:"picker", applied_run_id:"eater"},
    latest_think:{decision_id:b, has_input:enabled, profile:"THINK_REPLY"}
  }
});
const delivered = (decision_id, level) => ({
  status:"OK", session_id:"session",
  data:{decision_id, level, messages:[{role:"system", content:"instrument"}, {role:"user",content:"<i>text</i>"}]}
});
const l1 = decisions.get("prompt"), l2 = decisions.get("think-prompt"), extra = decisions.get("extra");
decisions.render(record(one,two,false));
assert.ok(l1.hidden && l2.hidden);
decisions.render(record());
assert.equal(decisions.calls.length, 1);
assert.match(decisions.get("metrics-body").textContent, /入力 12/);
assert.match(decisions.get("metrics-body").textContent, /抽出候補 2 件 · 提示 3 件/);
const selection = decisions.get("report").children.find(n => n.dataset.name.startsWith("L1"));
assert.match(selection.lastChild.textContent, /picker/);
assert.match(selection.lastChild.textContent, /eater/);
assert.match(decisions.get("metrics-body").textContent, /未計測/);
decisions.responses.push(delivered(two, "L2"));
await l2.onclick();
assert.equal(decisions.calls.at(-1).path, "/api/self/inspect/cognition?prompt=" + two);
assert.match(extra.textContent, /<i>text<\/i>/);
decisions.render(record(three,two));
assert.match(extra.textContent, /instrument/); // L1 advancement does not invalidate L2.
decisions.render(record(three,one));
assert.equal(extra.textContent, "");
decisions.responses.push(delivered(two, "L1"));
await l1.onclick();
assert.doesNotMatch(extra.textContent, /instrument/);
await l1.onclick();
assert.equal(extra.hidden, true);
decisions.responses.push(delivered(three, "L1"));
const oldRequest = l1.onclick();
decisions.render(record(two,one));
await oldRequest;
assert.equal(extra.textContent, "");
decisions.responses.push({...delivered(two,"L1"), session_id:"previous"});
await l1.onclick();
assert.doesNotMatch(extra.textContent, /instrument/);
decisions.render({status:"STOPPED"});
assert.equal(extra.textContent, "");
assert.equal(decisions.get("metrics-body").textContent, "");
assert.ok(l1.hidden && l2.hidden);
const secure = fixture(true);
secure.responses.push(200);
secure.start();
await settle();
secure.render(record());
assert.ok(secure.get("prompt").hidden && secure.get("think-prompt").hidden);
await secure.get("prompt").onclick();
assert.equal(secure.calls.length, 1);


// A real management-page visit never arms an ownerless HTTP or HTTPS app.
for (const authenticated of [false,true]) {
  const readOnly = fixture(authenticated);
  readOnly.responses.push(200);
  readOnly.start();
  await settle();
  readOnly.responses.push(200, 200);
  readOnly.get("nav-runtime").onclick();
  await settle();
  assert.equal(readOnly.get("paper-management").hidden, false);
  assert.equal(readOnly.get("paper-world-start").disabled, true);
  assert.equal(readOnly.get("paper-world-stop").disabled, true);
  assert.match(readOnly.get("paper-world-state").textContent, /管理先未設定/);
  assert.equal(readOnly.calls.some(({path}) => path.startsWith("/api/paper/")), false);
}

const managed = fixture(true, false, true);
managed.responses.push(200);
managed.start();
await settle();
const stopped = {status:"STOPPED", can_start:true, can_shutdown:false};
const stopping = {status:"STOPPING", can_start:false, can_shutdown:false};
const running = {status:"RUNNING", players:null, can_start:false, can_shutdown:true,
  confirmation:"a".repeat(32), extra_confirmation:true};
const worldStart = managed.get("paper-world-start"), worldStop = managed.get("paper-world-stop");
const worldReceipt = managed.get("paper-world-receipt");
const pushStatus = view => managed.responses.push(view, 200, 200);
pushStatus(stopped);
managed.get("nav-runtime").onclick();
await settle();
assert.equal(worldStart.disabled, false);
assert.equal(worldStop.disabled, true);
assert.equal(managed.calls.filter(({path}) => path === "/api/paper/status").length, 1);

let releaseStart;
managed.responses.push(new Promise(resolve => { releaseStart = resolve; }));
const pendingStart = worldStart.onclick();
await worldStart.onclick();
assert.equal(worldStart.disabled, true);
assert.equal(managed.calls.filter(({path}) => path === "/api/paper/start").length, 1);
pushStatus(stopping);
releaseStart({status:"UNKNOWN"});
await pendingStart;
await settle();
assert.match(worldReceipt.textContent, /確認できません。.*自動再送/);
assert.equal(worldStart.disabled, true);
assert.equal(worldStop.disabled, true);
assert.deepEqual(JSON.parse(managed.calls.find(({path}) => path === "/api/paper/start").options.body), {});

pushStatus({status:"RUNNING", players:1, can_start:false, can_shutdown:false}); // Observed, not owned.
await managed.advancePoll();
assert.equal(worldStart.disabled, true);
assert.equal(worldStop.disabled, true);
assert.match(managed.get("paper-world-state").textContent, /この画面からは操作できません/);
pushStatus({...running, confirmation:"invalid"});
await managed.advancePoll();
assert.equal(worldStop.disabled, true);
pushStatus(running);
await managed.advancePoll();
assert.equal(worldStop.disabled, false);
managed.approvals.push(true, false);
await worldStop.onclick();
assert.equal(managed.prompts.length, 2);
assert.equal(managed.calls.some(({path}) => path === "/api/paper/shutdown"), false);

managed.approvals.push(true, true);
managed.responses.push({status:"ACCEPTED"});
pushStatus(stopping);
await worldStop.onclick();
await settle();
assert.match(worldReceipt.textContent, /受け付けました。完了は未確認/);
const shutdown = managed.calls.find(({path}) => path === "/api/paper/shutdown");
assert.deepEqual(JSON.parse(shutdown.options.body), {
  confirmation:"a".repeat(32), confirmed:true, players_confirmed:true,
});
assert.equal(managed.calls.filter(({options}) => options.method === "POST").length, 2);

pushStatus(stopped);
await managed.advancePoll();
managed.responses.push(401);
await worldStart.onclick();
assert.equal(managed.get("paper-management").hidden, true);
assert.equal(worldStart.disabled, true);
assert.equal(worldReceipt.textContent, "");
assert.equal(managed.get("login").hidden, false);
assert.equal(managed.calls.filter(({options}) => options.method === "POST").length, 3);
assert.equal(managed.timers.size, 0);


// A delayed read from a previous visit cannot arm a control, even if the
// browser substitutes an abort-unaware fetch implementation.
const staleWorld = fixture(true, false, true);
staleWorld.responses.push(200);
staleWorld.start();
await settle();
let releaseOldWorld;
staleWorld.responses.push(new Promise(resolve => { releaseOldWorld = resolve; }), 200, 200);
staleWorld.get("nav-runtime").onclick();
await settle();
assert.equal(staleWorld.get("paper-world-start").disabled, true);
staleWorld.get("nav-overview").onclick();
releaseOldWorld(stopped);
await settle();
assert.equal(staleWorld.get("paper-management").hidden, true);
assert.equal(staleWorld.get("paper-world-start").disabled, true);
await staleWorld.get("paper-world-start").onclick();
assert.equal(staleWorld.calls.some(({options}) => options.method === "POST"), false);
