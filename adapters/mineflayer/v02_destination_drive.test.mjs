import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import test from 'node:test'
import { parseCommand, snapshotFromBot } from './protocol.mjs'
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
  function start (row, id, accepted = true, destination) {
    const witness = { id: id + ':before', footing: project(id + ':before') }
    assert.equal(steps.admit(snapshot(), witness, {
      witness: witness.id, action_id: id + ':start', step_seq: row.source_seq,
      pulse_ms: 200, state: true, control: row.walk.control, remaining: 1, ...(destination === undefined ? {} : { destination })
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


test('fixed destination uses one start across ticks, stops and retires only on linked read', () => {
  const f = fixture(9)
  const row = f.project()
  const target = key(row.walk.destination)
  f.start(row, 'drive', true, target)
  delete f.bot.entities[7] // Original place remains usable; no pursuit.
  for (let tick = 0; tick < 40 && !f.stopped(); tick++) {
    f.setClock(tick * 50)
    f.move(row, 0.2)
    f.bot.emit('physicsTick')
  }
  assert.equal(f.stopped(), 1)
  for (const request of ['other:watch:0', 'drive:watch:01', 'drive:watch:128']) {
    assert.equal(f.steps.driveStatus(request), null)
  }
  assert.deepEqual(f.steps.driveStatus('drive:watch:3'), { target, status: 'ARRIVED' })
  assert.equal(f.project(), null)
  f.stop('drive')
  assert.equal(f.project('unrelated:next', row.source_seq, target), null)
  assert.equal(f.steps.driveStatus('drive:watch:4').status, 'ARRIVED')
  assert.equal(f.project('drive:next', row.source_seq, target), null)
  assert.deepEqual(f.steps.destinationStatus(), { target, status: 'ARRIVED' })
  assert.equal(f.steps.driveStatus('drive:watch:5'), null)
  delete f.bot.entities[7]
  assert.ok(f.project())
})

for (const [label, update, reason] of [
  ['unread corridor', f => f.put(0, 0, -2, 'unloaded'), 'UNKNOWN'],
  ['wall', f => f.put(0, 0, -2, 'stone'), 'BLOCKED'],
  ['no progress', f => f.setClock(1200), 'NO_PROGRESS'],
  ['deadline', f => f.setClock(15000), 'LIMIT'],
  ['forced move', f => f.bot.emit('forcedMove'), 'INTERRUPTED'],
]) test('destination drive stops for ' + label, () => {
  const f = fixture(9)
  const row = f.project()
  const target = key(row.walk.destination)
  f.start(row, 'drive', true, target)
  if (label !== 'no progress') f.move(row, 0.15)
  update(f)
  f.bot.emit('physicsTick')
  assert.equal(f.stopped(), 1)
  assert.deepEqual(f.steps.driveStatus('drive:watch:0'), { target, status: reason })
})

test('wrong destination cannot start', () => {
  const f = fixture(9)
  const row = f.project()
  f.start(row, 'drive', false, 'place:9:0:0:-9')
  assert.equal(f.steps.driveStatus('drive:watch:0'), null)
})


test('an arrival with a changed settled height becomes unconfirmed', () => {
  const f = fixture(4)
  const row = f.project()
  const target = key(row.walk.destination)
  f.start(row, 'drive', true, target)
  delete f.bot.entities[7]
  for (let tick = 0; tick < 20 && !f.stopped(); tick++) {
    f.setClock(tick * 50)
    f.move(row, 0.2)
    f.bot.emit('physicsTick')
  }
  assert.equal(f.steps.driveStatus('drive:watch:0').status, 'ARRIVED')
  f.stop('drive')
  f.bot.entity.position = f.bot.entity.position.offset(0, 0.5, 0)
  assert.equal(f.project('drive:next', row.source_seq, target), null)
  assert.deepEqual(f.steps.destinationStatus(), { target, status: 'UNKNOWN' })
})

test('frontier wire is canonical, observed_steps only, and bound to exactly this source', () => {
  const command = { type: 'effect', effect: 'set_control', witness: 'f:before',
    action_id: 'f:start', step_seq: 3, control: 'forward', pulse_ms: 200, state: true,
    remaining: 1, destination: 'frontier:3:16' }
  const parse = (cmd, mode = 'observed_steps') => parseCommand(cmd, mode)
  assert.equal(parse(command).destination, 'frontier:3:16')
  assert.equal(parse({...command,control:'right',destination:'frontier:3:right:16'}).destination,'frontier:3:right:16')
  for (const destination of ['frontier:3:left:16','frontier:2:right:16',
    'frontier:03:right:16','frontier:3:right:17','frontier:3:jump:16']) {
    assert.throws(()=>parse({...command,control:'right',destination}))
  }
  for (const destination of ['frontier:2:16', 'frontier:03:16', 'frontier:3:17',
    'frontier:3:16:0', 'frontier:9007199254740993:16']) {
    assert.throws(() => parse({ ...command, destination }))
  }
  assert.throws(() => parse(command, 'adjacent_once'))
})

test('frontier has no fallback to a legacy unsteerable direct pulse', () => {
  const f = fixture()
  delete f.bot.entities[7]
  const row = f.project()
  assert.equal(row.walk.destination, undefined)
  assert.equal(Object.hasOwn(row.walk,'frontiers'),false)
  f.start(row, 'frontier', false, `frontier:${row.source_seq}:16`)
  assert.equal(f.steps.driveStatus('frontier:watch:0'), null)
  assert.equal(f.stopped(), 0)
  assert.ok(f.project())
})

test('frontier cannot borrow earlier source or supply a custom range', () => {
  const f = fixture()
  const row = f.project()
  f.start(row, 'stale', false, `frontier:${row.source_seq - 1}:16`)
  f.start(row, 'altered', false, `frontier:${row.source_seq}:8`)
})
