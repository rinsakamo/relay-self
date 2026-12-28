import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'
import { snapshotFromBot } from './protocol.mjs'
import { environmentObserver } from './v02_environment.mjs'
import { observedSteps } from './v02_walk.mjs'

const fromAdapter = createRequire(import.meta.url)
const require = createRequire(fromAdapter.resolve('mineflayer/package.json'))
const { RaycastIterator } = require('prismarine-world').iterators
const { Vec3 } = require('vec3')
const solid = [[0, 0, 0, 1, 1, 1]]
const air = { name: 'air', shapes: [] }
const waterBlock = level => ({ name: 'water', shapes: [], getProperties: () => ({ level }) })
const ground = { name: 'grass_block', shapes: solid }
const chest = { name: 'chest', shapes: [[1 / 16, 0, 1 / 16, 15 / 16, 14 / 16, 15 / 16]] }

function scenario (overlay = () => null, loaded = () => true) {
  const entity = {
    position: new Vec3(0.5, 64, 0.5), yaw: 0, pitch: 0, eyeHeight: 1.62, onGround: true
  }
  const touches = new Set()
  const bot = {
    entity,
    blockAt (p, extra) {
      assert.equal(extra, false)
      assert.equal(loaded(p), true, 'unloaded position must not be read')
      assert.ok([p.x, p.y, p.z].every(Number.isSafeInteger))
      assert.equal(touches.has(p.toString()), false, 'one shared cache for the rays')
      touches.add(p.toString())
      const block = overlay(p) || (p.y <= 63 ? ground : air)
      return { ...block, position: p }
    }
  }
  const columns = { level: () => 'fixture', epoch: () => 1, has: loaded }
  const observer = environmentObserver(bot, columns, RaycastIterator)
  const sample = () => {
    touches.clear()
    const result = observer.read()
    assert.ok(touches.size <= 6 * 13)
    return result
  }
  return { bot, columns, observer, touches, sample, read: () => sample().features }
}

test('a readable homogeneous flat view contributes no feature', () => {
  const scene = scenario()
  assert.deepEqual(scene.read(), [])
  assert.ok(scene.touches.size)
})

test('near chest and tree component are usable observations on flat terrain', () => {
  const scene = scenario(p => {
    if (p.x === 0 && p.z === -2 && p.y === 64) return chest
    if (p.x === 1 && p.z === -2 && p.y === 65) return { name: 'oak_leaves', shapes: solid }
    return null
  })
  const view = scene.read()
  assert.deepEqual(view.map(x => x.kind).sort(), ['chest', 'tree_part'])
  assert.ok(view.some(x => x.kind === 'chest' && x.bearing === 'front'))
  assert.ok(view.some(x => x.kind === 'tree_part' && x.bearing === 'right'))
  assert.ok(view.every(x => Number.isInteger(x.distance) && x.distance >= 1 && x.distance <= 5))
})

test('the first settled stance reveals a side chest without obstructing the next stride', () => {
  const actor = {
    id: 1, uuid: 'fixture', type: 'player', position: new Vec3(0.5, 64, 0.5),
    yaw: Math.PI, pitch: 0, eyeHeight: 1.62, onGround: true, effects: {},
    velocity: new Vec3(0, -0.0784, 0)
  }
  const bot = {
    entity: actor, entities: { 1: actor }, physicsEnabled: true, world: {},
    registry: { blocksByStateId: { 0: air, 1: ground, 2: chest } },
    health: 20, food: 20, foodSaturation: 1, inventory: { items: () => [] },
    game: { gameMode: 'survival', dimension: 'overworld' },
    time: { timeOfDay: 201, day: 0, isDay: true }, getControlState: () => false,
    blockAt (p) {
      let block = p.y < 64 ? ground : air
      if (p.x === 1 && p.y === 65) {
        if (p.z === 1) block = ground // Off-lane: occludes only the initial view.
        if (p.z === 3) block = chest
      }
      return { ...block, stateId: block === air ? 0 : block === ground ? 1 : 2, position: p }
    }
  }
  const columns = { level: () => 'fixture', epoch: () => 1, has: () => true }
  const scope = { handKnown: () => false, currentEntity: () => true }
  const snapshot = () => ({
    ...snapshotFromBot(bot, undefined, scope), actor: { entity_id: 1, spawn_seq: 3 }
  })
  const view = environmentObserver(bot, columns, RaycastIterator)
  assert.deepEqual(view.read().blocks, [{ x: 1, y: 65, z: 1, block: 'grass_block' }])
  const walk = observedSteps(bot, null, columns)
  assert.deepEqual(walk.project(snapshot(), 3), {
    dx: 0, dz: 1, source_seq: 3, issued: false, walk: { control: 'forward', observed: null }
  })
  const witness = { id: 'one:before', footing: walk.project(snapshot(), 4) }
  assert.ok(walk.admit(snapshot(), witness, {
    control: 'forward', state: true, pulse_ms: 200, witness: witness.id, action_id: 'one:start',
    step_seq: 3, remaining: 1
  }))
  actor.position = actor.position.offset(0, 0, 0.6418188768690334)
  walk.noteStop({ action_id: 'one:stop', witness: witness.id })
  assert.deepEqual(view.read().blocks, [{ x: 1, y: 65, z: 3, block: 'chest' }])
  assert.deepEqual(walk.project(snapshot(), 5, 'one:next', 3), {
    dx: 0, dz: 1, source_seq: 5, issued: false, walk: { control: 'forward', observed: null }
  })
})

test('positive water and terrain-height samples do not require a movement path', () => {
  const water = scenario(p => p.y === 63 ? waterBlock('0') : null)
  water.bot.entity.pitch = -Math.PI / 9
  water.bot.entity.position.z = 0.9 // Lower ray enters the first source voxel's core.
  assert.ok(water.read().some(x => x.kind === 'water'))
  const step = scenario(p => p.y === 64 && p.z === -2 ? ground : null)
  assert.ok(step.read().some(x => x.kind === 'height_change'))
  step.bot.entity.onGround = false
  assert.deepEqual(step.read(), [])
})

test('do not look through occluders or unqualified columns, and never invent absence', () => {
  const unseen = p => p.y === 65 && p.z === -3 ? chest : null
  const blocked = scenario(p => p.z === -1 ? ground : unseen(p))
  assert.equal(blocked.read().some(x => x.kind === 'chest'), false)
  const missing = scenario(unseen, p => p.z !== -1)
  assert.equal(missing.read(), null)
  missing.columns.level = () => null
  assert.equal(missing.read(), null)
  assert.equal(missing.touches.size, 0)
})

test('flower evidence is a positive first local hit, not a flat-terrain exception by inference', () => {
  const scene = scenario(p => p.x === 0 && p.y === 64 && p.z === -1
    ? { name: 'poppy', shapes: [] } : null)
  scene.bot.entity.pitch = -Math.PI / 7.5
  assert.ok(scene.read().some(x => x.kind === 'flower'))
})

test('shallow or unknown water cannot report an apparent hit above the sampled liquid', () => {
  for (const level of ['7', undefined]) {
    const scene = scenario(p => p.y === 65 && p.z < 0 ? waterBlock(level) : null)
    // The horizontal ray is inside the block voxel at y=65.82, but way above this water.
    scene.bot.entity.position.y = 64.2
    assert.deepEqual(scene.read(), [])
  }
  const source = scenario(p => p.y === 65 && p.z < 0 ? waterBlock('0') : null)
  source.bot.entity.position.y = 64.2
  source.bot.entity.pitch = Math.PI / 9 // Even the lower ray stays above the conservative core.
  assert.deepEqual(source.read(), [])
})

test('recheck the same flower interior; an event alone is not evidence of empty space', () => {
  const own = p => p.x === 0 && p.y === 64 && p.z === -2
  let block = { name: 'poppy', shapes: [] }, occluded = false, loaded = true
  const scene = scenario(p => own(p) ? block : occluded && p.z === -1 ? ground : null,
    p => !own(p) || loaded)
  scene.bot.entity.pitch = -Math.atan(1.37 / 2)
  const expected = { level: 'fixture', epoch: 1, x: 0, y: 64, z: -2, kind: 'flower' }
  assert.deepEqual(scene.sample().cells[0], expected)
  assert.equal(scene.observer.needsObservation({ ...air, position: new Vec3(1, 64, -2) }), false)
  const update = { ...air, position: new Vec3(0, 64, -2) }
  assert.equal(scene.observer.needsObservation(update), true)
  assert.deepEqual(scene.sample().cells[0], expected) // Event is only a hint.
  block = air
  loaded = false
  assert.deepEqual(scene.sample().cells, [])
  loaded = true
  occluded = true
  assert.deepEqual(scene.sample().cells, [])
  assert.equal(scene.touches.has('(0, 64, -2)'), false)
  occluded = false
  scene.bot.entity.yaw = Math.PI
  assert.deepEqual(scene.sample().cells, [])
  scene.bot.entity.yaw = 0
  // A ray merely through the high portion of the voxel is not a look at the flower.
  scene.bot.entity.position.y = 64.2
  scene.bot.entity.pitch = 0
  assert.deepEqual(scene.sample().cells, [])
  scene.bot.entity.position.y = 64
  scene.bot.entity.pitch = -Math.atan(1.37 / 2)
  assert.deepEqual(scene.sample().cells[0], { ...expected, kind: 'air' })
  assert.equal(scene.observer.needsObservation(update), false)
})

test('the previous physical scope does not qualify an air witness in another lifetime', () => {
  let flower = true
  const pos = new Vec3(0, 64, -1)
  const scene = scenario(p => flower && p.equals(pos) ? { name: 'poppy', shapes: [] } : null)
  scene.bot.entity.pitch = -Math.PI / 7.5
  assert.equal(scene.sample().cells[0]?.kind, 'flower')
  flower = false
  scene.columns.level = () => 'other'
  assert.equal(scene.observer.needsObservation({ ...air, position: pos }), false)
  assert.deepEqual(scene.sample().cells, [])
  scene.columns.level = () => 'fixture'
  scene.columns.epoch = () => 3
  assert.deepEqual(scene.sample().cells, [])
  flower = true
  assert.equal(scene.sample().cells[0]?.epoch, 3)
  flower = false
  scene.observer.reset()
  assert.deepEqual(scene.sample().cells, [])
})

test('the next visible flower and the last witnessed air can coexist', () => {
  const cells = [new Vec3(0, 65, -1), new Vec3(0, 65, -2)]
  const present = [true, true]
  const scene = scenario(p => cells.some((c, i) => present[i] && c.equals(p))
    ? { name: 'poppy', shapes: [] } : null)
  scene.bot.entity.eyeHeight = 1.3
  const keys = () => scene.sample().cells.map(({ z, kind }) => [kind, z])
  assert.deepEqual(keys(), [['flower', -1]])
  present[0] = false
  assert.deepEqual(keys(), [['flower', -2], ['air', -1]])
  assert.deepEqual(keys(), [['flower', -2], ['air', -1]])
  assert.equal(scene.observer.needsObservation({ ...air, position: cells[1] }), true)
  present[1] = false
  assert.deepEqual(keys(), [['air', -2]])
  assert.deepEqual(keys(), [['air', -2]])
})

test('object references reuse actual ray hits and are stable across observer movement', () => {
  const scene = scenario(p => {
    if (p.x === 0 && p.z === -2 && p.y === 64) return chest
    if (p.x === 1 && p.z === -2 && p.y === 65) return { name: 'oak_log', shapes: solid }
    return null
  })
  const expected = [
    { x: 0, y: 64, z: -2, block: 'chest' },
    { x: 1, y: 65, z: -2, block: 'oak_log' }
  ]
  const blocks = () => scene.sample().blocks.sort((a, b) => a.x - b.x)
  assert.deepEqual(blocks(), expected)
  scene.bot.entity.position.z += 0.06
  scene.bot.entity.yaw += 0.01
  assert.deepEqual(blocks(), expected)
  scene.bot.entity.yaw = Math.PI
  assert.deepEqual(blocks(), [])
})

test('leaves and the occluding block are witnesses, but hidden or unloaded trunks are not', () => {
  const pos = p => p.x === 0 && p.z === -2 && p.y === 65
  const oak = { name: 'oak_log', shapes: solid }
  const leaves = scenario(p => pos(p) ? { name: 'oak_leaves', shapes: solid } : null)
  assert.ok(leaves.read().some(row => row.kind === 'tree_part'))
  assert.deepEqual(leaves.sample().blocks, [{ x: 0, y: 65, z: -2, block: 'oak_leaves' }])
  const occluded = scenario(p => p.z === -1 ? ground : pos(p) ? oak : null)
  assert.ok(occluded.sample().blocks.some(b => b.block === 'grass_block'))
  assert.ok(!occluded.sample().blocks.some(b => b.block === 'oak_log'))
  const missing = scenario(p => pos(p) ? oak : null, p => p.z !== -1)
  assert.deepEqual(missing.sample().blocks, [])
})

test('nearest block witness uses pre-round distance without changing the feature summary', () => {
  const scene = scenario(p => {
    const front = p.x === 0 && p.y === 65 && p.z === -3
    const side = p.x === 1 && p.y === 64 && p.z === -2
    return front || side ? chest : null
  })
  const view = scene.sample()
  assert.deepEqual(view.features, [{ kind: 'chest', bearing: 'front', distance: 3 }])
  assert.deepEqual(view.blocks, [{ x: 1, y: 64, z: -2, block: 'chest' }])
})

test('an ordinary one-cell change of viewpoint can reveal a new object', () => {
  const scene = scenario(p => {
    if (p.x === 1 && p.y === 65 && p.z === 2) return { name: 'oak_log', shapes: solid }
    if (p.x === 0 && p.y === 65 && p.z === 6) return chest
    return null
  })
  scene.bot.entity.yaw = Math.PI
  const first = scene.sample().blocks
  assert.deepEqual(first, [{ x: 1, y: 65, z: 2, block: 'oak_log' }])
  // The test moves its viewpoint; production physical admission remains adjacentOnce.
  scene.bot.entity.position.z += 1
  assert.ok(scene.sample().blocks.some(block => block.block === 'chest' && block.z === 6))
})

test('ordinary generic objects include positive center hits without duplicate focus', () => {
  const scene = scenario(p => p.x === 0 && p.y === 65 && p.z === -3
    ? { name: 'stone', shapes: solid } : null)
  const view = scene.sample()
  assert.equal(view.frontSurface, undefined)
  assert.deepEqual(view.features, [])
  assert.deepEqual(view.cells, [])
  assert.deepEqual(view.blocks, [{ x: 0, y: 65, z: -3, block: 'stone' }])
})

test('a front ray stopped before reaching a wall by a missing cell does not read or report the wall', () => {
  const scene = scenario(p => p.x === 0 && p.y === 65 && p.z === -3
    ? { name: 'stone', shapes: solid } : null, p => !(p.x === 0 && p.y === 65 && p.z === -2))
  assert.equal(scene.sample().frontSurface, undefined)
  assert.equal(scene.touches.has('(0, 65, -3)'), false)
})

test('front surface omits an exact block already in the ordinary projection, and lower-only surfaces', () => {
  const log = { name: 'oak_log', shapes: solid }
  const scene = scenario(p => p.x === 0 && p.y === 65 && p.z === -3 ? log : null)
  const view = scene.sample()
  assert.deepEqual(view.blocks, [{ block: 'oak_log', x: 0, y: 65, z: -3 }])
  assert.equal(view.frontSurface, undefined)
  const lower = scenario(p => p.x === 0 && p.y === 64 && p.z === -3 ? { name: 'stone', shapes: solid } : null)
  assert.equal(lower.sample().frontSurface, undefined)
})

test('focused terrain confirms sparse rise, descent, opening, water edge and objects beyond normal sight', () => {
  const scene = scenario(p => {
    const { x, y, z } = p
    if (x === 0 && z === -6 && y === 64) return ground
    if (x === 2 && z === -6 && y === 63) return air
    if (x === -2 && z === -6 && y <= 63 && y >= 61) return air
    if (x === 0 && z === -9 && y === 63) return waterBlock('0')
    if (x === 3 && z === -8 && y === 64) return chest
    if (x === -3 && z === -8 && y === 64) return { name: 'oak_log', shapes: solid }
    return null
  })
  assert.deepEqual(scene.read(), [])
  scene.touches.clear()
  const rows = scene.observer.focus({ ...scene.bot.entity, level: 'fixture', epoch: 1 })
  assert.ok(scene.touches.size <= 64)
  assert.deepEqual(new Set(rows.map(row => row.kind)), new Set([
    'rise', 'descent', 'drop_opening', 'water_edge', 'block'
  ]))
  assert.equal(rows.find(row => row.kind === 'drop_opening').block, 'air')
  assert.ok(rows.some(row => row.block === 'oak_log'))
  assert.ok(rows.some(row => row.block === 'chest'))
})

test('focus only reports loaded positive cells with correct scope, band and cone', () => {
  let checks = 0
  const scene = scenario(p => {
    if (p.z === -6 && p.y === 64) return { name: p.x === 0 ? 'stone_bricks' : 'unknown', shapes: solid }
    if (p.z >= 5 || p.z <= -13 || p.y >= 66) return chest
    return null
  }, p => { checks++; return p.x !== -2 })
  const mark = { ...scene.bot.entity, level: 'fixture', epoch: 1 }
  assert.deepEqual(scene.observer.focus({ ...mark, epoch: 2 }), [])
  assert.equal(checks, 0)
  assert.deepEqual(scene.observer.focus(mark), [
    { kind: 'rise', block: 'stone_bricks', x: 0, y: 64, z: -6 }
  ])
  assert.ok(checks <= 128) // fixture also checks each actual blockAt consults a loaded column
})

test('missing boundary support cannot invent an opening or turn sampled water into a water edge', () => {
  const scene = scenario(p => {
    if (p.x === 0 && p.z === -6 && p.y >= 61 && p.y <= 63) return air
    if (p.x === 0 && p.z === -9 && p.y === 63) return waterBlock('0')
    return null
  }, p => p.z !== -5 && p.z !== -8)
  const mark = { ...scene.bot.entity, level: 'fixture', epoch: 1 }
  assert.deepEqual(scene.observer.focus(mark), [
    { kind: 'water', block: 'water', x: 0, y: 63, z: -9 }
  ])
})

test('source water under a solid roof is water, not an exposed water edge', () => {
  const scene = scenario(p => {
    if (p.x !== 0 || p.z !== -9) return null
    if (p.y === 63) return waterBlock('0')
    if (p.y === 64) return ground
    return null
  })
  const rows = scene.observer.focus({ ...scene.bot.entity, level: 'fixture', epoch: 1 })
  assert.deepEqual(rows.filter(row => row.kind.startsWith('water')), [
    { kind: 'water', block: 'water', x: 0, y: 63, z: -9 }
  ])
})

test('shape data does not turn a fluid or placeholder into an unidentified object', () => {
  const scene = scenario(p => {
    if (p.y !== 64 || p.z !== -6) return null
    const name = { '-2': 'unknown', 0: 'lava', 2: 'entity' }[p.x]
    return name ? { name, shapes: solid } : null
  })
  assert.deepEqual(scene.observer.focus({ ...scene.bot.entity, level: 'fixture', epoch: 1 }), [])
})


test('grounded adjacent loaded short grass is an observed seed plant, not an inferred seed',()=>{
  const block={name:'short_grass',shapes:[]}
  const f=scenario(p=>p.x===1&&p.y===64&&p.z===0?block:null)
  const o=environmentObserver(f.bot,f.columns,RaycastIterator,false,true)
  f.touches.clear();assert.ok(o.read().blocks.some(b=>b.block==='short_grass'&&b.x===1))
  const g=scenario(p=>p.x===1&&p.y===64&&p.z===0?block:null,p=>!(p.x===1&&p.z===0))
  const u=environmentObserver(g.bot,g.columns,RaycastIterator,false,true)
  g.touches.clear();assert.ok(!u.read().blocks.some(b=>b.block==='short_grass'))
})


test('an adjacent dirt wall appears as an exact positively sampled block',()=>{
  const scene=scenario(p=>p.x===0&&p.y===65&&p.z===-1?{name:'dirt',shapes:solid}:null)
  assert.ok(scene.sample().blocks.some(b=>b.x===0&&b.y===65&&b.z===-1&&b.block==='dirt'))
  const hidden=scenario(p=>p.x===0&&p.y===65&&p.z===-1?{name:'dirt',shapes:solid}:null,p=>p.z!==-1)
  assert.ok(!hidden.sample().blocks.some(b=>b.block==='dirt'))
})

test('bounded block observations favor geometry rather than chest or tree kind', () => {
  const scene = scenario(p => {
    if (p.x === 0 && p.y === 65 && p.z === -4) return chest
    if (p.x === 1 && p.y === 65 && p.z === -2) return { name: 'furnace', shapes: solid }
    if (p.x === -1 && p.y === 65 && p.z === -2) return { name: 'oak_log', shapes: solid }
    if (p.x === 0 && p.y === 64 && p.z === -2) return { name: 'spruce_log', shapes: solid }
    return null
  })
  assert.deepEqual(new Set(scene.sample().blocks.map(x => x.block)), new Set(['furnace','oak_log','spruce_log']))
})

test('deliberate LOOK retains the exact visible nonlegacy gaze block', () => {
  const scene = scenario(p => p.x === 0 && p.y === 65 && p.z === -3 ? { name:'furnace',shapes:solid } : null)
  const o = environmentObserver(scene.bot, scene.columns, RaycastIterator, true)
  const view = o.read()
  assert.deepEqual(view.gaze,{bearing:'front',block:{x:0,y:65,z:-3,block:'furnace'}})
  assert.ok(view.blocks.some(b => b.block === 'furnace'))
})

test('focus observes distinct arbitrary manufactured blocks with no preferred object class', () => {
  const scene = scenario(p => {
    if (p.y !== 65) return null
    if (p.x === 0 && p.z === -6) return { name: 'furnace', shapes: solid }
    if (p.x === 0 && p.z === -9) return { name: 'crafting_table', shapes: solid }
    return null
  })
  const mark = { ...scene.bot.entity, level: 'fixture', epoch: 1 }
  assert.deepEqual(scene.observer.focus(mark).map(row => [row.kind, row.block]), [
    ['block', 'furnace'], ['block', 'crafting_table']
  ])
})
