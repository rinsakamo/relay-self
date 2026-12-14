"use strict";

const el = id => document.getElementById(id);
const nav = [...document.querySelectorAll("nav button")];
const buttons = [...document.querySelectorAll("[data-op]")];
const intervals = {overview:1000, cognition:1000, understanding:5000, timeline:1000, runtime:3000};
const title = {overview:"概要", cognition:"認知", understanding:"理解", timeline:"履歴", runtime:"管理"};
const labels = {RUNNING:"稼働中", STARTING:"起動中", STOPPING:"終了中", STOPPED:"停止",
  NOT_CREATED:"個体未作成", UNAVAILABLE:"接続不可", RESTORE_INCOMPLETE:"復元の再開が必要"};
let active = "overview", paused = false, timer, controller, busy = false;
let epoch = 0, fails = 0, session = null, rows = [], cursor = null, revision = null, entries = [];
let command = null, sending = false;

async function request(path, signal, op) {
  const response = await fetch(path, op ? {
    method:"POST", headers:{"Content-Type":"application/json","X-Relay-Console":"manage"},
    body:"{}", signal,
  } : {signal, cache:"no-store"});
  if (!response.ok) throw new Error("HTTP " + response.status);
  return response.json();
}
function card(name, value) {
  const container = el("report");
  let box = [...container.children].find(x => x.dataset.name === name);
  if (!box) {
    box = document.createElement("article");
    box.dataset.name = name;
    const heading = document.createElement("h3");
    heading.textContent = name;
    box.append(heading, document.createElement("pre"));
    container.append(box);
  }
  const pre = box.lastChild;
  const text = value == null ? "未取得" : typeof value === "string" ? value : JSON.stringify(value, null, 2);
  if (pre.textContent !== text) pre.textContent = text;
}
function syncStatus(value, now) {
  const phase = value.status === "OK" ? "RUNNING" : value.status;
  el("status").dataset.state = phase;
  el("status").textContent = labels[phase] || phase;
  el("identity").textContent = value.self_id ? "Self " + value.self_id.slice(0,8) +
    (value.session_id ? " · Session " + value.session_id.slice(0,8) : "") : "ローカル · CPU DEV";
  if (now) el("updated").textContent = "取得 " + new Date().toLocaleTimeString("ja-JP");
  const allowed = phase === "RUNNING" ? ["shutdown","restart","save","backup"] :
    phase === "STARTING" ? ["shutdown"] : phase === "STOPPED" ? ["start"] : [];
  buttons.forEach(b => { b.disabled = sending || !allowed.includes(b.dataset.op) ||
    (value.save?.busy && ["save","backup"].includes(b.dataset.op)); });
}
function complete(value) {
  if (!command || !value) return;
  const {operation, identity, requestId, sessionBefore} = command;
  const item = value.save?.last;
  let result = "";
  if (requestId != null && value.session_id === identity && item?.request_id === requestId)
    result = item.status === "SUCCESS" ? "完了" : "失敗：" + item.step;
  if (operation === "start" && value.status === "RUNNING") result = "起動完了";
  if (operation === "restart" && value.status === "RUNNING" && value.session_id !== sessionBefore)
    result = "再起動完了";
  if (operation === "shutdown" && value.status === "STOPPED") result = value.last_exit === 0 ?
    "正常終了" : "停止を確認。正常終了結果は未確認です。";
  if (!result && Date.now() > command.expiry) result = "完了を確認できません。状態を確認してください。";
  if (result) {
    el("receipt").textContent = result;
    command = null;
  }
}
function render(value, operationStatus) {
  syncStatus(operationStatus || value, true);
  complete(operationStatus);
  el("notice").textContent = value.status === "OK" ? "" : "稼働中の観測データはありません。";
  if (value.status !== "OK") {
    el("report").replaceChildren();
    el("soul").hidden = el("prompt").hidden = el("extra").hidden = true;
    if (active === "runtime" && operationStatus) card("Launcher", operationStatus);
    return;
  }
  if (session !== value.session_id) {
    rows = []; cursor = revision = null; entries = []; session = value.session_id;
    el("report").replaceChildren(); el("extra").hidden = true;
  }
  const data = value.data;
  if (active === "overview") {
    const read = n => n ?? "未取得";
    card("身体・知覚", [
      "体力　" + read(data.body.health) + " / 20",
      "満腹　" + read(data.body.hunger) + " / 20",
      "パン　" + read(data.body.bread),
      "動き　" + (data.body.stationary === 1 ? "停止中" : data.body.stationary === 0 ? "移動中" : "未取得"),
    ].join("\n"));
    card("現在のGoal", data.goals.map(g => g.description + "　" + Math.round(g.strength*100) + "%").join("\n") || "現在のGoalなし");
    card("活動中のRun", data.active.map(r => r.skill_id + " → " + r.target).join("\n") || "実行中の行動なし");
    card("直近の活動", data.recent.map(e => "#" + e.sequence + "  " +
      (e.payload?.skill_id || e.event_type) + (e.payload?.outcome ? "  ·  " + e.payload.outcome : "")).join("\n") || "記録なし");
    card("保存", "保存世代　" + data.save.generation + "\n" +
      (data.save.busy ? "保存処理中" : data.save.error ? "要確認：" + data.save.error : "保存エラーなし"));
  } else if (active === "cognition") {
    card("現在の状態", {phase:data.phase, goals:data.goals, active:data.active, reflex:data.reflex_active});
    card("実際の提示と選択", data.latest);
    el("prompt").hidden = !data.latest;
  } else if (active === "understanding") {
    revision = data.revision;
    if (data.entries != null) entries = data.entries;
    card("理解 · Revision " + revision, entries);
    for (const item of [...el("report").children]) {
      if (item.dataset.name !== "理解 · Revision " + revision) item.remove();
    }
    el("soul").hidden = false;
  } else if (active === "timeline") {
    if (data.gap) { rows = []; el("notice").textContent = "保持範囲外の履歴があります。"; }
    if (data.events.length) {
      rows = rows.concat(data.events).slice(-500); cursor = data.events.at(-1).sequence;
    }
    card("受理済みイベント", [...rows].reverse());
  } else {
    card("保存・バックアップ", data.save);
    card("Runtime", {session_id:value.session_id, operations:data.operations, sequence:data.perception_sequence});
    if (operationStatus) card("Launcher", operationStatus);
  }
}
async function poll(force = false) {
  clearTimeout(timer);
  if (busy || (!force && (paused || document.hidden))) return;
  busy = true;
  const token = epoch, tab = active;
  const local = new AbortController(); controller = local;
  const limit = setTimeout(() => local.abort(), 4000);
  let delay = intervals[tab];
  try {
    const query = tab === "timeline" && cursor != null ? "?after=" + cursor :
      tab === "understanding" && revision != null ? "?revision=" + revision : "";
    const value = await request("/api/self/inspect/" + tab + query, local.signal);
    const state = tab === "runtime" ? await request("/api/self/status", local.signal) : null;
    if (token !== epoch) return;
    if (session && value.session_id && session !== value.session_id && query) {
      rows = []; cursor = revision = null; entries = []; delay = 0; return;
    }
    render(value, state); fails = 0;
  } catch {
    if (token === epoch) {
      el("notice").textContent = "接続できません。表示は最終取得時点のままです。";
      delay = [1000,2000,5000,10000][Math.min(fails++,3)];
      syncStatus({status:"UNAVAILABLE"}, false);
    }
  } finally {
    clearTimeout(limit); controller = null; busy = false;
    if (!paused && !document.hidden) timer = setTimeout(poll, token === epoch ? delay : 0);
  }
}
function invalidate() { epoch++; clearTimeout(timer); controller?.abort(); }
for (const b of nav) b.onclick = () => {
  if (active === b.dataset.target) return;
  active = b.dataset.target; invalidate();
  nav.forEach(x => x === b ? x.setAttribute("aria-current","page") : x.removeAttribute("aria-current"));
  el("title").textContent = title[active];
  el("report").replaceChildren(); rows = []; cursor = revision = null; entries = [];
  el("extra").hidden = el("prompt").hidden = el("soul").hidden = true;
  el("actions").hidden = active !== "runtime"; buttons.forEach(x => {x.disabled = true;});
  poll(true);
};
el("pause").onclick = () => {
  paused = !paused; invalidate(); el("pause").textContent = paused ? "LIVE再開" : "PAUSE";
  el("pause").setAttribute("aria-pressed", paused);
  el("notice").textContent = paused ? "表示のみ停止中。Selfの活動は続きます。" : "";
  if (!paused) poll(true);
};
el("refresh").onclick = () => poll(true);
document.addEventListener("visibilitychange", () => { invalidate(); if (!paused && !document.hidden) poll(); });

for (const b of buttons) b.onclick = async () => {
  const operation = b.dataset.op;
  if (sending || (["shutdown","restart"].includes(operation) && !confirm(b.textContent + "しますか？"))) return;
  sending = true; buttons.forEach(x => {x.disabled = true;});
  try {
    const result = await request("/api/self/" + operation, AbortSignal.timeout(4000), operation);
    el("receipt").textContent = result.status === "ACCEPTED" ? "受付済み。管理画面で完了を確認中。" :
      "受付 " + result.status + (result.reason ? " · " + result.reason : "");
    if (result.status === "ACCEPTED") command = {operation, identity:result.session_id,
      requestId:result.request_id, sessionBefore:result.session_id, expiry:Date.now()+20000};
  } catch { el("receipt").textContent = "受付不明。状態を確認してください（自動再送なし）。"; }
  finally { sending = false; poll(true); }
};
async function details(path, get) {
  const token = epoch;
  try {
    const value = await request(path, AbortSignal.timeout(4000));
    if (token === epoch) { el("extra").hidden = false; el("extra").textContent = get(value) || "未取得"; }
  } catch { if (token === epoch) el("notice").textContent = "詳細を取得できませんでした。"; }
}
el("prompt").onclick = () => details("/api/self/inspect/cognition?prompt=true", v => v.data?.latest?.prompt);
el("soul").onclick = () => details("/api/self/inspect/soul", v => v.data?.text);
poll();
