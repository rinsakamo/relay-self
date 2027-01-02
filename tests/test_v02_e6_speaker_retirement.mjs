import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {RendererPort,retireRendererFrame} from "../src/relay_v02/console_assets/renderer_port.mjs";

const A="a".repeat(32), B="b".repeat(32);
const ev=(epoch,sequence)=>({epoch,sequence,text:"reply",expression:"happy"});
const wait=ms=>new Promise(r=>setTimeout(r,ms));
async function until(fn){for(let i=0;i<160;i++){if(fn())return;await wait(10);}throw Error("timeout");}

test("pending receipt is exact; stale child messages and local abort cannot fake a terminal",async()=>{
  const c=new MessageChannel(),port=new RendererPort(c.port1);
  try{
    assert.equal(port.retirementTarget(),null);
    c.port2.postMessage({type:"ready",version:1});await port.waitReady(1000);
    const ctl=new AbortController(),promise=port.speak(ev(A,1),ctl.signal);
    assert.deepEqual(port.retirementTarget(),{epoch:A,sequence:1,state:"PLAY_PENDING",started_seen:false,result:null});
    port.receive({type:"speech.started",epoch:B,sequence:1});
    port.receive({type:"speech.result",epoch:A,sequence:2,status:"COMPLETED_GRAPH"});
    assert.equal(port.retirementTarget().started_seen,false);
    port.receive({type:"speech.started",epoch:A,sequence:1});
    assert.equal(port.retirementTarget().started_seen,true);
    port.receive({type:"speech.result",epoch:A,sequence:1,status:"COMPLETED_GRAPH"});
    await promise;
    assert.deepEqual(port.retirementTarget(),{epoch:A,sequence:1,state:"RESULT_RECEIVED",started_seen:true,result:"COMPLETED_GRAPH"});
    const second=new AbortController(),pending=port.speak(ev(A,2),second.signal);
    const aborted=assert.rejects(pending,/cancelled/);
    assert.equal(port.retirementTarget().sequence,2);
    port.receive({type:"speech.result",epoch:A,sequence:1,status:"COMPLETED_GRAPH"});
    second.abort();await aborted;
    assert.equal(port.retirementTarget(),null);
    port.receive({type:"speech.result",epoch:A,sequence:2,status:"CANCELLED"});
    assert.equal(port.retirementTarget(),null);
  }finally{port.close();c.port2.close();}
});

function environment(){
  const els={status:{},open:{},arm:{disabled:true},stop:{disabled:true}};
  const childPorts=[],messages=[];
  let snapshot={active:true,epoch:A,head:0,events:[]}, fetches=0, held=false, stopReason="normal";
  class Frame{
    constructor(attached=false){
      this.isConnected=attached;this.hidden=true;this.src=null;this.listeners=new Map();
      this.contentWindow=attached?{postMessage:(data,origin,ports)=>{
        assert.equal(data.type,"relay.renderer.attach");assert.equal(origin,"http://localhost:18781");
        const port=ports[0];childPorts.push(port);
        port.onmessage=e=>{messages.push(e.data);if(e.data.type==="speech.play"){
          const {epoch,sequence}=e.data.event;
          port.postMessage({type:"speech.started",epoch,sequence});
        }};port.start();port.postMessage({type:"ready",version:1});
      }}:null;
    }
    cloneNode(){if(stopReason==="cloneFail")throw Error("clone failed");const f=new Frame(true);f.isConnected=false;f.hidden=this.hidden;f.src=this.src;return f;}
    removeAttribute(k){assert.equal(k,"src");this.src=null;}
    hasAttribute(k){assert.equal(k,"src");return this.src!==null;}
    remove(){this.isConnected=false;this.contentWindow=null;}
    addEventListener(k,fn){this.listeners.set(k,fn);}
    fireLoad(){this.listeners.get("load")?.();}
    replaceWith(f){this.isConnected=false;if(stopReason!=="unconfirmed")this.contentWindow=null;f.isConnected=true;els.renderer=f;}
  }
  els.renderer=new Frame(true);
  const win={addEventListener(){}};
  const nav={locks:{request:async(_n,_options,fn)=>{
    if(held)return fn(null);held=true;
    try{return await fn({});}finally{held=false;}
  }}};
  const doc={getElementById:k=>els[k],querySelector:()=>({content:"http://localhost:18781"})};
  const original={window:globalThis.window,document:globalThis.document,
    navigator:Object.getOwnPropertyDescriptor(globalThis,"navigator"),fetch:globalThis.fetch};
  globalThis.window=win;globalThis.document=doc;
  Object.defineProperty(globalThis,"navigator",{value:nav,configurable:true});
  globalThis.fetch=async()=>{fetches++;if(stopReason==="unavailable")throw Error("network");
    return {ok:true,json:async()=>snapshot};};
  return {els,win,childPorts,messages,fetches:()=>fetches,held:()=>held,snapshot:s=>{snapshot=s},
    stopReason:s=>{stopReason=s},close(){for(const p of childPorts)p.close();
      globalThis.window=original.window;globalThis.document=original.document;
      if(original.navigator)Object.defineProperty(globalThis,"navigator",original.navigator);
      else delete globalThis.navigator;globalThis.fetch=original.fetch;}};
}
const assets=new URL("../src/relay_v02/console_assets/",import.meta.url);
let run=0;
async function speaker(){
  // Execute the actual browser module. Resolve only its two absolute asset
  // specifiers to the same file URLs for Node's module resolver.
  const transformed=readFileSync(new URL("speaker.mjs",assets),"utf8")
    .replaceAll('"/assets/','"'+assets.href);
  await import("data:text/javascript;base64,"+Buffer.from(transformed+"\n//"+ ++run).toString("base64"));
}
function active(epoch,...events){return {active:true,epoch,head:events.length,events};}
const inactive={active:false,epoch:null,head:0,events:[]};
async function arm(e){
  e.els.open.onclick();
  const frame=e.els.renderer;frame.fireLoad();
  const p=e.els.arm.onclick();
  await until(()=>e.els.status.textContent.includes("発話連携中"));
  return {p,frame};
}
async function play(e,epoch){
  e.snapshot(active(epoch,{sequence:1,text:"private reply",expression:"happy"}));
  await until(()=>e.els.status.textContent==="発話中（再生グラフ）");
}
test("actual speaker entrypoint detaches immediately, preserves exact pending receipt, and rearm clears it",async()=>{
  const e=environment();
  try{
    await speaker();
    const blank=e.els.renderer;
    const arm1=await arm(e);
    assert.equal(blank,arm1.frame);assert(e.els.arm.disabled);
    await until(()=>e.fetches()>0);
    await play(e,A);
    assert.equal(e.win.__relaySpeakerRetirement(),null);
    // Mock child intentionally never sends CANCELLED, like a retired
    // browsing context. The speaker must not wait for it or hold the lease.
    e.snapshot(inactive);
    await until(()=>!arm1.frame.isConnected);
    await arm1.p;await until(()=>!e.held());
    const receipt=e.win.__relaySpeakerRetirement();
    assert.deepEqual(receipt,{version:1,epoch:A,sequence:1,state:"PLAY_PENDING",started_seen:true,result:null,
      reason:"STUDIO_INACTIVE",status:"FRAME_CONTEXT_RETIRED"});
    assert.equal(arm1.frame.contentWindow,null);
    assert(e.els.renderer.hidden);assert.equal(e.els.renderer.src,null);
    assert(Object.isFrozen(receipt));
    e.els.stop.onclick();assert.deepEqual(e.win.__relaySpeakerRetirement(),receipt);
    e.snapshot(active(B));
    const arm2=await arm(e);
    arm1.frame.fireLoad();assert(e.els.arm.disabled);
    assert.equal(e.win.__relaySpeakerRetirement(),null);
    await play(e,B);
    const child=e.childPorts.at(-1);
    child.postMessage({type:"speech.result",epoch:B,sequence:1,status:"COMPLETED_GRAPH"});
    await until(()=>e.els.status.textContent.includes("発話終端"));
    e.snapshot(inactive);await until(()=>!arm2.frame.isConnected);
    await arm2.p;
    assert.deepEqual(e.win.__relaySpeakerRetirement(),{version:1,epoch:B,sequence:1,state:"RESULT_RECEIVED",
      started_seen:true,result:"COMPLETED_GRAPH",reason:"STUDIO_INACTIVE",status:"FRAME_CONTEXT_RETIRED"});
  }finally{e.els.stop.onclick?.();e.close();}
});
test("network loss retires exact context without claiming owner STOP or graph cancellation",async()=>{
  const e=environment();
  try{await speaker();const a=await arm(e);await play(e,A);
    e.stopReason("unavailable");await until(()=>!a.frame.isConnected);await a.p;
    assert.equal(e.win.__relaySpeakerRetirement().reason,"STUDIO_UNAVAILABLE");
    assert.equal(e.win.__relaySpeakerRetirement().status,"FRAME_CONTEXT_RETIRED");
    assert.equal(e.win.__relaySpeakerRetirement().result,null);
  }finally{e.els.stop.onclick?.();e.close();}
});
test("uncertain context detachment never creates confirmed receipt",async()=>{
  const e=environment();
  try{await speaker();const a=await arm(e);await play(e,A);
    e.stopReason("unconfirmed");e.els.stop.onclick();await a.p;
    const receipt=e.win.__relaySpeakerRetirement();
    assert(receipt);assert.equal(receipt.sequence,1);assert.equal(receipt.reason,"LOCAL_STOP");
    assert.equal(receipt.status,"RETIREMENT_UNCONFIRMED");
    assert.equal(e.els.open.disabled,true);
    e.els.stop.onclick();e.els.open.onclick();
    assert.equal(e.els.renderer.src,null);assert.equal(e.els.open.disabled,true);
  }finally{e.els.stop.onclick?.();e.close();}
});
test("blank frame replacement cannot prove previous context retirement when no old context existed",()=>{
  const old={isConnected:false,contentWindow:null,hidden:false,removeAttribute(){},
     cloneNode(){return {isConnected:false,removeAttribute(){}}},replaceWith(){}};
  assert.equal(retireRendererFrame(old).retired,false);
});
test("replacement exception clears old source, detaches fallback and requires reload without confirmation",async()=>{
  const e=environment();
  try{await speaker();const a=await arm(e);await play(e,A);
    e.stopReason("cloneFail");e.els.stop.onclick();await a.p;
    assert.equal(a.frame.src,null);assert.equal(a.frame.isConnected,false);
    assert.equal(e.els.open.disabled,true);assert.equal(e.held(),false);
    assert.equal(e.win.__relaySpeakerRetirement().status,"RETIREMENT_UNCONFIRMED");
    e.els.open.onclick();assert.equal(a.frame.src,null);
  }finally{e.els.stop.onclick?.();e.close();}
});
