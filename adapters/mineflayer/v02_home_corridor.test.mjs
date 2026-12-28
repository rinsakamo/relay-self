import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import test from 'node:test'
import { parseArgs, parseCommand } from './protocol.mjs'

const base = ['--host', '127.0.0.1', '--port', '25579', '--username', 'C1Trial', '--version', '1.21.8']
const mode = ['--move', 'home_corridor', '--life-view', 'paper_home_return_v1']

test('the corridor is explicitly negotiated, not an expansion of adjacent_once', () => {
  assert.equal(parseArgs([...base, ...mode]).move, 'home_corridor')
  assert.throws(() => parseArgs([...base, ...mode.slice(0, 2)]))
  assert.throws(() => parseArgs([...base, ...mode, '--chat', 'receive']))
  assert.throws(() => parseArgs([...base, ...mode, '--host', '0.0.0.0']))
  assert.throws(() => parseArgs([...base, ...mode, '--port', '25565']))
  const cmd = { type: 'effect', action_id: 'a:start', effect: 'set_control',
    control: 'back', pulse_ms: 200, state: true, witness: 'a:before', remaining: 0.7, step_seq: 2 }
  assert.throws(() => parseCommand(cmd))
  assert.equal(parseCommand(cmd, 'home_corridor').control, 'back')
})

class Point {
  constructor (x, y, z) { Object.assign(this, { x, y, z }) }
  offset (dx, dy, dz) { return new Point(this.x + dx, this.y + dy, this.z + dz) }
  floored () { return new Point(...[this.x, this.y, this.z].map(Math.floor)) }
}
function scenario (homeCorridor, start = 0.5) {
  const bot = new EventEmitter()
  const entity = { id: 4, type: 'player', uuid: 'actor', yaw: Math.PI,
    position: new Point(0.5, -60, start), velocity: new Point(0, 0, 0), effects: {}, onGround: true }
  const palette = ['air', 'oak_planks', 'stone']
  const shapes = [[0, 0, 0, 1, 1, 1]]
  const registry = { blocksByStateId: Object.fromEntries(palette.map((name, i) =>
    [i, { name, shapes: name === 'air' ? [] : shapes }])) }
  Object.assign(bot, { registry, entity, entities: { 4: entity }, game: { gameMode: 'survival' }, world: {},
    health: 20, physicsEnabled: true, _client: Object.assign(new EventEmitter(), {state: 'play'}),
    getControlState: () => false, blockAt: p => ({
      name: p.y !== -61 ? 'air' : p.z === 1 ? 'oak_planks' : 'stone',
      position: p, stateId: p.y !== -61 ? 0 : p.z === 1 ? 1 : 2, shapes: p.y === -61 ? shapes : []
    }) })
  const snap = () => ({
    actor: { entity_id: 4, spawn_seq: 1 }, position: entity.position, health: 20,
    readiness: { nearby: true }, time: { day: 0, time_of_day: 12800 },
    nearby_entities: [], nearby_entities_coverage: { source_scope: 'mineflayer_entity_registry',
      max_distance: 16, max_entities: 16, candidate_count: 0, truncated: false }
  })
  const access = (present) => ({ level: 'minecraft:overworld', pad: [0, -60, 1],
    present, forward_clear: !present })
  const columns = { level: () => 'minecraft:overworld', has: () => true }
  let cutoff = 0
  const route = homeCorridor(bot, columns, { stop: () => { cutoff++ }, active: () => true })
  const position = z => { entity.position = positionAt(z) }
  const positionAt = z => new Point(0.5, -60, z)
  const project = (seq, request, site = null) => route.project(snap(), seq, request, site)
  const startLeg = (name, row, control, remaining, site = null) => route.admit(snap(), site,
    { id: name + ':before', footing: row }, { witness: name + ':before',
      action_id: name + ':start', step_seq: row?.source_seq, control, pulse_ms: 200,
      remaining, state: true })
  const stop = name => route.noteStop({ action_id: name + ':stop', witness: name + ':before' })
  return { bot, entity, access, position, project, startLeg, stop, cutoff: () => cutoff }
}

test('isolated native corridor has one entrance, witnessed departure, and one return', async () => {
  const { homeCorridor } = await import('./v02_home_corridor.mjs')
  const c = scenario(homeCorridor)
  const enter = c.project(2, 'a:before')
  assert.equal(enter.leg, 'enter')
  assert.equal(c.startLeg('a', enter, 'back', 1), false)
  assert.equal(c.startLeg('a', enter, 'forward', 1), true)
  c.position(1.14)
  assert.equal(c.project(3, 'a:after:0', c.access(true))?.leg, 'enter')
  c.stop('wrong')
  assert.equal(c.project(4, undefined, c.access(true))?.issued, true)
  c.stop('a')
  assert.equal(c.project(5, undefined)?.issued, true)
  const leave = c.project(6, 'b:before', c.access(true))
  assert.equal(leave.leg, 'leave')
  assert.equal(c.project(7, 'a:after:1', c.access(true))?.leg, 'enter')
  assert.equal(c.startLeg('b', leave, 'back', 0.64, c.access(true)), true)
  c.position(0.47)
  c.stop('b')
  const back = c.project(8, 'c:before', c.access(false))
  assert.equal(back.leg, 'return')
  assert.equal(c.project(9, 'b:after:1', c.access(false))?.leg, 'leave')
  assert.equal(c.startLeg('c', back, 'forward', 1.03, c.access(false)), true)
  c.position(1.2)
  c.stop('c')
  assert.equal(c.project(10, 'c:after:0', c.access(true))?.leg, 'return')
  assert.equal(c.project(11, undefined, c.access(true))?.issued, true)
  assert.equal(c.startLeg('c', back, 'forward', 1.03, c.access(false)), false)
})

test('gate will not use a new actor or stack another operation after losing the lane', async () => {
  const { homeCorridor } = await import('./v02_home_corridor.mjs')
  const c = scenario(homeCorridor)
  const enter = c.project(2, 'a:before')
  assert.equal(c.startLeg('a', enter, 'forward', 1), true)
  c.position(2.01)
  c.bot.emit('physicsTick')
  assert.equal(c.cutoff(), 1)
  c.position(0.5)
  assert.equal(c.project(3, undefined), null)
  const another = scenario(homeCorridor)
  const first = another.project(2, 'b:before')
  another.bot.emit('forcedMove')
  assert.equal(another.startLeg('b', first, 'forward', 1), false)
})

test('native START still needs the same actor, current pad, and the same four cells', async () => {
  const { homeCorridor } = await import('./v02_home_corridor.mjs')
  const actor = scenario(homeCorridor)
  const a = actor.project(2, 'a:before')
  actor.bot.entity = { ...actor.entity }
  actor.bot.entities[4] = actor.bot.entity
  assert.equal(actor.startLeg('a', a, 'forward', 1), false)
  const cells = scenario(homeCorridor)
  const b = cells.project(2, 'b:before')
  const old = cells.bot.blockAt
  cells.bot.blockAt = p => p.z === -1 ? null : old(p)
  assert.equal(cells.startLeg('b', b, 'forward', 1), false)
  const unregistered = scenario(homeCorridor)
  const c = unregistered.project(2, 'c:before')
  assert.equal(unregistered.startLeg('c', c, 'forward', 1), true)
  unregistered.position(1.1)
  unregistered.stop('c')
  assert.equal(unregistered.project(3, undefined, { ...unregistered.access(true), pad: [1, -60, 1] }).issued, true)
})
