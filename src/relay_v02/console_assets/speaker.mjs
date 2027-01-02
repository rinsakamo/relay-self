import {SpeechFeed} from "/assets/speech_feed.mjs";
import {attachRendererFrame,retireRendererFrame,withSpeakerLease} from "/assets/renderer_port.mjs";
const by=id=>document.getElementById(id), origin=document.querySelector('meta[name="relay-renderer-origin"]').content;
let frame=by("renderer");
let retirement=null,requiresReload=false;
// Private speaker-page readback only; no credentials, text, or commands.
Object.defineProperty(window,"__relaySpeakerRetirement",{value:()=>retirement});
let link=null,feed=null,timer=null,polling=false,epoch=0,armed=false,ready=false,releaseLease=null;
const status=text=>{by("status").textContent=text;};
function stop(message="停止しました。",reason="LOCAL_STOP"){
  // Snapshot before reset: abort clears the link's pending identity.
  const target=link?.retirementTarget();
  const needsRetire=Boolean(link)||!frame.hidden||frame.hasAttribute("src");
  epoch++;armed=false;clearInterval(timer);timer=null;feed?.reset();feed=null;link?.close();link=null;
  ready=false;let available=!requiresReload&&frame.isConnected===true;
  try{
    if(needsRetire){
      const retired=retireRendererFrame(frame);
      frame=retired.frame;requiresReload ||= !retired.available;
      available=!requiresReload;
      if(available)watchRenderer(frame);
      if(target)retirement=Object.freeze({version:1,...target,reason,
        status:retired.retired?"FRAME_CONTEXT_RETIRED":"RETIREMENT_UNCONFIRMED"});
    }
  }finally{
    const release=releaseLease;releaseLease=null;release?.();
    by("open").disabled=!available;by("stop").disabled=true;by("arm").disabled=true;
    status(available?message:"レンダラー停止。画面を再読み込みしてください。");
  }
  return available;
}
async function poll(){
  if(!armed||polling) return;
  polling=true;const own=epoch;
  try{
    const r=await fetch("/api/studio/speech-events",{cache:"no-store",signal:AbortSignal.timeout(3000)});
    if(!armed||own!==epoch)return;
    if(!r.ok){stop("Studio認証または接続が切れました。","STUDIO_UNAVAILABLE");return;}
    const data=await r.json();
    if(!armed||own!==epoch)return;
    if(!data.active){stop("Studio停止中","STUDIO_INACTIVE");return;}
    feed.update(data);
  }catch{if(armed&&own===epoch)stop("Studioとの接続が切れました。","STUDIO_UNAVAILABLE");}
  finally{polling=false;}
}
by("open").onclick=()=>{
  if(!stop("レンダラー読込中…","REOPEN"))return;retirement=null;ready=false;by("arm").disabled=true;
  frame.hidden=false;frame.src=origin+"/relay-speech.html";by("open").disabled=true;
};
function watchRenderer(owner){
  owner.addEventListener("load",()=>{
    if(owner!==frame||owner.hidden)return;
    if(armed||link){stop("レンダラーが再読込されました。","RENDERER_RELOAD");return;}
    ready=true;by("open").disabled=false;by("arm").disabled=false;status("レンダラーを確認し、連携を開始してください。");
  });
}
watchRenderer(frame);
by("arm").onclick=async()=>{
  if(!ready||armed||link)return;
  const own=++epoch;by("arm").disabled=true;by("stop").disabled=false;
  try{
    const acquired=await withSpeakerLease(navigator.locks,async()=>{
      if(epoch!==own)return;
      const held=new Promise(resolve=>{releaseLease=resolve;});
      retirement=null;
      link=attachRendererFrame(frame,origin,{status});
      await link.waitReady(17000);
      if(epoch!==own)return;
      // Baseline first successful feed read; no pre-arm playback.
      const ownLink=link;feed=new SpeechFeed((event,signal)=>ownLink.speak(event,signal));
      armed=true;status("発話連携中（新規発話のみ）");await poll();
      if(armed&&epoch===own)timer=setInterval(poll,500);
      await held;
    });
    if(!acquired&&epoch===own)stop("別の発話連携が起動中、またはこのブラウザは排他制御に非対応です。","ARM_FAILED");
  }catch{if(epoch===own)stop("レンダラー未接続。ローカル設定を確認してください。","ARM_FAILED");}
};
by("stop").onclick=()=>stop();
window.addEventListener("pagehide",()=>stop("停止しました。","PAGEHIDE"));
