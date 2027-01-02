"use strict";
// Projection only. All data are text, and the optional owner-selected
// portrait is fetched from the same authenticated, fixed local endpoint.
const byId = id => document.getElementById(id);
const expressions = {neutral:"通常", happy:"喜び", angry:"怒り", sad:"悲しみ", relaxed:"穏やか", surprised:"驚き"};
let generation = 0, polling = false, timer, running = false;
let portraitVersion = null, portraitEpoch = 0, portraitURL = null;

function clearPortrait() {
  portraitVersion = null;
  portraitEpoch++;
  byId("portrait").hidden = true;
  byId("portrait").removeAttribute("src");
  byId("fallback").hidden = false;
  if (portraitURL) URL.revokeObjectURL(portraitURL);
  portraitURL = null;
}
async function loadPortrait(version) {
  // A new process on the same port can have new artwork, even without
  // any observed offline poll. Never keep old pixels for a new version.
  if (version === portraitVersion) return;
  clearPortrait();
  if (typeof version !== "string" || !/^[a-f0-9]{64}$/.test(version)) return;
  portraitVersion = version;
  const ticket = portraitEpoch;
  try {
    const response = await fetch("/api/studio/portrait", {cache:"no-store", signal:AbortSignal.timeout(4000)});
    if (ticket !== portraitEpoch || !running) return;
    if (response.status === 401) {clear("Consoleでログインしてください。"); generation++; return;}
    if (!response.ok || response.headers.get("X-Relay-Studio-Portrait") !== version ||
        response.headers.get("Content-Type") !== "image/png") throw new Error("stale portrait");
    const blob = await response.blob();
    if (ticket !== portraitEpoch || !running) return;
    portraitURL = URL.createObjectURL(blob);
    byId("portrait").setAttribute("src", portraitURL);
  } catch {
    if (ticket === portraitEpoch) clearPortrait();
  }
}
byId("portrait").onload = () => {
  const img = byId("portrait");
  if (!running || byId("stage").hidden || !portraitURL || img.getAttribute("src") !== portraitURL ||
      !img.complete || !img.naturalWidth) return;
  img.hidden = false;
  byId("fallback").hidden = true;
};
byId("portrait").onerror = () => clearPortrait();

function clear(message) {
  byId("stage").hidden = true;
  if (byId("speakerLink")) byId("speakerLink").hidden = true;
  byId("name").textContent = "Private Stage";
  byId("status").textContent = message;
  byId("comments").replaceChildren();
  byId("speech").textContent = "まだ発話はありません。";
  byId("expression").textContent = "表情：未指定";
  clearPortrait();
}
function render(data) {
  if (!data.active) { clear("Studio停止中または未接続"); return; }
  byId("name").textContent = data.name;
  if (byId("speakerLink")) byId("speakerLink").hidden = data.speaker_available !== true;
  byId("status").textContent = "接続中 · 非公開・字幕のみ";
  byId("comments").replaceChildren(...data.comments.map(comment => {
    const row = document.createElement("li"), title = document.createElement("strong");
    title.textContent = comment.display_name;
    row.append(title, document.createTextNode(comment.text));
    return row;
  }));
  byId("speech").textContent = data.latest?.text || "まだ発話はありません。";
  byId("expression").textContent = "表情：" + (expressions[data.latest?.expression] || "未指定");
  byId("stage").hidden = false;
  loadPortrait(data.portrait_version);
}
async function refresh() {
  if (!running || polling) return;
  polling = true;
  const epoch = generation;
  try {
    const reply = await fetch("/api/studio/presentation", {cache:"no-store", signal:AbortSignal.timeout(4000)});
    if (!running || epoch !== generation) return;
    if (!reply.ok) {
      clear(reply.status === 401 ? "Consoleでログインしてください。" : "Studioに接続できません。");
      return;
    }
    const data = await reply.json();
    if (running && epoch === generation) render(data);
  } catch {
    if (running && epoch === generation) clear("Studioとの接続が切れました。");
  } finally { polling = false; }
}
window.addEventListener("pagehide", () => {
  running = false; generation++; clearInterval(timer); clear("画面終了");
});
window.addEventListener("pageshow", () => {
  running = true; generation++; clearInterval(timer); refresh();
  timer = setInterval(refresh, 1000);
});
