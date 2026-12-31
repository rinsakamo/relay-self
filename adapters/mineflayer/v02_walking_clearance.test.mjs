import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'

import { snapshotFromBot } from './protocol.mjs'
import { terrain } from './v02_route.mjs'
import { observedSteps } from './v02_walk.mjs'

// Exercise the collision tables actually used by the pinned Mineflayer
// dependency, not name-only synthetic "non-solid" objects.
const require = createRequire(import.meta.url)
const pinned = createRequire(require.resolve('mineflayer/package.json'))
const { Vec3 } = pinned('vec3')
const registry = pinned('prismarine-registry')('1.21.8')
const Block = pinned('prismarine-block')(registry)
const feet = new Vec3(0, 0, 0)
const head = feet.offset(0, 1, 0)
const floor = feet.offset(0, -1, 0)
const upcoming = feet.offset(0, 0, -1)
const coord = p => [p.x, p.y, p.z].join(':')
const changed = (block, overrides) => Object.assign(block, overrides)

function block (name, props = null) {
  return props ? Block.fromProperties(name, props, 0) : Block.fromStateId(registry.blocksByName[name].defaultState, 0)
}

function fixture () {
  const body = { id: 1, uuid: 'test-self', type: 'player', yaw: 0, onGround: true, effects: {},
    velocity: new Vec3(0, -0.0784, 0), position: new Vec3(.5, 0, .5) }
  const cells = new Map()
  const bot = Object.assign(new EventEmitter(), {
    entity: body, entities: { 1: body }, physicsEnabled: true, world: {}, registry,
    game: { gameMode: 'survival', dimension: 'overworld' },
    _client: Object.assign(new EventEmitter(), { state: 'play' }),
    time: { timeOfDay: 201, day: 0, isDay: true }, food: 20, foodSaturation: 1, health: 20,
    inventory: { items: () => [] }, getControlState: () => false,
    blockAt (p) {
      const k = coord(p)
      const value = cells.has(k) ? cells.get(k) : block(p.y === -1 ? 'grass_block' : 'air')
      return value && Object.assign(value, { position: p })
    }
  })
  const unavailable = new Set()
  const columns = { level: () => 'overworld', epoch: () => 1, has: p => !unavailable.has(coord(p)) }
  let active = false; let forcedStops = 0; let n = 1
  const pulse = { active: () => active, stop () { active = false; forcedStops++ } }
  const steps = observedSteps(bot, pulse, columns, undefined, true)
  bot.emit('inject_allowed')
  const snapshot = () => ({
    ...snapshotFromBot(bot, undefined, { handKnown: () => false, currentEntity: () => true }),
    actor: { entity_id: body.id, spawn_seq: 1 }
  })
  const project = (id, settledStep) => steps.project(snapshot(), ++n, id, settledStep)
  function commandFor (row, id) {
    const witness = { id: id + ':before', footing: project(id + ':before') }
    return { witness, command: {
      witness: witness.id, action_id: id + ':start', step_seq: row.source_seq,
      pulse_ms: 200, state: true, control: row.walk.control, remaining: 1
    } }
  }
  function start (row, id) {
    const { witness, command } = commandFor(row, id)
    assert.equal(steps.admit(snapshot(), witness, { ...command, step_seq: row.source_seq + 1 }), false)
    assert.equal(steps.admit(snapshot(), witness, command), true)
    assert.equal(steps.admit(snapshot(), witness, command), false)
    active = true
    return { witness, command }
  }
  function stop (id) {
    active = false
    steps.noteStop({ action_id: id + ':stop', witness: id + ':before' })
  }
  return {
    bot, body, snapshot, project, start, stop, steps, commandFor, columns, unavailable,
    put: (p, value) => cells.set(coord(p), value), forcedStops: () => forcedStops, pulse,
    beginTestPulse:()=>{active=true}
  }
}

for (const [name, tall] of [
  ['dandelion', false], ['poppy', false], ['sunflower', true], ['rose_bush', true], ['large_fern', true],
  ['leaf_litter', false], ['wildflowers', false], ['snow', false], ['short_dry_grass', false]
]) {
  test(`walking through dry ${name} binds exactly one start and verified next read after stop`, () => {
    const f = fixture()
    const atFeet = block(name, tall ? { half: 'lower' } : null)
    assert.deepEqual(atFeet.shapes, [])
    f.put(feet, atFeet)
    if (tall) {
      const upper = block(name, { half: 'upper' })
      assert.deepEqual(upper.shapes, [])
      assert.notEqual(upper.stateId, atFeet.stateId)
      f.put(head, upper)
    }
    const row = f.project()
    assert.equal(row.walk.control, 'forward')
    const id = 'move-grant'
    f.start(row, id)
    f.body.position = f.body.position.offset(0, 0, -.65)
    f.bot.emit('physicsTick')
    assert.equal(f.pulse.active(), true)
    assert.equal(f.forcedStops(), 0)
    assert.equal(f.project(id + ':next', row.source_seq), null)
    f.stop(id)
    const fresh = f.project(id + ':next', row.source_seq)
    assert.ok(fresh?.source_seq > row.source_seq)
    assert.equal(fresh.issued, false)
    assert.equal(f.project(id + ':next', row.source_seq), null)
  })
}

for (const name of ['wither_rose', 'sweet_berry_bush', 'cobweb', 'seagrass', 'water',
  'lava', 'fire', 'soul_fire', 'powder_snow', 'bubble_column', 'nether_portal',
  'end_portal', 'end_gateway', 'kelp', 'vine']) {
  test(`zero collision alone does not admit ${name} at feet or head`, () => {
    for (const cell of [feet, head]) {
      const f = fixture()
      const value = block(name)
      assert.deepEqual(value.shapes, [])
      f.put(cell, value)
      assert.equal(f.project(), null)
    }
  })
}

test('known solid obstructs even in otherwise level terrain', () => {
  const f = fixture()
  f.put(head, block('stone'))
  assert.equal(f.project(), null)
})

test('dry same-height top surfaces support the step without a block-name allowlist', () => {
  for (const support of [block('packed_mud'), block('oak_slab', { type: 'top', waterlogged: false }),
    block('oak_slab', { type: 'double', waterlogged: false })]) {
    const f = fixture()
    f.put(floor, support)
    assert.equal(f.project().walk.control, 'forward')
    const fullySolid = support.shapes.length === 1 && support.shapes[0].every((n,i)=>n===[0,0,0,1,1,1][i])
    assert.equal(Boolean(terrain(f.bot, f.columns.has).standing(feet)), fullySolid)
  }
})

test('no clearance supplies support; step height, fluids and special motion stay unqualified', () => {
  for (const support of [block('dandelion'), block('oak_slab', { type: 'bottom', waterlogged: false }),
    block('oak_slab', { type: 'top', waterlogged: true }),
    block('oak_slab', { type: 'double', waterlogged: true }), block('magma_block'),
    block('ice'), block('packed_ice'), block('frosted_ice'), block('blue_ice'),
    block('slime_block'), block('honey_block'), block('soul_sand')]) {
    const f = fixture()
    f.put(floor, support)
    assert.equal(f.project(), null, support.name)
  }
  // Actual pinned waterlogged block has no collision, but is not dry clearance.
  const f = fixture()
  const waterlogged = block('light', { level: 0, waterlogged: true })
  assert.equal(waterlogged.isWaterlogged, true)
  assert.deepEqual(waterlogged.shapes, [])
  f.put(feet, waterlogged)
  assert.equal(f.project(), null)
})

test('unloaded, absent, unknown and defaulted collision states do not grant a stride', () => {
  const lastState = registry.blocksArray.at(-1).maxStateId
  const examples = [null, Block.fromStateId(lastState + 1000, 0),
    changed(block('dandelion'), { missingStateShape: true }),
    changed(block('dandelion'), { stateId: registry.blocksByName.stone.defaultState }),
    changed(block('dandelion'), { isWaterlogged: 'unknown' }),
    changed(block('light', { level: 0, waterlogged: false }), { isWaterlogged: undefined }),
    changed(block('light', { level: 0, waterlogged: true }), { isWaterlogged: false }),
    changed(block('stone'), { shapes: [] }),
    changed(block('dandelion'), { shapes: [[0, 0, 0, 1, NaN, 1]] })]
  for (const unknown of examples) {
    const f = fixture()
    f.put(feet, unknown)
    assert.equal(f.project(), null)
    const map = terrain(f.bot, f.columns.has, true)
    assert.equal(map.standing(feet), null)
    assert.equal(map.incomplete(), true)
  }
  const f = fixture()
  f.put(feet, block('dandelion'))
  f.unavailable.add(coord(feet))
  assert.equal(f.project(), null)
})

test('a readable empty shape without a negotiated state registry is not clearance', () => {
  const f = fixture()
  f.bot.registry = null
  assert.equal(f.project(), null)
})

test('the historical route mode still requires clear air, not the ordinary walking C category', () => {
  const f = fixture()
  f.put(feet, block('poppy'))
  assert.equal(terrain(f.bot, f.columns.has).standing(feet), null)
  assert.ok(terrain(f.bot, f.columns.has, true).standing(feet))
})

test('a side lane offers MOVE if the front is blocked; no flat step is inferred across height change', () => {
  const f = fixture()
  f.put(feet, block('dandelion'))
  f.put(upcoming, block('stone'))
  const side = f.project()
  assert.equal(side.walk.control, 'left')
  for (const cell of [
    upcoming, feet.offset(-1, 0, 0), feet.offset(1, 0, 0), feet.offset(0, 0, 1)
  ]) f.put(cell, block('stone'))
  assert.equal(f.project(), null)
})

for (const fault of ['new hazard', 'entity intrusion']) {
  test(`${fault} inside a qualified flower stride still ends the active pulse and voids its old grant`, () => {
    const f = fixture()
    f.put(feet, block('dandelion'))
    const row = f.project()
    const { witness, command } = f.start(row, 'intrusion')
    if (fault === 'new hazard') {
      f.put(upcoming, block('wither_rose'))
      f.bot.emit('physicsTick')  // No blockUpdate needed to observe changed clearance.
    } else {
      const mob = { id: 2, type: 'mob', position: new Vec3(.5, 0, -.5), width: .6, height: 1.6 }
      f.bot.entities[2] = mob
      f.bot.emit('entityMoved', mob)
    }
    assert.equal(f.pulse.active(), false)
    assert.equal(f.forcedStops(), 1)
    assert.equal(f.steps.admit(f.snapshot(), witness, command), false)
    assert.equal(f.project('intrusion:next', row.source_seq), null)
  })
}

for (const [kind, distance] of [['skeleton',15],['creeper',10],['zombie',2]]) {
  test(`legacy adjacent projection orders a dry outward lane from ${kind} at ${distance}`, () => {
    const f = fixture()
    const species = registry.entitiesByName[kind]
    f.bot.entities[2] = { id:2, name:kind, type:species.type,
      position:f.body.position.offset(0,0,-distance), width:species.width,height:species.height }
    const row = f.project()
    assert.equal(row?.walk?.control, 'back')
  })
}

test('direction-bound short read is not the primary, and ordinary read cannot change it before START', () => {
  const f = fixture()
  const primary = f.project()
  assert.equal(primary.walk.control, 'forward')
  const read = (...extra) => f.steps.project(f.snapshot(), primary.source_seq + extra[0],
    extra[1], undefined, undefined, false, extra[2])
  const row = read(1, 'evade:before', [1,0])
  assert.ok(row)
  assert.equal(row.walk.control, 'right')
  assert.equal(row.dx, 1)
  assert.equal(row.dz, 0)
  assert.equal(row.issued, false)
  const witness = {id:'evade:before',footing:row,directBefore:f.steps.captureDirect(row)}
  assert.deepEqual(read(2), row)
  const command = {witness:witness.id,action_id:'evade:start',step_seq:row.source_seq,
    pulse_ms:200,state:true,control:'right',remaining:1}
  assert.equal(f.steps.admit(f.snapshot(),witness,command),true)
  assert.equal(f.steps.admit(f.snapshot(),witness,command),false)
})

test('directional read chooses a proven aligned alternative; never substitutes inward or route-only', () => {
  const f = fixture()
  const primary = f.project()
  f.put(upcoming,block('stone'))
  const row=f.steps.project(f.snapshot(),primary.source_seq+1,'evade:before',
    undefined,undefined,false,[Math.SQRT1_2,-Math.SQRT1_2])
  assert.ok(row)
  assert.equal(row.walk.control,'right')
  assert.equal(row.walk.route_only,undefined)
  f.put(feet.offset(1,0,0),block('stone'))
  assert.equal(f.steps.project(f.snapshot(),primary.source_seq+2,'next:before',
    undefined,undefined,false,[Math.SQRT1_2,-Math.SQRT1_2]),null)
})

test('direct read cannot bypass stance, current clearance or active owner', () => {
  for (const change of ['unsafe-velocity','obstructed','actor','owned','next-probe']) {
    const f=fixture()
    const primary=f.project()
    const seq=primary.source_seq+1
    if (change==='unsafe-velocity') f.body.velocity.x=.4
    const row=f.steps.project(f.snapshot(),seq,'evade:before',undefined,undefined,false,[1,0])
    if(change==='unsafe-velocity'){assert.equal(row,null);continue}
    assert.ok(row,change)
    const witness={id:'evade:before',footing:row,directBefore:f.steps.captureDirect(row)}
    const command={witness:witness.id,action_id:'evade:start',step_seq:row.source_seq,
      pulse_ms:200,state:true,control:'right',remaining:1}
    if(change==='obstructed')f.put(feet.offset(1,0,0),block('stone'))
    if(change==='actor')f.body.uuid='replacement'
    if(change==='next-probe') f.steps.project(f.snapshot(),seq+1,'other:before')
    if(change==='owned'){
      assert.equal(f.steps.admit(f.snapshot(),witness,command),true)
      assert.equal(f.steps.project(f.snapshot(),seq+1,'other:before',undefined,undefined,false,[0,1]),null)
    }
    assert.equal(f.steps.admit(f.snapshot(),witness,command),false,change)
  }
})

test('blocked radial retreat can qualify a perpendicular non-inward direct lane', () => {
  const f=fixture()
  const initial=f.project()
  f.put(upcoming,block('stone'))
  const row=f.steps.project(f.snapshot(),initial.source_seq+1,'evade:before',
    undefined,undefined,false,[0,-1])
  assert.ok(row)
  assert.equal(row.dz,0)
  assert.equal(Math.abs(row.dx),1)
  assert.equal(row.walk.route_only,undefined)
  // With both tangents obstructed, the clear inward/backward direction
  // must not be used for this read.
  f.put(feet.offset(1,0,0),block('stone'))
  f.put(feet.offset(-1,0,0),block('stone'))
  assert.equal(f.steps.project(f.snapshot(),initial.source_seq+2,'another:before',
    undefined,undefined,false,[0,-1]),null)
})

for (const kind of ['coasting','landing']) {
  test(`reflex ${kind} gets a direct grant without ordinary quiet/stance`, () => {
    const f=fixture()
    if(kind==='coasting') f.body.velocity.x=.1
    else f.body.onGround=false
    assert.equal(f.project(),null)
    const row=f.steps.project(f.snapshot(),3,'evade:before',undefined,undefined,false,[1,0])
    assert.ok(row);assert.equal(row.walk.control,'right')
    const witness={id:'evade:before',footing:row,directBefore:f.steps.captureDirect(row)}
    const command={witness:witness.id,action_id:'evade:start',step_seq:row.source_seq,
      pulse_ms:200,state:true,control:'right',remaining:1}
    // Re-check current physical sweep; a normal uncorrelated read may retain
    // the exact direct witness but cannot create a new one.
    assert.deepEqual(f.steps.project(f.snapshot(),4),row)
    assert.equal(f.steps.admit(f.snapshot(),witness,command),true)
    assert.equal(f.steps.admit(f.snapshot(),witness,command),false)
  })
}
for (const fault of ['unknown','ledge','wall','jump','fall','held','coast-wall']) {
  test(`reflex ${fault} remains denied by current physical evidence`,()=>{
    const f=fixture();f.body.velocity.x=.1
    if(fault==='jump')f.body.velocity.y=.1
    if(fault==='fall')f.body.velocity.y=-.4
    if(fault==='held')f.bot.getControlState=()=>true
    if(fault==='unknown')f.unavailable.add(coord(floor))
    if(fault==='ledge')f.put(floor,block('air'))
    if(fault==='wall'){
      f.put(feet.offset(1,0,0),block('stone'))
      f.put(feet.offset(0,0,1),block('stone'))
      f.put(feet.offset(0,0,-1),block('stone'))
    }
    if(fault==='coast-wall'){
      f.body.velocity.z=.25;f.body.velocity.x=0
      f.put(feet.offset(0,0,1),block('stone'))
    }
    assert.equal(f.steps.project(f.snapshot(),2,'evade:before',undefined,undefined,false,[1,0]),null)
  })
}


test('short reflex can recede from an existing entity contact, not enter a new one',()=>{
  const f=fixture()
  const mob={id:2,type:'mob',position:new Vec3(-.15,0,.5),width:.6,height:1.6}
  f.bot.entities[2]=mob
  const row=f.steps.project(f.snapshot(),2,'contact:before',undefined,undefined,false,[1,0])
  assert.ok(row);assert.equal(row.walk.control,'right')
  const witness={id:'contact:before',footing:row,directBefore:f.steps.captureDirect(row)}
  const command={witness:witness.id,action_id:'contact:start',step_seq:row.source_seq,
    pulse_ms:200,state:true,control:'right',remaining:1}
  // A new obstruction in the swept destination cannot borrow the contact exception.
  f.bot.entities[3]={id:3,type:'mob',position:new Vec3(1.5,0,.5),width:.6,height:1.6}
  assert.equal(f.steps.admit(f.snapshot(),witness,command),false)
  delete f.bot.entities[3]
  assert.equal(f.steps.admit(f.snapshot(),witness,command),true)
})
test('coincident or approaching contact cannot qualify retreat by unknown collision',()=>{
  for(const fault of ['coincident','approaching','unknown-shape']){
    const f=fixture()
    f.bot.entities[2]={id:2,type:'mob',position:new Vec3(fault==='coincident'?.5:-.15,0,.5),
      width:fault==='unknown-shape'?undefined:.6,height:1.6}
    if(fault==='approaching')f.body.velocity.x=-.1
    assert.equal(f.steps.project(f.snapshot(),2,'contact:before',undefined,undefined,false,[1,0]),null)
  }
})


test('a changing support or intruding entity releases the active reflex input',()=>{
  for(const kind of ['support','entity']){
    const f=fixture();f.body.velocity.x=.1
    const row=f.steps.project(f.snapshot(),2,'evade:before',undefined,undefined,false,[1,0]);assert.ok(row)
    const witness={id:'evade:before',footing:row,directBefore:f.steps.captureDirect(row)}
    const command={witness:witness.id,action_id:'evade:start',step_seq:row.source_seq,
      pulse_ms:200,state:true,control:'right',remaining:1}
    assert.equal(f.steps.admit(f.snapshot(),witness,command),true);f.beginTestPulse()
    if(kind==='support')f.put(floor.offset(1,0,0),block('air'))
    else f.bot.entities[4]={id:4,type:'mob',position:new Vec3(1.4,0,.5),width:.6,height:1.6}
    f.bot.emit('physicsTick');assert.equal(f.pulse.active(),false);assert.equal(f.forcedStops(),1)
    assert.equal(f.steps.admit(f.snapshot(),witness,command),false)
  }
})
