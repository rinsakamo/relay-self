// Single dedicated capability port. Only a validated, local renderer child
// receives delivered speech; it never receives owner/auth/session credentials.
export class RendererPort {
  constructor(port, {waitMs=90000, status=()=>{}}={}) {
    this.port=port; this.waitMs=waitMs; this.status=status;
    this.closed=false; this.ready=false; this.pending=null;
    this.handshake=null; this.lastResult=null;
    port.onmessage=e=>this.receive(e.data);
    port.onmessageerror=()=>this.close();
    port.start?.();
  }
  waitReady(timeout=8000) {
    if (this.closed) return Promise.reject(Error("closed renderer"));
    if (this.ready) return Promise.resolve();
    if (this.handshake) throw Error("handshake already pending");
    return new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>{this.close();reject(Error("renderer unavailable"));},timeout);
      this.handshake={resolve,reject,timer};
    });
  }
  receive(m) {
    if (this.closed || !m || typeof m!=="object") return;
    if (m.type==="ready" && m.version===1 && !this.ready) {
      this.ready=true;
      const h=this.handshake;this.handshake=null;
      if(h){clearTimeout(h.timer);h.resolve();}
      return;
    }
    const p=this.pending;
    if(!p || m.epoch!==p.event.epoch || m.sequence!==p.event.sequence) return;
    if(m.type==="speech.started") { p.started=true; this.status("発話中（再生グラフ）");return; }
    if(m.type==="speech.result" && ["COMPLETED_GRAPH","CANCELLED","FAILED","REJECTED"].includes(m.status)){
      // Receipt of an exact child message is distinct from physical graph
      // or acoustic confirmation (e.g. cancellation before graph startup).
      this.lastResult={epoch:p.event.epoch,sequence:p.event.sequence,
                       state:"RESULT_RECEIVED",started_seen:p.started,result:m.status};
      this.finish(p,m.status==="COMPLETED_GRAPH" || (p.signal.aborted && m.status==="CANCELLED"),
                  m.status);
    }
  }
  speak(event, signal) {
    if (!this.ready || this.closed || this.pending || signal.aborted)
      return Promise.reject(Error("renderer unavailable"));
    return new Promise((resolve,reject)=>{
      this.lastResult=null;
      const p={event,signal,resolve,reject,started:false};
      p.abort=()=>{try{this.port.postMessage({type:"speech.cancel",epoch:event.epoch,sequence:event.sequence});}catch{}
        this.finish(p,false,"cancelled");};
      p.timer=setTimeout(()=>{try{this.port.postMessage({type:"speech.cancel",epoch:event.epoch,sequence:event.sequence});}catch{}
        this.finish(p,false,"timeout");},this.waitMs);
      this.pending=p;signal.addEventListener("abort",p.abort,{once:true});
      try {this.port.postMessage({type:"speech.play",event});}
      catch {this.finish(p,false,"transport");}
    });
  }
  finish(p,ok,why) {
    if(this.pending!==p) return;
    this.pending=null; clearTimeout(p.timer);p.signal.removeEventListener("abort",p.abort);
    this.status(ok?"発話終端（音響成功未確認）":"発話停止："+why);
    if(ok)p.resolve(); else p.reject(Error(why));
  }
  retirementTarget() {
    const p=this.pending;
    if(p)return {epoch:p.event.epoch,sequence:p.event.sequence,
                 state:"PLAY_PENDING",started_seen:p.started,result:null};
    return this.lastResult && {...this.lastResult};
  }
  close() {
    if(this.closed) return;this.closed=true;
    if(this.pending){const p=this.pending;try{this.port.postMessage({type:"speech.cancel",epoch:p.event.epoch,sequence:p.event.sequence});}catch{}
      this.finish(p,false,"disconnected");}
    if(this.handshake){const h=this.handshake;this.handshake=null;clearTimeout(h.timer);h.reject(Error("closed renderer"));}
    try{this.port.postMessage({type:"close"});}catch{}
    this.port.close();
  }
}
export function attachRendererFrame(frame,origin,options) {
  const match=/^http:\/\/localhost:([1-9][0-9]{0,4})$/.exec(origin);
  if(!match || Number(match[1])<1024 || Number(match[1])>65535 || !frame.contentWindow)
    throw Error("invalid renderer origin");
  const channel=new MessageChannel(), link=new RendererPort(channel.port1,options);
  try{
    frame.contentWindow.postMessage({type:"relay.renderer.attach",version:1},origin,[channel.port2]);
  }catch(e){link.close();throw e;}
  return link;
}

// Retire synchronously; never keep a live frame or port solely to await
// telemetry. A detached browsing context is lifecycle evidence, not a
// graph CANCELLED result or measured acoustic silence.
export function retireRendererFrame(old) {
  const wasAttached=old.isConnected===true&&old.contentWindow!=null;
  // Clear the old source first even if replacement subsequently fails.
  old.hidden=true;
  old.removeAttribute("src");
  try{
    const fresh=old.cloneNode(false);
    fresh.hidden=true;
    fresh.removeAttribute("src");
    old.replaceWith(fresh);
    const detached=old.isConnected===false&&old.contentWindow===null&&fresh.isConnected===true;
    return {frame:fresh,retired:wasAttached&&detached,available:detached};
  }catch{
    // No confirmation, no continued use of an ambiguous frame. The owner
    // must reload the page before rearming.
    try{old.remove();}catch{}
    return {frame:old,retired:false,available:false};
  }
}

// A single active owner renderer across cooperating tabs of the exact
// authenticated Studio origin. Unsupported lock API fails closed.
export async function withSpeakerLease(locks, run) {
  if (!locks || typeof locks.request!=="function") return false;
  return locks.request("relay-private-speaker-v1",{mode:"exclusive",ifAvailable:true},async lock=>{
    if(!lock)return false;
    await run();return true;
  });
}
