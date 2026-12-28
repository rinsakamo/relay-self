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
    put: (p, value) => cells.set(coord(p), value), forcedStops: () => forcedStops, pulse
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
