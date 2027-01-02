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
const authRequired = document.body.dataset.authRequired === "true";
let authBlocked = false, authBusy = false, authEpoch = 0;
const paperManaged = authRequired && document.body.dataset.paperManagement === "true";
const worldStart = el("paper-world-start"), worldStop = el("paper-world-stop");
const worldReceipt = el("paper-world-receipt");
let paperView = null, paperSending = false;

async function authPost(operation, payload) {
  return fetch("/api/auth/" + operation, {
    method:"POST", headers:{"Content-Type":"application/json","X-Relay-Console":"manage"},
    body:JSON.stringify(payload), cache:"no-store", signal:AbortSignal.timeout(4000),
  });
}

function blockAuth(message) {
  authBlocked = true; authEpoch++; invalidate(); clearDecisions();
  closeChat(); el("chat-toggle").disabled = true;
  session = cursor = revision = command = null; rows = []; entries = []; fails = 0;
  for (const id of ["report","extra","receipt","notice"]) el(id).replaceChildren();
  el("identity").textContent = "認証が必要です";
  el("status").textContent = "未認証"; el("status").dataset.state = "STOPPED";
  el("updated").textContent = "未取得";
  for (const id of ["report","extra","prompt","soul","actions","logout","title"]) el(id).hidden = true;
  el("pause").disabled = el("refresh").disabled = true;
  [...nav, ...buttons].forEach(b => { b.disabled = true; });
  el("login").hidden = false; el("auth-message").hidden = false;
  el("auth-message").textContent = message;
}

el("login").onsubmit = async event => {
  event.preventDefault();
  if (!authRequired || !authBlocked || authBusy) return;
  const input = el("password"), password = input.value;
  input.value = ""; authBusy = true; el("sign-in").disabled = true;
  try {
    const reply = await authPost("login", {password});
    if (!reply.ok) {
      el("auth-message").textContent = reply.status === 429 ?
        "試行が続きました。少し待ってからやり直してください。" : reply.status === 401 ?
        "パスワードを確認してください。" : "ログインできませんでした。";
      return;
    }
    authEpoch++; invalidate(); authBlocked = false; paused = false;
    el("chat-toggle").disabled = false;
    for (const id of ["login","auth-message"]) el(id).hidden = true;
    for (const id of ["logout","report","title"]) el(id).hidden = false;
    el("pause").disabled = el("refresh").disabled = false;
    el("pause").textContent = "PAUSE"; el("pause").setAttribute("aria-pressed","false");
    nav.forEach(b => { b.disabled = false; });
    el("actions").hidden = active !== "runtime";
    renderPaper();
    poll(true);
  } catch { el("auth-message").textContent = "接続できませんでした。"; }
  finally { authBusy = false; el("sign-in").disabled = false; }
};

el("logout").onclick = async () => {
  if (!authRequired || authBusy) return;
  authBusy = true;
  blockAuth("ログアウト中…");
  el("login").hidden = true;
  try {
    if (!(await authPost("logout", {})).ok) throw new Error("logout unavailable");
    el("login").hidden = false;
    el("auth-message").textContent = "ログアウトしました。";
  } catch {
    el("logout").hidden = false;
    el("auth-message").textContent = "ログアウトを確認できません。再度ログアウトを押してください。";
  } finally { authBusy = false; }
};

async function request(path, signal, op, payload = {}) {
  const authToken = authEpoch;
  const response = await fetch(path, op ? {
    method:"POST", headers:{"Content-Type":"application/json","X-Relay-Console":"manage"},
    body:JSON.stringify(payload), signal,
  } : {signal, cache:"no-store"});
  if (response.status === 401 && authRequired && authToken === authEpoch)
    blockAuth("ログインしてください。");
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
let detailRequest = 0;
const inputs = {L1:el("prompt"), L2:el("think-prompt")};
function clearInput() {
  detailRequest++;
  for (const button of Object.values(inputs)) button.setAttribute("aria-expanded", "false");
  el("extra").hidden = true; el("extra").replaceChildren();
  delete el("extra").dataset.decision;
}
function clearDecisions() {
  clearInput();
  for (const button of Object.values(inputs)) {
    button.hidden = true; delete button.dataset.decision;
  }
  el("metrics").hidden = true; el("metrics").open = false;
  el("metrics-body").replaceChildren();
}
function showDecision(level, view) {
  const button = inputs[level];
  const id = !authRequired && view?.has_input && /^[0-9a-f]{32}$/.test(view.decision_id)
    ? view.decision_id : "";
  if (button.dataset.decision && button.dataset.decision !== id &&
      el("extra").dataset.decision === button.dataset.decision) clearInput();
  button.hidden = !id;
  button.dataset.decision = id;
}
function measurements(level, view) {
  if (!view) return level + "　未取得";
  const known = n => n ?? "未計測";
  const ms = n => n == null ? "未計測" : n + " ms";
  const budget = view.budget;
  return [
    level + "　" + view.profile,
    ...(level === "L1" ? ["抽出候補 " + known(view.candidates?.length) + " 件 · 提示 " +
      known(view.presented && Object.keys(view.presented).length) + " 件"] : []),
    "入力 " + known(view.characters) + " 文字 · 実トークン 入力 " +
      known(view.usage?.input_tokens) + " / 出力 " + known(view.usage?.output_tokens),
    "Slot 待ち " + ms(view.wait_ms) + " · 推論処理 " + ms(view.inference_ms) +
      " · Backend 応答 " + ms(view.usage?.response_ms),
    "Context 生成 未計測 · 適用 未計測",
    "予算 " + (budget ? budget.max_input_chars + " 文字 / 出力 " +
      budget.max_output_tokens + " token / " + budget.max_inference_time + " 秒" : "未取得")
  ].join("\n");
}
function render(value, operationStatus) {
  syncStatus(operationStatus || value, true);
  complete(operationStatus);
  el("notice").textContent = value.status === "OK" ? "" : "稼働中の観測データはありません。";
  if (value.status !== "OK") {
    clearDecisions();
    el("report").replaceChildren();
    el("soul").hidden = el("prompt").hidden = el("extra").hidden = true;
    if (active === "runtime" && operationStatus) card("Launcher", operationStatus);
    return;
  }
  if (session !== value.session_id) {
    clearDecisions();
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
    const l1 = data.latest, l2 = data.latest_think;
    card("現在の状態", {phase:data.phase, slot_busy:data.slot_busy, wait_timeouts:data.wait_timeouts});
    card("現在のGoal", data.goals);
    card("直近の候補", l1?.candidates);
    card("L1 · 提示と選択", l1 && {profile:l1.profile, input_sequence:l1.input_sequence,
      basis:l1.basis, options:l1.presented, selected:l1.selected, status:l1.status,
      run_id:l1.run_id, applied_run_id:l1.applied_run_id});
    card("L2 · 検証状態", l2 && {profile:l2.profile, input_sequence:l2.input_sequence,
      run_id:l2.run_id, status:l2.status, reply_audit:l2.reply_audit});
    card("実行中のRun", data.active);
    card("反射", data.reflex_active == null ? null : data.reflex_active ? "実行中" : "待機中");
    card("直近の実行結果", data.results);
    el("metrics").hidden = false;
    el("metrics-body").textContent = measurements("L1", l1) + "\n\n" + measurements("L2", l2);
    showDecision("L1", l1); showDecision("L2", l2);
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
function renderPaper(view = null) {
  paperView = view;
  const visible = !authBlocked && active === "runtime";
  el("paper-management").hidden = !visible;
  const phase = view?.status;
  const canStart = phase === "STOPPED" && view.can_start === true;
  const canStop = phase === "RUNNING" && view.can_shutdown === true &&
    typeof view.extra_confirmation === "boolean" && typeof view.confirmation === "string" &&
    /^[a-f0-9]{32}$/.test(view.confirmation);
  const enabled = visible && paperManaged && !paused && !document.hidden && !paperSending;
  worldStart.disabled = !enabled || !canStart;
  worldStop.disabled = !enabled || !canStop;
  const known = ["STOPPED", "STARTING", "RUNNING", "STOPPING"].includes(phase);
  const players = Number.isSafeInteger(view?.players) && view.players >= 0 ?
    " · 参加者 " + view.players + "人" : phase === "RUNNING" ? " · 参加状況不明" : "";
  const readOnly = (phase === "STOPPED" || phase === "RUNNING") && !canStart && !canStop;
  el("paper-world-state").textContent = !paperManaged ? "管理先未設定" : !known ?
    "Paperの状態を確認できません" :
    labels[phase] + players + (readOnly ? " · この画面からは操作できません" : "");
}
async function managePaper(stop) {
  if ((stop ? worldStop : worldStart).disabled) return;
  const view = paperView;
  const extra = stop && view.extra_confirmation;
  if (stop && !confirm("ワールドを正常停止しますか？ Selfが稼働中なら最終保存は保証されません。")) return;
  if (extra && !confirm("ほかの参加者がいるか、参加状況が不明です。それでも停止しますか？")) return;
  const payload = stop ? {confirmation:view.confirmation, confirmed:true, players_confirmed:extra} : {};
  paperSending = true;
  invalidate();
  const token = epoch;
  let message = "完了を確認できません。状態を再確認します（自動再送なし）。";
  try {
    const path = stop ? "/api/paper/shutdown" : "/api/paper/start";
    const result = await request(path, AbortSignal.timeout(4000), true, payload);
    if (result.status === "ACCEPTED") message = "操作を受け付けました。完了は未確認です。";
    if (result.status === "REJECTED") message = "操作は拒否されました。状態を確認してください。";
    if (result.status === "BUSY") message = "Paperは処理中です。この操作は実行していません。";
    if (result.status === "UNAVAILABLE") message = "Paperの管理は利用できません。";
  } catch { /* No automatic repeat after ambiguous delivery or lost authorization. */ }
  finally {
    paperSending = false;
    if (token === epoch) worldReceipt.textContent = message;
    if (active === "runtime" && !document.hidden && !paused && !authBlocked) poll(true);
  }
}
worldStart.onclick = () => managePaper(false);
worldStop.onclick = () => managePaper(true);

async function poll(force = false) {
  clearTimeout(timer);
  if (authBlocked || busy || (!force && (paused || document.hidden))) return;
  busy = true;
  const token = epoch, tab = active;
  const local = new AbortController(); controller = local;
  const limit = setTimeout(() => local.abort(), 4000);
  let delay = intervals[tab];
  const paperRead = tab === "runtime" && paperManaged && !paperSending ?
    request("/api/paper/status", local.signal).catch(() => null).then(view => {
      if (token === epoch && !paperSending) renderPaper(view);
    }) : null;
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
      clearDecisions();
      el("notice").textContent = "接続できません。表示は最終取得時点のままです。";
      delay = [1000,2000,5000,10000][Math.min(fails++,3)];
      syncStatus({status:"UNAVAILABLE"}, false);
    }
  } finally {
    await paperRead;
    clearTimeout(limit); controller = null; busy = false;
    if (!authBlocked && !paused && !document.hidden) timer = setTimeout(poll, token === epoch ? delay : 0);
  }
}
function invalidate() {
  epoch++; clearTimeout(timer); controller?.abort();
  renderPaper(); worldReceipt.textContent = "";
}
for (const b of nav) b.onclick = () => {
  if (authBlocked || active === b.dataset.target) return;
  active = b.dataset.target; invalidate(); clearDecisions();
  nav.forEach(x => x === b ? x.setAttribute("aria-current","page") : x.removeAttribute("aria-current"));
  el("title").textContent = title[active];
  el("report").replaceChildren(); rows = []; cursor = revision = null; entries = [];
  el("extra").hidden = el("prompt").hidden = el("soul").hidden = true;
  el("actions").hidden = active !== "runtime"; buttons.forEach(x => {x.disabled = true;});
  poll(true);
};
el("pause").onclick = () => {
  if (authBlocked) return;
  paused = !paused; invalidate(); el("pause").textContent = paused ? "LIVE再開" : "PAUSE";
  el("pause").setAttribute("aria-pressed", paused);
  el("notice").textContent = paused ? "表示のみ停止中。Selfの活動は続きます。" : "";
  stopChatRead();
  if (!paused) { poll(true); readChat(); }
};
el("refresh").onclick = () => { readChat(true); return poll(true); };
document.addEventListener("visibilitychange", () => {
  invalidate(); stopChatRead(); clearInput();
  if (!paused && !document.hidden) { poll(); readChat(); }
});

for (const b of buttons) b.onclick = async () => {
  const operation = b.dataset.op;
  if (authBlocked || sending || (["shutdown","restart"].includes(operation) && !confirm(b.textContent + "しますか？"))) return;
  const authToken = authEpoch;
  sending = true; buttons.forEach(x => {x.disabled = true;});
  try {
    const result = await request("/api/self/" + operation, AbortSignal.timeout(4000), operation);
    if (authToken !== authEpoch) return;
    el("receipt").textContent = result.status === "ACCEPTED" ? "受付済み。管理画面で完了を確認中。" :
      "受付 " + result.status + (result.reason ? " · " + result.reason : "");
    if (result.status === "ACCEPTED") command = {operation, identity:result.session_id,
      requestId:result.request_id, sessionBefore:result.session_id, expiry:Date.now()+20000};
  } catch { if (authToken === authEpoch) el("receipt").textContent = "受付不明。状態を確認してください（自動再送なし）。"; }
  finally { sending = false; poll(true); }
};
async function details(path, get) {
  if (authBlocked) return;
  const token = epoch;
  try {
    const value = await request(path, AbortSignal.timeout(4000));
    if (token === epoch) { el("extra").hidden = false; el("extra").textContent = get(value) || "未取得"; }
  } catch { if (token === epoch) el("notice").textContent = "詳細を取得できませんでした。"; }
}
for (const [level, button] of Object.entries(inputs)) button.onclick = async () => {
  const id = button.dataset.decision;
  if (!id || authRequired || authBlocked || active !== "cognition" || document.hidden) return;
  const extra = el("extra"), open = extra.dataset.decision === id;
  clearInput();
  if (open) return;
  const token = detailRequest, owner = session;
  extra.dataset.decision = id;
  extra.hidden = false; extra.textContent = "取得中…";
  button.setAttribute("aria-expanded", "true");
  try {
    const reply = await request("/api/self/inspect/cognition?prompt=" + id, AbortSignal.timeout(4000));
    if (token !== detailRequest || owner !== session || id !== button.dataset.decision) return;
    const data = reply.data;
    if (reply.status !== "OK" || reply.session_id !== owner || data?.level !== level ||
        data.decision_id !== id || data.messages?.length !== 2) {
      extra.textContent = "その判断の送信内容は取得できません。";
      return;
    }
    extra.textContent = data.messages.map(m => m.role + "\n" + m.content).join("\n\n");
  } catch {
    if (token === detailRequest) extra.textContent = "送信内容を取得できませんでした。";
  }
};
el("soul").onclick = () => details("/api/self/inspect/soul", v => v.data?.text);
const chatPath = "/api/paper/chat";
let chatOpen = false, chatCanSend = false, chatSending = false;
let chatTimer, chatReadEpoch = 0, chatReader, chatFirst = null, composing = false;

function enableChat() {
  const disabled = !chatOpen || !chatCanSend || chatSending || authBlocked;
  el("chat-text").disabled = disabled;
  el("chat-send").disabled = disabled || composing;
}
function stopChatRead() {
  ++chatReadEpoch; clearTimeout(chatTimer); chatReader?.abort();
}
function closeChat() {
  stopChatRead(); chatOpen = chatCanSend = false;
  el("paper-chat").hidden = true;
  el("chat-toggle").setAttribute("aria-expanded","false");
  composing = false; chatFirst = null;
  if (authBlocked) el("chat-text").value = "";
  for (const id of ["chat-log","chat-source","chat-result"]) el(id).textContent = "";
  enableChat();
}
async function readChat(force = false) {
  if (!chatOpen || authBlocked || (!force && (paused || document.hidden))) return;
  stopChatRead();
  const token = chatReadEpoch, local = new AbortController(); chatReader = local;
  const timer = setTimeout(() => local.abort(), 3000);
  try {
    const query = chatFirst ? "?first=" + encodeURIComponent(chatFirst) : "";
    const value = await request(chatPath + query, local.signal);
    if (token !== chatReadEpoch) return;
    chatCanSend = value.can_send === true;
    el("chat-source").textContent = value.read === "OK" ?
      "Paper · 公開発話" : chatCanSend ? "送信のみ利用できます" : "Paperのチャット連携は未接続です";
    const log = el("chat-log");
    if (value.read !== "OK") {
      log.textContent = ""; chatFirst = null;
    } else if (log.textContent && log.scrollHeight - log.clientHeight - log.scrollTop > 2) {
      // Never replace the reader's scrollback. The next poll at the bottom catches up.
      el("chat-source").textContent += " · 過去を表示中。末尾で更新します";
    } else {
      const content = value.messages.slice(-200).map(row => row.speaker + "　" + row.text)
        .join("\n") || "発話はまだありません。";
      chatFirst = value.first || null;
      if (value.gap) el("chat-source").textContent += " · 保持範囲外の発話があります";
      if (log.textContent !== content) { log.textContent = content; log.scrollTop = log.scrollHeight; }
    }
  } catch {
    if (token === chatReadEpoch) {
      chatCanSend = false; el("chat-log").textContent = "";
      el("chat-source").textContent = "Paperに接続できません";
    }
  } finally {
    clearTimeout(timer);
    if (token === chatReadEpoch) {
      enableChat();
      if (chatOpen && !authBlocked && !paused && !document.hidden)
        chatTimer = setTimeout(readChat, 1000);
    }
  }
}
el("chat-toggle").onclick = () => {
  if (authBlocked) return;
  if (chatOpen) { closeChat(); return; }
  chatOpen = true; el("paper-chat").hidden = false;
  el("chat-toggle").setAttribute("aria-expanded","true");
  return readChat(true);
};
el("chat-close").onclick = closeChat;
// Implicit submission (including an IME confirmation) is never a send gesture.
el("chat-form").onsubmit = event => event.preventDefault();
el("chat-text").oncompositionstart = () => { composing = true; enableChat(); };
el("chat-text").oncompositionend = () => { composing = false; enableChat(); };
el("chat-text").onkeydown = event => {
  if (event.key !== "Enter" || composing || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  if (!event.repeat && !globalThis.matchMedia?.("(pointer: coarse)").matches) return sendChat();
};
el("chat-send").onclick = sendChat;
async function sendChat() {
  if (composing || authBlocked || !chatOpen || !chatCanSend || chatSending) return;
  const input = el("chat-text"), text = input.value, token = authEpoch;
  if (!text.trim() || text.trimStart().startsWith("/")) {
    el("chat-result").textContent = "コマンドではなく、発話を入力してください。"; return;
  }
  chatSending = true; input.value = ""; enableChat();
  el("chat-result").textContent = "送信中…";
  let message = "送信結果は不明です。自動再送はしません。";
  try {
    const result = await request(chatPath, AbortSignal.timeout(3000), true, {text});
    if (result.status === "ACCEPTED") message = "Paperが受け付けました。";
    if (result.status === "REJECTED") message = "送信は拒否されました。";
    if (result.status === "UNAVAILABLE") message = "送信は利用できません。";
    if (result.status === "BUSY") {
      message = "Paperが別の処理中です。送信していません。";
      if (token === authEpoch && !authBlocked && !input.value) input.value = text;
    }
  } catch { /* No retry. */ }
  finally {
    chatSending = false; enableChat();
    if (token === authEpoch && chatOpen) el("chat-result").textContent = message;
  }
}
el("logout").hidden = !authRequired;
poll();
