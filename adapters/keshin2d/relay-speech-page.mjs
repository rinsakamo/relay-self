import {installRendererLink} from "./renderer_link.mjs";
import {config,createProvider} from "./relay-speech-local-config.mjs";
const frame=document.getElementById("avatar"),status=document.getElementById("status"),unlock=document.getElementById("unlock");
const model=config.model;
if(typeof model!=="string"||!/^[-_a-zA-Z0-9]{1,64}$/.test(model))throw Error("invalid local model");
const query=new URLSearchParams({model,ui:"0",bg:"white",hands:"0",twin:"0",yaw:"0",pitch:"0",roll:"0",life:"0",bodyMove:"0",exprLive:"0",eyeR:"1",eyeL:"1",mouthOpen:"0",relaySpeech:"1"});
let renderer=null,timer,resolveReady,rejectReady,until=performance.now()+15000;
const ready=new Promise((resolve,reject)=>{resolveReady=resolve;rejectReady=reject;});
ready.catch(()=>{});
const proxy=Object.fromEntries(["openEpoch","unlock","play","cancel","close","state"]
  .map(name=>[name,(...args)=>renderer[name](...args)]));
const bridge=installRendererLink({expectedOrigin:config.parentOrigin,renderer:proxy,
  provider:createProvider(),muted:config.muted,announce:s=>status.textContent=s,ready});
function check(){
  const child=frame.contentWindow;
  if(child?.__ready&&child.__relaySpeech){
    renderer=child.__relaySpeech;resolveReady();
    status.textContent=config.muted?"ローカル描画準備完了（無音検証）":"準備完了：音声を有効化してください";
    unlock.disabled=config.muted;return;
  }
  if(performance.now()>until){status.textContent="描画エラー";rejectReady(Error("renderer timeout"));return;}
  timer=setTimeout(check,100);
}
unlock.onclick=async()=>{if(!renderer)return;const r=await renderer.unlock();
  status.textContent=r.ready?"音声を有効化しました":"未許可：再度クリックしてください";unlock.disabled=false;};
frame.addEventListener("load",()=>{clearTimeout(timer);
  if(renderer){bridge.close();status.textContent="描画再読込：親画面から再接続が必要";unlock.disabled=true;return;}
  until=performance.now()+15000;check();});
frame.src="index.html?"+query;
window.addEventListener("pagehide",()=>{clearTimeout(timer);bridge.close();});
