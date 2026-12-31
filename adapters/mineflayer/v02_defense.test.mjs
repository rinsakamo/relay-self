import assert from 'node:assert/strict'
import test from 'node:test'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import { nativeDefense, BRACE_EFFECT } from './v02_defense.mjs'
import { parseCommand } from './protocol.mjs'

function fixture(hand=0, mode='proof') {
  const bot = new EventEmitter()
  bot.version = '1.21.8'
  bot._client = new EventEmitter()
  bot.entity = {id:1, metadata:{}}
  bot.entities = {1:bot.entity}
  bot.registry = {entitiesByName:{player:{metadataKeys:['living_entity_flags']}}}
  bot.quickBarSlot = 0
  bot.inventory = {slots:Array(46).fill(null)}
  bot.inventory.slots[hand===0 ? 36 : 45] = {name:'shield'}
  bot.heldItem = bot.inventory.slots[36]
  bot.usingHeldItem = false
  const actor = {id:1,entity:bot.entity}
  const world = {}
  let live = true, known = true
  const calls = []
  const own = () => live ? {actor,world,level:'overworld',epoch:1} : null
  function meta(value, id=1) {
    if (id===1) bot.entity.metadata[0]=value
    bot._client.emit('entity_metadata', {entityId:id,metadata:[{key:0,type:'byte',value}]})
  }
  bot.activateItem = off => {
    calls.push(['activate',off])
    bot.usingHeldItem=true
    if(mode==='proof'||mode==='foreign') meta(off?3:1,mode==='foreign'?2:1)
  }
  bot.deactivateItem = () => {
    calls.push(['deactivate'])
    bot.usingHeldItem=false
    if(mode!=='missing_release') meta(0)
  }
  const d = nativeDefense(bot,own,()=>known,()=>{},async()=>{
    if(mode==='death') {live=false;d.invalidate()}
  })
  bot.emit('inject_allowed')
  const command = {action_id:'s:brace_item',witness:'s:before'}
  return {bot,d,calls,meta,command,perform:()=>d.perform(command,{stage:'ready',defense:d.read()},
    ()=>live,()=>calls.push(['dispatch']),()=>calls.push(['writer_terminal'])),
  loseHand(){known=false}, replace(){live=false;d.invalidate()}}
}

test('witnessed same-hand activation and later inactive packet qualify defense use without hit claim', async()=>{
  for(const hand of [0,1]){
    const f=fixture(hand)
    assert.deepEqual(f.d.read(),{defense_available:true,defense_active:null})
    f.meta(0)
    assert.equal(f.d.read().defense_active,false)
    await f.perform()
    assert.deepEqual(f.calls,[['dispatch'],['activate',hand===1],['deactivate'],['writer_terminal']])
    assert.equal(f.d.releaseCurrent(f.command),true)
    assert.equal(f.d.used(f.command),true)
    assert.equal(f.d.used({action_id:'other:brace_item'}),null)
    f.replace()
    assert.equal(f.d.releaseCurrent(f.command),false)
  }
})

test('local usingHeldItem and unrelated own/foreign metadata cannot prove a defensive use', async()=>{
  for(const mode of ['optimistic','foreign']){
    const f=fixture(0,mode)
    f.meta(0)
    await f.perform()
    assert.equal(f.d.releaseCurrent(f.command),true)
    assert.equal(f.d.used(f.command),null)
  }
})

test('unconfirmed release and body changes cannot produce release or application evidence', async()=>{
  for(const mode of ['missing_release','death']){
    const f=fixture(0,mode)
    f.meta(0)
    await assert.rejects(f.perform(), /defense_release_unconfirmed|defense_body_changed/)
    assert.equal(f.d.releaseCurrent(f.command),false)
    assert.equal(f.d.used(f.command),null)
    if(mode==='death') assert.equal(f.calls.some(c=>c[0]==='deactivate'),false)
  }
})

test('unknown held state, absent shield, current use and missing independent idle metadata never dispatch', async()=>{
  for(const mode of ['no_metadata','hand_unknown','no_shield','active']){
    const f=fixture()
    if(mode!=='no_metadata') f.meta(mode==='active'?1:0)
    if(mode==='hand_unknown') f.loseHand()
    if(mode==='no_shield'){f.bot.heldItem=null;f.bot.inventory.slots[36]=null}
    await assert.rejects(f.perform(), /defense_unavailable/)
    assert.deepEqual(f.calls,[])
  }
})

test('brace wire requires exact before-correlated action; arbitrary hand/target or unbound effect rejected',()=>{
  const good={type:'effect',action_id:'s:brace_item',effect:BRACE_EFFECT,witness:'s:before'}
  assert.deepEqual(parseCommand(good),good)
  for(const bad of [{...good,witness:'t:before'},{...good,target:'off'},{...good,hand:1},{...good,witness:undefined}]){
    assert.throws(()=>parseCommand(bad))
  }
})

test('locked 1.21.8 entities plugin applies own wire living flags before defense observer',()=>{
  const require=createRequire(import.meta.url)
  assert.equal(require('mineflayer/package.json').version,'4.39.0')
  const bot=new EventEmitter()
  bot.version='1.21.8'
  bot.registry=require('prismarine-registry')(bot.version)
  bot.registry.loadDimensionCodec(bot.registry.loginPacket.dimensionCodec['minecraft:chat_type'])
  bot.supportFeature=bot.registry.supportFeature
  bot._client=new EventEmitter()
  bot.player={uuid:'12345678-1234-4321-abcd-098765432100'}
  bot._client.username='self'
  bot._client.write=()=>assert.fail('observer must not send')
  bot.quickBarSlot=0
  bot.heldItem={name:'shield'}
  bot.inventory={slots:Array(46).fill(null)}
  bot.inventory.slots[36]=bot.heldItem
  require('mineflayer/lib/plugins/entities')(bot)
  let actor=null
  const scope={}
  const defense=nativeDefense(bot,()=>actor?{actor,world:scope,level:'overworld',epoch:1}:null,()=>true)
  bot.emit('inject_allowed')
  bot._client.emit('login',{entityId:1})
  actor={id:1,entity:bot.entity}
  const protocol=require('minecraft-protocol')
  const config={version:bot.version,state:'play'}
  const serializer=protocol.createSerializer({...config,isServer:true})
  const deserializer=protocol.createDeserializer(config)
  const key=bot.registry.entitiesByName.player.metadataKeys.indexOf('living_entity_flags')
  assert.ok(key>=0)
  const send=(id,value)=>{
    const binary=serializer.createPacketBuffer({name:'entity_metadata',params:{
      entityId:id,metadata:[{key,type:'byte',value}]}})
    bot._client.emit('entity_metadata',deserializer.parsePacketBuffer(binary).data.params)
  }
  send(1,0)
  assert.deepEqual(defense.read(),{defense_available:true,defense_active:false})
  send(2,1)
  assert.equal(defense.read().defense_active,false)
  send(1,1)
  assert.equal(defense.read().defense_active,true)
  send(1,0)
  assert.equal(defense.read().defense_active,false)
})
