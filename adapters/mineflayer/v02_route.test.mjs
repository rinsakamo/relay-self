import assert from 'node:assert/strict'
import test from 'node:test'
import { EventEmitter } from 'node:events'
import { makeEnvelope, parseArgs, parseCommand, snapshotFromBot } from './protocol.mjs'
import { adjacentOnce, rememberFooting } from './v02_route.mjs'
import { observedSteps } from './v02_walk.mjs'

const walkColumns = { level: () => 'overworld', epoch: () => 1, has: () => true }

class Position {
  constructor (x, y, z) { Object.assign(this, { x, y, z }) }
  offset (x, y, z) { return new Position(this.x + x, this.y + y, this.z + z) }
  floored () { return new Position(Math.floor(this.x), Math.floor(this.y), Math.floor(this.z)) }
}

function fixture (goal = 2, height = 0) {
  const blocks = new Map()
  const blocksByStateId = {}
  const palette = new Map()
  let reads = 0
  let effects = 0
  let seq = 0
  const forbid = () => { effects++ }
  const center = (x, y, z) => new Position(x + 0.5, y, z + 0.5)
  const put = (x, y, z, material) => blocks.set([x, y, z].join(':'), material)
  const bot = {
    entity: { id: 1, position: center(goal, height, 0), onGround: true },
    registry: { blocksByStateId },
    entities: {}, game: { dimension: 'overworld' }, world: {}, food: 12, foodSaturation: 1, health: 17,
    inventory: { items: () => [{ name: 'cobblestone', slot: 1, count: 64 }] },
    dig: forbid, placeBlock: forbid, setControlState: forbid, lookAt: forbid,
    blockAt (p, extras) {
      reads++
      assert.equal(extras, false)
      const key = [p.x, p.y, p.z].join(':')
      const name = blocks.has(key) ? blocks.get(key) : p.y === -1 ? 'stone' : 'air'
      if (name === 'unloaded') return null
      if (name === 'error') throw new Error('no loaded chunks')
      const shapes = name === 'air' ? [] : [[0, 0, 0, 1, name === 'slab' ? 0.5 : 1, 1]]
      const type = name === 'slab' ? 'stone' : name
      if (!palette.has(name)) {
        const stateId = palette.size
        palette.set(name, stateId)
        blocksByStateId[stateId] = { name: type, shapes }
      }
      return { name: type, position: p, stateId: palette.get(name), shapes }
    }
  }
  const frame = () => makeEnvelope('native', ++seq, 'observation', { kind: 'probe', snapshot: snapshotFromBot(bot) })
  if (height !== 0) put(goal, height - 1, 0, 'stone')
  const plan = rememberFooting(bot, frame(), 3)
  assert.ok(plan)
  const at = (x, y = 0, z = 0) => { bot.entity.position = center(x, y, z) }
  at(0)
  return { bot, plan, put, at, frame, counts: () => ({ reads, effects }) }
}

test('recomputes a bounded cardinal detour, then no path without digging or scaffolding', () => {
  const { plan, put, at, frame, counts } = fixture()
  assert.deepEqual(plan(frame(), 3), { status: 'PLAN_ONLY', steps: 2, next: { dx: 1, dy: 0, dz: 0 } })
  put(1, 0, 0, 'stone')
  put(1, 1, 0, 'stone')
  const around = plan(frame(), 3)
  assert.equal(around.steps, 4)
  assert.deepEqual(around.next, { dx: 0, dy: 0, dz: 1 })
  for (const [x, z] of [[-1, 0], [0, -1], [0, 1]]) put(x, -1, z, 'air')
  assert.equal(plan(frame(), 3).status, 'NO_PATH')
  at(2)
  assert.deepEqual(plan(frame(), 3), { status: 'AT_VISIT' })
  assert.equal(counts().effects, 0)
})

test('proposes one-block jumps and downsteps only with full landing and headroom', () => {
  const { plan, put, frame, at } = fixture(1, 1)
  assert.deepEqual(plan(frame(), 3).next, { dx: 1, dy: 1, dz: 0 })
  put(0, 3, 0, 'stone')
  assert.notEqual(plan(frame(), 3).next?.dy, 1)
  put(1, 3, 0, 'stone')
  assert.notEqual(plan(frame(), 3).status, 'PLAN_ONLY')
  put(0, 3, 0, 'air')
  put(1, 3, 0, 'air')
  put(0, 0, 0, 'stone')
  put(0, 1, 0, 'stone')
  at(0, 2)
  assert.deepEqual(plan(frame(), 3).next, { dx: 1, dy: -1, dz: 0 })
  put(1, 3, 0, 'stone')
  assert.notEqual(plan(frame(), 3).next?.dy, -1)
})

test('missing or changed support, hazards, partial blocks and gaps cannot qualify a direct step', () => {
  const { plan, put, frame, counts } = fixture()
  for (const material of ['unloaded', 'lava', 'water', 'slab', 'sand', 'air', 'magma_block']) {
    put(1, -1, 0, material)
    assert.notEqual(plan(frame(), 3).next?.dx, 1)
  }
  put(2, -1, 0, 'dirt')
  assert.equal(plan(frame(), 3).status, 'SITE_UNCONFIRMED')
  put(2, -1, 0, 'unloaded')
  assert.equal(plan(frame(), 3).status, 'SITE_UNCONFIRMED')
  put(0, 0, 0, 'error')
  assert.equal(plan(frame(), 3).status, 'UNKNOWN')
  assert.equal(counts().effects, 0)
})

test('no stale observation, foreign attachment, respawn, crowded or airborne guess', () => {
  const { bot, plan, frame } = fixture()
  const first = frame()
  assert.equal(plan(first, 3).status, 'PLAN_ONLY')
  assert.equal(plan(first, 3).status, 'STALE')
  assert.equal(plan({ ...frame(), session_id: 'other' }, 3).status, 'STALE')
  assert.equal(plan(frame(), 4).status, 'STALE')
  const invalid = frame()
  invalid.snapshot.nearby_entities_coverage.truncated = true
  assert.equal(plan(invalid, 3).status, 'UNKNOWN')
  const wrong = frame()
  wrong.snapshot.position.z += 1
  assert.equal(plan(wrong, 3).status, 'UNKNOWN')
  bot.entities[7] = { id: 7, position: bot.entity.position.offset(1, 0, 0), type: 'player' }
  assert.equal(plan(frame(), 3).status, 'UNKNOWN')
  delete bot.entities[7]
  bot.entity.onGround = false
  assert.equal(plan(frame(), 3).status, 'UNKNOWN')
  assert.equal(rememberFooting(bot, frame(), 3), null)
  bot.entity.onGround = true
  bot.game.dimension = 'nether'
  assert.equal(plan(frame(), 3).status, 'STALE')
  bot.game.dimension = 'overworld'
  bot.entity = { ...bot.entity }
  assert.equal(plan(frame(), 3).status, 'STALE')
})

test('never turns an out-of-bounds search into a straight-line fallback', () => {
  const { counts, plan, frame } = fixture(14)
  assert.equal(plan(frame(), 3).status, 'SEARCH_LIMIT')
  assert.ok(counts().reads <= 771)
  assert.equal(counts().effects, 0)
})

test('requires precise coverage, a present clear registry and the original body ID', () => {
  const { bot, frame, plan } = fixture()
  assert.equal(rememberFooting(bot, { ...frame(), seq: 0 }, 3), null)
  for (const gap of [{ max_entities: undefined }, { max_entities: 0 }, { max_distance: 12 }, { max_distance: 50 }]) {
    const row = frame()
    Object.assign(row.snapshot.nearby_entities_coverage, gap)
    assert.equal(plan(row, 3).status, 'UNKNOWN')
  }
  const before = frame()
  bot.entities[10] = { id: 10, type: 'player', position: bot.entity.position.offset(1, 0, 0) }
  assert.equal(plan(before, 3).status, 'UNKNOWN')
  delete bot.entities[10].position
  assert.equal(rememberFooting(bot, frame(), 3), null)
  delete bot.entities
  assert.equal(rememberFooting(bot, frame(), 3), null)
  bot.entities = {}
  for (let i = 0; i < 65; i++) bot.entities[100 + i] = { id: 100 + i, position: bot.entity.position.offset(40, 0, 0) }
  assert.equal(plan(frame(), 3).status, 'UNKNOWN')
  bot.entities = { 1: bot.entity }
  assert.equal(plan(frame(), 3).status, 'PLAN_ONLY')
  bot.entity.id = 2
  assert.equal(plan(frame(), 3).status, 'STALE')
})

function adjacentFixture (yaw = -Math.PI / 2) {
  const { bot, put, counts } = fixture()
  bot.entities = { 1: bot.entity }
  bot.physicsEnabled = true
  bot.game.gameMode = 'survival'
  bot.time = { timeOfDay: 201, day: 0, isDay: true }
  bot.getControlState = () => false
  Object.assign(bot.entity, { uuid: 'actor', type: 'player', yaw, effects: {}, velocity: new Position(0, -0.0784, 0) })
  const scope = { handKnown: () => false, currentEntity: () => true }
  const snapshot = () => ({
    ...snapshotFromBot(bot, undefined, scope), actor: { entity_id: 1, spawn_seq: 3 }
  })
  const step = adjacentOnce(bot)
  const command = {
    type: 'effect', effect: 'set_control', state: true, control: 'forward', pulse_ms: 200,
    action_id: 'one:start', witness: 'one:before', step_seq: 3, remaining: 1
  }
  const offer = () => step.project(snapshot(), 3)
  const probe = () => ({ id: command.witness, footing: step.project(snapshot(), 4) })
  return { bot, put, counts, snapshot, step, command, offer, probe }
}

test('adjacent_once: one exact observed flat arrival without prior displacement or coordinates', () => {
  for (const [yaw, dx, dz] of [[0, 0, -1], [Math.PI, 0, 1], [-Math.PI / 2, 1, 0], [Math.PI / 2, -1, 0]]) {
    const { bot, step, snapshot, command, offer, probe, counts } = adjacentFixture(yaw)
    const reads = counts().reads
    const view = { dx, dz, source_seq: 3, issued: false }
    assert.deepEqual(offer(), view)
    assert.equal(step.project(snapshot(), 3), null)
    const witness = probe()
    assert.deepEqual(witness.footing, view)
    assert.equal(step.admit(snapshot(), witness, parseCommand(command)), true)
    assert.equal(counts().reads - reads, 27)
    assert.equal(step.admit(snapshot(), witness, command), false)
    bot.entity.position = bot.entity.position.offset(dx * 0.83, 0, dz * 0.83)
    assert.deepEqual(step.project(snapshot(), 5), { ...view, issued: true })
    step.close()
    assert.equal(step.project(snapshot(), 6), null)
    assert.equal(counts().effects, 0)
  }
})

test('no issuance for movement, unbound actor, other occupants, changed facing, world or lane', () => {
  const invalid = [
    b => { b.entity.yaw += 0.01 },
    b => { b.entity.velocity.x = 0.02 },
    b => { b.entity.velocity.y = 0.2 },
    b => { b.entity.onGround = false },
    b => { b.entity.effects = { 1: { amplifier: 2 } } },
    b => { b.physicsEnabled = false },
    b => { b.entity.attributes = { 'generic.movement_speed': { value: 0.6, modifiers: [] } } },
    b => { b.entity.attributes = { 'minecraft:movement_speed': { value: 0.1, modifiers: [{ amount: 0.5 }] } } },
    b => { b.game.gameMode = 'spectator' },
    b => { b.getControlState = key => key === 'jump' },
    b => { b.entity.position.x += 0.11 },
    b => { delete b.entities[1] },
    b => { b.entities[7] = { id: 7, type: 'player', position: b.entity.position.offset(1, 0, 0) } },
    b => { b.entities[7] = { id: 7, type: 'player' } },
    ...[0, 1, 2].flatMap(x => [
      (_, put) => put(x, -1, 0, 'slab'),
      (_, put) => put(x, -1, 0, 'air'),
      (_, put) => put(x, 0, 0, 'water'),
      (_, put) => put(x, 1, 0, 'stone'),
      (_, put) => put(x, 1, 0, 'unloaded')
    ])
  ]
  for (const alter of invalid) {
    const { offer, bot, put } = adjacentFixture()
    alter(bot, put)
    assert.equal(offer(), null)
  }
  for (const alter of [...invalid,
    b => { b.world = {} },
    b => { b.game.dimension = 'nether' },
    b => { b.entity.uuid = 'changed' },
    b => { b.entity = b.entities[1] = { ...b.entity } },
    b => { b.entity.yaw = Math.PI },
    b => { b.entity.position.x += 0.05 },
    (_, put) => put(1, -1, 0, 'dirt')
  ]) {
    const { step, command, bot, put, offer, probe, snapshot, counts } = adjacentFixture()
    assert.ok(offer())
    const witness = probe()
    alter(bot, put)
    assert.equal(step.admit(snapshot(), witness, command), false)
    assert.equal(step.project(snapshot(), 5), null)
    assert.equal(counts().effects, 0)
  }
})

test('negotiated adjacent mode refuses unbound controls, old probes, stale spawn and replay', () => {
  const args = ['--port', '25579', '--version', '1.21.8']
  assert.equal(parseArgs([...args, '--move', 'adjacent_once']).move, 'adjacent_once')
  assert.equal(parseArgs(args).move, undefined)
  for (const invalid of [
    ['--move', 'adjacent_once'], [...args, '--move', 'arbitrary'],
    [...args, '--move', 'adjacent_once', '--host', 'other'],
    [...args, '--move', 'adjacent_once', '--move', 'adjacent_once']
  ]) assert.throws(() => parseArgs(invalid))
  const { step, offer, probe, snapshot, command } = adjacentFixture()
  assert.ok(offer())
  const witness = probe()
  for (const change of [
    { witness: 'other' }, { step_seq: undefined }, { step_seq: 4 }, { action_id: 'two:start' },
    { control: 'back' }, { pulse_ms: undefined }, { remaining: 0.5 }
  ]) assert.equal(step.admit(snapshot(), witness, { ...command, ...change }), false)
  for (const change of [
    { step_seq: true }, { step_seq: 0 }, { step_seq: 1.5 }, { step_seq: null },
    { control: 'left' }, { remaining: undefined }, { target: [0, 0, 0] }
  ]) assert.throws(() => parseCommand({ ...command, ...change }))
  const fresh = snapshot()
  fresh.actor.spawn_seq = 4
  assert.equal(step.admit(fresh, witness, command), false)
  assert.equal(step.admit(snapshot(), witness, command), false)
})

test('adjacent_once: a phase change or any loss during a pulse releases once and retires the site', () => {
  for (const cause of [
    b => b._client.emit('start_configuration'),
    b => b._client.emit('position'),
    b => b.emit('forcedMove'),
    b => b._client.emit('entity_velocity', { entityId: 1 }),
    b => b.emit('blockUpdate', null, { position: new Position(2, -1, 0) }),
    b => b.emit('entityMoved', { position: b.entity.position.offset(2, 0, 0) }),
    (b, put) => { put(1, -1, 0, 'unloaded'); b.emit('physicsTick') },
    b => {
      b.physics = { playerSpeed: 0.1, movementSpeedAttribute: 'speed' }
      b.entity.attributes = { speed: { value: 0.6, modifiers: [] } }
      b.emit('entityAttributes', b.entity)
    }
  ]) {
    const { bot, put, snapshot, command } = adjacentFixture()
    Object.setPrototypeOf(bot, EventEmitter.prototype)
    bot._client = new EventEmitter()
    bot._client.state = 'play'
    let released = 0
    const step = adjacentOnce(bot, { active: () => true, stop: () => released++ })
    bot.emit('inject_allowed')
    assert.ok(step.project(snapshot(), 3))
    const witness = { id: command.witness, footing: step.project(snapshot(), 4) }
    assert.ok(step.admit(snapshot(), witness, command))
    cause(bot, put)
    assert.equal(released, 1)
    bot._client.emit('finish_configuration')
    bot.emit('forcedMove')
    assert.equal(step.project(snapshot(), 5), null)
    assert.equal(step.admit(snapshot(), witness, command), false)
    assert.equal(released, 1)
  }
})

test('server configuration cannot resurrect a prior proposal, or grant outside play', () => {
  const { bot, snapshot, command } = adjacentFixture()
  Object.setPrototypeOf(bot, EventEmitter.prototype)
  bot._client = new EventEmitter()
  bot._client.state = 'configuration'
  const step = adjacentOnce(bot, { stop: assert.fail })
  bot.emit('inject_allowed')
  assert.equal(step.project(snapshot(), 2), null)
  bot._client.state = 'play'
  assert.ok(step.project(snapshot(), 3))
  const witness = { id: command.witness, footing: step.project(snapshot(), 4) }
  bot._client.emit('start_configuration')
  bot._client.emit('finish_configuration')
  assert.equal(step.admit(snapshot(), witness, command), false)
  assert.equal(step.project(snapshot(), 5), null)
})

test('a temporary speed, game or lane column change retires only the affected proposal', () => {
  for (const issued of [false, true]) {
    for (const invalidate of [
      b => b.emit('chunkColumnUnload', new Position(-16, 0, 0)),
      b => b.emit('chunkColumnUnload', new Position(0, 0, 0)),
      b => { b.game.gameMode = 'spectator'; b.emit('game'); b.game.gameMode = 'survival' },
      b => { b.game.dimension = 'end'; b.emit('game'); b.game.dimension = 'overworld' },
      ...[{ value: 0.8, modifiers: [] }, { value: 0.1, modifiers: [{ amount: 0.75 }] }].map(speed => b => {
        b.entity.attributes = { 'generic.movement_speed': speed }
        b.emit('entityAttributes', b.entity)
        delete b.entity.attributes
      })
    ]) {
      const { bot, command, snapshot } = adjacentFixture()
      // Both feet are in column -1; only the overrun cell lies in column 0.
      bot.entity.position = new Position(-1.5, 0, 0.5)
      Object.setPrototypeOf(bot, EventEmitter.prototype)
      bot._client = new EventEmitter()
      bot._client.state = 'play'
      let releases = 0
      const step = adjacentOnce(bot, { active: () => issued, stop: () => releases++ })
      bot.emit('inject_allowed')
      assert.ok(step.project(snapshot(), 3))
      bot.emit('chunkColumnUnload', new Position(0, 0, 16))
      bot.emit('game')
      const witness = { id: command.witness, footing: step.project(snapshot(), 4) }
      assert.ok(witness.footing)
      if (issued) assert.ok(step.admit(snapshot(), witness, command))
      invalidate(bot)
      assert.equal(releases, Number(issued))
      assert.equal(step.admit(snapshot(), witness, command), false)
      assert.equal(step.project(snapshot(), 5), null)
    }
  }
})

test('observed steps use a new accepted settled stance, including partial progress in the same cell', () => {
  const { bot, snapshot, command } = adjacentFixture(Math.PI)
  const step = observedSteps(bot, null, walkColumns)
  const parse = raw => parseCommand(raw, 'observed_steps')
  const initial = { dx: 0, dz: 1, source_seq: 3, issued: false, walk: { control: 'forward', observed: null } }
  assert.deepEqual(step.project(snapshot(), 3), initial)
  const firstProbe = { id: 'one:before', footing: step.project(snapshot(), 4) }
  assert.equal(step.admit(snapshot(), firstProbe, parse(command)), true)

  // Actual locked-adapter walking displacement: first foot rests at z=1.141819,
  // not at the centre of the new cell. The second may stop in that same cell.
  bot.entity.position = bot.entity.position.offset(0, 0, 0.6418188768690334)
  const old = { ...initial, issued: true }
  assert.deepEqual(step.project(snapshot(), 5), old)
  assert.equal(step.project(snapshot(), 6, 'one:next', 3), null) // no STOP yet
  step.noteStop({ action_id: 'other:stop', witness: 'one:before' })
  assert.equal(step.project(snapshot(), 7, 'one:next', 3), null)
  step.noteStop({ action_id: 'one:stop', witness: 'one:before' })
  assert.deepEqual(step.project(snapshot(), 8, 'one:after:5'), old)
  assert.equal(step.project(snapshot(), 9, 'one:next', 2), null)
  const next = { ...initial, source_seq: 10 }
  assert.deepEqual(step.project(snapshot(), 10, 'one:next', 3), next)
  assert.equal(step.project(snapshot(), 11, 'one:next', 3), null) // no replay
  const secondProbe = { id: 'two:before', footing: step.project(snapshot(), 12) }
  assert.deepEqual(secondProbe.footing, next)
  assert.equal(step.admit(snapshot(), firstProbe, parse(command)), false)
  const second = parse({ ...command, action_id: 'two:start', witness: 'two:before', step_seq: 10 })
  assert.equal(step.admit(snapshot(), secondProbe, second), true)
  bot.entity.position = bot.entity.position.offset(0, 0, 0.6418188768690334)
  assert.equal(Math.floor(bot.entity.position.z), 1)
  step.noteStop({ action_id: 'two:stop', witness: 'two:before' })
  assert.deepEqual(step.project(snapshot(), 13, 'two:after:6'), { ...next, issued: true })
  assert.deepEqual(step.project(snapshot(), 14, 'two:next', 10), { ...initial, source_seq: 14 })
})

test('observed steps refuse missing progress, unsafe next lane and a replaced actor', () => {
  for (const change of ['stalled', 'hazard-ahead', 'trailing-unloaded', 'actor', 'not-quiet', 'closed']) {
    const { bot, put, snapshot, command } = adjacentFixture(Math.PI)
    const step = observedSteps(bot, null, walkColumns)
    step.project(snapshot(), 3)
    const witness = { id: 'one:before', footing: step.project(snapshot(), 4) }
    assert.equal(step.admit(snapshot(), witness, parseCommand(command, 'observed_steps')), true)
    if (change !== 'stalled') bot.entity.position = bot.entity.position.offset(0, 0, 0.6418188768690334)
    step.noteStop({ action_id: 'one:stop', witness: 'one:before' })
    if (change === 'hazard-ahead') put(0, -1, 3, 'magma_block')
    if (change === 'trailing-unloaded') put(0, -1, 0, 'unloaded')
    if (change === 'actor') bot.entity.uuid = 'replacement'
    if (change === 'not-quiet') bot.entity.velocity.x = 0.1
    if (change === 'closed') step.close()
    const next = step.project(snapshot(), 5, 'one:next', 3)
    if (change === 'hazard-ahead') assert.equal(next.walk.control, 'left')
    else assert.equal(next, null, change)
  }
})

test('only negotiated observed steps accept a typed settled source on correlated observe', () => {
  const config = parseArgs(['--port', '25579', '--version', '1.21.8', '--move', 'observed_steps'])
  assert.equal(config.move, 'observed_steps')
  const req = { type: 'observe', request_id: 'one:next', settled_step: 3 }
  assert.deepEqual(parseCommand(req, config.move), req)
  for (const mode of ['off', 'adjacent_once', 'home_corridor']) assert.throws(() => parseCommand(req, mode))
  for (const settled_step of [true, 0, -1, 1.5, Number.MAX_SAFE_INTEGER + 1]) {
    assert.throws(() => parseCommand({ ...req, settled_step }, config.move))
  }
  assert.throws(() => parseCommand({ type: 'observe', settled_step: 3 }, config.move))
})
function normalFixture (yaw = 0, loaded = () => true, born = () => null) {
  const { bot, put, snapshot } = adjacentFixture(yaw)
  Object.setPrototypeOf(bot, EventEmitter.prototype)
  bot._client = new EventEmitter()
  bot._client.state = 'play'
  let active = false, stops = 0
  const pulse = { active: () => active, stop () { active = false; stops++ } }
  const step = observedSteps(bot, pulse, { ...walkColumns, has: loaded }, born)
  bot.emit('inject_allowed')
  return { bot, put, snapshot, step, active: v => { active = v }, stops: () => stops }
}

function startWalk (step, snapshot, source, control, id = 'one') {
  const witness = { id: id + ':before', footing: step.project(snapshot(), source + 1) }
  const command = {
    effect: 'set_control', type: 'effect', action_id: id + ':start', witness: witness.id,
    step_seq: source, remaining: 1, pulse_ms: 200, state: true, control
  }
  return { witness, command }
}

test('normal walking uses the exact observed yaw, not a cardinal/cell-center assumption', () => {
  const { bot, put, step, snapshot } = normalFixture(0.35)
  bot.entity.position = new Position(0.29, 0, 0.66)
  put(0, -1, 0, 'sand')
  const view = step.project(snapshot(), 3)
  assert.equal(view.walk.control, 'forward')
  assert.equal(view.walk.observed, null)
  assert.ok(Math.abs(view.dx + Math.sin(0.35)) < 1e-12)
  assert.ok(Math.abs(view.dz + Math.cos(0.35)) < 1e-12)
  const { command, witness } = startWalk(step, snapshot, 3, 'forward')
  assert.equal(step.admit(snapshot(), witness, command), true)
})

test('normal walking keeps a separately safe side when the forward lane is a hole, liquid or unreadable', () => {
  for (const [level, block] of [[-1, 'air'], [0, 'water'], [1, 'stone'], [1, 'unloaded'], [-1, 'magma_block']]) {
    const { step, snapshot, put } = normalFixture(0)
    put(0, level, -1, block)
    const side = step.project(snapshot(), 3)
    assert.deepEqual(side, { source_seq: 3, dx: -1, dz: 0, issued: false,
      walk: { control: 'left', observed: null } })
    const { command, witness } = startWalk(step, snapshot, 3, 'left')
    assert.throws(() => parseCommand(command, 'adjacent_once'))
    assert.throws(() => parseCommand(command, 'home_corridor'))
    assert.equal(step.admit(snapshot(), witness, { ...command, control: 'right' }), false)
    assert.equal(step.admit(snapshot(), witness, parseCommand(command, 'observed_steps')), true)
  }
  const unknown = normalFixture(0, p => p.x === 0 && p.z === 0)
  assert.equal(unknown.step.project(unknown.snapshot(), 3), null)
})

test('normal walking tolerates an off-lane actor but avoids overlap at issuance', () => {
  const { bot, step, snapshot } = normalFixture(0)
  const sheep = bot.entities[7] = { id: 7, type: 'mob', name: 'sheep', width: 0.7, height: 1,
    position: bot.entity.position.offset(4, 0, 0) }
  const directed = step.project(snapshot(), 3)
  assert.deepEqual(directed.walk, { control: 'right', observed: { source: 'nearby', kind: 'sheep' } })
  const { command, witness } = startWalk(step, snapshot, 3, 'right')
  sheep.position = bot.entity.position.offset(1, 0, 0)
  // No packet or notifier is needed to reject an already stale probe.
  assert.equal(step.admit(snapshot(), witness, command), false)
  const fallback = step.project(snapshot(), 5)
  assert.equal(fallback.walk.control, 'forward')
  assert.equal(fallback.source_seq, 5)
})

test('a correlated LOOK can label a direction but cannot qualify unreadable or blocked ground', () => {
  const { bot, step, snapshot, put } = normalFixture(0, undefined, e => ({ bornAt: e.born }))
  const sheep = bot.entities[7] = { id: 7, type: 'mob', name: 'sheep', width: 0.7, height: 1, born: 2,
    position: bot.entity.position.offset(0, 0, -28) }
  const withFocus = () => ({ ...snapshot(), look_focus: { level: 'overworld', epoch: 1, yaw: 0, sample: {
    witness: 'lookup:before', entities: [{ id: 7, kind: 'sheep', born_seq: 2, ...sheep.position }]
  } } })
  assert.equal(step.project(withFocus(), 3, 'other:after:0').walk.observed, null)
  const aimed = step.project(withFocus(), 4, 'lookup:after:0')
  assert.deepEqual(aimed.walk, { control: 'forward', observed: { source: 'look', kind: 'sheep' } })
  put(0, 1, -1, 'unloaded')
  const other = step.project(snapshot(), 5)
  assert.deepEqual(other.walk, { control: 'left', observed: null })
  put(0, 1, -1, 'air')
  sheep.born = 6
  assert.equal(step.project(withFocus(), 6, 'lookup:after:0').walk.observed, null)
})

test('a revoked started lane releases, forbids replay, and only correlated STOP read offers a fresh side', () => {
  const { bot, step, snapshot, put, active, stops } = normalFixture(0)
  assert.ok(step.project(snapshot(), 3))
  const { command, witness } = startWalk(step, snapshot, 3, 'forward')
  assert.ok(step.admit(snapshot(), witness, command))
  active(true)
  put(0, -1, -1, 'air')
  bot.emit('blockUpdate', null, { position: new Position(0, -1, -1) })
  assert.equal(stops(), 1)
  assert.equal(step.project(snapshot(), 5), null)
  assert.equal(step.project(snapshot(), 6, 'one:next', 3), null)
  step.noteStop({ action_id: 'other:stop', witness: witness.id })
  assert.equal(step.project(snapshot(), 7, 'one:next', 3), null)
  step.noteStop({ action_id: 'one:stop', witness: witness.id })
  assert.equal(step.project(snapshot(), 8, 'other:next', 3), null)
  const next = step.project(snapshot(), 9, 'one:next', 3)
  assert.deepEqual(next.walk, { control: 'left', observed: null })
  assert.equal(next.source_seq, 9)
  assert.equal(step.project(snapshot(), 10, 'one:next', 3), null)
  assert.equal(step.admit(snapshot(), witness, command), false)
  assert.equal(stops(), 1)
})

test('never chooses immediate reverse over another unvisited clear direction', () => {
  const { bot, step, snapshot, put } = normalFixture(0)
  step.project(snapshot(), 3)
  const { command, witness } = startWalk(step, snapshot, 3, 'forward')
  assert.ok(step.admit(snapshot(), witness, command))
  bot.entity.position = bot.entity.position.offset(0, 0, -0.7)
  step.noteStop({ action_id: 'one:stop', witness: witness.id })
  // Further forward is blocked, and back points into the cell just left.
  put(0, 1, -3, 'stone')
  assert.equal(step.project(snapshot(), 5, 'one:next', 3).walk.control, 'left')
})

test('directional qualification is read-only, scoped to :before and negotiated observed steps', () => {
  const req={type:'observe',request_id:'evade:before',retreat_direction:[1,0]}
  assert.deepEqual(parseCommand(req,'observed_steps'),req)
  for (const mode of ['off','adjacent_once','home_corridor']) assert.throws(()=>parseCommand(req,mode))
  for (const d of [[],[1,1],[0,0],[true,0],[null,1],'forward']) {
    assert.throws(()=>parseCommand({...req,retreat_direction:d},'observed_steps'))
  }
  assert.throws(()=>parseCommand({...req,request_id:'evade:next'},'observed_steps'))
  assert.throws(()=>parseCommand({...req,settled_step:1},'observed_steps'))
})
