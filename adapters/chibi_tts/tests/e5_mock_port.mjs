// The real E4 feed/port/renderer-link plus the real local PCM provider.
// The WebAudio buffer and renderer are test doubles; no browser/device/model.
import assert from "node:assert/strict";
import {MessageChannel} from "node:worker_threads";
import {pathToFileURL} from "node:url";
import path from "node:path";
import {SpeechFeed} from "../../../src/relay_v02/console_assets/speech_feed.mjs";
import {RendererPort} from "../../../src/relay_v02/console_assets/renderer_port.mjs";
import {installRendererLink} from "../../keshin2d/renderer_link.mjs";
import {createChibiProvider} from "../client_provider.mjs";

const [base,origin,stagePath] = process.argv.slice(2);
const PARENT="http://127.0.0.1:8765", E="a".repeat(32), actual=[];
const builtinFetch=globalThis.fetch;
const wireFetch=async(relative, o)=>{
  const response=await builtinFetch(new URL(relative,base),{...o,headers:{...o.headers,
    Origin:origin,"Sec-Fetch-Site":"same-origin","Sec-Fetch-Mode":"same-origin"}});
  if(response.status!==200)console.error("mock local wire status",response.status);
  return response;
};
function buffer(frames,channels,rate){
  const values=new Float32Array(frames);
  return {length:frames,numberOfChannels:channels,sampleRate:rate,getChannelData:i=>{assert.equal(i,0);return values;}};
}
let provider;
if(stagePath){
  globalThis.fetch=wireFetch;
  globalThis.AudioBuffer=class {constructor({length,numberOfChannels,sampleRate}){return buffer(length,numberOfChannels,sampleRate)}};
  const staged=await import(pathToFileURL(path.join(stagePath,"relay-speech-local-config.mjs")).href);
  assert.equal(staged.config.model,"relm_preview_v6");assert.equal(staged.config.parentOrigin,PARENT);assert.equal(staged.config.muted,true);
  provider=staged.createProvider();
}else provider=createChibiProvider({fetchImpl:wireFetch,createAudioBuffer:buffer,deadlineMs:2000});

let active=null;
const renderer={openEpoch:e=>{assert.equal(e,E);return true},
 play(e,b,o){actual.push({e,pcm:[...b.getChannelData(0)],rate:b.sampleRate,muted:o.muted});active=e;
  return Promise.resolve({epoch:e.epoch,sequence:e.sequence,status:"COMPLETED_GRAPH"})},
 state:()=>({last:active&&{...active,started:true}}),cancel:()=>{},close:()=>{}};
const listeners=new Map(),parent={};
const win={parent,addEventListener:(t,f)=>listeners.set(t,f),removeEventListener:(t,f)=>{if(listeners.get(t)===f)listeners.delete(t);}};
const link=installRendererLink({win,expectedOrigin:PARENT,provider,renderer,muted:true});
const ch=new MessageChannel();const host=new RendererPort(ch.port1);
listeners.get("message")({source:parent,origin:PARENT,data:{type:"relay.renderer.attach",version:1},ports:[ch.port2]});
await host.waitReady(1000);
const feed=new SpeechFeed((e,s)=>host.speak(e,s));
const old={sequence:1,text:"過去の返答",expression:null},fresh={sequence:2,text:"私はリルム。",expression:"happy"};
feed.update({active:true,epoch:E,head:1,events:[old]});
assert.equal(actual.length,0);
feed.update({active:true,epoch:E,head:2,events:[old,fresh]});
for(let i=0;i<100&&!actual.length;i++)await new Promise(r=>setTimeout(r,20));
assert.equal(actual.length,1);
assert.equal(actual[0].e.sequence,2);assert.equal(actual[0].e.expression,"happy");assert(actual[0].muted);
assert.equal(actual[0].rate,24000);assert.deepEqual(actual[0].pcm.slice(0,3),[0,409/32768,-512/32768]);
feed.update({active:true,epoch:E,head:2,events:[old,fresh]});
await new Promise(r=>setTimeout(r,25));assert.equal(actual.length,1);
feed.update({active:false,epoch:null,head:0,events:[]});feed.reset();host.close();link.close();
console.log(JSON.stringify({observedOnly:true,delivered:actual.length,sequence:actual[0].e.sequence,rate:actual[0].rate,
 expression:actual[0].e.expression,muted:actual[0].muted,actualBrowser:false,realAudio:false,approvedStage:!!stagePath}));
