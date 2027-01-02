import assert from 'node:assert/strict'
import test from 'node:test'
import {bodyFence,controlsReleased} from './v02_body_fence.mjs'
import {createControlPulse,entityBinding,queueBridgeCommands} from './bridge_hooks.mjs'
function fixture(){
  const entity={id:1,uuid:'same'},keys={}
  const bot={entity,entities:{1:entity},health:20,_client:{state:'play'},jumpQueued:false,
    setControlState:(k,v)=>{keys[k]=v;if(k==='jump'&&v)bot.jumpQueued=true},
    getControlState:k=>keys[k]??false}
  const pulse=createControlPulse(bot,assert.fail,()=>1,()=>{})
  let epoch=1,actor=entityBinding(entity,1)
  const fence=bodyFence(bot,pulse,()=>epoch)
  assert.equal(fence.admit(actor,false),null)
  return {bot,pulse,fence,actor:()=>actor,rejoin:seq=>{epoch++;actor=entityBinding(entity,seq);return fence.admit(actor,true)}}
}
test('STOP ACK does not prove release until the same actor exact after probe sees no live controls',()=>{
 const f=fixture(),command={action_id:'walk:stop',witness:'walk:before'}
 f.fence.begin()
 assert.equal(f.pulse.start('forward',200,1,true),true)
 assert.equal(f.pulse.steer('forward',true),true)
 f.fence.cleared(command,f.actor())
 assert.equal(f.fence.proof('walk:after:0',f.actor()),null)
 f.pulse.stop()
 assert.ok(controlsReleased(f.bot,f.pulse))
 f.fence.cleared(command,f.actor())
 assert.equal(f.fence.proof('walk:after:0',f.actor()),null) // still dispatching
 f.fence.end()
 assert.deepEqual(f.fence.proof('walk:after:0',f.actor()),{action_id:'walk:stop',actor:{entity_id:1,spawn_seq:1}})
 for(const id of ['other:after:0','walk:before','walk:next','walk:after:01','walk:after:128'])
   assert.equal(f.fence.proof(id,f.actor()),null)
 assert.ok(f.fence.proof('walk:next',f.actor(),true))
 f.bot.jumpQueued=true
 assert.equal(f.fence.proof('walk:after:1',f.actor()),null)
 f.bot.jumpQueued=false;f.bot.setControlState('back',true)
 assert.equal(f.fence.proof('walk:after:1',f.actor()),null)
 f.bot.setControlState('back',false)
 f.fence.begin();f.fence.end()
 assert.equal(f.fence.proof('walk:after:1',f.actor()),null)
})
test('eight positively retired bodies with reused numeric ID get fresh generations; old queued work cannot execute',()=>{
 const f=fixture()
 for(let i=0;i<8;i++){
   const actor=f.actor(),old=f.fence.capture({type:'effect'})
   assert.ok(f.fence.accepts(old,actor))
   const death=actor.since+1
   f.bot.health=0;f.fence.death(actor,death,true)
   assert.equal(f.fence.accepts(old,actor),false)
   f.fence.respawn(true);f.bot.health=20
   assert.deepEqual(f.rejoin(death+1),{entity_id:1,spawn_seq:actor.since,death_seq:death})
   assert.equal(f.fence.accepts(old,f.actor()),false)
   assert.ok(f.fence.accepts(f.fence.capture({type:'effect'}),f.actor()))
 }
})
test('missing actual death or in-flight effect or uncleared control never certifies old body retirement',()=>{
 for(const condition of ['missing','active','control']){
   const f=fixture(),a=f.actor()
   if(condition==='active')f.fence.begin()
   if(condition==='control')f.bot.setControlState('forward',true)
   f.bot.health=0
   if(condition!=='missing')f.fence.death(a,2,true)
   f.fence.respawn(true)
   if(condition==='active')f.fence.end()
   if(condition==='control')f.bot.setControlState('forward',false)
   f.bot.health=20
   assert.equal(f.rejoin(3),null)
 }
})
test('actual awaited command queue rejects a decoded unbound old effect after same numeric ID respawn',async()=>{
 const f=fixture(),writes=[]
 let resume
 const blocked=new Promise(r=>{resume=r})
 const input=queueBridgeCommands(line=>f.fence.capture(JSON.parse(line)),async command=>{
   if(!f.fence.accepts(command,f.actor()))return
   if(command.kind==='block'){await blocked;return}
   writes.push(command.kind)
 },()=>true,assert.fail,assert.fail)
 input('{"type":"effect","kind":"block"}')
 await Promise.resolve()
 input('{"type":"effect","kind":"old-unbound"}')
 const old=f.actor();f.bot.health=0;f.fence.death(old,2,true);f.fence.respawn(true)
 f.bot.health=20;assert.ok(f.rejoin(3))
 input('{"type":"effect","kind":"new"}')
 resume()
 await new Promise(r=>setImmediate(r))
 assert.deepEqual(writes,['new'])
})

test('uncertain old async body writer closes Native once and cannot rearm a new generation',()=>{
 const f=fixture(),old=f.actor();let ended=0
 f.fence.begin()
 f.bot.health=0;f.fence.death(old,2,true)
 assert.equal(f.fence.abortIfUnsafe(true,()=>ended++),true)
 assert.equal(f.fence.abortIfUnsafe(true,()=>ended++),true)
 assert.equal(ended,1)
 f.fence.end();f.fence.respawn(true);f.bot.health=20
 assert.equal(f.rejoin(3),null)
 assert.ok(!f.fence.accepts(f.fence.capture({type:'effect'}),f.actor()))
 assert.equal(f.fence.proof('walk:after:0',f.actor()),null)
})

test('fresh terminal effect proof is exact, inactive and not available after later queued writes',()=>{
 const f=fixture(),a=f.actor(),c={type:'effect',effect:'place_oak_plank',witness:'run:before',action_id:'run:place_oak_plank'}
 f.fence.capture(c);f.fence.begin()
 assert.equal(f.fence.rememberEffect(c,a,()=>true),true)
 assert.equal(f.fence.effectProof('run:effect_release:place_oak_plank',a),null)
 f.fence.end()
 assert.ok(f.fence.effectProof('run:effect_release:place_oak_plank',a))
 assert.equal(f.fence.effectProof('run:effect_release:dig_block',a),null)
 f.fence.capture({type:'observe'})
 assert.ok(f.fence.effectProof('run:effect_release:place_oak_plank',a))
 f.fence.capture({type:'effect',effect:'dig_block'})
 assert.equal(f.fence.effectProof('run:effect_release:place_oak_plank',a),null)
 f.fence.begin()
 assert.equal(f.fence.rememberEffect(c,a,()=>true),false)
 f.fence.end()
})
test('terminal effect proof is lost on explicit fence invalidation and body retire',()=>{
 for(const event of ['clearRelease','death','invalidate']){
  const f=fixture(),a=f.actor(),c={type:'effect',effect:'place_oak_plank',witness:'run:before',action_id:'run:place_oak_plank'}
  f.fence.capture(c);f.fence.begin();f.fence.rememberEffect(c,a,()=>true);f.fence.end()
  assert.ok(f.fence.effectProof('run:effect_release:place_oak_plank',a))
  if(event==='death')f.fence.death(a,2,true);else f.fence[event]()
  assert.equal(f.fence.effectProof('run:effect_release:place_oak_plank',a),null)
 }
})

test('retired observe wire proof is tied to a queued exact dead body, not STOP or writer release',async()=>{
 const {parseCommand,admitProbeRequestId,makeEnvelope}=await import('./protocol.mjs')
 const f=fixture(),seen=new Set(),rows=[]
 let resume
 const blocked=new Promise(r=>{resume=r})
 const wire=queueBridgeCommands(line=>f.fence.capture(parseCommand(JSON.parse(line))),async command=>{
  if(command.request_id==='block'){await blocked;return}
  if(f.fence.accepts(command,f.actor())){rows.push('CURRENT');return}
  const first=command.type==='observe'&&command.request_id!==undefined&&admitProbeRequestId(seen,command.request_id)
  const proof=first?f.fence.retiredObserve(command):null
  rows.push(makeEnvelope('native',rows.length+4,proof?'retired_observe':'command_error',proof??{message:'retired_body_command'}))
 },()=>true,assert.fail,assert.fail)
 wire('{"type":"observe","request_id":"block"}');await Promise.resolve()
 wire('{"type":"observe","request_id":"old:before"}')
 wire('{"type":"observe","request_id":"old:before"}')
 const old=f.actor();f.bot.health=0;f.fence.death(old,2,true)
 wire('{"type":"observe","request_id":"unbound"}')
 f.fence.respawn(true);f.bot.health=20;assert.ok(f.rejoin(3))
 wire('{"type":"observe","request_id":"fresh"}')
 resume();await new Promise(r=>setImmediate(r))
 assert.deepEqual(rows[0],{type:'retired_observe',session_id:'native',seq:4,request_id:'old:before',actor:{entity_id:1,spawn_seq:1},death_seq:2,capture:'BOUND_OLD'})
 assert.equal(rows[1].type,'command_error'); assert.deepEqual(rows[2],{type:'retired_observe',session_id:'native',seq:6,request_id:'unbound',actor:{entity_id:1,spawn_seq:1},death_seq:2,capture:'DEAD_UNBOUND'});assert.equal(rows[3],'CURRENT')
 assert.equal(f.fence.proof('old:after:0',f.actor()),null)
})

test('scope-only replacement, foreign death and old writes never certify a read-only refusal',()=>{
 for(const mode of ['scope-only','wrong-death','write','chat']){
  const f=fixture(),old=f.actor(),command=f.fence.capture({type:mode==='write'?'effect':mode==='chat'?'chat_reply':'observe',request_id:'old'})
  if(mode!=='scope-only')f.fence.death(mode==='wrong-death'?{}:old,2,true)
  f.rejoin(3)
  assert.equal(f.fence.retiredObserve(command),null)
 }
})

test('wire-bound command decoded after scope transition or new spawn is refused once with exact old provenance',async()=>{
 const {parseCommand,admitProbeRequestId}=await import('./protocol.mjs')
 const f=fixture(),seen=new Set(),rows=[],starts=[]
 const handle=async command=>{
  if(f.fence.accepts(command,f.actor())){starts.push(command.action_id??command.request_id);return}
  const key=command.action_id??command.request_id
  if(!admitProbeRequestId(seen,key)){rows.push(null);return}
  rows.push(f.fence.retiredCommand(command))
 }
 const queue=queueBridgeCommands(line=>f.fence.capture(parseCommand(JSON.parse(line))),handle,()=>true,assert.fail,assert.fail)
 const source={entity_id:1,spawn_seq:1}
 const read={type:'observe',request_id:'same:before',body_actor:source}
 const effect={type:'effect',effect:'clear_controls',action_id:'same:stop',body_actor:source}
 let resume
 const wait=new Promise(r=>{resume=r})
 // Explicitly delayed decode, rather than merely delayed queue execution.
 const old=f.actor();f.bot.health=0;f.fence.death(old,2,true);f.fence.respawn(true)
 f.bot.health=20;assert.ok(f.rejoin(3))
 queue(JSON.stringify(read));queue(JSON.stringify(effect))
 queue(JSON.stringify(read))
 queue(JSON.stringify({...read,request_id:'unknown:before',body_actor:{entity_id:2,spawn_seq:1}}))
 queue(JSON.stringify({...read,request_id:'fresh:before',body_actor:{entity_id:1,spawn_seq:3}}))
 resume();await wait;await new Promise(r=>setImmediate(r))
 assert.deepEqual(rows,[{request_id:'same:before',actor:source,death_seq:2,capture:'WIRE_BOUND'},
 {action_id:'same:stop',effect:'clear_controls',actor:source,death_seq:2,capture:'WIRE_BOUND'},null,null])
 assert.deepEqual(starts,['fresh:before'])
})

test('wire-bound preexecution proof requires published death; malformed actor and unbound control rejected',async()=>{
 const {parseCommand}=await import('./protocol.mjs')
 for(const actor of [{entity_id:1,spawn_seq:0},{entity_id:1,spawn_seq:true},{entity_id:1,spawn_seq:1,other:1}]){
   assert.throws(()=>parseCommand({type:'observe',request_id:'r',body_actor:actor}))
 }
 assert.throws(()=>parseCommand({type:'observe',body_actor:{entity_id:1,spawn_seq:1}}))
 const f=fixture(),c=f.fence.capture(parseCommand({type:'observe',request_id:'old',body_actor:{entity_id:1,spawn_seq:1}}))
 f.rejoin(3)
 assert.ok(!f.fence.accepts(c,f.actor()))
 assert.equal(f.fence.retiredCommand(c),null)
})

test('positive passive writer retirement follows the same fence without a new probe or write',()=>{
 const f=fixture(),a=f.actor(),c={type:'effect',effect:'place_oak_plank',witness:'run:before',action_id:'run:place_oak_plank'}
 let released=false
 f.fence.capture(c);f.fence.begin()
 assert.equal(f.fence.rememberEffect(c,a,()=>released),true)
 assert.equal(f.fence.effectProof(undefined,a,true),null)
 f.fence.end()
 assert.equal(f.fence.effectProof(undefined,a,true),null)
 released=true
 assert.deepEqual(f.fence.effectProof(undefined,a,true),{action_id:c.action_id,actor:{entity_id:a.id,spawn_seq:a.since}})
 assert.equal(f.fence.effectProof(undefined,a),null)
 assert.equal(f.fence.effectProof('foreign:effect_release:place_oak_plank',a,true),null)
 f.fence.capture({type:'effect',effect:'dig_block'})
 assert.equal(f.fence.effectProof(undefined,a,true),null)
})
