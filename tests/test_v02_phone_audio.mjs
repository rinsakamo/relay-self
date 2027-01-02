import {test} from "node:test";
import assert from "node:assert/strict";
import {createPhoneAudio,createPhoneStudio,parseAudioStatus} from "../src/relay_v02/console_assets/studio-phone.js";

const A="a".repeat(32),B="b".repeat(32),E="e".repeat(32),F="f".repeat(32);
const S={session_id:"session",handle:A};
const turn=()=>new Promise(r=>setImmediate(r));
async function flush(){for(let i=0;i<4;i++)await turn();}
function deferred(){let resolve,reject;const promise=new Promise((r,j)=>{resolve=r;reject=j});return {promise,resolve,reject};}
const reply=(code,value={})=>({status:code,ok:code>=200&&code<300,json:async()=>value});
const status=(sequence,epoch=E)=>({active:true,epoch,sequence});
const inactive={active:false,epoch:null,sequence:null};
const pcm=(seq,epoch=E,bytes=new Uint8Array([0,128,0,0,255,127]))=>new Response(bytes,{headers:{
  "Content-Type":"application/octet-stream","X-Sample-Rate":"24000","X-Relay-Epoch":epoch,
  "X-Relay-Sequence":String(seq),"Content-Length":String(bytes.length)}});
class Node {
  constructor(tag="div"){this.tag=tag;this.value="";this.children=[];this.hidden=false;this.disabled=false;this._text="";this.attributes={};}
  set textContent(x){this._text=String(x);this.children=[];}
  get textContent(){return this._text+this.children.map(c=>c.textContent).join("");}
  replaceChildren(...items){this.children=items;if(this.tag==="select")this.value=items[0]?.value||"";}
  append(...items){this.children.push(...items);}
  setAttribute(k,v){this.attributes[k]=v;}
}
function rig(handler,{pcmMs=100,requestMs=100,resumeGate=null,studio=false,locks=null}={}){
  const contexts=[],sources=[],calls=[],listeners=new Map(),docs=new Map(),intervals=new Map();let count=0,lost=0;
  class AudioContext {
    constructor(){this.state="suspended";this.destination={};contexts.push(this);}
    async resume(){if(resumeGate)await resumeGate.promise;this.state="running";}
    async close(){this.state="closed";this.closed=true;}
    createBuffer(ch,n,rate){assert.equal(ch,1);assert.equal(rate,24000);let values=new Float32Array(n);return {values,getChannelData:()=>values};}
    createBufferSource(){const s={starts:0,stops:0,disconnects:0,connect(){},disconnect(){this.disconnects++},start(){this.starts++},stop(){this.stops++}};sources.push(s);return s;}
  }
  const ids=["audio-panel","audio-toggle","audio-status","status","notice","login-panel","logout","sign-in","refresh","content","viewer","viewer-name","admit-send","comment","comment-send","history","empty-history","admit-details","password","login","admit-form","comment-form"];
  const nodes=Object.fromEntries(ids.map(id=>[id,new Node(id==="viewer"?"select":"div")]));
  const doc={hidden:false,getElementById:id=>nodes[id],createElement:t=>new Node(t),createTextNode:t=>({textContent:String(t)}),addEventListener:(name,fn)=>docs.set(name,fn)};
  const win={AudioContext,navigator:locks?{locks}:undefined,setTimeout,clearTimeout,setInterval(fn,ms){intervals.set(++count,{fn,ms});return count},
    clearInterval:id=>intervals.delete(id),addEventListener:(name,fn)=>listeners.set(name,fn)};
  const fetchImpl=(url,opt)=>{calls.push({url,opt,payload:opt.body?JSON.parse(opt.body):null});return handler(url,opt,calls.at(-1).payload)};
  const control=studio?createPhoneStudio({win,doc,fetchImpl,requestMs,pcmMs}):createPhoneAudio({win,doc,fetchImpl,requestMs,pcmMs,onAuthLost:()=>lost++});
  return {control,nodes,contexts,sources,calls,listeners,docs,doc,lost:()=>lost,
    tick:async()=>{for(const x of intervals.values())if(x.ms===600)x.fn();await flush()},
    pcmCalls:()=>calls.filter(c=>c.url.endsWith("/pcm")),
    statusCalls:()=>calls.filter(c=>c.url==="/api/studio/audio/status"),intervals};
}
async function arm(r){r.control.setScope(S);await flush();assert.equal(r.control.state().available,true);await r.control.toggle();await flush();}
function ordinary({sequence=3}={}){let seq=sequence;return {set:v=>seq=v,fn:async url=>url.endsWith("capability")?reply(200,{available:true}):url.endsWith("/status")?reply(200,status(seq)):pcm(seq)};}

test("strict projection, capability is optional, no audio before explicit ON",async()=>{
  for(const bad of [{active:true,epoch:null,sequence:1},status(0),status(1,"bad"),{...inactive,other:1},{...inactive,sequence:1}])assert.throws(()=>parseAudioStatus(bad));
  assert.deepEqual(parseAudioStatus(inactive),inactive);assert.deepEqual(parseAudioStatus(status(null)),status(null));
  const r=rig(async()=>reply(200,{available:false}));assert.equal(r.nodes["audio-panel"].hidden,true);
  r.control.setScope(S);await flush();await r.control.toggle();assert.equal(r.contexts.length,0);assert.equal(r.calls.length,1);assert.equal(r.calls[0].opt.method,"GET");
});

test("explicit AudioContext resume, baseline never plays, exact authorized signed16 PCM once",async()=>{
  const o=ordinary(),r=rig(o.fn);await arm(r);assert.equal(r.contexts.length,1);assert.equal(r.pcmCalls().length,0);
  assert.equal(r.nodes["audio-toggle"].attributes["aria-pressed"],"true");o.set(4);await r.tick();
  assert.equal(r.sources.length,1);assert.equal(r.sources[0].starts,1);
  assert.deepEqual(Array.from(r.sources[0].buffer.values),[-1,0,32767/32768]);
  const call=r.pcmCalls()[0];assert.deepEqual(call.payload,{...S,epoch:E,sequence:4});assert.equal(call.opt.headers["X-Relay-Console"],"manage");
  assert.equal(call.opt.credentials,"same-origin");assert.equal(call.opt.mode,"same-origin");assert.equal(call.opt.redirect,"error");
  r.sources[0].onended();await flush();await r.tick();assert.equal(r.pcmCalls().length,1);
  await r.control.toggle();assert.equal(r.contexts[0].closed,true);assert.equal(r.nodes["audio-toggle"].attributes["aria-pressed"],"false");
  await r.control.toggle();await flush();assert.equal(r.pcmCalls().length,1);r.control.stop();
});

test("new sequence retires a pending old fetch; late old PCM cannot play",async()=>{
  let seq=10;const late=deferred();const r=rig(async(url,opt,payload)=>url.endsWith("capability")?reply(200,{available:true}):url.endsWith("/status")?reply(200,status(seq)):
    payload.sequence===11?late.promise:pcm(payload.sequence));await arm(r);
  seq=11;await r.tick();const first=r.pcmCalls()[0];assert.equal(first.opt.signal.aborted,false);
  seq=12;await r.tick();assert.equal(first.opt.signal.aborted,true);assert.equal(r.sources.length,1);
  late.resolve(pcm(11));await flush();assert.equal(r.sources.length,1);assert.deepEqual(r.pcmCalls().map(x=>x.payload.sequence),[11,12]);r.control.stop();
});

test("already playing can finish; only newest unseen reply follows, never queue",async()=>{
  const o=ordinary(),r=rig(o.fn);await arm(r);o.set(4);await r.tick();const old=r.sources[0];
  o.set(5);await r.tick();o.set(6);await r.tick();assert.equal(old.stops,0);assert.equal(r.pcmCalls().length,1);
  old.onended();await flush();assert.deepEqual(r.pcmCalls().map(x=>x.payload.sequence),[4,6]);assert.equal(r.sources.length,2);r.control.stop();
});

test("STOP or epoch switch or sequence regression stops audio",async()=>{
  for(const fault of [inactive,status(5,F),status(2),status(null)]){
    let latest=status(3);const r=rig(async(url,opt,p)=>url.endsWith("capability")?reply(200,{available:true}):url.endsWith("/status")?reply(200,latest):pcm(p.sequence));
    await arm(r);latest=status(4);await r.tick();const source=r.sources[0];latest=fault;await r.tick();
    assert.equal(source.stops,1);assert.equal(r.control.state().on,false);assert.equal(r.contexts[0].closed,true);assert.equal(r.intervals.size,0);
  }
});

test("auth loss, identity switch and visibility hide stop, no implicit resume",async()=>{
  let auth=true;let seq=5;const r=rig(async(url,opt,p)=>url.endsWith("capability")?reply(200,{available:true}):url.endsWith("/status")?(auth?reply(200,status(seq)):reply(401)):pcm(p.sequence));
  await arm(r);seq=6;await r.tick();auth=false;await r.tick();assert.equal(r.lost(),1);assert.equal(r.sources[0].stops,1);
  auth=true;await r.control.toggle();await flush();seq=7;await r.tick();r.control.setScope({...S,handle:B});await flush();assert.equal(r.control.state().on,false);assert.equal(r.sources[1].stops,1);
  await r.control.toggle();await flush();seq=8;await r.tick();r.doc.hidden=true;r.docs.get("visibilitychange")();assert.equal(r.sources[2].stops,1);assert.equal(r.control.state().on,false);
  r.doc.hidden=false;r.docs.get("visibilitychange")();await r.tick();assert.equal(r.sources.length,3);r.control.setScope(null);
});

test("PCM errors do not replay; stale 409/timeout skip, bad wire fails closed",async()=>{
  let seq=1;const hung=deferred();const r=rig(async(url,opt,p)=>url.endsWith("capability")?reply(200,{available:true}):url.endsWith("/status")?reply(200,status(seq)):
    p.sequence===2?reply(409):p.sequence===3?hung.promise:pcm(p.sequence+1),{pcmMs:15});
  await arm(r);seq=2;await r.tick();await r.tick();assert.equal(r.pcmCalls().length,1);assert.equal(r.control.state().on,true);
  seq=3;await r.tick();await new Promise(resolve=>setTimeout(resolve,25));await r.tick();assert.equal(r.pcmCalls().length,2);
  assert.equal(r.pcmCalls()[1].opt.signal.aborted,true);seq=4;await r.tick();assert.equal(r.control.state().on,false);assert.equal(r.sources.length,0);
  hung.resolve(pcm(3));await flush();assert.equal(r.sources.length,0);
});

test("oversized, odd, empty or length-incorrect PCM fails closed and plays nothing",async()=>{
  const max=24000*2*60;
  for(const make of [()=>pcm(2,E,new Uint8Array(max+2)),()=>pcm(2,E,new Uint8Array(1)),()=>pcm(2,E,new Uint8Array(0)),()=>new Response(new Uint8Array(2),{headers:{"Content-Type":"application/octet-stream","X-Sample-Rate":"24000","X-Relay-Epoch":E,"X-Relay-Sequence":"2","Content-Length":"4"}})]){
    let seq=1;const r=rig(async url=>url.endsWith("capability")?reply(200,{available:true}):url.endsWith("/status")?reply(200,status(seq)):make());
    await arm(r);seq=2;await r.tick();assert.equal(r.sources.length,0);assert.equal(r.control.state().on,false);
  }
});

test("unresolved resume can be retired by user OFF before any status or speech",async()=>{
  const resumeGate=deferred();const r=rig(async()=>reply(200,{available:true}),{resumeGate});r.control.setScope(S);await flush();
  const pending=r.control.toggle();assert.equal(r.contexts.length,1);await r.control.toggle();resumeGate.resolve();await pending;
  assert.equal(r.control.state().on,false);assert.equal(r.statusCalls().length,0);assert.equal(r.pcmCalls().length,0);
});

test("actual Studio entrypoint wires selection, authenticated capability, user gesture, log out and pagehide",async()=>{
  const body={connected:true,accepting:true,session_id:S.session_id,viewers:[{handle:A,display_name:"A"},{handle:B,display_name:"B"}],comments:[],outputs:[]};
  let seq=1,logged=true;const r=rig(async(url,opt,p)=>{
    if(url==="/api/studio/status")return logged?reply(200,body):reply(401);
    if(url.endsWith("capability"))return reply(200,{available:true});
    if(url==="/api/studio/audio/status"){assert.equal(p.handle,A);return reply(200,status(seq));}
    if(url.endsWith("/pcm"))return pcm(p.sequence);
    if(url.endsWith("/logout")){logged=false;return reply(200);}
    throw Error(url);
  },{studio:true});r.control.start();await flush();assert.equal(r.calls.length,1);assert.equal(r.nodes["audio-panel"].hidden,true);
  r.nodes.viewer.value=A;r.nodes.viewer.onchange();await flush();assert.equal(r.nodes["audio-panel"].hidden,false);assert.equal(r.contexts.length,0);
  await r.nodes["audio-toggle"].onclick();await flush();seq=2;await r.tick();assert.equal(r.sources.length,1);
  await r.control.logout();assert.equal(r.sources[0].stops,1);assert.equal(r.contexts[0].closed,true);assert.equal(r.nodes["audio-panel"].hidden,true);
  r.listeners.get("pagehide")();assert.equal(r.intervals.size,0);r.listeners.get("pageshow")();await flush();assert.equal(r.control.state().auth,"required");
  r.control.suspend();
});

test("one bounded allocation while reading PCM without Content-Length; overrun rejected",async()=>{
  const max=24000*2*60,stream=new ReadableStream({start(controller){controller.enqueue(new Uint8Array(max));controller.enqueue(new Uint8Array(2));controller.close()}});
  let seq=1;const r=rig(async url=>url.endsWith("capability")?reply(200,{available:true}):url.endsWith("/status")?reply(200,status(seq)):
    new Response(stream,{headers:{"Content-Type":"application/octet-stream","X-Sample-Rate":"24000","X-Relay-Epoch":E,"X-Relay-Sequence":"2"}}));
  await arm(r);seq=2;await r.tick();assert.equal(r.sources.length,0);assert.equal(r.control.state().on,false);
});

test("optional cross-tab lease blocks overlapping phone playback until OFF",async()=>{
  let held=false;const locks={async request(name,options,callback){
    assert.equal(name,"relay-studio-phone-audio");assert.equal(options.ifAvailable,true);
    if(held){await callback(null);return;}
    held=true;try{await callback({name});}finally{held=false;}
  }};
  const one=rig(ordinary().fn,{locks}),two=rig(ordinary().fn,{locks});
  await arm(one);assert.equal(held,true);two.control.setScope(S);await flush();await two.control.toggle();assert.equal(two.control.state().on,false);
  assert.equal(two.statusCalls().length,0);one.control.stop();await flush();assert.equal(held,false);
  await two.control.toggle();await flush();assert.equal(two.control.state().on,true);assert.equal(held,true);two.control.stop();await flush();assert.equal(held,false);
});

test("E9 ordered cursor delivers retained segments sequentially without superseding playback",async()=>{
  const retained=[]; let active=true;
  const r=rig(async(url,opt,p)=>{
    if(url.endsWith("capability"))return reply(200,{available:true});
    if(url.endsWith("/status")){
      const sequence=p.after===undefined?(retained.at(-1)??null):(retained.find(n=>n>p.after)??null);
      return reply(200,active?{...status(sequence),ordered:true}:{...inactive,ordered:true});
    }
    assert.equal(p.sequence,retained.find(n=>n>p.after));return pcm(p.sequence);
  });
  await arm(r);retained.push(1,2,4);await r.tick();
  assert.deepEqual(r.pcmCalls().map(x=>[x.payload.after,x.payload.sequence]),[[0,1]]);
  await r.tick();assert.equal(r.sources[0].stops,0);assert.equal(r.pcmCalls().length,1);
  r.sources[0].onended();await flush();
  assert.deepEqual(r.pcmCalls().map(x=>x.payload.sequence),[1,2]);
  r.sources[1].onended();await flush();
  assert.deepEqual(r.pcmCalls().map(x=>[x.payload.after,x.payload.sequence]),[[0,1],[1,2],[2,4]]);
  active=false;await r.tick();assert.equal(r.sources[2].stops,1);assert.equal(r.control.state().on,false);
});
