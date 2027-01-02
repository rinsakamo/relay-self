import assert from "node:assert/strict";
import {SpeechFeed} from "../src/relay_v02/console_assets/speech_feed.mjs";
const epoch = "a".repeat(32), next = "b".repeat(32), snap = (h,e=epoch) => ({active:true,epoch:e,head:h,events:Array.from({length:Math.min(h,32)},(_,i)=>({sequence:h-Math.min(h,32)+i+1,text:"speech",expression:null}))});
const tick = () => new Promise(r=>setTimeout(r,0));
let heard = [], cancelled = 0;
const feed = new SpeechFeed((event,signal) => {
  assert(Object.isFrozen(event));
  heard.push([event.epoch,event.sequence]);
  return new Promise(resolve=> {
    signal.addEventListener("abort",()=>{cancelled++;resolve()},{once:true});
    setTimeout(resolve,8);
  });
});
feed.update(snap(3));
feed.update(snap(4));
feed.update(snap(3)); // same epoch stale snapshot never rewinds
feed.update(snap(4));
await new Promise(r=>setTimeout(r,15));
assert.deepEqual(heard,[[epoch,4]]);
feed.update(snap(40)); // gap: skip retained backlog
feed.update(snap(41));
await tick();
feed.update(snap(1,next)); // epoch transition abort old
feed.update(snap(42,epoch)); // retired epoch ignored
feed.update(snap(2,next));
await new Promise(r=>setTimeout(r,20));
assert.deepEqual(heard,[[epoch,4],[epoch,41],[next,2]]);
assert.equal(cancelled,1);
feed.update(snap(4,next));
feed.update({active:false,epoch:null,head:0,events:[]});
await tick();
assert.deepEqual(heard,[[epoch,4],[epoch,41],[next,2],[next,3]]);
assert.equal(cancelled,2);
feed.update(snap(4,next)); // same epoch reconnect baseline
feed.update(snap(5,next));
await new Promise(r=>setTimeout(r,15));
assert.deepEqual(heard.at(-1),[next,5]);
console.log("speech feed PASS");
