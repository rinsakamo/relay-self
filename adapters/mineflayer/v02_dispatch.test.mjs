import assert from 'node:assert/strict'
import test from 'node:test'
import {readFileSync} from 'node:fs'
import {EventEmitter} from 'node:events'
import {nativeDefense} from './v02_defense.mjs'
import * as hooks from './bridge_hooks.mjs'
import {makeEnvelope} from './protocol.mjs'
import {bodyFence,controlsReleased,terminalAuthorityEffects} from './v02_body_fence.mjs'
import {menuEffects} from './v02_menu_physical.mjs'
import {droppedObjects,enrichObservedObjects} from './v02_objects.mjs'

const source=readFileSync(new URL('./bridge.mjs',import.meta.url),'utf8')
const entry=source.slice(source.indexOf('function emitEffectResult (command'),source.indexOf('\nfunction handleShutdown ()'))

function fixture(operation, mode) {
  let writes=0, seq=1
  const receipts=[]
  const entity={id:1,uuid:'self',type:'player',position:{distanceTo:p=>p.distance}}
  const actor=hooks.entityBinding(entity,1)
  const pig={id:7,uuid:'pig',name:'pig',type:'animal',position:{distance:2}}
  const item={name:'bread',count:1,slot:36}
  const bot={entity,entities:{1:entity,7:pig},world:{},health:20,food:10,inventory:{items:()=>[item]},
    equip:async()=>{writes++;if(mode!=='eat-first-ok')throw Error('stale_food')},attack:async()=>{writes++;if(mode!=='attack-applied')throw Error('stale_mob')},heldItem:item}
  const snap={food:10,inventory:[item],nearby_entities:[{id:7,name:'pig',type:'animal',distance:2}],readiness:{nearby:true}}
  const currentMobs=hooks.observedMobs(bot,snap,2)
  const witness=hooks.captureProbeWitness(bot,'run:before',snap,currentMobs,actor)
  if(operation==='ATTACK'&&mode==='before') pig.position.distance=4
  if(operation==='EAT'&&mode==='before') bot.inventory.items=()=>[]
  const command={action_id:operation==='BRACE'?'run:brace_item':'run:start',witness:'run:before',
    effect:operation==='MOVE'?'set_control':operation==='ATTACK'?'attack_entity':operation==='DIG'?'dig_block':operation==='BRACE'?'brace_item':'equip_item',
    ...(operation==='MOVE'?{state:true,pulse_ms:200,step_seq:2,control:'forward'}:operation==='ATTACK'?{entity_id:7,seen_since:2}:{item_name:'bread'})}
  if(mode==='active-menu')bot.currentWindow={id:5}
  const metadata={}
  if(mode==='subject-drop') {
    command.destination='subject:7:1'
    Object.assign(pig,{name:'item',entityType:19,metadata:{8:metadata},getDroppedItem:()=>({name:'oak_log',type:5,count:1})})
    bot.registry={entitiesByName:{item:{id:19}},items:{5:{name:'oak_log'}},supportFeature:()=>8}
  }
  // Stable birth object, as in the production server incarnation tracking.
  const birth={bornAt:1}
  const observedItems=droppedObjects(bot,e=>e===pig?birth:null)
  if(mode==='subject-drop')observedItems.appliedMetadata({entityId:7,metadata:[{key:8,type:'item_stack',value:metadata}]})
  Object.assign(bot,{jumpQueued:false,getControlState:()=>false,targetDigBlock:null,usingHeldItem:false,
    _client:{state:'play',ended:false,serializer:{writable:true},socket:{writable:true,destroyed:false}}})
  bot.inventory.selectedItem=null
  const movePulse={active:()=>mode==='prior-active',start:()=>{if(mode==='admitted-no-start') return false;writes++;throw Error('unconfirmed_adjacent_step')}}
  const fence=bodyFence(bot,movePulse,()=>1);fence.admit(actor,false)
  const gather={dig:async (_command,_witness,_moving,markDispatched,markAuthorityReleased)=>{
    if(mode==='dig-before')throw Error('unissued')
    markDispatched();writes++
    if(mode==='dig-rejected')throw Error('unjoined')
    if(mode==='dig-dirty'||mode==='dig-stopped-dirty')bot.targetDigBlock={}
    if(mode==='dig-stopped-wrong-transport')bot._client={...bot._client}
    if(mode!=='dig-no-marker')markAuthorityReleased()
    if(mode.startsWith('dig-stopped'))throw Error('dig_scope_changed')
  }}
  let defense=operation==='BRACE'?{
    perform:async(_command,_bound,_current,markDispatched,markAuthorityReleased)=>{
      if(mode==='before')throw Error('defense_unavailable')
      markDispatched();writes++;markAuthorityReleased()
      if(mode==='unconfirmed')throw Error('defense_release_unconfirmed')
    },
    releaseCurrent:()=>mode==='released'
  }:null
  if(operation==='BRACE'&&mode.startsWith('native-')){
    // Actual provider and bridge dispatch entry share one exact physical
    // body, witness and transport; no server contact is used.
    bot.inventory.slots=Array(46).fill(null)
    bot.quickBarSlot=0
    bot.inventory.slots[36]=bot.heldItem
    if(mode!=='native-main-only')bot.inventory.slots[45]={name:'shield'}
    else {bot.inventory.slots[36]={name:'shield'};bot.heldItem=bot.inventory.slots[36]}
    bot.version='1.21.8'
    bot.entity.metadata={}
    bot.registry={entitiesByName:{player:{metadataKeys:['living_entity_flags']}}}
    bot.once=(event,fn)=>{assert.equal(event,'inject_allowed');fn()}
    bot._client=Object.assign(new EventEmitter(),bot._client)
    const meta=value=>{
      bot.entity.metadata[0]=value
      bot._client.emit('entity_metadata',{entityId:actor.id,metadata:[{key:0,type:'byte',value}]})
    }
    bot.activateItem=off=>{
      assert.equal(off,true);writes++;bot.usingHeldItem=true
      if(mode==='native-flags')meta(3)
    }
    bot.deactivateItem=()=>{
      writes++;bot.usingHeldItem=false
      if(mode==='native-flags')meta(0)
    }
    defense=nativeDefense(bot,()=>({actor,world:bot.world,level:'overworld',epoch:1}),()=>true,()=>{},async()=>{})
    witness.defense=defense.read()
  }
  const env={fence,gather,config:{menu:mode==='active-menu'},menu:null,menuEffects,seenActionIds:new Set(),emit:(type,payload)=>receipts.push(makeEnvelope('native',seq++,type,payload)),
    spawned:true,freshInventory:{currentSelf:()=>true,handKnown:()=>true},sleep:null,pulseReady:true,closing:false,ended:false,parentGone:false,bodyAborted:false,nativeErrorVersion:0,terminalAuthorityEffects,controlsReleased,
    lastLifeTick:0,step:operation==='MOVE'?{admit:current=>mode==='subject-drop'?current.observed_objects?.drops?.[0]?.item==='oak_log':mode!=='before',retireUnissued:()=>mode==='before'}:null,corridor:null,homeProbe:null,bot,actor,
    movePulse,
    snapshotFromBot:()=>({readiness:{nearby:true},nearby_entities:mode==='subject-drop'?[{id:7,name:'item'}]:[]}),
    enrichObservedObjects,items:observedItems,seq,DESTINATION_WALK_MS:1000,DROP_EFFECT:'drop_item',agroEffects:new Set(),equipmentEffects:new Set(),creationEffects:new Set(),BRACE_EFFECT:'brace_item',defense,SWIM_EFFECT:'swim_escape',LOOK_EFFECT:'look_at_observed',
    witness,currentMobs,issuedNpc:null,columns:{level:()=> 'overworld',epoch:()=>1},sameEntity:hooks.sameEntity,admitWitnessedEffect:hooks.admitWitnessedEffect,resolveAttackEntity:hooks.resolveAttackEntity,attackableMob:hooks.attackableMob}
  const handler=new Function(...Object.keys(env),entry+'\nreturn handleEffect;')(...Object.values(env))
  const run=async cmd=>{fence.capture(cmd);fence.begin();try{return await handler(cmd)}finally{fence.end()}}
  return {run,command,receipts,bot,writes:()=>writes,fence,actor,defense}
}
for(const operation of ['MOVE','ATTACK','EAT']) test('only exact pre-effect refusal proves NOT_APPLIED: '+operation,async()=>{
  const pre=fixture(operation,'before')
  await pre.run(pre.command)
  assert.equal(pre.writes(),0)
  assert.equal(pre.receipts[0].dispatch,'NOT_APPLIED')
  assert.equal(pre.receipts[0].result,'rejected')
  assert.equal(pre.receipts[0].action_id,pre.command.action_id)
  await pre.run(pre.command)
  assert.equal(pre.receipts[1].dispatch,undefined) // duplicate never certifies
  const post=fixture(operation,'after')
  await post.run(post.command)
  assert.equal(post.writes(),1)
  assert.equal(post.receipts[0].error,pre.receipts[0].error) // identical text is not proof
  assert.equal(post.receipts[0].dispatch,undefined)
})
test('MOVE successful admission even without pulse start retains unresolved dispatch',async()=>{
  const s=fixture('MOVE','admitted-no-start')
  await s.run(s.command)
  assert.equal(s.writes(),0)
  assert.equal(s.receipts[0].dispatch,undefined)
})
test('missing or foreign witness cannot certify pre-effect release',async()=>{
  const s=fixture('ATTACK','before')
  await s.run({...s.command,witness:'old:before'})
  assert.equal(s.writes(),0)
  assert.equal(s.receipts[0].dispatch,undefined)
})
test('prior active movement means no evidence that current body is safely prepared',async()=>{
 const s=fixture('ATTACK','prior-active')
 // Vehicle is in prior active state; even a preflight stale request lacks the
 // required quiescent body scope for a positive certificate.
 await s.run({...s.command,witness:'old:before'})
 assert.equal(s.receipts[0].dispatch,undefined)
})

test('a second EAT command may prove its own no-effect after the prior equip was applied',async()=>{
 const s=fixture('EAT','eat-first-ok')
 await s.run(s.command)
 assert.equal(s.receipts[0].result,'applied')
 assert.equal(s.receipts[0].dispatch,undefined)
 assert.equal(s.writes(),1)
 s.bot.heldItem=null
 await s.run({...s.command,action_id:'run:consume_held',effect:'consume_held'})
 assert.equal(s.receipts[1].dispatch,'NOT_APPLIED')
 assert.equal(s.writes(),1) // host knows prior equip did happen
})

test('active menu prevents unrelated operation before any effect', async()=>{
  const s=fixture('ATTACK','active-menu')
  await s.run(s.command)
  assert.equal(s.writes(),0)
  assert.equal(s.receipts[0].error,'active_menu_excludes_other_effects')
  assert.equal(s.receipts[0].dispatch,'NOT_APPLIED')
})

test('actual bridge STOP applies clear before ACK; only separately correlated fresh observation proves release',async()=>{
 const entity={id:1,uuid:'same'},actor=hooks.entityBinding(entity,1),controls=new Set(['forward','jump'])
 const bot={entity,entities:{1:entity},health:20,_client:{state:'play'},jumpQueued:true,world:{},
   getControlState:k=>controls.has(k),clearControlStates:()=>controls.clear()}
 let active=true
 const pulse={active:()=>active,stop:()=>{active=false}}
 const fence=bodyFence(bot,pulse,()=>1);fence.admit(actor,false)
 const witness={id:'stoprun:before',actor,stage:'set_control'}
 const receipts=[]
 const env={bot,actor,fence,witness,step:null,corridor:null,config:{menu:false},menuEffects,seenActionIds:new Set(),
   emit:(type,row)=>receipts.push(row),spawned:true,pulseReady:true,freshInventory:{currentSelf:()=>true,handKnown:()=>true},
   closing:false,ended:false,parentGone:false,bodyAborted:false,nativeErrorVersion:0,terminalAuthorityEffects,controlsReleased,movePulse:pulse,sleep:null,homeProbe:null,
   columns:{level:()=> 'overworld',epoch:()=>1},sameEntity:hooks.sameEntity,admitWitnessedEffect:hooks.admitWitnessedEffect,
   currentMobs:new Map(),DROP_EFFECT:'drop_dirt',agroEffects:new Set(),equipmentEffects:new Set(),BRACE_EFFECT:'brace_item',defense:null,SWIM_EFFECT:'swim_escape',LOOK_EFFECT:'look_at_observed'}
 const run=new Function(...Object.keys(env),entry+'\nreturn handleEffect;')(...Object.values(env))
 fence.begin()
 await run({effect:'clear_controls',action_id:'stoprun:stop',witness:'stoprun:before'})
 assert.deepEqual(receipts,[{action_id:'stoprun:stop',effect:'clear_controls',result:'applied',error:null}])
 assert.equal(fence.proof('stoprun:after:0',actor),null)
 fence.end()
 assert.deepEqual(fence.proof('stoprun:after:0',actor),{action_id:'stoprun:stop',actor:{entity_id:1,spawn_seq:1}})
})

test('terminal actual ATTACK applied and post-send rejected carry scoped writer release; duplicate and preflight do not',async()=>{
 for(const mode of ['attack-applied','after','before']){
  const f=fixture('ATTACK',mode),command={...f.command,action_id:'run:attack_entity'}
  await f.run(command)
  const row=f.receipts[0]
  assert.equal(row.result,mode==='attack-applied'?'applied':'rejected')
  assert.equal(row.authority_released,mode==='before'?undefined:true)
  assert.equal(row.dispatch,mode==='before'?'NOT_APPLIED':undefined)
  await f.run(command)
  assert.equal(f.receipts[1].authority_released,undefined)
 }
})

test('DIG terminal authority uses the same exact fenced Native ACK, not applied alone',async()=>{
 for(const mode of ['dig-joined','dig-no-marker','dig-before','dig-rejected','dig-dirty']){
   const f=fixture('DIG',mode),command={...f.command,action_id:'run:dig_block'}
   await f.run(command)
   const row=f.receipts[0]
   assert.equal(row.authority_released,mode==='dig-joined'?true:undefined,mode)
   assert.equal(row.dispatch,mode==='dig-before'?'NOT_APPLIED':undefined)
   await f.run(command)
   assert.equal(f.receipts[1].authority_released,undefined)
 }
})

test('joined rejected DIG gets fenced authority ACK and fresh exact proof only',async()=>{
 for(const mode of ['dig-stopped','dig-stopped-dirty','dig-stopped-wrong-transport','dig-rejected']){
   const f=fixture('DIG',mode),command={...f.command,action_id:'run:dig_block'}
   await f.run(command)
   const accepted=mode==='dig-stopped',row=f.receipts[0]
   assert.equal(row.result,'rejected')
   assert.equal(row.authority_released,accepted?true:undefined)
   assert.equal(row.dispatch,undefined) // never NOT_APPLIED
   const proof=f.fence.effectProof('run:effect_release:dig_block',f.actor)
   assert.deepEqual(proof,accepted?{action_id:'run:dig_block',actor:{entity_id:1,spawn_seq:1}}:null)
   assert.equal(f.fence.effectProof('foreign:effect_release:dig_block',f.actor),null)
   await f.run(command) // duplicate never grants writer authority
   assert.equal(f.receipts[1].authority_released,undefined)
   assert.equal(f.fence.effectProof('run:effect_release:dig_block',f.actor),null)
 }
})

test('EAT stage ACK proof requires fulfilment and exact quiescent state',async()=>{
  const f=fixture('EAT','eat-first-ok')
  await f.run({...f.command,action_id:'run:equip_item'})
  assert.equal(f.receipts[0].authority_released,true)
  f.bot.consume=async()=>{}
  await f.run({...f.command,effect:'consume_held',action_id:'run:consume_held'})
  assert.equal(f.receipts[1].authority_released,true)
  for(const mode of ['rejected','using']){
    const g=fixture('EAT','eat-first-ok')
    await g.run({...g.command,action_id:'run:equip_item'})
    g.bot.consume=async()=>{if(mode==='rejected')throw Error('timeout');g.bot.usingHeldItem=true}
    await g.run({...g.command,effect:'consume_held',action_id:'run:consume_held'})
    assert.equal(g.receipts[1].authority_released,undefined)
  }
})

test('actual bridge START samples current drop classification through the shared observation helper', async()=>{
  const f=fixture('MOVE','subject-drop')
  await f.run(f.command)
  // The admitted fake drive writes once then throws (uncertain dispatch);
  // the read-only metadata sample is not itself a physical write.
  assert.equal(f.writes(),1,JSON.stringify(f.receipts))
  assert.equal(f.receipts[0].dispatch,undefined)
})

test('actual BRACE bridge entry preserves definite refusal and correlated independent release',async()=>{
  for(const mode of ['before','released','unconfirmed']){
    const f=fixture('BRACE',mode)
    await f.run(f.command)
    const ack=f.receipts[0]
    assert.equal(ack.effect,'brace_item')
    assert.equal(f.writes(),mode==='before'?0:1)
    assert.equal(ack.dispatch,mode==='before'?'NOT_APPLIED':undefined)
    assert.equal(ack.authority_released,mode==='released'?true:undefined)
    assert.equal(f.fence.effectProof('run:after:0',f.actor),null)
    const proof=f.fence.effectProof('run:effect_release:brace_item',f.actor)
    assert.equal(proof?.action_id,mode==='released'?'run:brace_item':undefined)
  }
})


test('actual bridge and actual defense provider execute offhand input without initial idle metadata',async()=>{
  for(const mode of ['native-no-flags','native-flags','native-main-only']){
    const f=fixture('BRACE',mode)
    await f.run(f.command)
    const ack=f.receipts[0], proof=f.fence.effectProof('run:effect_release:brace_item',f.actor)
    if(mode==='native-main-only'){
      assert.equal(f.writes(),0)
      assert.equal(ack.dispatch,'NOT_APPLIED')
      assert.equal(proof,null)
    }else{
      assert.equal(f.writes(),2)
      assert.equal(ack.result,'applied')
      assert.equal(ack.authority_released,true)
      assert.deepEqual(proof,{action_id:'run:brace_item',actor:{entity_id:1,spawn_seq:1}})
      assert.equal(f.defense.used(f.command),mode==='native-flags'?true:null)
      assert.equal(f.fence.effectProof('other:effect_release:brace_item',f.actor),null)
      f.fence.invalidate()
      assert.equal(f.fence.effectProof('run:effect_release:brace_item',f.actor),null)
    }
  }
})
