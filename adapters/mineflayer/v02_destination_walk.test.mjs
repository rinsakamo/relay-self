import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import test from 'node:test'
import { snapshotFromBot } from './protocol.mjs'
import { observedSteps } from './v02_walk.mjs'

class Position {
  constructor (x, y, z) { Object.assign(this, { x, y, z }) }
  offset (x, y, z) { return new Position(this.x + x, this.y + y, this.z + z) }
  floored () { return new Position(Math.floor(this.x), Math.floor(this.y), Math.floor(this.z)) }
}

function fixture (distance = 28, approach = false) {
  const body = { id: 1, uuid: 'one', type: 'player', yaw: 0, onGround: true,
    effects: {}, velocity: new Position(0, -0.0784, 0), position: new Position(0.5, 0, 0.5) }
  const horse = { id: 7, type: 'mob', name: 'horse', born: 2, width: 1.4, height: 1.6,
    position: body.position.offset(0, 0, -distance) }
  const changes = new Map()
  const blocksByStateId = {}
  const palette = new Map()
  const put = (x, y, z, name) => changes.set(`${x}:${y}:${z}`, name)
  const bot = Object.assign(new EventEmitter(), {
    entity: body, entities: { 1: body, 7: horse }, physicsEnabled: true,
    registry: { blocksByStateId },
    game: { gameMode: 'survival', dimension: 'overworld' }, world: {},
    _client: Object.assign(new EventEmitter(), { state: 'play' }),
    time: { timeOfDay: 201, day: 0, isDay: true }, food: 20, foodSaturation: 1, health: 20,
    inventory: { items: () => [] }, getControlState: () => false,
    blockAt (p) {
      const name = changes.get(`${p.x}:${p.y}:${p.z}`) ?? (p.y === -1 ? 'stone' : 'air')
      if (name === 'unloaded') return null
      const shapes = name === 'air' ? [] : [[0, 0, 0, 1, 1, 1]]
      if (!palette.has(name)) {
        const stateId = palette.size
        palette.set(name, stateId)
        blocksByStateId[stateId] = { name, shapes }
      }
      return { name, position: p, stateId: palette.get(name), shapes }
    }
  })
  let active = false; let stopped = 0; let n = 2
  const pulse = { active: () => active, stop () { active = false; stopped++ } }
  const columns = { level: () => 'overworld', epoch: () => 1, has: () => true }
  let clock = 0
  horse.birth = { bornAt: horse.born }
  const steps = observedSteps(bot, pulse, columns, e => e?.birth, true, approach, () => clock)
  bot.emit('inject_allowed')
  const snapshot = () => ({
    ...snapshotFromBot(bot, undefined, { handKnown: () => false, currentEntity: () => true }),
    actor: { entity_id: body.id, spawn_seq: 2 }
  })
  const project = (id, source, target) => steps.project(snapshot(), ++n, id, source, target)
  const focus = (terrain = []) => steps.project({
    ...snapshot(), look_focus: { level: 'overworld', epoch: 1, yaw: 0, sample: {
      witness: 'look:before', terrain, entities: bot.entities[7]
        ? [{ id: horse.id, kind: horse.name, born_seq: horse.born, ...horse.position }] : []
    } }
  }, ++n, 'look:after:0')
  function start (row, id, accepted = true) {
    const witness = { id: id + ':before', footing: project(id + ':before') }
    assert.equal(steps.admit(snapshot(), witness, {
      witness: witness.id, action_id: id + ':start', step_seq: row.source_seq,
      pulse_ms: 200, state: true, control: row.walk.control, remaining: 1
    }), accepted)
    active = accepted
  }
  const move = (row, distance = 0.65) => { body.position = body.position.offset(row.dx * distance, 0, row.dz * distance) }
  function stop (id) {
    active = false
    steps.noteStop({ action_id: id + ':stop', witness: id + ':before' })
  }
  return { bot, horse, steps, snapshot, project, focus, start, move, stop, put, stopped: () => stopped, setClock: value => { clock = value } }
}

const key = d => `place:${d.seq}:${d.x}:${d.y}:${d.z}`

test('fixed LOOK place survives ordinary omission and source loss, and uses the same destination through arrival', () => {
  const f = fixture()
  assert.equal(f.snapshot().nearby_entities.length, 0)
  let route = f.focus()
  const dest = route.walk.destination
  assert.deepEqual(dest, { seq: 3, x: 0, y: 0, z: -28, source: 'look', kind: 'horse' })
  delete f.bot.entities[7]
  assert.deepEqual(f.project('verify:before'), route)
  let segments = 0
  for (; route && segments < 60; segments++) {
    assert.deepEqual(route.walk.destination, dest)
    const id = 'segment' + segments
    f.start(route, id)
    f.move(route)
    f.bot.emit('physicsTick')
    f.stop(id)
    if (!segments) {
      assert.equal(f.project(id + ':next', route.source_seq, 'place:3:0:0:-3'), null)
      assert.equal(f.steps.destinationStatus(), null)
    }
    route = f.project(id + ':next', route.source_seq, key(dest))
  }
  assert.ok(segments > 30 && segments < 60)
  assert.deepEqual(f.steps.destinationStatus(), { target: key(dest), status: 'ARRIVED' })
  assert.equal(f.stopped(), 0)
  assert.equal(f.project('segment' + (segments - 1) + ':next', 3, key(dest)), null)
  assert.equal(f.steps.destinationStatus(), null)
})

test('nearby observed point stays still when its subject moves before the first segment', () => {
  const f = fixture(9)
  const row = f.project()
  assert.equal(row.walk.destination.source, 'nearby')
  f.horse.position = f.horse.position.offset(4, 0, -3)
  assert.deepEqual(f.project(), row)
  f.start(row, 'walk')
  f.move(row)
  f.stop('walk')
  assert.deepEqual(f.project('walk:next', row.source_seq, key(row.walk.destination)).walk.destination,
    row.walk.destination)
})

for (const result of ['BLOCKED', 'UNKNOWN', 'INTERRUPTED']) {
  test(`anchored move stops with ${result} and no continuation grant`, () => {
    const f = fixture()
    const row = f.focus()
    const id = 'walk'
    f.start(row, id)
    f.move(row)
    if (result === 'INTERRUPTED') {
      const block = new Position(0, 0, -1)
      f.put(block.x, block.y, block.z, 'stone')
      f.bot.emit('blockUpdate', null, { position: block })
      assert.equal(f.stopped(), 1)
    } else {
      f.put(0, 0, -3, result === 'UNKNOWN' ? 'unloaded' : 'stone')
    }
    f.stop(id)
    assert.equal(f.project(id + ':next', row.source_seq, key(row.walk.destination)), null)
    assert.deepEqual(f.steps.destinationStatus(), { target: key(row.walk.destination), status: result })
  })
}

test('walking with no observed point remains one ordinary step and accepts the old follow-up contract', () => {
  const f = fixture()
  delete f.bot.entities[7]
  const row = f.project()
  assert.equal(Object.hasOwn(row.walk, 'destination'), false)
  f.start(row, 'old')
  f.move(row)
  f.stop('old')
  const next = f.project('old:next', row.source_seq)
  assert.equal(Object.hasOwn(next.walk, 'destination'), false)
  assert.equal(f.steps.destinationStatus(), null)
})

test('a horse can remain at the snapshot location without colliding with the arrival zone', () => {
  const f = fixture()
  let route = f.focus()
  const target = key(route.walk.destination)
  for (let segment = 0; route && segment < 60; segment++) {
    const id = 'present' + segment
    f.start(route, id)
    f.move(route)
    f.bot.emit('physicsTick')
    f.stop(id)
    route = f.project(id + ':next', route.source_seq, target)
  }
  assert.deepEqual(f.steps.destinationStatus(), { target, status: 'ARRIVED' })
  assert.equal(f.stopped(), 0)
  assert.ok(f.bot.entity.position.z - f.horse.position.z > 1.4)
})

for (const [block, kind] of [['chest', 'chest'], ['oak_log', 'trunk']]) {
  test(`positive LOOK ${block} can select a fixed place, not its occupied block`, () => {
    const f = fixture()
    delete f.bot.entities[7]
    f.put(0, 0, -8, block)
    let route = f.focus([{ kind, block, x: 0, y: 0, z: -8 }])
    assert.deepEqual(route.walk.destination, { seq: 3, x: 0, y: 0, z: -8, kind: block, source: 'look' })
    const target = key(route.walk.destination)
    for (let i = 0; route && i < 20; i++) {
      const id = 'block' + i
      f.start(route, id)
      f.move(route)
      f.stop(id)
      route = f.project(id + ':next', route.source_seq, target)
    }
    assert.deepEqual(f.steps.destinationStatus(), { target, status: 'ARRIVED' })
    assert.ok(f.bot.entity.position.z > -7)
  })
}

test('a legacy one-step inspection may share anchored footing without continuing its suggested place', () => {
  const f = fixture()
  const row = f.focus()
  assert.equal(row.walk.destination.kind, 'horse')
  f.start(row, 'inspect')
  f.move(row)
  f.stop('inspect')
  const next = f.project('inspect:next', row.source_seq)
  assert.ok(next.source_seq > row.source_seq)
  assert.equal(Object.hasOwn(next.walk, 'destination'), false)
  assert.equal(f.steps.destinationStatus(), null)
})

for (const source of ['nearby', 'look']) {
  test(`a genuine ${source} animal brands a static place without granting pursuit`, () => {
    const f = fixture(source === 'look' ? 28 : 9, true)
    const row = source === 'look' ? f.focus() : f.project()
    const dest = row.walk.destination
    assert.equal(dest.source, source)
    assert.deepEqual(dest.subject, { entity_id: f.horse.id, born_seq: f.horse.born })
    f.start(row, 'walk')
    delete f.bot.entities[7]
    f.move(row)
    f.stop('walk')
    assert.deepEqual(f.project('walk:next', row.source_seq, key(dest)).walk.destination, dest)
  })
}

for (const changed of ['move-cell', 'replace-same-id-and-seq', 'timeout', 'foreign', 'lane-lost']) {
  test(`a branded animal stale before START cannot authorize: ${changed}`, () => {
    const f = fixture(28, true)
    const row = f.focus()
    assert.ok(row.walk.destination.subject)
    if (changed === 'move-cell') f.horse.position = f.horse.position.offset(0, 0, 1)
    if (changed === 'replace-same-id-and-seq') f.bot.entities[7] = { ...f.horse, birth: { ...f.horse.birth } }
    if (changed === 'timeout') f.setClock(20001)
    if (changed === 'foreign') f.bot.world = {}
    if (changed === 'lane-lost') f.put(0, 0, -1, 'water')
    f.start(row, 'walk', false)
    if (changed === 'move-cell') {
      const fresh = f.focus()
      assert.ok(fresh.walk.destination.subject)
      assert.notEqual(key(fresh.walk.destination), key(row.walk.destination))
    }
  })
}

test('within two blocks, no approach point is emitted', () => {
  const f = fixture(2, true)
  assert.equal(f.project()?.walk.destination, undefined)
})
