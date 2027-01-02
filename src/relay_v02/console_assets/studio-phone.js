// Private, owner-authenticated Android browser comment/reply shell.
// No renderer, credential storage, viewer name matching or privileged controls.
const STATES={
  QUEUED:"待機中",OFFERED:"認知へ提示",SENT:"返事を記録",DECLINED:"見送り",
  REVOKED:"視聴者失効",CLOSED:"終了",STALE_RESPONSE:"古い応答",EXPIRED:"期限切れ"
};
const EXPRESSIONS={neutral:"通常",happy:"喜び",angry:"怒り",sad:"悲しみ",relaxed:"穏やか",surprised:"驚き"};
const routes=Object.freeze({
  status:"/api/studio/status",login:"/api/auth/login",logout:"/api/auth/logout",
  admit:"/api/studio/viewer/admit",comment:"/api/studio/comment"
});
const isHandle=v=>typeof v==="string" && /^[0-9a-f]{32}$/.test(v);
const isSequence=v=>Number.isSafeInteger(v) && v>0;
const isText=(s,max)=>typeof s==="string" && s.trim().length>0 && [...s].length<=max;
const fields=(row,keys)=>row && typeof row==="object" && !Array.isArray(row) &&
  Object.keys(row).length===keys.length && keys.every(k=>Object.hasOwn(row,k));
const nullableSequence=v=>v===null || isSequence(v);

export function parseStatus(value) {
  // Exact phone projection only; never pass unrecognized server fields to UI.
  if(!fields(value,["connected","session_id","accepting","viewers","comments","outputs"]) ||
      typeof value.connected!=="boolean" || typeof value.accepting!=="boolean" ||
      !Array.isArray(value.viewers) || !Array.isArray(value.comments) || !Array.isArray(value.outputs) ||
      value.viewers.length>64 || value.comments.length>128 || value.outputs.length>128 ||
      (value.connected && value.accepting ? !isText(value.session_id,128) :
        value.session_id!==null || value.accepting || value.viewers.length || value.comments.length || value.outputs.length))
    throw Error("invalid phone status");
  if(!value.viewers.every(v=>fields(v,["handle","display_name"]) && isHandle(v.handle) && isText(v.display_name,64)) ||
      new Set(value.viewers.map(v=>v.handle)).size!==value.viewers.length ||
      !value.comments.every(c=>fields(c,["sequence","speech_sequence","display_name","text","status"]) &&
        isSequence(c.sequence) && nullableSequence(c.speech_sequence) && isText(c.display_name,64) &&
        isText(c.text,512) && typeof c.status==="string" && Object.hasOwn(STATES,c.status)) ||
      new Set(value.comments.map(c=>c.sequence)).size!==value.comments.length ||
      new Set(value.comments.filter(c=>c.speech_sequence!==null).map(c=>c.speech_sequence)).size!==
        value.comments.filter(c=>c.speech_sequence!==null).length ||
      !value.outputs.every(o=>fields(o,["response_to","text","expression"]) && nullableSequence(o.response_to) &&
        isText(o.text,512) && (o.expression===null || typeof o.expression==="string" && Object.hasOwn(EXPRESSIONS,o.expression))))
    throw Error("invalid phone projection");
  return value;
}

// Browser audio is a read-only audience of the exact, authorized Body event.
// It never asks for arbitrary speech or changes PC renderer ownership.
const AUDIO_RATE=24000, MAX_PCM_BYTES=AUDIO_RATE*2*60;
const audioEpoch=v=>typeof v==="string"&&/^[0-9a-f]{32}$/.test(v);
const audioRoutes=Object.freeze({capability:"/api/studio/audio-capability",
  status:"/api/studio/audio/status",pcm:"/api/studio/audio/pcm"});
export function parseAudioStatus(v) {
  if(!(fields(v,["active","epoch","sequence"]) || fields(v,["active","epoch","sequence","ordered"])&&v.ordered===true)||typeof v.active!=="boolean"||
      (v.active? !audioEpoch(v.epoch)||!nullableSequence(v.sequence):v.epoch!==null||v.sequence!==null))
    throw Error("invalid audio status");
  return v;
}
async function abortable(job,signal) {
  let cancel;
  const aborted=new Promise((_,reject)=>{
    cancel=()=>reject(Error("request aborted"));
    signal.addEventListener("abort",cancel,{once:true});
    if(signal.aborted)cancel();
  });
  try{return await Promise.race([job,aborted]);}
  finally{signal.removeEventListener("abort",cancel);}
}
async function exactPCM(response,epoch,sequence,signal) {
  const h=response.headers;
  if(h?.get("Content-Type")!=="application/octet-stream"||h.get("X-Sample-Rate")!==String(AUDIO_RATE)||h.get("X-Relay-Epoch")!==epoch||
     h.get("X-Relay-Sequence")!==String(sequence)||!response.body?.getReader)
    throw Error("unmatched audio");
  const rawLength=h.get("Content-Length"),expected=rawLength===null?null:Number(rawLength);
  if(expected!==null&&(!/^[0-9]+$/.test(rawLength)||!Number.isSafeInteger(expected)||expected<=0||
                       expected>MAX_PCM_BYTES||expected%2!==0))throw Error("invalid audio length");
  // Enforce the memory bound during read, not after an unbounded arrayBuffer.
  const reader=response.body.getReader(),pcm=new Uint8Array(expected??MAX_PCM_BYTES);let bytes=0,complete=false;
  try {
    while(true){
      const part=await abortable(reader.read(),signal);
      if(part.done)break;
      if(!(part.value instanceof Uint8Array)||part.value.length>pcm.length-bytes)
        throw Error("oversized audio");
      if(part.value.length){pcm.set(part.value,bytes);bytes+=part.value.length;}
    }
    if(!bytes||bytes%2||(expected!==null&&expected!==bytes))throw Error("invalid audio length");
    complete=true;
  }finally{
    if(!complete)try{Promise.resolve(reader.cancel()).catch(()=>{});}catch{}
    try{reader.releaseLock();}catch{}
  }
  return new DataView(pcm.buffer,0,bytes);
}

export function createPhoneAudio({win,doc,fetchImpl,requestMs=4000,pollMs=600,pcmMs=65000,onAuthLost=()=>{}}) {
  const panel=doc.getElementById("audio-panel"),button=doc.getElementById("audio-toggle"),label=doc.getElementById("audio-status");
  const Audio=win.AudioContext||win.webkitAudioContext;
  let scope=null,available=false,capability=null,run=null,notice="音声 OFF";
  const same=(a,b)=>a?.session_id===b?.session_id&&a?.handle===b?.handle;
  function paint(){if(!panel)return;panel.hidden=!scope||!available;button.disabled=!scope||!available;
    button.textContent=run?"音声 ON（停止）":"音声 OFF（聞く）";
    button.setAttribute?.("aria-pressed",String(!!run));label.textContent=notice;}
  function stop(message="音声 OFF") {
    const old=run;run=null;notice=message;
    if(old){
      win.clearInterval(old.timer);old.start?.abort();old.status?.abort();old.pcm?.abort();old.releaseLease?.();
      if(old.source){old.source.onended=null;try{old.source.stop();}catch{}try{old.source.disconnect();}catch{}}
      try{Promise.resolve(old.context.close()).catch(()=>{});}catch{}
    }
    paint();
  }
  function still(r){return run===r&&same(scope,r.scope)&&!doc.hidden;}
  async function request(kind,controller,payload){
    const options={method:payload===undefined?"GET":"POST",mode:"same-origin",credentials:"same-origin",
      redirect:"error",cache:"no-store",referrerPolicy:"no-referrer",signal:controller.signal};
    if(payload!==undefined){options.headers={"Content-Type":"application/json","X-Relay-Console":"manage"};
      options.body=JSON.stringify(payload);}
    return abortable(fetchImpl(audioRoutes[kind],options),controller.signal);
  }
  function authLost(){stop("認証が切れました。音声 OFF");onAuthLost();}
  async function discover(target,controller){
    const deadline=win.setTimeout(()=>controller.abort(),requestMs);
    try{
      const response=await request("capability",controller);
      if(capability!==controller||!same(target,scope)||controller.signal.aborted)return;
      if(response.status===401){authLost();return;}
      if(!response.ok)return;
      const value=await abortable(response.json(),controller.signal);
      if(capability===controller&&same(target,scope)&&!controller.signal.aborted&&fields(value,["available"])&&typeof value.available==="boolean"){
        available=value.available;paint();
      }
    }catch{}finally{win.clearTimeout(deadline);if(capability===controller)capability=null;}
  }
  function setScope(value){
    const target=Audio&&value&&isHandle(value.handle)&&isText(value.session_id,128)?Object.freeze({session_id:value.session_id,handle:value.handle}):null;
    if(same(scope,target))return;
    stop();capability?.abort();capability=null;scope=target;available=false;paint();
    if(target){capability=new AbortController();void discover(target,capability);}
  }
  function play(r,pcm){
    if(!still(r)||r.context.state!=="running")throw Error("audio blocked");
    const buffer=r.context.createBuffer(1,pcm.byteLength/2,AUDIO_RATE),samples=buffer.getChannelData(0);
    for(let i=0;i<samples.length;i++)samples[i]=pcm.getInt16(i*2,true)/32768;
    const source=r.context.createBufferSource();r.source=source;source.buffer=buffer;source.connect(r.context.destination);
    source.onended=()=>{
      if(r.source!==source)return;r.source=null;try{source.disconnect();}catch{}
      if(still(r)){notice="音声 ON";paint();void tick(r);}
    };
    source.start();notice="読み上げ中…";paint();
  }
  async function fetchPCM(r,sequence,after=null){
    // Mark before dispatch: lost/error responses never replay this event.
    r.consumed=sequence;
    const controller=new AbortController();r.pcm=controller;
    const deadline=win.setTimeout(()=>controller.abort(),pcmMs);
    try{
      const response=await request("pcm",controller,{...r.scope,epoch:r.epoch,sequence,...(after===null?{}:{after})});
      if(!still(r)||r.pcm!==controller||controller.signal.aborted)return;
      if(response.status===401){authLost();return;}
      if([403,404].includes(response.status)){stop("音声を利用できません。音声 OFF");return;}
      if(!response.ok){notice="この発話の音声は取得できませんでした。次の発話を待ちます。";paint();return;}
      const pcm=await exactPCM(response,r.epoch,sequence,controller.signal);
      if(still(r)&&r.pcm===controller&&!controller.signal.aborted&&r.latest===sequence)play(r,pcm);
    }catch{
      if(still(r)&&r.pcm===controller&&!controller.signal.aborted)stop("音声の接続を確認できません。音声 OFF");
      else if(still(r)&&r.pcm===controller){notice="音声取得がタイムアウトしました。次の発話を待ちます。";paint();}
    }finally{win.clearTimeout(deadline);if(r.pcm===controller)r.pcm=null;}
  }
  async function tick(r){
    if(!still(r)||r.status)return;
    if(r.context.state!=="running"){stop("音声の再生状態が変わりました。音声 OFF");return;}
    const controller=new AbortController();r.status=controller;
    const deadline=win.setTimeout(()=>controller.abort(),requestMs);
    try{
      const response=await request("status",controller,r.ordered&&r.epoch!==null?{...r.scope,epoch:r.epoch,after:r.consumed}:r.scope);
      if(!still(r)||r.status!==controller)return;
      if(response.status===401){authLost();return;}
      if(!response.ok)throw Error("audio status unavailable");
      const data=parseAudioStatus(await abortable(response.json(),controller.signal));
      if(!still(r)||r.status!==controller||controller.signal.aborted)return;
      if(!data.active){stop("Studio 停止または視聴者失効。音声 OFF");return;}
      if(r.epoch===null){r.epoch=data.epoch;r.ordered=data.ordered===true;r.consumed=data.sequence??0;r.latest=r.consumed;notice="音声 ON（新規の返事のみ）";paint();return;}
      if(r.ordered!==(data.ordered===true)||data.epoch!==r.epoch){stop("音声の接続先が変わりました。音声 OFF");return;}
      if(r.ordered){
        // E9: retain the earliest new authorized segment rather than jumping
        // to the newest. No local queue; server exposes one cursor-qualified event.
        // Poll for revocation while active, never supersede a pending/playback segment.
        if(data.sequence!==null&&data.sequence<=r.consumed){stop("音声の順序を確認できません。音声 OFF");return;}
        if(!r.source&&!r.pcm&&data.sequence!==null){const after=r.consumed;r.latest=data.sequence;void fetchPCM(r,data.sequence,after);}
        return;
      }
      const next=data.sequence??0;
      if(data.epoch!==r.epoch||next<r.latest){stop("音声の接続先が変わりました。音声 OFF");return;}
      r.latest=next;
      // Already-started speech may finish; never accumulate a queue. A newer
      // event invalidates the old pending fetch, which can no longer play.
      if(r.pcm&&next>r.consumed){const old=r.pcm;r.pcm=null;old.abort();}
      if(!r.source&&!r.pcm&&next>r.consumed)void fetchPCM(r,next);
    }catch{if(still(r)&&r.status===controller)stop("音声との接続が切れました。音声 OFF");}
    finally{win.clearTimeout(deadline);if(r.status===controller)r.status=null;}
  }
  // Same-origin tabs share one optional lock. PC stage is a different
  // origin and retains its independent explicit playback control.
  function acquireLease(r){
    const locks=win.navigator?.locks;
    if(!locks?.request)return Promise.resolve(true);
    const held=new Promise(resolve=>{r.releaseLease=resolve;});
    return new Promise(resolve=>{
      try{Promise.resolve(locks.request("relay-studio-phone-audio",{ifAvailable:true},lock=>{
        resolve(!!lock);return lock?held:undefined;
      })).catch(()=>{resolve(false);if(run===r)stop("音声の排他状態が変わりました。音声 OFF");});}
      catch{resolve(false);}
    });
  }
  async function toggle(){
    if(run){stop();return;}
    if(!scope||!available||doc.hidden)return;
    let context;
    try{context=new Audio();}catch{stop("音声を開始できません。音声 OFF");return;}
    const r={scope,context,epoch:null,ordered:false,latest:0,consumed:0,status:null,pcm:null,source:null,timer:null,start:new AbortController()};run=r;
    notice="音声開始中…";paint();
    const deadline=win.setTimeout(()=>r.start.abort(),requestMs);
    try{
      // resume() invoked directly within the ON tap's user activation.
      await abortable(context.resume(),r.start.signal);
      if(!still(r))return;
      if(context.state!=="running")throw Error("autoplay blocked");
      const acquired=await abortable(acquireLease(r),r.start.signal);
      if(!still(r))return;
      if(!acquired){stop("別のブラウザ画面で音声が ON です。音声 OFF");return;}
      void tick(r);r.timer=win.setInterval(()=>void tick(r),pollMs);
    }catch{if(run===r)stop("音声の再生許可を確認できません。音声 OFF");}
    finally{win.clearTimeout(deadline);}
  }
  if(panel){button.onclick=toggle;doc.addEventListener?.("visibilitychange",()=>{if(doc.hidden)stop();});}
  paint();
  return Object.freeze({setScope,stop,toggle,state:()=>({on:!!run,available,epoch:run?.epoch??null,consumed:run?.consumed??0})});
}

export function createPhoneStudio({doc=document,win=window,fetchImpl=globalThis.fetch,
  requestMs=4000,pollMs=1500,audioPollMs=600,pcmMs=65000}={}) {
  const byId=id=>doc.getElementById(id);
  let auth="checking",snapshot=null,session=null,active=true,operation=null,poll=null,generation=0,timer=null;
  let preferredHandle="",notice="",status="接続を確認しています…",viewerKey=null,historyKey=null;
  const stop=()=>{generation++;poll?.controller.abort();poll=null;};
  const audio=byId("audio-panel")?createPhoneAudio({win,doc,fetchImpl,requestMs,pollMs:audioPollMs,pcmMs,
    onAuthLost:()=>blockAuth("ログインが切れました。")}):null;
  const controls=()=>[byId("viewer"),byId("viewer-name"),byId("admit-send"),byId("comment"),byId("comment-send")];
  function clearView({draft=true}={}) {
    audio?.setScope(null);
    snapshot=null;
    preferredHandle="";viewerKey=historyKey=null;
    byId("viewer").replaceChildren();
    byId("history").replaceChildren();
    byId("empty-history").hidden=false;
    if(draft) {
      byId("comment").value="";
      byId("viewer-name").value="";
      byId("admit-details").open=false;
    }
  }
  function updateControls() {
    const owner=auth==="authenticated";
    byId("status").textContent=status;
    byId("notice").textContent=notice;
    byId("login-panel").hidden=auth!=="required";
    byId("logout").hidden=!owner && auth!=="logout_unknown";
    byId("logout").textContent=auth==="logout_unknown"?"ログアウト再試行":"ログアウト";
    byId("logout").disabled=!!operation;
    byId("sign-in").disabled=!!operation;
    byId("refresh").hidden=auth==="required" || auth==="logout_unknown";
    byId("refresh").disabled=!!operation || !!poll;
    byId("content").hidden=!(owner && snapshot?.connected);
    const unavailable=!!operation || !snapshot?.connected || !snapshot?.accepting || !owner;
    for(const item of controls())item.disabled=unavailable;
    const selected=owner&&snapshot?.connected&&snapshot.accepting&&snapshot.viewers.some(v=>v.handle===byId("viewer").value);
    byId("comment-send").disabled=unavailable || !selected;
    audio?.setScope(selected?{session_id:snapshot.session_id,handle:byId("viewer").value}:null);
  }
  function blockAuth(message) {
    stop();auth="required";session=null;clearView();status="ログインが必要です";notice=message;
    byId("password").value="";updateControls();
  }
  function option(value,label) {
    const item=doc.createElement("option");item.value=value;item.textContent=label;return item;
  }
  function message(label,text,reply=false) {
    const item=doc.createElement("li"),title=doc.createElement("strong");
    item.className=reply?"message reply":"message";
    title.textContent=label;item.append(title,doc.createTextNode(text));return item;
  }
  function render(data) {
    const changed=session!==null && session!==data.session_id;
    if(changed) {clearView();notice="接続先が変わりました。視聴者を選び直してください。";}
    session=data.session_id;auth="authenticated";
    snapshot=data;
    status=!data.connected?"Studio 未接続":data.accepting?"Studio 接続中":"Studio 受付停止中";
    if(!data.connected) {
      clearView();snapshot=data;updateControls();return;
    }
    const oldHandle=preferredHandle || byId("viewer").value;
    const counts=new Map();
    for(const v of data.viewers)counts.set(v.display_name,(counts.get(v.display_name)||0)+1);
    // A display name never conveys identity; a server handle is the sole
    // option value, and a duplicate label includes the stable short handle.
    const nextViewers=JSON.stringify(data.viewers);
    // Leave native Android selection UI alone when the server list is unchanged.
    if(nextViewers!==viewerKey){
      byId("viewer").replaceChildren(option("","視聴者を選んでください"),
        ...data.viewers.map(v=>option(v.handle,
          counts.get(v.display_name)>1?v.display_name+" · "+v.handle.slice(0,8):v.display_name)));
      viewerKey=nextViewers;
    }
    byId("viewer").value=data.viewers.some(v=>v.handle===oldHandle)?oldHandle:"";
    preferredHandle="";
    const nextHistory=JSON.stringify([data.comments,data.outputs]);
    if(nextHistory===historyKey){updateControls();return;}
    const list=byId("history");
    const atEnd=historyKey===null || list.scrollHeight-list.scrollTop-list.clientHeight<40;
    const previousScroll=list.scrollTop;
    const linked=new Set(),history=[];
    for(const c of data.comments) {
      history.push(message(c.display_name+" · "+STATES[c.status],c.text));
      if(c.speech_sequence===null)continue;
      data.outputs.forEach((o,i)=>{
        if(o.response_to===c.speech_sequence) {
          linked.add(i);history.push(message("Self"+(o.expression?" · "+EXPRESSIONS[o.expression]:""),o.text,true));
        }
      });
    }
    data.outputs.forEach((o,i)=>{
      if(!linked.has(i))history.push(message("Self"+(o.expression?" · "+EXPRESSIONS[o.expression]:""),o.text,true));
    });
    list.replaceChildren(...history);historyKey=nextHistory;
    if(Number.isFinite(list.scrollHeight))list.scrollTop=atEnd?list.scrollHeight:previousScroll;
    byId("empty-history").hidden=history.length>0;
    updateControls();
  }
  async function request(route,controller,payload) {
    const options={method:payload===undefined?"GET":"POST",mode:"same-origin",credentials:"same-origin",
      redirect:"error",cache:"no-store",referrerPolicy:"no-referrer",signal:controller.signal};
    if(payload!==undefined) {
      options.headers={"Content-Type":"application/json","X-Relay-Console":"manage"};
      options.body=JSON.stringify(payload);
    }
    return abortable(fetchImpl(routes[route],options),controller.signal);
  }
  function bounded(controller) {return win.setTimeout(()=>controller.abort(),requestMs);}
  async function refresh() {
    if(!active || operation || poll || auth==="required" || auth==="logout_unknown")return;
    const record={controller:new AbortController(),version:generation};
    poll=record;updateControls();
    const deadline=bounded(record.controller);
    try {
      const r=await request("status",record.controller);
      if(!active || poll!==record || record.version!==generation || record.controller.signal.aborted)return;
      if(r.status===401){blockAuth("ログインしてください。");return;}
      if(!r.ok)throw Error("status unavailable");
      const data=parseStatus(await abortable(r.json(),record.controller.signal));
      if(active && poll===record && record.version===generation && !record.controller.signal.aborted)render(data);
    }catch{
      if(active && poll===record && record.version===generation) {
        clearView();status="Studio に接続できません。";updateControls();
      }
    }finally{
      win.clearTimeout(deadline);
      if(poll===record) {
        if(record.controller.signal.aborted && active && record.version===generation) {
          clearView();status="接続確認がタイムアウトしました。";
        }
        poll=null;updateControls();
      }
    }
  }
  function begin(kind) {
    if(!active||operation)return null;
    stop();const record={kind,controller:new AbortController(),version:generation};
    operation=record;record.deadline=bounded(record.controller);updateControls();return record;
  }
  const owns=record=>active && operation===record && record.version===generation;
  function finish(record,{refreshAfter=true}={}) {
    win.clearTimeout(record.deadline);
    if(operation!==record)return;
    operation=null;updateControls();
    if(refreshAfter && active && auth!=="required" && auth!=="logout_unknown")void refresh();
  }
  async function login(event) {
    event?.preventDefault();
    if(auth!=="required"||operation)return;
    const password=byId("password").value;
    byId("password").value="";
    if(!password)return;
    const record=begin("login");if(!record)return;
    try {
      const r=await request("login",record.controller,{password});
      if(!owns(record))return;
      if(record.controller.signal.aborted)throw Error("timeout");
      if(!r.ok) {
        notice=r.status===429?"試行が続きました。少し待ってからやり直してください。":
          r.status===401?"パスワードを確認してください。":"ログインできませんでした。";
        return;
      }
      auth="checking";status="認証を確認しています…";notice="";
    }catch {
      if(owns(record)){
        auth="checking";status="認証状態を再確認しています…";
        notice="ログイン結果は不明です。接続確認後、必要な場合だけ再入力してください。";
      }
    }finally{finish(record);}
  }
  async function logout() {
    if(!["authenticated","logout_unknown"].includes(auth)||operation)return;
    const record=begin("logout");if(!record)return;
    auth="logout_unknown";session=null;clearView();status="ログアウトを確認しています…";notice="";
    byId("password").value="";updateControls();
    try {
      const r=await request("logout",record.controller,{});
      if(!owns(record))return;
      if(record.controller.signal.aborted||!r.ok)throw Error("logout uncertain");
      auth="required";status="ログアウトしました";notice="";
    }catch {
      if(owns(record)) {
        status="ログアウト結果を確認できません。";
        notice="表示を停止しました。ログアウト再試行を押してください。";
      }
    }finally{finish(record,{refreshAfter:false});}
  }
  async function mutate(kind,event) {
    event?.preventDefault();
    if(auth!=="authenticated"||operation||!snapshot?.connected||!snapshot?.accepting)return;
    const sessionId=snapshot.session_id,element=byId(kind==="comment"?"comment":"viewer-name");
    const text=element.value;
    const handle=byId("viewer").value;
    if(kind==="comment" ? !isText(text,512)||!snapshot.viewers.some(v=>v.handle===handle) :
      !isText(text,64)||/[\u0000-\u001f]/.test(text))return;
    const payload=kind==="comment"?{session_id:sessionId,handle,text}:{session_id:sessionId,display_name:text};
    const record=begin(kind);
    if(!record)return;
    try{
      const r=await request(kind,record.controller,payload);
      if(!owns(record))return;
      if(record.controller.signal.aborted)throw Error("timeout");
      if(r.status===401){blockAuth("ログインが切れました。");return;}
      if([400,403,404,409,415,422,429].includes(r.status)){
        notice="受け付けられませんでした。接続状態と視聴者を確認してください。";return;
      }
      if(!r.ok)throw Error("unknown acceptance");
      const result=await abortable(r.json(),record.controller.signal);
      if(!owns(record))return;
      if(record.controller.signal.aborted || !result || result.status!=="ACCEPTED" ||
          (kind==="comment"?!isSequence(result.sequence):!isHandle(result.handle)))throw Error("unknown acceptance");
      element.value="";
      if(kind==="admit"){preferredHandle=result.handle;byId("admit-details").open=false;}
      notice=kind==="comment"?"コメントを受け付けました。返事は自動更新されます。":"視聴者を発行しました。";
    }catch{
      if(owns(record)){
        // The server may have accepted it before the response was lost.
        // Clear the attempted input, never replay it or infer success.
        element.value="";
        notice="受付結果が不明です。履歴を確認してから、必要な場合だけ手動で再入力してください。";
      }
    }finally{finish(record);}
  }
  function start() {
    if(active&&timer!==null)return;
    active=true;
    // Do not silently recover data after a logout whose disposition is unknown.
    if(auth!=="logout_unknown"){auth="checking";status="接続を確認しています…";}
    updateControls();void refresh();
    timer=win.setInterval(refresh,pollMs);
  }
  function suspend() {
    active=false;stop();
    if(operation){
      const pending=operation;operation=null;pending.controller.abort();
      win.clearTimeout(pending.deadline);
      if(pending.kind==="logout"){
        auth="logout_unknown";status="ログアウト結果を確認できません。";
        notice="表示を停止しました。ログアウト再試行を押してください。";
      }
      else if(pending.kind==="admit"||pending.kind==="comment")
        notice="受付結果が不明です。再接続後に履歴を確認してください。";
    }
    if(timer!==null)win.clearInterval(timer);timer=null;
    session=null;clearView();
    byId("password").value="";
    updateControls();
  }
  byId("login").onsubmit=login;
  byId("logout").onclick=logout;
  byId("refresh").onclick=refresh;
  byId("admit-form").onsubmit=e=>mutate("admit",e);
  byId("comment-form").onsubmit=e=>mutate("comment",e);
  byId("viewer").onchange=updateControls;
  win.addEventListener("pagehide",suspend);
  win.addEventListener("pageshow",start);
  updateControls();
  return Object.freeze({start,suspend,refresh,login,logout,
    admit:e=>mutate("admit",e),comment:e=>mutate("comment",e),
    state:()=>({auth,session,connected:!!snapshot?.connected,busy:!!operation,notice,status}),
    audio:audio?.state});
}
if(typeof document!=="undefined"&&typeof window!=="undefined")
  createPhoneStudio().start();
