import {test} from "node:test";
import assert from "node:assert/strict";
import {createChibiProvider} from "../adapters/chibi_tts/client_provider.mjs";

const A = "a".repeat(32), B = "b".repeat(32);
const event = (sequence = 1, text = "こんにちは", expression = null) => ({epoch:A,sequence,text,expression});
const expected = (e) => ({epoch:e.epoch,sequence:e.sequence,text:e.text,language:"ja"});
const signal = () => new AbortController().signal;
const validHeaders = (e,extra={}) => ({"Content-Type":"application/octet-stream","X-Sample-Rate":"24000",
  "X-Relay-Epoch":e.epoch,"X-Relay-Sequence":String(e.sequence),...extra});
const makePCM = (...values) => {
  const data = new Uint8Array(values.length * 2), view = new DataView(data.buffer);
  values.forEach((x,i) => view.setInt16(i*2,x,true)); return data;
};
const pcm = makePCM(-32768,-16384,-1,0,1,16384,32767);
const response = (e,bytes=pcm,headers={},status=200) =>
  new Response(bytes,{status,headers:validHeaders(e,headers)});
function buffer(frames,channels,rate) {
  const data = new Float32Array(frames);
  return {length:frames,numberOfChannels:channels,sampleRate:rate,duration:frames/rate,
    getChannelData(i){assert.equal(i,0);return data;}};
}
function provider(fetchImpl,extra={}) {return createChibiProvider({fetchImpl,createAudioBuffer:buffer,...extra})}
const pending = () => {
  let resolve;const promise=new Promise(r=>{resolve=r});return {promise,resolve};
};

test("exact local wire and little-endian 24 kHz mono floats",async()=>{
  const e=event(77,"ずっと同じ声で。","happy");let calls=0;
  const p=provider(async(url,opts)=>{
    calls++;assert.equal(url,"/relay-tts/synthesize");
    assert.equal(opts.method,"POST");assert.equal(opts.mode,"same-origin");
    assert.equal(opts.credentials,"omit");assert.equal(opts.redirect,"error");
    assert.equal(opts.cache,"no-store");assert.equal(opts.referrerPolicy,"no-referrer");
    assert.deepEqual(opts.headers,{"Content-Type":"application/json","Accept":"application/octet-stream"});
    assert.deepEqual(JSON.parse(opts.body),expected(e));assert(!opts.signal.aborted);
    return response(e,pcm,{"Content-Length":String(pcm.length)});
  });
  const b=await p(e,signal());assert.equal(calls,1);
  assert.equal(b.numberOfChannels,1);assert.equal(b.sampleRate,24000);assert.equal(b.length,7);
  assert.deepEqual([...b.getChannelData(0)],[-1,-.5,-1/32768,0,1/32768,.5,32767/32768]);
});
test("streamed partial sample boundaries are reassembled losslessly",async()=>{
  const e=event(), stream=new ReadableStream({start(c){for(const s of [pcm.slice(0,1),pcm.slice(1,9),pcm.slice(9)])c.enqueue(s);c.close();}});
  const b=await provider(async()=>response(e,stream))(e,signal());
  assert.equal(b.length,7);assert.equal(b.getChannelData(0)[6],32767/32768);
});
test("strict E4 event identity, expression and 400 Unicode-codepoint bound",async()=>{
  const e=event();let calls=0;const p=provider(async()=>{calls++;return response(e)});
  for(const invalid of [null,{},[],{...e,epoch:B.toUpperCase()},{...e,epoch:"bad"},
    {...e,sequence:0},{...e,sequence:1.1},{...e,sequence:Number.MAX_SAFE_INTEGER+1},
    {...e,text:""},{...e,text:" "},{...e,text:"a\0b"},{...e,text:"😀".repeat(401)},
    {...e,expression:"arbitrary"}, {...e,apiKey:"secret"}, {...e,language:"en"}]){
    await assert.rejects(p(invalid,signal()),/Invalid local speech event/);
  }
  assert.equal(calls,0);
  await p(event(1,"😀".repeat(400)),signal());assert.equal(calls,1);
});
test("bad HTTP status, mismatched metadata, compressed/redirected/malformed response",async()=>{
  const e=event(), invalid=[
    response(e,pcm,{},429),response(e,pcm,{},206),response(e,pcm,{"X-Sample-Rate":"48000"}),
    response(e,pcm,{"X-Relay-Epoch":B}),response(e,pcm,{"X-Relay-Sequence":"2"}),
    response(e,pcm,{"X-Relay-Sequence":"01"}),response(e,pcm,{"Content-Type":"audio/wav"}),
    response(e,pcm,{"Content-Encoding":"gzip"}),response(e,pcm,{"Content-Length":"0"}),
    response(e,pcm,{"Content-Length":"14.0"}),response(e,pcm,{"Content-Length":"2880002"}),
    response(e,pcm,{"Content-Length":"15"}),{...response(e),status:200,redirected:true,body:null,
      headers:new Headers(validHeaders(e))},
    new Response(null,{headers:validHeaders(e)}),
  ];
  for(const r of invalid)await assert.rejects(provider(async()=>r)(e,signal()),/Local PCM response rejected/);
});
test("odd, empty, truncated, extra and oversized raw audio rejected",async()=>{
  const e=event(),max=2880000;
  for(const [data,h] of [[new Uint8Array(0),{}],[pcm.slice(0,-1),{}],[pcm,{"Content-Length":"16"}],
    [pcm,{"Content-Length":"12"}],[new Uint8Array(max+2),{}]]) {
    await assert.rejects(provider(async()=>response(e,data,h))(e,signal()),/body (size|incomplete)/);
  }
});
test("exact 60-second upper bound accepts without needing content-length",async()=>{
  const e=event(),bytes=new Uint8Array(2880000);
  const b=await provider(async()=>response(e,bytes))(e,signal());assert.equal(b.duration,60);
});
test("pre-abort must never contact upstream; caller cancellation while fetch waits",async()=>{
  const e=event();let calls=0;const ctl=new AbortController(),entered=pending();
  let cancellation;
  const p=provider(async(u,opts)=>{
    calls++;
    if(u==="/relay-tts/cancel"){cancellation=opts;return new Response("{}");}
    entered.resolve(opts.signal);return new Promise(()=>{});
  });
  ctl.abort();await assert.rejects(p(e,ctl.signal),{name:"AbortError"});assert.equal(calls,0);
  const fresh=new AbortController(),job=p(e,fresh.signal),observed=await entered.promise;
  fresh.abort();await assert.rejects(job,{name:"AbortError"});assert.equal(observed.aborted,true);
  assert.equal(calls,2);assert.deepEqual(JSON.parse(cancellation.body),{epoch:e.epoch,sequence:e.sequence});
  assert.equal(cancellation.credentials,"omit");assert.equal(cancellation.signal.aborted,false);
  assert.notStrictEqual(cancellation.signal,observed);
});
test("abort blocked response body promptly and cancel reader",async()=>{
  const e=event(),started=pending();let canceled=false;
  const stream=new ReadableStream({pull(){started.resolve();return new Promise(()=>{});},
    cancel(){canceled=true;}});
  const ctl=new AbortController(),job=provider(async(u)=>u==="/relay-tts/cancel"?new Response("{}"):response(e,stream))(e,ctl.signal);
  await started.promise;await Promise.resolve();ctl.abort();await assert.rejects(job,{name:"AbortError"});
  await new Promise(r=>setImmediate(r));assert.equal(canceled,true);
});
test("deadline is bounded even if transport never resolves, no retry/fallback",async()=>{
  const e=event();let calls=0,local;
  const p=provider(async(u,o)=>{calls++;
    if(u==="/relay-tts/cancel"){assert.deepEqual(JSON.parse(o.body),{epoch:e.epoch,sequence:e.sequence});return new Response("{}");}
    local=o.signal;return new Promise(()=>{});
  },{deadlineMs:15});
  await assert.rejects(p(e,signal()),{name:"AbortError"});assert.equal(calls,2);assert.equal(local.aborted,true);
});
test("abandoned late response is not decoded; malformed buffer factory refused",async()=>{
  const e=event(),req=pending();let decodes=0;
  const p=provider(async(u)=>u==="/relay-tts/cancel"?new Response("{}"):req.promise,{createAudioBuffer:(...args)=>{decodes++;return buffer(...args);}});
  const ctl=new AbortController(),job=p(e,ctl.signal);ctl.abort();
  await assert.rejects(job,{name:"AbortError"});req.resolve(response(e));
  await new Promise(r=>setImmediate(r));assert.equal(decodes,0);
  const bad=provider(async()=>response(e),{createAudioBuffer:()=>({length:7,numberOfChannels:2,sampleRate:24000})});
  await assert.rejects(bad(e,signal()),/buffer contract/);
});
test("snapshot event correlation is not changed by caller mutation",async()=>{
  const e=event(),r=pending(),job=provider(async()=>r.promise)(e,signal());
  e.epoch=B;e.sequence=2;e.text="other";
  r.resolve(response(event()));assert.equal((await job).length,7);
});
test("reject custom deadline/transport config; caller cannot configure an untrusted URL",()=>{
  for(const v of [0,-1,Infinity,65001,1.5])assert.throws(()=>createChibiProvider({deadlineMs:v}));
  assert.throws(()=>createChibiProvider({fetchImpl:"bad"}));
});
