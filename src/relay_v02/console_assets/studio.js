"use strict";
// The Console cookie is HttpOnly; this page never receives any token except
// owner-managed viewer handles and the current Body session binding.
const byId = id => document.getElementById(id);
const statusNode = byId("status"), notice = byId("notice");
let snapshot = null, busy = false, polling = false, generation = 0, pollTimer;
const expressions = {neutral:"通常", happy:"喜び", angry:"怒り", sad:"悲しみ", relaxed:"穏やか", surprised:"驚き"};
const stateLabels = {QUEUED:"待機", OFFERED:"知覚へ提示", SENT:"発話記録", DECLINED:"見送り", REVOKED:"失効", CLOSED:"終了", STALE_RESPONSE:"古い応答"};
function clear(message) {
  generation++; snapshot = null;
  byId("content").hidden = true; statusNode.textContent = message;
  for (const id of ["viewer","response","history"]) byId(id).replaceChildren();
  byId("comment").value = byId("viewer-name").value = ""; byId("reaction").value = "";
  byId("caption").textContent = "まだ発話はありません。";
  byId("expression").textContent = "表情：未指定"; byId("floor-status").textContent = "開いた会話の場：未観測"; notice.textContent = "";
}
function option(value, text) {
  const item = document.createElement("option"); item.value = value; item.textContent = text; return item;
}
function choices(select, rows) {
  const before = select.value;
  select.replaceChildren(...rows.map(row => option(row[0], row[1])));
  if (rows.some(row => row[0] === before)) select.value = before;
}
function row(label, text) {
  const item = document.createElement("li"), title = document.createElement("strong");
  title.textContent = label; item.append(title, document.createTextNode(text)); return item;
}
function render(data) {
  const oldSession = snapshot?.session_id;
  if (oldSession && oldSession !== data.session_id) clear("別のSessionを取得しました。");
  snapshot = data;
  byId("content").hidden = false;
  statusNode.textContent = !data.connected ? "切断" : data.accepting ? "非公開 Studio 接続中" : "終了処理中";
  choices(byId("viewer"), data.viewers.map((v,i) => [v.handle, v.display_name + " [" + (i+1) + "]"]));
  choices(byId("response"), [["","なし"],...data.outputs.map(o=>[o.request_id,o.text.slice(0,64)])]);
  const latest = data.outputs.at(-1);
  byId("caption").textContent = latest?.text || "まだ発話はありません。";
  byId("expression").textContent = "表情：" + (expressions[latest?.expression] || "未指定");
  byId("history").replaceChildren(
    ...data.comments.map(c=>row(c.display_name + " · " + (stateLabels[c.status] || c.status),c.text)),
    ...data.outputs.map(o=>row("Self · 字幕依頼",o.text))
  );
  for (const element of [...byId("admit-form").elements,...byId("comment-form").elements,byId("revoke")])
    element.disabled = busy || !data.connected || !data.accepting;
  byId("comment-send").disabled ||= !byId("viewer").value;
  byId("revoke").disabled ||= !byId("viewer").value;
  byId("floor-status").textContent = data.floor_open ? "開いた会話の場：観測済み" : "開いた会話の場：未観測";
  const group = byId("floor-audience");
  if (group) {
    const selected = new Set(Array.from(group.selectedOptions || [], o=>o.value));
    group.replaceChildren(...data.viewers.map((v,i)=> {
      const o=option(v.handle,v.display_name+" ["+(i+1)+"]"); o.selected=selected.has(v.handle); return o;
    }));
    group.hidden = !data.automatic_talk;
    group.disabled = busy || !data.accepting || !data.automatic_talk;
  }
  byId("floor-open").disabled = busy || !data.connected || !data.accepting || data.floor_open ||
    (!data.automatic_talk && (!data.viewers.length || data.comments.some(c=>["QUEUED","OFFERED"].includes(c.status))));
  byId("stop").disabled = busy || !data.connected || !data.accepting;
}
async function refresh() {
  if (busy || polling) return;
  polling = true;
  const epoch = ++generation;
  try {
    const r = await fetch("/api/studio/status",{cache:"no-store",signal:AbortSignal.timeout(4000)});
    if (epoch !== generation) return;
    if (!r.ok) { clear(r.status===401?"Consoleでログインしてください。":"Studioに接続できません。"); return; }
    const data = await r.json();
    if (epoch === generation && !busy) render(data);
  } catch { if (epoch === generation) clear("Studioとの接続が切れました。"); }
  finally { polling = false; }
}
async function update(command, fields) {
  if (busy || !snapshot?.connected || !snapshot?.accepting) return;
  busy = true; generation++; const epoch = generation, session = snapshot.session_id;
  render(snapshot);
  try {
    const reply = await fetch("/api/studio/"+command, {
      method:"POST", headers:{"Content-Type":"application/json","X-Relay-Console":"manage"},
      cache:"no-store", body:JSON.stringify({...fields,session_id:session}),
      signal:AbortSignal.timeout(4000),
    });
    if (epoch !== generation) return;
    if (reply.status === 401) { clear("Consoleでログインしてください。"); return; }
    if (!reply.ok) throw new Error("rejected");
    const result = await reply.json();
    if (epoch !== generation) return;
    notice.textContent = result.status === "STOPPING" ? "終了を要求しました。完了は接続状態で確認します。" :
      "受け付けました。認知・発話の成功を意味しません。";
    if (command === "comment") byId("comment").value = "";
    if (command === "viewer/admit") byId("viewer-name").value = "";
  } catch {
    if (epoch === generation) notice.textContent = "結果を確認できません。状態を確認してから、必要な場合だけ再入力してください。";
  } finally { busy = false; refresh(); }
}
byId("admit-form").onsubmit = event => {event.preventDefault(); update("viewer/admit",{display_name:byId("viewer-name").value});};
byId("revoke").onclick = () => update("viewer/revoke",{handle:byId("viewer").value});
byId("comment-form").onsubmit = event => {
  event.preventDefault();
  const fields = {handle:byId("viewer").value,text:byId("comment").value};
  if (byId("response").value) fields.response_to = byId("response").value;
  if (byId("reaction").value) {
    if (!fields.response_to) {notice.textContent="評価対象の発話を選んでください。";return;}
    fields.reaction = byId("reaction").value;
  }
  update("comment",fields);
};
byId("floor-open").onclick = () => {
  const handles = snapshot?.automatic_talk ? Array.from(byId("floor-audience")?.selectedOptions || [], o=>o.value) : [];
  if(handles.length>8){notice.textContent="話せるグループは8人までです。";return;}
  update("floor/open", handles.length ? {audience_handles:handles.join(",")} : {});
};
byId("stop").onclick = () => {if (confirm("新規受付を停止し、Runtimeを終了しますか？")) update("stop",{});};
byId("viewer").onchange = () => {
  byId("comment-send").disabled = byId("revoke").disabled = busy || !snapshot?.accepting || !byId("viewer").value;
};
window.addEventListener("pagehide",()=>{clearInterval(pollTimer);clear("画面終了");});
window.addEventListener("pageshow",()=>{clearInterval(pollTimer);refresh();pollTimer=setInterval(refresh,1500);});
