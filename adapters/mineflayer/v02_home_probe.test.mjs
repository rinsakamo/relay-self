import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import test from 'node:test'
import { registeredPadProbe } from './v02_home_probe.mjs'

const point = (x, y, z) => ({
  x, y, z,
  floored () { return point(Math.floor(x), Math.floor(y), Math.floor(z)) },
  offset (dx, dy, dz) { return point(x + dx, y + dy, z + dz) }
})

function fixture () {
  const bot = new EventEmitter()
  bot._client = new EventEmitter()
  bot._client.state = 'play'
  bot.game = { gameMode: 'survival' }
  bot.physicsEnabled = true
  bot.world = {}
  bot.health = 20
  bot.getControlState = () => false
  bot.entity = {
    id: 21, position: point(0.5, -60, 1.5), onGround: true, yaw: Math.PI,
    velocity: point(0, 0, 0), effects: {}
  }
  bot.entities = { 21: bot.entity }
  let level = 'minecraft:overworld'
  const loaded = new Set([0, 1, 2])
  const blocks = new Map()
  const registry = {}
  const codes = new Map()
  bot.registry = { blocksByStateId: registry }
  bot.blockAt = p => {
    const name = blocks.get(p.z + ':' + p.y) ??
      (p.y === -61 ? (p.z === 1 ? 'oak_planks' : 'stone') : 'air')
    const shapes = name === 'air' ? [] : [[0, 0, 0, 1, 1, 1]]
    if (!codes.has(name)) {
      codes.set(name, codes.size + 1)
      registry[codes.get(name)] = { name, shapes }
    }
    return { name, position: p, stateId: codes.get(name), shapes }
  }
  const columns = { level: () => level, has: p => loaded.has(p.z) }
  const probe = registeredPadProbe(bot, columns)
  bot.emit('inject_allowed')
  const snapshot = (spawn = 1) => ({
    actor: { entity_id: bot.entity.id, spawn_seq: spawn }, health: 20, position: bot.entity.position,
    readiness: { nearby: true }
  })
  return { bot, loaded, blocks, probe, snapshot, setLevel: v => { level = v } }
}

test('requires the real HOME mark; ordinary probes read fresh stance and clear forward cells', () => {
  const { bot, probe, snapshot, blocks, loaded } = fixture()
  assert.equal(probe.read(snapshot()), null)
  probe.confirmVisited(snapshot())
  const present = probe.read(snapshot())
  assert.deepEqual(present, {
    level: 'minecraft:overworld', pad: [0, -60, 1], present: true, forward_clear: false
  })
  bot.entity.position = point(0.5, -60, 0.5)
  assert.deepEqual(probe.read(snapshot()), { ...present, present: false, forward_clear: true })
  bot.entity.yaw = 0
  assert.equal(probe.read(snapshot())?.forward_clear, false)
  bot.entity.yaw = Math.PI
  blocks.set('2:-60', 'stone')
  assert.equal(probe.read(snapshot())?.forward_clear, false)
  blocks.delete('2:-60')
  loaded.delete(1)
  assert.equal(probe.read(snapshot()), null)
  loaded.add(1)
  assert.equal(probe.read(snapshot())?.forward_clear, true)
  blocks.set('1:-59', 'stone')
  assert.equal(probe.read(snapshot()), null)
  bot.entity.position = point(0.5, -60, 1.5)
  assert.equal(probe.read(snapshot()), null) // Even at the old cell, geometry is not arrival.
})

test('no qualification across forced relocation, a new body or a different level', () => {
  for (const reset of ['forcedMove', 'death', 'actor', 'level']) {
    const { bot, probe, snapshot, setLevel } = fixture()
    probe.confirmVisited(snapshot())
    assert.equal(probe.read(snapshot())?.present, true)
    if (reset === 'actor') assert.equal(probe.read(snapshot(2)), null)
    else if (reset === 'level') setLevel('minecraft:other')
    else bot.emit(reset)
    assert.equal(probe.read(snapshot()), null)
  }
})

test('registered visit binds actual safe pad material and refuses later replacement', () => {
  const { bot, probe, snapshot, blocks } = fixture()
  blocks.set('1:-61', 'stone_bricks')
  assert.equal(probe.read(snapshot()), null)
  probe.confirmVisited(snapshot())
  assert.equal(probe.read(snapshot())?.present, true)
  bot.entity.position = point(0.5, -60, 0.5)
  assert.equal(probe.read(snapshot())?.forward_clear, true)
  blocks.set('1:-61', 'packed_mud')
  assert.equal(probe.read(snapshot()), null)
})
