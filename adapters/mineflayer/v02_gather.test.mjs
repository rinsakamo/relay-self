import { observeCollections } from './v02_collection.mjs'
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'

import { parseArgs, parseCommand } from './protocol.mjs'
import { gatherObserver } from './v02_gather.mjs'

class Point {
  constructor (x, y, z) { Object.assign(this, { x, y, z }) }
  clone () { return new Point(this.x, this.y, this.z) }
  scaled (n) { return new Point(this.x * n, this.y * n, this.z * n) }
  offset (x, y, z) { return new Point(this.x + x, this.y + y, this.z + z) }
  equals (p) { return this.distanceTo(p) === 0 }
  distanceTo (p) { return Math.hypot(this.x - p.x, this.y - p.y, this.z - p.z) }
}

function scene (mode = 'both', item = 'oak_log', blockName='oak_log', terrain = false) {
  const bot = new EventEmitter()
  const at = new Point(0, 2, terrain ? 1 : 2)
  const log = { position: at, name: blockName, stateId: 22 }
  const air = { position: at, name: 'air', stateId: 0 }
  const actor = { id: 2, onGround: true, position: new Point(0.5, 1, 0.5) }
  const drop = { id: 4, name:'item', position: new Point(0.5, 1, 0.8), getDroppedItem: () => ({ name: item }) }
  const birth = { bornAt: 8 }
  let block = log, loaded = true, seen = true, alive = true, epoch = 1
  let digs = 0, stops = 0, finishPending = false
  let resolve, reject
  let duringReadiness = () => {}
  Object.assign(bot, {
    _client: new EventEmitter(), entity: actor, game: { gameMode: 'survival' },
    health: 20, targetDigBlock: null, entities: { 2: actor, 4: drop },
    registry: { blocksByName: { air: { defaultState: 0 }, [blockName]: {} }, itemsByName: {[item]: {}} },
    blockAt: (p) => at.equals(p) ? block : p.equals(at.offset(0,1,0)) ? {name:'air',shapes:[]} : null,
    canDigBlock: () => true, digTime: () => 3000,
    dig: (b, gaze) => {
      assert.equal(gaze, 'ignore')
      assert.equal(b, log)
      digs += 1
      finishPending = true
      bot.targetDigBlock = b
      return new Promise((yes, no) => { resolve = yes; reject = no })
    },
    stopDigging: () => {
      stops += 1
      finishPending = false
      bot.targetDigBlock = null
      reject(new Error('target stop confirmed'))
    }
  })
  // Match pinned 4.39 registration ordering: apply a server packet before observing it.
  bot._client.on('block_change', (p) => {
    if (!p.location.equals(at)) return
    if (p.type === 0) block = air
    if (p.type === 22) block = log
    if (p.type === 23) block = { ...log, stateId: 23 }
    if (p.type === 39) block = { position: at, name: 'stone', stateId: 39 }
  })
  const row = { readiness: { hand: true, nearby: true },
    nearby_entities_coverage: { truncated: false },
    observed_objects: {
      level: 'minecraft:overworld', epoch: 1,
      blocks: terrain ? [] : [{ x: at.x, y: at.y, z: at.z, block: blockName }],
      adjacent_walls: terrain ? [{ x: at.x, y: at.y, z: at.z, block: blockName }] : [],
      drops: [{ entity_id: 4, born_seq: 8, item }]
    } }
  const columns = { has: () => loaded, level: () => 'minecraft:overworld', epoch: () => epoch }
  const gather = gatherObserver(bot, columns, {
    read: () => ({ blocks: seen ? row.observed_objects.blocks : [], adjacentWalls: seen ? row.observed_objects.adjacent_walls : [] })
  }, { handKnown: () => true, serverIncarnation: e => e === drop ? birth : null },
  () => { duringReadiness(); return alive }, mode)
  const collectionFacts=[]
  observeCollections(bot,e=>e===drop?birth:null,()=>alive?{actor,body_spawn:1,
    sequence:10,level:columns.level(),epoch:columns.epoch()}:null,(fact,duplicate)=>{
    if(!duplicate)collectionFacts.push(fact)
    gather.noteCollection(fact,duplicate)
  }, entity=>entity.getDroppedItem()?.name)
  bot.emit('inject_allowed')
  gather.before('native:before', row)
  return {
    bot, at, drop, gather, row, collectionFacts, onReadiness: fn => { duringReadiness = fn }, hide: () => { seen = false },
    leave: () => { alive = false }, unload: () => { loaded = false }, renew: () => { epoch++ },
    done: () => {
      if (!finishPending) return false
      finishPending = false
      block = air
      bot.targetDigBlock = null
      resolve()
      return true
    },
    counters: () => [digs, stops],
    command: { witness: 'native:before', action_id: 'native:dig_block', cell: [at.x, at.y, at.z] },
    collect: (actorId = 2, count = 2) => bot._client.emit('collect', {
      collectorEntityId: actorId, collectedEntityId: 4, pickupItemCount: count
    })
  }
}

test('dig rejects uncorrelated requests and only a server packet can certify removal', async () => {
  const s = scene()
  const witness = { id: 'native:before', stage: 'ready' }
  await assert.rejects(s.gather.dig({ ...s.command, cell: [0, 2, 3] }, witness, false), /visibility/)
  await assert.rejects(s.gather.dig(s.command, witness, true), /unavailable/)
  const dig = s.gather.dig(s.command, witness, false)
  s.done() // Mineflayer's local prediction and completion are not a server result.
  await dig
  assert.equal(s.gather.proof('native:after:0'), null)
  s.bot._client.emit('block_change', { location: s.at.offset(1, 0, 0), type: 0 })
  assert.equal(s.gather.proof('native:after:0'), null)
  s.bot._client.emit('block_change', { location: s.at, type: 0 })
  assert.deepEqual(s.gather.proof('native:after:0').removed, [0, 2, 2])
  await assert.rejects(s.gather.dig(s.command, witness, false), /unavailable/)
  assert.deepEqual(s.counters(), [1, 0])
})

test('batched block update matches only the exact cell and section', async () => {
  const s = scene()
  const dig = s.gather.dig(s.command, { id: 'native:before', stage: 'ready' }, false)
  s.done()
  await dig
  const section = { x: 0, y: 0, z: 0 }
  const offset = (2 << 4) | 2
  const send = (chunkCoordinates, records) => s.bot._client.emit('multi_block_change', { chunkCoordinates, records })
  send({ ...section, z: -1 }, [offset])
  send(section, [offset + 1])
  send(section, [offset, offset])
  assert.equal(s.gather.proof('native:after:0'), null)
  send(section, [offset + 1, offset])
  assert.deepEqual(s.gather.proof('native:after:0').removed, [0, 2, 2])
})

test('exact server replacement retires only the pending owned dig before FINISH', async () => {
  for (const state of [23, 39, null]) {
    const s = scene()
    const dig = s.gather.dig(s.command, { id: 'native:before', stage: 'ready' }, false)
    s.bot._client.emit('block_change', { location: s.at.offset(1, 0, 0), type: 39 })
    s.bot._client.emit('block_change', { location: s.at, type: 22 })
    assert.deepEqual(s.counters(), [1, 0])
    s.bot._client.emit('block_change', { location: s.at, type: state })
    await assert.rejects(dig, /dig_target_changed|stop confirmed/)
    assert.equal(s.done(), false)
    s.bot._client.emit('block_change', { location: s.at, type: 0 })
    assert.equal(s.gather.proof('native:after:0'), null)
    assert.deepEqual(s.counters(), [1, 1])
  }

  const s = scene()
  const dig = s.gather.dig(s.command, { id: 'native:before', stage: 'ready' }, false)
  assert.equal(s.done(), true)
  await dig
  s.bot._client.emit('block_change', { location: s.at, type: 0 })
  assert.deepEqual(s.gather.proof('native:after:0').removed, [0, 2, 2])
  s.bot._client.emit('block_change', { location: s.at, type: 39 })
  assert.equal(s.gather.proof('native:after:1'), null)
  assert.deepEqual(s.counters(), [1, 0])
})

test('an exact pending DIG cancels on column loss without any physics tick', async () => {
  const s = scene()
  const dig = s.gather.dig(s.command, { id: 'native:before', stage: 'ready' }, false)
  s.bot.emit('chunkColumnUnload', new Point(16, 0, 0))
  assert.deepEqual(s.counters(), [1, 0])
  s.unload()
  s.bot.emit('chunkColumnUnload', new Point(0, 0, 0))
  await assert.rejects(dig, /dig_column_unloaded|stop confirmed/)
  assert.equal(s.done(), false)
  assert.deepEqual(s.counters(), [1, 1])
  for (const event of ['physicsTick', 'health', 'game', 'chunkColumnUnload', 'forcedMove']) {
    assert.equal(s.bot.listenerCount(event), 0)
  }
  assert.equal(s.bot._client.listenerCount('start_configuration'), 0)
  assert.equal(s.gather.proof('native:after:0'), null)
})

test('server move, reconfiguration and deteriorating health stop only the active DIG', async () => {
  for (const change of [
    s => s.bot.emit('forcedMove'),
    s => s.bot._client.emit('start_configuration'),
    s => { s.bot.health -= 1; s.bot.emit('health') },
    s => { s.bot.game.gameMode = 'creative'; s.bot.emit('game') }
  ]) {
    const s = scene()
    const dig = s.gather.dig(s.command, { id: 'native:before', stage: 'ready' }, false)
    change(s)
    await assert.rejects(dig, /dig_scope_changed|stop confirmed/)
    assert.equal(s.done(), false)
    s.gather.cancel()
    assert.deepEqual(s.counters(), [1, 1])
  }
})

test('actor loss during the readiness read cannot cancel twice or throw from physics', async () => {
  const s = scene()
  const dig = s.gather.dig(s.command, { id: 'native:before', stage: 'ready' }, false)
  s.onReadiness(() => { s.leave(); s.gather.cancel() })
  assert.doesNotThrow(() => s.bot.emit('physicsTick'))
  await assert.rejects(dig, /dig_body_unavailable|stop confirmed/)
  assert.deepEqual(s.counters(), [1, 1])
  assert.equal(s.bot.listenerCount('physicsTick'), 0)
})

test('failed STOP retires the native child and cannot write a second STOP', async () => {
  const s = scene()
  let attempts = 0, quits = 0
  s.bot.stopDigging = () => { attempts++; throw new Error('lost pipe') }
  s.bot.quit = () => { quits++ }
  const dig = s.gather.dig(s.command, { id: 'native:before', stage: 'ready' }, false)
  s.bot._client.emit('block_change', { location: s.at, type: 39 })
  await assert.rejects(dig, /dig_target_changed/)
  s.gather.cancel()
  assert.deepEqual([attempts, quits], [1, 1])
  assert.equal(s.bot.listenerCount('chunkColumnUnload'), 0)
  assert.equal(s.bot._client.listenerCount('start_configuration'), 0)
  assert.equal(s.gather.proof('native:after:0'), null)
})

test('scope change explicitly stops the issued dig once and retires its proof', async () => {
  const s = scene()
  const dig = s.gather.dig(s.command, { id: 'native:before', stage: 'ready' }, false)
  s.renew()
  s.bot.emit('physicsTick')
  await assert.rejects(dig, /scope_changed|stop confirmed/)
  s.gather.cancel()
  s.bot._client.emit('block_change', { location: s.at, type: 0 })
  assert.equal(s.gather.proof('native:after:0'), null)
  assert.deepEqual(s.counters(), [1, 1])
})

test('cancel is stop-only for the exact admitted dig, including not-yet-dispatched', async () => {
  const waiting = scene()
  waiting.gather.cancelRequest(waiting.command)
  await assert.rejects(waiting.gather.dig(waiting.command, { id: 'native:before', stage: 'ready' }, false),
    /unavailable/)
  assert.deepEqual(waiting.counters(), [0, 0])
  const s = scene()
  const dig = s.gather.dig(s.command, { id: 'native:before', stage: 'ready' }, false)
  s.gather.cancelRequest({ ...s.command, action_id: 'foreign:dig_block' })
  assert.deepEqual(s.counters(), [1, 0])
  s.gather.cancelRequest(s.command)
  s.gather.cancelRequest(s.command)
  await assert.rejects(dig, /dig_canceled|stop confirmed/)
  assert.deepEqual(s.counters(), [1, 1])
})

test('vanilla pickup report requires exact actor, current incarnation and matching probe', () => {
  const s = scene('acquire')
  s.collect(7)
  assert.equal(s.gather.proof('native:after:0'), null)
  s.bot.entities[4] = { ...s.drop }
  s.collect()
  assert.equal(s.gather.proof('native:after:0'), null)
  s.bot.entities[4] = s.drop
  s.collect(2, 0)
  assert.equal(s.gather.proof('native:after:0'), null)
  s.collect()
  assert.equal(s.gather.proof('foreign:after:0'), null)
  assert.deepEqual(s.gather.proof('native:after:0').collected, [
    { entity_id: 4, born_seq: 8, count: 2 }
  ])
  s.collect()
  assert.equal(s.gather.proof('native:after:1'), null)
  assert.deepEqual(s.counters(), [0, 0])
})

test('opt-in and exact bounded dig format', () => {
  assert.throws(() => parseArgs(['--gather', 'both', '--version', '1.21.8']), /dedicated/)
  assert.throws(() => parseArgs(['--gather', 'both', '--port', '25579', '--version', '1.21.8',
    '--life-view', 'paper_home_return_v1']), /return view/)
  assert.equal(parseArgs(['--gather', 'both', '--port', '25579', '--version', '1.21.8']).gather, 'both')
  const base = { type: 'effect', effect: 'dig_block', action_id: 'r:dig_block', cell: [0, 1, 2] }
  assert.throws(() => parseCommand(base), /fields/)
  assert.throws(() => parseCommand({ ...base, cell: [0, 3000, 0], witness: 'r:before' }), /cell/)
  assert.deepEqual(parseCommand({ ...base, witness: 'r:before' }).cell, [0, 1, 2])
  assert.throws(() => parseCommand({ ...base, type: 'cancel_dig', witness: 'r:before' }), /fields/)
  assert.equal(parseCommand({ type: 'cancel_dig', action_id: 'r:dig_block', witness: 'r:before' }).type, 'cancel_dig')
})

test('observed food pickup witnesses only own exact drop incarnation', () => {
  const s = scene('both', 'porkchop')
  s.collect(12)
  assert.equal(s.gather.proof('native:after:0'), null)
  s.collect(2, 1)
  assert.deepEqual(s.gather.proof('native:after:0').collected, [
    {entity_id:4,born_seq:8,count:1}
  ])
  const mismatched = scene('both', 'porkchop')
  mismatched.drop.getDroppedItem = () => ({name:'oak_log'})
  mismatched.collect(2,1)
  assert.equal(mismatched.gather.proof('native:after:0'), null)
})

test('dig rejects stale binding before marking, but marked API rejection is ambiguous',async()=>{
 const s=scene();let marked=0
 const witness={id:'native:before',stage:'ready'}
 await assert.rejects(s.gather.dig({...s.command,cell:[0,2,3]},witness,false,()=>marked++))
 assert.equal(marked,0)
 s.bot.dig=async()=>{throw Error('injected failure after entering game API')}
 await assert.rejects(s.gather.dig(s.command,witness,false,()=>marked++))
 assert.equal(marked,1)
})


test('actual seed plant can be dug without promising a seed drop; observed hoe collection remains exact',async()=>{
 const s=scene('both','wheat_seeds','short_grass')
 const dig=s.gather.dig(s.command,{id:'native:before',stage:'ready'},false)
 s.done();await dig
 s.bot._client.emit('block_change',{location:s.at,type:0})
 assert.deepEqual(s.gather.proof('native:after:0').removed,[0,2,2]);assert.deepEqual(s.gather.proof('native:after:0').collected,[])
 const x=scene('acquire','iron_hoe');x.collect(99,1);assert.equal(x.gather.proof('native:after:0'),null)
 x.collect(2,1);assert.equal(x.gather.proof('native:after:0').collected[0].count,1)
})


test('adjacent observed soil wall uses ordinary DIG and exact server removal, never support/unknown upper',async()=>{
  const s=scene('both','oak_log','dirt',true)
  const result=s.gather.dig(s.command,{id:'native:before',stage:'ready'},false)
  s.done();await result
  assert.equal(s.gather.proof('native:after:0'),null)
  s.bot._client.emit('block_change',{location:s.at,type:0})
  assert.deepEqual(s.gather.proof('native:after:0').removed,[0,2,1])
  for(const cause of ['unknownUpper','fallingUpper','support','notAdjacent']) {
    const f=scene('both','oak_log','dirt',true), old=f.bot.blockAt
    if(cause==='unknownUpper'||cause==='fallingUpper') f.bot.blockAt=p=>p.equals(f.at.offset(0,1,0))?(cause==='unknownUpper'?null:{name:'sand'}):old(p)
    if(cause==='support') f.bot.entity.position=new Point(.5,3,1.5)
    if(cause==='notAdjacent') f.bot.entity.position=new Point(.5,1,-.5)
    await assert.rejects(f.gather.dig(f.command,{id:'native:before',stage:'ready'},false),/visibility/)
    assert.deepEqual(f.counters(),[0,0])
  }
})

test('registry-derived nearby stone wall uses exact DIG; cobblestone pickup is independently observed', async()=>{
  const s=scene('both','cobblestone','stone',true)
  const result=s.gather.dig(s.command,{id:'native:before',stage:'ready'},false)
  s.done();await result
  s.bot._client.emit('block_change',{location:s.at,type:0})
  assert.deepEqual(s.gather.proof('native:after:0').removed,[0,2,1])
  // A removed block does not prove a drop or acquisition.
  assert.deepEqual(s.gather.proof('native:after:0').collected,[])
  s.collect(2,1)
  assert.deepEqual(s.gather.proof('native:after:0').collected,[{entity_id:4,born_seq:8,count:1}])
})

test('DIG joined writer retires independently of authoritative removal, never on unjoined failure', async()=>{
  const s=scene();let sent=0,released=0
  const task=s.gather.dig(s.command,{id:'native:before',stage:'ready'},false,
    ()=>sent++,()=>released++)
  assert.deepEqual([sent,released],[1,0])
  s.done();await task
  assert.equal(released,1)
  assert.equal(s.gather.proof('native:after:0'),null)
  s.bot._client.emit('block_change',{location:s.at,type:0})
  assert.deepEqual(s.gather.proof('native:after:4').removed,[0,2,2])
  assert.equal(released,1)

  for (const mode of ['abort','rejected','wrong-body','failed-stop']) {
    const f=scene();let marker=0
    if(mode==='rejected')f.bot.dig=async()=>{throw Error('API rejected')}
    if(mode==='failed-stop') {
      f.bot.stopDigging=()=>{throw Error('still pending')}
      f.bot.quit=()=>{}
    }
    const run=f.gather.dig(f.command,{id:'native:before',stage:'ready'},false,()=>{},()=>marker++)
    if(mode==='wrong-body'){f.renew();f.done()}
    else if(mode!=='rejected')f.gather.cancelRequest(f.command)
    await assert.rejects(run)
    assert.equal(marker,0,mode)
  }
})


test('pinned Mineflayer DIG FINISH and local prediction join without certifying block removal',async()=>{
  const s=scene()
  const require=createRequire(import.meta.url)
  assert.equal(require('mineflayer/package.json').version,'4.39.0')
  require('mineflayer/lib/plugins/digging')(s.bot)
  const writes=[]
  s.bot._client.write=(name,row)=>writes.push([name,row.status])
  s.bot.swingArm=()=>{}
  s.bot.digTime=()=>10
  s.bot.canDigBlock=()=>true
  const base=s.bot.blockAt,air={position:s.at,name:'air',stateId:0,type:0}
  s.bot._updateBlockState=(at,state)=>{
    assert.equal(state,0)
    const old=base(at)
    s.bot.blockAt=p=>p.equals(at)?air:base(p)
    s.bot.emit(`blockUpdate:${at}`,old,air)
  }
  let released=0
  await s.gather.dig(s.command,{id:'native:before',stage:'ready'},false,()=>{},()=>released++)
  assert.equal(released,1)
  assert.deepEqual(writes,[['block_dig',0],['block_dig',2]])
  assert.equal(s.bot.targetDigBlock,null)
  assert.equal(s.bot.targetDigFace,null)
  assert.equal(s.gather.proof('native:after:0'),null)
  s.bot._client.emit('block_change',{location:s.at,type:0})
  assert.deepEqual(s.gather.proof('native:after:4').removed,[0,2,2])
})

// Run the actual pinned plugin: this exercises its per-dig STOP closure,
// exact listener, FINISH/swing timers and task cancellation, not a mocked
// promise that simply resolves when told to stop.
function pinnedScene(waitTime=30) {
  const s=scene(), require=createRequire(import.meta.url)
  assert.equal(require('mineflayer/package.json').version,'4.39.0')
  require('mineflayer/lib/plugins/digging')(s.bot)
  const writes=[], swings=[]
  s.bot._client.write=(name,row)=>writes.push([name,row.status])
  s.bot.swingArm=()=>swings.push(true)
  s.bot.digTime=()=>waitTime
  s.bot.canDigBlock=()=>true
  const base=s.bot.blockAt,air={position:s.at,name:'air',stateId:0,type:0}
  s.bot._updateBlockState=(at,state)=>{
    assert.equal(state,0)
    const old=base(at)
    s.bot.blockAt=p=>p.equals(at)?air:base(p)
    s.bot.emit(`blockUpdate:${at}`,old,air)
  }
  return {...s,writes,swings}
}

test('pinned DIG own STOP and joined rejection release the writer, not the effect',async()=>{
  const cases=[
    ['dig_target_changed',s=>s.bot._client.emit('block_change',{location:s.at,type:39})],
    ['dig_scope_changed',s=>{s.bot.health--;s.bot.emit('health')}],
    ['dig_scope_changed',s=>{s.bot.entity.position=s.bot.entity.position.offset(.09,0,0);s.bot.emit('physicsTick')}],
    ['dig_scope_changed',s=>s.bot.emit('forcedMove')],
    ['dig_column_unloaded',s=>{s.unload();s.bot.emit('chunkColumnUnload',new Point(0,0,0))}],
    ['dig_canceled',s=>s.gather.cancelRequest(s.command)],
  ]
  const scenes=[]
  for (const [reason,abort] of cases) {
    const s=pinnedScene(); scenes.push(s); let dispatched=0,released=0
    const task=s.gather.dig(s.command,{id:'native:before',stage:'ready'},false,()=>dispatched++,()=>released++)
    const stop=s.bot.stopDigging
    assert.equal(s.bot.listenerCount(`blockUpdate:${s.at}`),1)
    assert.deepEqual([dispatched,released],[1,0])
    abort(s)
    assert.equal(released,0,'STOP must not certify before joining its task')
    await assert.rejects(task,new RegExp(reason))
    assert.equal(released,1,reason)
    assert.equal(s.bot.targetDigBlock,null)
    assert.equal(s.bot.targetDigFace,null)
    assert.notEqual(s.bot.stopDigging,stop)
    assert.equal(s.bot.listenerCount(`blockUpdate:${s.at}`),0)
    assert.deepEqual(s.writes,[['block_dig',0],['block_dig',1]])
    s.gather.cancelRequest(s.command) // duplicate; never another STOP
    s.bot._client.emit('block_change',{location:s.at,type:0})
    assert.equal(s.gather.proof('native:after:0'),null)
  }
  // Beyond both stock FINISH and swing interval. No delayed write/animation
  // from an original writer can survive its admitted terminal proof.
  await new Promise(resolve=>setTimeout(resolve,380))
  for(const s of scenes) {
    assert.deepEqual(s.writes,[['block_dig',0],['block_dig',1]])
    assert.equal(s.swings.length,1)
  }
})

test('pinned DIG changed actor/epoch/witness STOP does not confer new-scope authority',async()=>{
  for(const mutation of ['actor','epoch','witness','configuration']) {
    const s=pinnedScene();let released=0
    const task=s.gather.dig(s.command,{id:'native:before',stage:'ready'},false,()=>{},()=>released++)
    if(mutation==='actor')s.bot.entity={...s.bot.entity}
    if(mutation==='epoch')s.renew()
    if(mutation==='configuration')s.bot._client.state='configuration'
    if(mutation==='witness')s.gather.before('newer:before',s.row)
    s.gather.cancel()
    await assert.rejects(task,/dig_body_unavailable/)
    assert.deepEqual(s.writes,[['block_dig',0],['block_dig',1]])
    assert.equal(released,0,mutation)
  }
})

test('pinned DIG externally stopped or unexpectedly rejected writer is not an owned cancellation proof',async()=>{
  for(const mode of ['foreign-stop','unexpected-rejection']) {
    const s=pinnedScene();let released=0
    if(mode==='unexpected-rejection') {
      const dig=s.bot.dig
      s.bot.dig=(...args)=>dig(...args).catch(()=>{throw new Error('unexpected')})
    }
    const task=s.gather.dig(s.command,{id:'native:before',stage:'ready'},false,()=>{},()=>released++)
    if(mode==='foreign-stop')s.bot.stopDigging()
    else s.gather.cancelRequest(s.command)
    await assert.rejects(task)
    assert.deepEqual(s.writes,[['block_dig',0],['block_dig',1]])
    assert.equal(released,0,mode)
  }
})

test('pinned DIG failed STOP and late original writer cannot manufacture terminal authority',async()=>{
  for(const mode of ['failed-stop','late-writer']) {
    const s=pinnedScene();let released=0,quits=0,attempts=0,unblock
    s.bot.quit=()=>quits++
    if(mode==='failed-stop') {
      const write=s.bot._client.write
      s.bot._client.write=(name,row)=>{
        if(row.status===1){attempts++;throw Error('lost transport')}
        write(name,row)
      }
    } else {
      const dig=s.bot.dig, gate=new Promise(resolve=>{unblock=resolve})
      s.bot.dig=(...args)=>dig(...args).catch(async error=>{await gate;throw error})
    }
    const task=s.gather.dig(s.command,{id:'native:before',stage:'ready'},false,()=>{},()=>released++)
    s.gather.cancelRequest(s.command)
    await assert.rejects(task,/dig_canceled/)
    assert.equal(released,0,mode)
    if(mode==='failed-stop') {
      assert.deepEqual([attempts,quits],[1,1])
      assert.deepEqual(s.writes,[['block_dig',0]])
      assert.equal(s.bot.listenerCount(`blockUpdate:${s.at}`),0)
      // The actual failed packet never reset the target; no fake release.
      assert.notEqual(s.bot.targetDigBlock,null)
    } else {
      assert.deepEqual(s.writes,[['block_dig',0],['block_dig',1]])
      unblock()
      await new Promise(resolve=>setImmediate(resolve))
      assert.equal(released,0,'late completion cannot mark old request')
    }
  }
})

test('pinned DIG changed transport or replaced STOP closure is not touched',async()=>{
  for (const mode of ['transport','closure']) {
    const s=pinnedScene(1000);let released=0,foreignWrites=0,quits=0
    s.bot.quit=()=>quits++
    const task=s.gather.dig(s.command,{id:'native:before',stage:'ready'},false,()=>{},()=>released++)
    const originalClient=s.bot._client, originalStop=s.bot.stopDigging
    if(mode==='transport') {
      s.bot._client=new EventEmitter()
      s.bot._client.write=()=>foreignWrites++
    } else s.bot.stopDigging=()=>foreignWrites++
    try {
      s.gather.cancelRequest(s.command)
      await assert.rejects(task,/dig_canceled/)
      assert.equal(released,0)
      assert.equal(foreignWrites,0)
      assert.deepEqual(s.writes,[['block_dig',0]])
      assert.equal(quits,mode==='transport'?1:0)
    } finally {
      // Fixture-only teardown: restore the original owner and join its
      // pending stock task before timers fire. Production never swaps clients.
      s.bot._client=originalClient
      s.bot.stopDigging=originalStop
      if(s.bot.targetDigBlock)originalStop()
    }
  }
})

test('unlisted actual registry items share the independent pickup witness', () => {
  for (const item of ['wooden_pickaxe', 'iron_sword', 'iron_ingot', 'coal', 'torch']) {
    const s = scene('acquire', item)
    s.collect(99, 1)
    assert.equal(s.gather.proof('native:after:0'), null)
    s.collect(2, 1)
    assert.equal(s.gather.proof('native:after:0').collected[0].count, 1)
    const invalid = scene('acquire', item)
    delete invalid.bot.registry.itemsByName[item]
    invalid.gather.before('native:before', invalid.row)
    invalid.collect(2, 1)
    assert.equal(invalid.gather.proof('native:after:0'), null)
  }
})

test('unlisted visible ore removal still requires loaded stable upper cell and exact server proof', async () => {
  const s = scene('both', 'iron_ingot', 'iron_ore')
  const dig = s.gather.dig(s.command,{id:'native:before', stage:'ready'},false)
  s.done()
  await dig
  assert.equal(s.gather.proof('native:after:0'), null)
  s.bot._client.emit('block_change', {location: s.at, type: 0})
  assert.deepEqual(s.gather.proof('native:after:0').removed, [0, 2, 2])
  const invalid = scene('both', 'iron_ingot', 'iron_ore')
  const oldRead = invalid.bot.blockAt
  invalid.bot.blockAt = p => p.equals(invalid.at.offset(0,1,0)) ? {name: 'red_sand'} : oldRead(p)
  await assert.rejects(invalid.gather.dig(invalid.command, {id:'native:before', stage:'ready'},false), /visibility/)
  assert.deepEqual(invalid.counters(), [0, 0])
})

test('ordinary observed stone beyond the adjacent wall survey shares the generic DIG boundary', async () => {
  const s = scene('both', 'cobblestone', 'stone')
  const dig = s.gather.dig(s.command, {id: 'native:before', stage: 'ready'}, false)
  s.done()
  await dig
  assert.equal(s.gather.proof('native:after:0'), null)
  s.bot._client.emit('block_change', {location: s.at, type: 0})
  assert.deepEqual(s.gather.proof('native:after:0').removed, [0, 2, 2])
})

test('collection during unrelated DIG is passive and not a block-removal result',()=>{
  const s=scene('dig')
  s.collect()
  assert.equal(s.collectionFacts.length,1)
  assert.equal(s.gather.proof('native:after:0'),null)
  s.collect()
  assert.equal(s.collectionFacts.length,1)
})

test('positive physical DIG qualification admits ordinary plant and rejects changed tool at boundary', async () => {
  const s = scene('both','oak_log','short_grass')
  const { digQualification } = await import('./v02_gather.mjs')
  const columns = { has: () => true }
  const positive = digQualification(s.bot, columns, s.at, 'short_grass')
  assert.deepEqual(positive.signature, [22,-1,3000])
  s.bot.canDigBlock = () => false
  assert.equal(digQualification(s.bot, columns, s.at, 'short_grass'), null)
  s.bot.canDigBlock = () => true
  s.bot.digTime = () => 7000
  assert.equal(digQualification(s.bot, columns, s.at, 'short_grass'), null)
  s.bot.digTime = () => 1000
  s.bot.heldItem = {type:77}
  assert.deepEqual(digQualification(s.bot, columns, s.at, 'short_grass').signature, [22,77,1000])
})
