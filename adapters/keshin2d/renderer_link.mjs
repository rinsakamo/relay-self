// Private generic host link. No renderer credential, Self ID, arbitrary
// commands or external assets; only the exact configured parent capability.
const EXPRESSIONS=new Set(["neutral","happy","angry","sad","relaxed","surprised"]);
function validEvent(e){
  return e && /^[0-9a-f]{32}$/.test(e.epoch) && Number.isSafeInteger(e.sequence) && e.sequence>0 &&
    typeof e.text==="string" && [...e.text].length>0 && [...e.text].length<=512 &&
    (e.expression===null || EXPRESSIONS.has(e.expression));
}
export function installRendererLink({win=window,expectedOrigin,renderer,provider,muted=true,announce=()=>{},ready=Promise.resolve()}){
  const m=/^http:\/\/127\.0\.0\.1:([1-9][0-9]{0,4})$/.exec(expectedOrigin);
  if(!m||Number(m[1])<1024||Number(m[1])>65535||typeof provider!=="function"||typeof muted!=="boolean")
    throw Error("invalid private renderer configuration");
  let port=null,wholeClosed=false,currentEpoch=null,high=0,active=null,connectedReady=false;
  const retired=new Set();
  function emit(data){try{port?.postMessage(data);}catch{}}
  function result(event,status){emit({type:"speech.result",epoch:event.epoch,sequence:event.sequence,status});}
  function cancel(record){
    if(!record)return;
    record.controller.abort();renderer.cancel(record.event.epoch,record.event.sequence);
    clearInterval(record.timer);
    if(active===record)active=null;
    result(record.event,"CANCELLED");
  }
  function close(){
    if(wholeClosed)return;
    wholeClosed=true;cancel(active);
    if(currentEpoch!==null)renderer.close(currentEpoch);
    try{port?.close();}catch{}port=null;
    win.removeEventListener("message",attach);win.removeEventListener("pagehide",close);
  }
  async function play(e){
    if(!validEvent(e))return;
    if(retired.has(e.epoch)||active || (e.epoch===currentEpoch&&e.sequence<=high)){
      result(e,"REJECTED");return;
    }
    if(e.epoch!==currentEpoch){
      if(retired.size>=1024||!renderer.openEpoch(e.epoch)){result(e,"REJECTED");return;}
      if(currentEpoch!==null)retired.add(currentEpoch);
      currentEpoch=e.epoch;high=0;
    }
    high=e.sequence;
    const record={event:e,controller:new AbortController(),timer:null,started:false};
    active=record;
    try{
      const audio=await provider(e,record.controller.signal);
      if(active!==record||record.controller.signal.aborted||wholeClosed)return;
      // Poll only the exact renderer's graph state; never treat a send ACK
      // or a queued source as an actual playback start.
      record.timer=setInterval(()=>{
        const s=renderer.state().last;
        if(active===record&&!record.started&&s?.epoch===e.epoch&&s?.sequence===e.sequence&&s.started){
          record.started=true;emit({type:"speech.started",epoch:e.epoch,sequence:e.sequence});announce("発話中");
        }
      },40);
      const terminal=await renderer.play({...e,expression:e.expression??"neutral"},audio,{muted});
      if(active!==record||wholeClosed)return;
      const status=["COMPLETED_GRAPH","FAILED","CANCELLED","REJECTED"].includes(terminal?.status)&&
        terminal.epoch===e.epoch&&terminal.sequence===e.sequence?terminal.status:"FAILED";
      result(e,status);announce(status);
    }catch{if(active===record&&!wholeClosed){result(e,"FAILED");announce("音声または描画を開始できませんでした。");}}
    finally{clearInterval(record.timer);if(active===record)active=null;}
  }
  function receive(m){
    if(wholeClosed||!m||typeof m!=="object")return;
    if(m.type==="close"){close();return;}
    if(!connectedReady)return;
    if(m.type==="speech.play"){void play(m.event);return;}
    if(m.type==="speech.cancel"&&active?.event.epoch===m.epoch&&active?.event.sequence===m.sequence)cancel(active);

  }
  function attach(e){
    if(wholeClosed||port||e.source!==win.parent||e.origin!==expectedOrigin||
       e.data?.type!=="relay.renderer.attach"||e.data.version!==1||e.ports?.length!==1)return;
    port=e.ports[0];port.onmessage=msg=>receive(msg.data);port.onmessageerror=close;port.start?.();
    Promise.resolve(ready).then(()=>{if(!wholeClosed){connectedReady=true;emit({type:"ready",version:1});}},close);
  }
  win.addEventListener("message",attach);win.addEventListener("pagehide",close,{once:true});
  return {close};
}
