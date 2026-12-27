// Locked Mineflayer registry; no network or game.
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'
import { parseArgs, parseCommand, snapshotFromBot } from './protocol.mjs'
import { admitWitnessedEffect, captureProbeWitness, queueBridgeCommands } from './bridge_hooks.mjs'
import { LOOK_EFFECT, nativeLook } from './v02_look.mjs'

const local = createRequire(import.meta.url)
const require = createRequire(local.resolve('mineflayer/package.json'))
const { Vec3 } = require('vec3')
const args = ['--port', '25579', '--version', '1.21.8', '--look', 'observed']
const command = { type: 'effect', action_id: 'r:look_at_observed', effect: LOOK_EFFECT, witness: 'r:before' }

function fixture (focusTerrain, directional=false) {
  const bot = new EventEmitter()
  let epoch = 1
  let reads = 0
  const notLoaded = new Set(), blocked = new Set(), localCells = new Map(), missingHead = new Set()
  const births = new WeakMap()
  Object.assign(bot, {
    _client: { state: 'play', write: assert.fail },
    registry: require('prismarine-registry')('1.21.8'),
    entity: { id: 1, uuid: 'fixture', type: 'player', position: new Vec3(0.5, 64, 0.5),
      velocity: new Vec3(0, 0, 0), eyeHeight: 1.62, yaw: 0, pitch: 0, onGround: true, isInWater: false, isInLava: false },
    game: { gameMode: 'survival' },
    health: 20, food: 20, foodSaturation: 1, inventory: { items: () => [] },
    time: { timeOfDay: 200, day: 0, isDay: true },
    getControlState: () => false,
    blockAt (p) {
      reads++
      const position = p.floored()
      const solid = blocked.has(position.z)
      const local = localCells.get(position.y)
      if (local === null) return null
      if (local !== undefined) return {position, stateId:1, name:local.name, shapes:local.shapes??[],
        getProperties:()=>({level:local.level})}
      return { position, name: solid ? 'stone' : 'air', shapes: solid ? [[0, 0, 0, 1, 1, 1]] : [], stateId:0 }
    },
    look: assert.fail, setControlState: assert.fail, clearControlStates: assert.fail
  })
  bot.entities = { 1: bot.entity }
  const columns = {
    level: () => 'minecraft:overworld',
    epoch: () => epoch,
    has: p => !notLoaded.has(p.z) && !missingHead.has(p.y)
  }
  const look = nativeLook(bot, columns, e => births.get(e), focusTerrain, directional)
  const receive = (id, d, a, opts = {}) => {
    const sheep = bot.registry.entitiesByName.sheep, rad = a * Math.PI / 180
    const entity = {
      id, uuid: 'c' + id, type: sheep.type, entityType: sheep.id, name: sheep.name,
      height: sheep.height, isValid: true, position: bot.entity.position.offset(
        Math.sin(rad) * d, opts.dy ?? 0, -Math.cos(rad) * d
      )
    }
    bot.entities[id] = entity
    if (!opts.unsent) births.set(entity, { bornAt: opts.born ?? 2 })
    return entity
  }
  const witness = () => ({
    ...captureProbeWitness(bot, command.witness, { inventory: [], food: 20 }),
    look: look.capture()
  })
  const send = w => { admitWitnessedEffect(bot, w, command); look.arm(w, () => true) }
  return { bot, look, receive, witness, send, reads: () => reads,
    bump: () => { epoch++ }, hide: z => notLoaded.add(z), block: z => blocked.add(z),
    cell: (y, row) => localCells.set(y,row), hideY: y=>missingHead.add(y) }
}

function ids (view) { return view.sample.entities.map(x => x.id) }

test('LOOK protocol is still opt-in, one witness, and accepts no coordinates or raw directions', () => {
  assert.equal(parseArgs(args).look, true)
  for (const options of [args.slice(2), [...args, '--host', '192.0.2.7'],
    [...args, '--life-view', 'paper_home_return_v1']]) assert.throws(() => parseArgs(options))
  assert.deepEqual(parseCommand(command, undefined, undefined, { look: true }), command)
  assert.throws(() => parseCommand(command))
  for (const fields of [{ yaw: 1 }, { cell: [0, 64, 0] }, { action_id: 'old:look_at_observed' }]) {
    assert.throws(() => parseCommand({ ...command, ...fields }, undefined, undefined, { look: true }))
  }
  const legacy = { type: 'effect', action_id: 'legacy', effect: 'look', yaw: 0, pitch: 0 }
  assert.deepEqual(parseCommand(legacy), legacy)
  assert.throws(() => parseCommand(legacy, undefined, undefined, { look: true }))
})

test('LOOK samples the current 60-degree/40-block cone once without moving or changing normal 16/16', () => {
  const { bot, look, receive, witness, send, reads } = fixture()
  receive(2, 16, 0) // Normal 16 inclusive.
  receive(3, 17, 0)
  receive(4, 40, 30)
  receive(5, 40, -30)
  receive(6, 40.001, 0)
  receive(7, 30, 30.01)
  receive(8, 28, 180)
  receive(9, 18, 0, { unsent: true })
  receive(10, 19, 0, { born: 520 })
  receive(11, 21, 0).isValid = false
  receive(12, 40, 0, { dy: 3 }) // 3D distance, not horizontal only.
  const same = receive(13, 23, 0)
  bot.entities[118] = same // Registry-key alias is not a second current entity.
  receive(14, 24, -5).name = 'not_the_registry_kind'
  const usual = () => snapshotFromBot(bot, undefined, { handKnown: () => true, currentEntity: () => true })
  const before = usual()
  assert.deepEqual(before.nearby_entities.map(x => x.id), [2])
  assert.equal(before.nearby_entities_coverage.max_distance, 16)
  assert.equal(before.nearby_entities_coverage.max_entities, 16)
  assert.deepEqual(look.view(), { level: 'minecraft:overworld', epoch: 1, yaw: 0 })
  assert.equal(reads(), 0)
  const mark = witness()
  send(mark)
  assert.equal(reads(), 0, 'ACK side does not read the world')
  assert.throws(() => admitWitnessedEffect(bot, mark, command), /used_body_witness/)
  assert.deepEqual(ids(look.read('r:after:0', 25, true)), [3, 13, 4, 5])
  assert.deepEqual(usual(), before)
  assert.equal(bot.entity.pitch, 0)
  assert.equal(bot.entity.yaw, 0)
  assert.ok(bot.entity.position.equals(mark.look.position))
  const total = reads()
  assert.equal(look.read('r:after:0', 26, true).sample, undefined)
  assert.equal(reads(), total)
})

test('received entities survive walls and unloaded remote ray cells, but not stale identity', () => {
  for (const scenario of ['empty', 'blocked', 'unloaded', 'stale replacement']) {
    const f = fixture()
    if (scenario !== 'empty') {
      const entity = f.receive(5, 32, 0)
      if (scenario === 'blocked') f.block(-21)
      if (scenario === 'unloaded') f.hide(-21)
      if (scenario === 'stale replacement') f.bot.entities[5] = { ...entity, uuid: 'unseen' }
    }
    f.send(f.witness())
    const view = f.look.read('r:after:0', 25, true)
    assert.deepEqual(ids(view), ['blocked', 'unloaded'].includes(scenario) ? [5] : [], scenario)
    assert.equal(f.reads(), 0)
    assert.ok(!Object.hasOwn(view.sample, 'complete') && !Object.hasOwn(view.sample, 'absent'))
  }
})

test('foreign probe consumes pending state, and body movement, correction, or world change fences it', () => {
  for (const mode of ['foreign', 'position', 'heading', 'same-position correction', 'epoch', 'expiry']) {
    const f = fixture()
    f.receive(3, 23, 0)
    const before = f.witness()
    f.send(before)
    if (mode === 'position') f.bot.entity.position.x += 0.001
    if (mode === 'heading') f.bot.entity.yaw += 0.01
    if (mode === 'same-position correction') f.bot.emit('forcedMove')
    if (mode === 'epoch') f.bump()
    if (mode === 'expiry') f.look.clear()
    const view = f.look.read(mode === 'foreign' ? 'q:after:0' : 'r:after:0', 30, true)
    assert.equal(view?.sample, undefined, mode)
    assert.equal(f.look.read('r:after:0', 31, true)?.sample, undefined)
    assert.equal(f.reads(), 0)
  }
})

test('pre-arm correction retires the existing witness even if exact numeric pose is restored', () => {
  const f = fixture()
  const prior = f.witness()
  f.bot.emit('forcedMove')
  assert.throws(() => f.send(prior), /stale_look/)
  assert.equal(f.reads(), 0)
  const next = f.witness()
  f.send(next)
  assert.deepEqual(ids(f.look.read('r:after:0', 31, true)), [])
})

test('at most 16 distinct nearest entities are emitted without terrain reads', () => {
  const f = fixture()
  for (let i = 0; i < 27; i++) f.receive(2 + i, 17 + i * .25, 0)
  f.send(f.witness())
  assert.deepEqual(ids(f.look.read('r:after:0', 66, true)), Array.from({ length: 16 }, (_, i) => i + 2))
  assert.equal(f.reads(), 0)
})

test('validated shutdown prevents dispatch of a queued LOOK and any world read', async () => {
  const f = fixture()
  const w = f.witness()
  let closed = false
  let invoked = 0
  const input = queueBridgeCommands(
    line => parseCommand(JSON.parse(line), undefined, undefined, { look: true }),
    () => { invoked++; f.look.arm(w, () => !closed) },
    () => !closed, () => { closed = true; f.look.clear() }, assert.fail
  )
  input(JSON.stringify(command))
  input('{"type":"shutdown"}')
  await new Promise(queueMicrotask)
  assert.equal(invoked, 0)
  assert.equal(f.reads(), 0)
})

test('only the matched one-shot sample carries the existing foreground terrain observation', () => {
  const f = fixture()
  f.receive(2, 25, 10).height = undefined
  const front = { block: 'minecraft:stone', x: 0, y: 64, z: -2, distance: 2 }
  f.send(f.witness())
  assert.equal(f.look.view().front_surface, undefined)
  const result = f.look.read('r:after:0', 25, true, front)
  assert.deepEqual(ids(result), [2])
  assert.deepEqual(result.sample.front_surface, front)
  assert.equal(f.look.read('r:after:0', 26, true, front).sample, undefined)
  assert.equal(f.reads(), 0)
})

test('terrain profile runs lazily exactly once only after the matched live LOOK witness', () => {
  let calls = 0
  const terrain = [{ kind: 'chest', x: 0, y: 64, z: -9, block: 'chest' }]
  const f = fixture(mark => {
    calls++
    assert.equal(mark.level, 'minecraft:overworld')
    return terrain
  })
  f.look.view()
  assert.equal(f.look.read('r:after:0', 12, true).sample, undefined)
  f.send(f.witness())
  assert.equal(f.look.read('different:after:0', 12, true).sample, undefined)
  assert.equal(f.look.read('r:after:0', 12, true).sample, undefined)
  f.send(f.witness())
  f.bump()
  assert.equal(f.look.read('r:after:0', 12, true).sample, undefined)
  assert.equal(calls, 0)
  f.receive(2, 30, 0)
  f.block(-3)
  f.send(f.witness())
  const view = f.look.read('r:after:0', 12, true)
  assert.deepEqual(ids(view), [2])
  assert.deepEqual(view.sample.terrain, terrain)
  assert.equal(f.look.read('r:after:0', 12, true).sample, undefined)
  assert.equal(calls, 1)
})

test('only a valid LOOK arm consumes the readback dispatch latch',()=>{
 const f=fixture();let marked=0
 assert.throws(()=>f.look.arm(null,()=>true,()=>marked++),/stale_look/)
 assert.equal(marked,0)
 const w=f.witness()
 f.look.arm(w,()=>true,()=>marked++)
 assert.equal(marked,1)
})


test('bounded relative LOOK samples separate cones without turning the actor',()=>{
  const terrainYaw=[]
  const f=fixture(mark=>{terrainYaw.push(mark.yaw);return []},true)
  for(const [id,angle] of [[2,0],[3,-90],[4,90],[5,180]]) f.receive(id,23,angle)
  assert.equal(f.look.view().directional,true)
  for(const [direction,id] of [['forward',2],['left',3],['right',4],['back',5]]){
    const fields=direction==='forward'?{}:{direction}
    assert.deepEqual(parseCommand({...command,...fields},undefined,undefined,{look:true}),{...command,...fields})
    f.look.arm(f.witness(),()=>true,undefined,direction)
    const sample=f.look.read('r:after:0',25,true,{block:'stone',x:0,y:64,z:-2,distance:2})
    assert.deepEqual(ids(sample),[id])
    assert.equal(sample.sample.direction??'forward',direction)
    assert.equal(sample.yaw,0)
    assert.equal(!!sample.sample.front_surface,direction==='forward')
    assert.equal(f.bot.entity.yaw,0)
  }
  assert.deepEqual(terrainYaw,[0,Math.PI/2,-Math.PI/2,Math.PI])
  assert.throws(()=>parseCommand({...command,direction:'diagonal'},undefined,undefined,{look:true}))
  const legacy=fixture();assert.throws(()=>legacy.look.arm(legacy.witness(),()=>true,undefined,'left'))
})


function wet(f, submerged, ground=false) {
  Object.assign(f.bot.entity,{isInWater:true,onGround:ground})
  f.cell(64,{name:'water',level:0})
  f.cell(65,submerged?{name:'water',level:0}:{name:'air'})
  return f
}

test('grounded surface water and actually stationary submerged LOOK require no land movement grant', () => {
  for (const [submerged,ground] of [[false,true],[false,false],[true,false],[true,true]]) {
    const f=wet(fixture(undefined,true),submerged,ground)
    if(ground)f.bot.entity.velocity.y=-.0784 // existing grounded gravity residual, no displacement
    f.receive(2,23,0)
    f.receive(3,23,-90)
    const pose=f.bot.entity.position.clone(), yaw=f.bot.entity.yaw
    assert.equal(f.look.view().directional,true)
    f.look.arm(f.witness(),()=>true,undefined,'left')
    const result=f.look.read('r:after:0',25,true)
    assert.deepEqual(ids(result),[3])
    assert.equal(result.sample.direction,'left')
    assert.ok(f.bot.entity.position.equals(pose))
    assert.equal(f.bot.entity.yaw,yaw)
    assert.equal(f.look.read('r:after:0',26,true).sample,undefined)
  }
})

test('aquatic LOOK excludes unknown/current/flowing medium, actual drift, and stale exact witness',()=>{
  for(const mode of ['unknown-water','unknown-lava','unknown-foot','unknown-head','unloaded-head','flow-foot','flow-head','lava','waterlogged','falling','rising','horizontal','active-control','flying']){
    const f=wet(fixture(),true)
    const e=f.bot.entity
    if(mode==='unknown-water')e.isInWater=undefined
    if(mode==='unknown-lava')e.isInLava=undefined
    if(mode==='unknown-foot')f.cell(64,null)
    if(mode==='unknown-head')f.cell(65,null)
    if(mode==='unloaded-head')f.hideY(65)
    if(mode==='flow-foot')f.cell(64,{name:'water',level:1})
    if(mode==='flow-head')f.cell(65,{name:'water',level:7})
    if(mode==='lava')e.isInLava=true
    if(mode==='waterlogged')f.cell(65,{name:'oak_fence',shapes:[[0,0,0,1,1,1]]})
    if(mode==='falling')e.velocity.y=-.001
    if(mode==='rising')e.velocity.y=.001
    if(mode==='horizontal')e.velocity.x=.001
    if(mode==='active-control')f.bot.getControlState=c=>c==='forward'
    if(mode==='flying'){e.isInWater=false;e.onGround=false}
    assert.equal(f.look.view(),null,mode)
    assert.throws(()=>f.look.arm(f.witness(),()=>true),/stale_look/,mode)
  }
  for(const mode of ['drift','medium-change','forced','epoch','actor','readback-denied']){
    const f=wet(fixture(),true)
    f.look.arm(f.witness(),()=>true)
    if(mode==='drift')f.bot.entity.position.y+=.001
    if(mode==='medium-change')f.cell(65,{name:'air'})
    if(mode==='forced')f.bot.emit('forcedMove')
    if(mode==='epoch')f.bump()
    if(mode==='actor')f.bot.entities[1]={...f.bot.entity}
    assert.equal(f.look.read('r:after:0',25,mode!=='readback-denied')?.sample,undefined,mode)
    assert.equal(f.look.read('r:after:0',26,true)?.sample,undefined,mode)
  }
})
