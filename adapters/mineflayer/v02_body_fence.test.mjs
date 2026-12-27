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
