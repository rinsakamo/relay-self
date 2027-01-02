// Reproducible private smoke test only; never use for arbitrary messages.
export const config={parentOrigin:"http://127.0.0.1:8765",model:"relm_preview_v2",muted:true};
const SAMPLE_TEXT="私はリルム。できないこともあるけど、もう一回やってみるね！";
const SHA="8c164e09aa95ce7a3189d8ca68861cc181372ee2384cbfbe4ea307f0b0e05297";
export function createProvider(){return async(event,signal)=>{
  if(event.text!==SAMPLE_TEXT||signal.aborted)throw Error("not the approved test utterance");
  const response=await fetch("./relm_e4/ReLM-voice-caption-A.wav",{signal,redirect:"error",cache:"no-store",credentials:"omit"});
  if(!response.ok)throw Error("sample absent");
  const expected=491564, bytes=new Uint8Array(expected);let used=0;
  const reader=response.body.getReader();
  try{
    for(;;){const {done,value}=await reader.read();
      if(done)break;
      if(signal.aborted||used+value.byteLength>expected)throw Error("sample size");
      bytes.set(value,used);used+=value.byteLength;
    }
    if(used!==expected)throw Error("sample size");
  }finally{await reader.cancel().catch(()=>{});reader.releaseLock();}
  const hash=[...new Uint8Array(await crypto.subtle.digest("SHA-256",bytes.buffer))].map(x=>x.toString(16).padStart(2,"0")).join("");
  if(hash!==SHA||signal.aborted)throw Error("sample changed");
  const decoder=new OfflineAudioContext(1,1,48000);
  const decoded=await decoder.decodeAudioData(bytes.buffer);
  if(signal.aborted||Math.abs(decoded.duration-5.12)>.001||decoded.numberOfChannels!==1||decoded.sampleRate!==48000||decoded.length!==245760)
    throw Error("sample decode");
  return decoded;
};}
