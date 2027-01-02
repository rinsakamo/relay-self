import {test} from "node:test";
import assert from "node:assert/strict";
import {MessageChannel} from "node:worker_threads";
import {SpeechFeed} from "../src/relay_v02/console_assets/speech_feed.mjs";
import {RendererPort,attachRendererFrame,withSpeakerLease} from "../src/relay_v02/console_assets/renderer_port.mjs";
import {createProvider} from "../adapters/keshin2d/relay-speech-sample-config.mjs";
import {installRendererLink} from "../adapters/keshin2d/renderer_link.mjs";
const A="a".repeat(32),B="b".repeat(32),PARENT="http://127.0.0.1:8765";
const wait=()=>new Promise(r=>setTimeout(r,15));
async function until(p){for(let i=0;i<80;i++){if(p())return;await wait();}throw Error("timeout");}
const event=(sequence,text="same text",expression="happy")=>({sequence,text,expression});
const snap=(epoch,events)=>({active:true,epoch,head:events.length,events});
const stop={active:false,epoch:null,head:0,events:[]};
function fakeWindow(){
  const ls=new Map(),parent={};
  return {parent,addEventListener:(t,f)=>ls.set(t,f),removeEventListener:(t,f)=>{if(ls.get(t)===f)ls.delete(t);},
    fire:(t,e)=>ls.get(t)?.(e)};
}
function fakeRenderer(){
  const calls=[];let active=null;
  return {calls,openEpoch:e=>{calls.push(["epoch",e]);return true},
    play:(e,a,o)=>{calls.push(["play",e,a,o]);return new Promise(resolve=>{active={e,resolve};});},
    state:()=>({last:active&&{...active.e,started:true}}),
    cancel:(e,s)=>{calls.push(["cancel",e,s]);return true},close:e=>{calls.push(["close",e]);},
    finish:()=>{let a=active;active=null;a?.resolve({status:"COMPLETED_GRAPH",epoch:a.e.epoch,sequence:a.e.sequence});}};
}
test("end-to-end feed / capability port / renderer mock: only observed events, exact correlation, cancellation",async()=>{
  const win=fakeWindow(),renderer=fakeRenderer(),providerCalls=[],messages=[];
  const bridge=installRendererLink({win,expectedOrigin:PARENT,renderer,provider:async(e,s)=>{assert(!s.aborted);providerCalls.push(e);return "PCM";}});
  const wrong=new MessageChannel();wrong.port1.on("message",x=>messages.push(x));
  win.fire("message",{source:{},origin:PARENT,data:{type:"relay.renderer.attach",version:1},ports:[wrong.port2]});
  win.fire("message",{source:win.parent,origin:"http://evil.example",data:{type:"relay.renderer.attach",version:1},ports:[wrong.port2]});
  await wait();assert(!messages.length);wrong.port1.close();wrong.port2.close();
  const c=new MessageChannel(),host=new RendererPort(c.port1);
  win.fire("message",{source:win.parent,origin:PARENT,data:{type:"relay.renderer.attach",version:1},ports:[c.port2]});
  await host.waitReady(1000);
  const feed=new SpeechFeed((e,s)=>host.speak(e,s));
  feed.update(snap(A,[event(1,"historic old")]));
  await wait();assert.equal(providerCalls.length,0);
  feed.update(snap(A,[event(1,"historic old"),event(2,"reply",null)]));
  await until(()=>renderer.calls.some(x=>x[0]==="play"));
  assert.equal(providerCalls.length,1);
  const played=renderer.calls.find(x=>x[0]==="play");
  assert.deepEqual(played[1],{epoch:A,sequence:2,text:"reply",expression:"neutral"});
  assert.equal(played[3].muted,true);
  feed.update(snap(A,[event(1,"historic old"),event(2,"reply",null)]));
  renderer.finish();await until(()=>!feed.inflight);
  assert.equal(providerCalls.length,1);
  feed.update(snap(A,[event(1,"historic old"),event(2,"reply",null),event(3,"autonomous speech","surprised")]));
  await until(()=>providerCalls.length===2&&renderer.calls.filter(x=>x[0]==="play").length===2);
  feed.update(stop);await until(()=>renderer.calls.some(x=>x[0]==="cancel"&&x[2]===3));
  // Old completion after STOP neither produces another play nor retires next event.
  renderer.finish();await wait();assert.equal(providerCalls.length,2);
  feed.update(snap(B,[event(1,"old of new epoch")]));
  await wait();assert.equal(providerCalls.length,2);
  feed.reset();host.close();await wait();bridge.close();
  assert(renderer.calls.some(x=>x[0]==="close"));
});
test("renderer waits for actual loaded bridge; stale/wrong-port disposition ignored",async()=>{
  let r;const ready=new Promise(resolve=>{r=resolve});
  const win=fakeWindow(),renderer=fakeRenderer(),bridge=installRendererLink({win,expectedOrigin:PARENT,renderer,provider:async()=>{throw Error("no audio");},ready});
  const c=new MessageChannel(),host=new RendererPort(c.port1);
  win.fire("message",{source:win.parent,origin:PARENT,data:{type:"relay.renderer.attach",version:1},ports:[c.port2]});
  const pending=host.waitReady(1000);await wait();assert.equal(host.ready,false);r();await pending;assert.equal(host.ready,true);
  const ctl=new AbortController();
  await assert.rejects(host.speak({epoch:A,...event(1)},ctl.signal),/FAILED/);
  host.close();await wait();bridge.close();
});
test("renderer target must be distinct exact localhost and bounded port",()=>{
  for(const bad of ["http://127.0.0.1:18781","http://localhost:80","http://localhost:65536","https://localhost:18781","http://localhost:18781/x"])
    assert.throws(()=>attachRendererFrame({contentWindow:{}},bad),/invalid renderer origin/);
});

test("one cooperating speaker tab per owner origin; unsupported locks fail closed",async()=>{
  let held=false,release,ran=0;
  const lock={request:async(n,mode,fn)=>{assert.equal(n,"relay-private-speaker-v1");assert.equal(mode.ifAvailable,true);if(held)return fn(null);held=true;try{return await fn({name:n})}finally{held=false;}}};
  const first=withSpeakerLease(lock,async()=>{ran++;await new Promise(r=>{release=r;});});
  await until(()=>held&&release);assert.equal(await withSpeakerLease(lock,async()=>{ran++;}),false);assert.equal(ran,1);
  assert.equal(await withSpeakerLease(null,async()=>{ran++;}),false);release();assert.equal(await first,true);
  assert.equal(await withSpeakerLease(lock,async()=>{ran++;}),true);assert.equal(ran,2);
});

test("sample provider refuses arbitrary utterance and oversized local PCM",async()=>{
  let fetched=0,old=globalThis.fetch;globalThis.fetch=async()=>{fetched++;return new Response(new Uint8Array(491565));};
  try{const p=createProvider(),signal=new AbortController().signal;
    await assert.rejects(p({text:"not the chosen utterance"},signal),/not the approved/);assert.equal(fetched,0);
    await assert.rejects(p({text:"私はリルム。できないこともあるけど、もう一回やってみるね！"},signal),/sample size/);assert.equal(fetched,1);
  }finally{globalThis.fetch=old;}
});
