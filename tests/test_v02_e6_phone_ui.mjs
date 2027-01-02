import {test} from "node:test";
import assert from "node:assert/strict";
import {createPhoneStudio,parseStatus} from "../src/relay_v02/console_assets/studio-phone.js";

const A="a".repeat(32),B="b".repeat(32),C="c".repeat(32);
const S1="session-1",S2="session-2";
const owner={connected:true,session_id:S1,accepting:true,
  viewers:[{handle:A,display_name:"同じ名前"},{handle:B,display_name:"同じ名前"}],comments:[],outputs:[]};
const status=(extra={})=>({...structuredClone(owner),...extra});
const reply=(code,value={})=>({status:code,ok:code>=200&&code<300,json:async()=>value});
const deferred=()=>{let resolve,reject;const promise=new Promise((r,j)=>{resolve=r;reject=j});return {promise,resolve,reject}};
const turn=()=>new Promise(r=>setImmediate(r));

class Node {
  constructor(tag,id=""){this.tag=tag;this.id=id;this.children=[];this.value="";this._text="";this.hidden=false;this.disabled=false;this.open=false}
  set textContent(x){this._text=String(x);this.children=[]}
  get textContent(){return this._text+this.children.map(c=>c.textContent).join("")}
  set innerHTML(_){throw Error("unsafe HTML sink")}
  append(...items){this.children.push(...items)}
  replaceChildren(...items){this.children=items;if(this.tag==="select")this.value=items[0]?.value||"";}
}
function fakeDOM(){
  const ids=["status","notice","login-panel","logout","sign-in","refresh","content","viewer","viewer-name",
    "admit-send","comment","comment-send","history","empty-history","admit-details","password","login","admit-form","comment-form"];
  const nodes=Object.fromEntries(ids.map(id=>[id,new Node(id==="viewer"?"select":"div",id)]));
  const doc={getElementById:id=>nodes[id],createElement:t=>new Node(t),createTextNode:t=>({textContent:String(t)})};
  const listeners=new Map(),intervals=new Map();let counter=0;
  const win={setTimeout,clearTimeout,setInterval(fn){intervals.set(++counter,fn);return counter},
    clearInterval:id=>intervals.delete(id),addEventListener:(name,fn)=>listeners.set(name,fn)};
  return {doc,win,nodes,listeners,intervals};
}
function rig(handler,opts={}){
  const ui=fakeDOM(),calls=[];
  const studio=createPhoneStudio({...ui,requestMs:100,...opts,fetchImpl:(url,opt)=>{
    calls.push({url,opt,payload:opt.body?JSON.parse(opt.body):null});
    return handler(url,opt,calls.length);
  }});
  return {...ui,studio,calls};
}
const posts=r=>r.calls.filter(c=>c.opt.method==="POST");
async function first(r){r.studio.start();await turn();await turn()}
function choose(r,handle){r.nodes.viewer.value=handle;r.nodes.viewer.onchange()}

test("exact status projection, no unrecognized private fields and bounded types",()=>{
  assert.equal(parseStatus(status()).session_id,S1);
  assert.equal(parseStatus(status({connected:false,accepting:false,session_id:null,viewers:[]})).connected,false);
  assert.equal(parseStatus(status({connected:true,accepting:false,session_id:null,viewers:[]})).accepting,false);
  for(const bad of [status({accepting:false}),status({floor_open:true}),status({viewers:[{handle:A,display_name:"x",actor:"private"}]}),
    status({viewers:[{handle:A,display_name:"a"},{handle:A,display_name:"b"}]}),
    status({connected:false}),status({comments:[{sequence:1,speech_sequence:null,display_name:"a",text:"x",status:"unknown"}]}),
    status({outputs:[{request_id:"old",response_to:null,text:"x",expression:null}]})]){
    assert.throws(()=>parseStatus(bad));
  }
  assert.equal(parseStatus(status({comments:[{sequence:1,speech_sequence:null,display_name:"a",text:"x",status:"EXPIRED"}]})).comments.length,1);
});

test("401 → password login, exact wire, cleared password, no implicit viewer selection",async()=>{
  let authenticated=false,loginGate=deferred();
  const r=rig(async(url,o)=>{
    if(url.endsWith("/status"))return authenticated?reply(200,status()):reply(401);
    assert.equal(url,"/api/auth/login");assert.equal(o.credentials,"same-origin");assert.equal(o.mode,"same-origin");
    assert.equal(o.redirect,"error");assert.equal(o.headers["X-Relay-Console"],"manage");
    assert.deepEqual(JSON.parse(o.body),{password:"private-password"});
    await loginGate.promise;authenticated=true;return reply(200,{status:"OK"});
  });
  await first(r);assert.equal(r.studio.state().auth,"required");assert.equal(r.nodes["login-panel"].hidden,false);
  r.nodes.password.value="private-password";const task=r.studio.login();
  assert.equal(r.nodes.password.value,"");assert.equal(r.nodes["sign-in"].disabled,true);
  loginGate.resolve();await task;await turn();
  assert.equal(r.studio.state().auth,"authenticated");assert.equal(r.nodes.viewer.value,"");
  assert.equal(r.nodes.viewer.children[1].value,A);assert.equal(r.nodes.viewer.children[2].value,B);
  assert.notEqual(r.nodes.viewer.children[1].textContent,r.nodes.viewer.children[2].textContent);
  assert.equal(r.nodes["comment-send"].disabled,true);assert.equal(posts(r).length,1);
  r.studio.suspend();
});

test("admit only explicit server-generated handle and send exact selected handle",async()=>{
  let admitted=false,commented=false;
  const label="<img src=x onerror=bad()>",userText="<script>example</script>",answer="こんにちは";
  const r=rig(async(url,o)=>{
    if(url.endsWith("/status"))return reply(200,status({
      viewers:admitted?[...owner.viewers,{handle:C,display_name:label}]:owner.viewers,
      comments:commented?[{sequence:1,speech_sequence:4,display_name:label,text:userText,status:"SENT"}]:[],
      outputs:commented?[{response_to:4,text:answer,expression:"happy"}]:[]
    }));
    if(url.endsWith("/viewer/admit")){assert.deepEqual(JSON.parse(o.body),{session_id:S1,display_name:label});admitted=true;
      return reply(200,{status:"ACCEPTED",handle:C})}
    assert.equal(url,"/api/studio/comment");assert.deepEqual(JSON.parse(o.body),{session_id:S1,handle:C,text:userText});
    commented=true;return reply(200,{status:"ACCEPTED",sequence:1});
  });
  await first(r);r.nodes["viewer-name"].value=label;await r.studio.admit();await turn();
  assert.equal(r.nodes.viewer.value,C);assert.equal(r.nodes["viewer-name"].value,"");
  r.nodes.comment.value=userText;await r.studio.comment();await turn();
  assert.equal(r.nodes.comment.value,"");assert.equal(r.nodes.history.children.length,2);
  assert.ok(r.nodes.history.children[0].textContent.includes(userText));
  assert.equal(r.nodes.history.children[1].textContent,"Self · 喜び"+answer);
  assert.equal(posts(r).length,2);assert.equal(r.nodes["empty-history"].hidden,true);r.studio.suspend();
});

test("unknown submit clears attempted draft, polls status once, never replays comment",async()=>{
  const r=rig(async(url)=>{
    if(url.endsWith("/status"))return reply(200,status());
    assert.equal(url,"/api/studio/comment");throw Error("network lost");
  });
  await first(r);choose(r,B);r.nodes.comment.value="送信結果は不明";
  await r.studio.comment();await turn();
  assert.equal(r.nodes.comment.value,"");assert.match(r.studio.state().notice,/不明/);
  await r.studio.refresh();await turn();assert.equal(posts(r).length,1);
  assert.equal(r.nodes.viewer.value,B);r.studio.suspend();
});

test("hung submit deadline bounded; late completion cannot overwrite state",async()=>{
  const gate=deferred();
  const r=rig(url=>url.endsWith("/status")?Promise.resolve(reply(200,status())):gate.promise,{requestMs:20});
  await first(r);choose(r,A);r.nodes.comment.value="timeout";
  const job=r.studio.comment();await job;await turn();
  assert.match(r.studio.state().notice,/不明/);assert.equal(r.nodes.comment.value,"");
  assert.equal(r.studio.state().busy,false);gate.resolve(reply(200,{status:"ACCEPTED",sequence:1}));await turn();
  assert.match(r.studio.state().notice,/不明/);assert.equal(posts(r).length,1);r.studio.suspend();
});

test("session change invalidates old handle and draft; 409 never retries stale comment",async()=>{
  let switched=false;
  const r=rig(async(url)=>{
    if(url.endsWith("/status"))return reply(200,status(switched?{session_id:S2}:{}));
    switched=true;return reply(409,{status:"REJECTED"});
  });
  await first(r);choose(r,A);r.nodes.comment.value="古いセッション";
  await r.studio.comment();await turn();
  assert.equal(r.studio.state().session,S2);assert.equal(r.nodes.viewer.value,"");
  assert.equal(r.nodes.comment.value,"");assert.equal(posts(r).length,1);
  assert.match(r.studio.state().notice,/接続先が変わりました/);r.studio.suspend();
});

test("stale poll arriving after a mutation cannot replace fresh state",async()=>{
  let reads=0;const late=deferred();
  const r=rig(async(url)=>{
    if(url.endsWith("/status")){reads++;return reads===2?late.promise:reply(200,status())}
    return reply(200,{status:"ACCEPTED",sequence:2});
  });
  await first(r);choose(r,A);
  const read=r.studio.refresh();assert.equal(reads,2);r.nodes.comment.value="new";
  await r.studio.comment();await turn();late.resolve(reply(200,status({session_id:S2})));await read;
  assert.equal(r.studio.state().session,S1);assert.equal(posts(r).length,1);r.studio.suspend();
});

test("expired auth clears content, password and selected handle; no hidden polling",async()=>{
  let expired=false;
  const r=rig(async()=>expired?reply(401):reply(200,status()));
  await first(r);choose(r,B);r.nodes.comment.value="unsent";r.nodes.password.value="old credential";
  expired=true;await r.studio.refresh();
  const n=r.calls.length;await r.studio.refresh();
  assert.equal(r.calls.length,n);assert.equal(r.studio.state().auth,"required");
  assert.equal(r.nodes.content.hidden,true);assert.equal(r.nodes.history.children.length,0);
  assert.equal(r.nodes.comment.value,"");assert.equal(r.nodes.password.value,"");r.studio.suspend();
});

test("logout uncertainty is fail-closed until manual same-origin logout retry",async()=>{
  let logoutCount=0;
  const r=rig(async(url,o)=>{
    if(url.endsWith("/status"))return reply(200,status());
    assert.equal(url,"/api/auth/logout");assert.deepEqual(JSON.parse(o.body),{});logoutCount++;
    return reply(logoutCount===1?503:200);
  });
  await first(r);choose(r,A);await r.studio.logout();
  assert.equal(r.studio.state().auth,"logout_unknown");assert.equal(r.nodes.content.hidden,true);
  assert.equal(r.nodes.logout.textContent,"ログアウト再試行");
  const count=r.calls.length;await r.studio.refresh();assert.equal(r.calls.length,count);
  r.studio.suspend();r.studio.start();await turn();assert.equal(r.calls.length,count);
  await r.studio.logout();assert.equal(logoutCount,2);
  assert.equal(r.studio.state().auth,"required");r.studio.suspend();
});

test("pagehide aborts active request; pageshow checks status without re-sending",async()=>{
  const late=deferred();let switched=false;
  const r=rig(url=>url.endsWith("/status")?Promise.resolve(reply(200,status(switched?{session_id:S2}:{}))):late.promise);
  await first(r);choose(r,A);r.nodes.comment.value="outgoing";
  const job=r.studio.comment();r.listeners.get("pagehide")();switched=true;
  assert.equal(r.nodes.content.hidden,true);assert.equal(r.nodes.comment.value,"");
  r.listeners.get("pageshow")();await turn();late.resolve(reply(200,{status:"ACCEPTED",sequence:5}));await job;
  assert.equal(r.studio.state().session,S2);assert.equal(r.nodes.viewer.value,"");assert.equal(posts(r).length,1);
  assert.match(r.studio.state().notice,/不明/);r.studio.suspend();
});

test("unchanged poll does not rebuild native viewer select or message scroll DOM",async()=>{
  const r=rig(async()=>reply(200,status({comments:[{sequence:1,speech_sequence:null,display_name:"視聴者",
    text:"古いコメント",status:"QUEUED"}]})));
  await first(r);choose(r,B);
  const optionNode=r.nodes.viewer.children[2],historyNode=r.nodes.history.children[0];
  await r.studio.refresh();
  assert.equal(r.nodes.viewer.children[2],optionNode);
  assert.equal(r.nodes.history.children[0],historyNode);
  assert.equal(r.nodes.viewer.value,B);r.studio.suspend();
});

test("connected STOP selects the closed empty view, clears history and prevents another comment",async()=>{
  let stopped=false;
  const r=rig(async()=>reply(200,status(stopped?{
    connected:true,accepting:false,session_id:null,viewers:[],comments:[],outputs:[]
  }:{comments:[{sequence:1,speech_sequence:3,display_name:"a",text:"前のコメント",status:"SENT"}],
      outputs:[{response_to:3,text:"前の返事",expression:null}]})));
  await first(r);choose(r,A);r.nodes.comment.value="未送信";assert.equal(r.nodes.history.children.length,2);
  stopped=true;await r.studio.refresh();
  assert.equal(r.nodes.history.children.length,0);assert.equal(r.nodes.comment.value,"");
  assert.equal(r.nodes["comment-send"].disabled,true);
  assert.equal(r.studio.state().status,"Studio 受付停止中");
  await r.studio.comment();assert.equal(posts(r).length,0);r.studio.suspend();
});
