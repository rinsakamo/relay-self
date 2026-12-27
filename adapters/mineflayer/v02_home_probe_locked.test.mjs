// The existing Mineflayer chunk reader serves both the life ray and C1 pad
// probe. Keep this test offline; no connection, controls or server is started.
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'
import { loadedLifeColumns } from './v02_bed.mjs'
import { registeredPadProbe } from './v02_home_probe.mjs'

const require = createRequire(import.meta.url)
const registry = require('prismarine-registry')('1.21.8')
const { Vec3 } = require('vec3')
const Chunk = require('prismarine-chunk')(registry)

test('current pad and forward read require real same-level loaded Mineflayer columns', () => {
  const bot = new EventEmitter()
  const client = bot._client = new EventEmitter()
  client.state = 'play'
  client.write = () => assert.fail('readback must not write to the server')
  bot.registry = registry
  bot.supportFeature = registry.supportFeature
  bot.game = { dimension: 'overworld', gameMode: 'survival', minY: -64, height: 384 }
  bot.health = 20
  bot.physicsEnabled = true
  bot.getControlState = () => false
  bot.entity = {
    id: 4, position: new Vec3(16.5, -60, 0.5), velocity: new Vec3(0, 0, 0),
    onGround: true, yaw: -Math.PI / 2, effects: {}
  }
  bot.entities = { 4: bot.entity }
  require('mineflayer/lib/plugins/blocks')(bot, { version: '1.21.8', respawn: true })
  const columns = loadedLifeColumns(bot)
  const read = registeredPadProbe(bot, columns)
  const level = name => ({ worldState: { name, dimension: 0 } })
  const load = x => {
    const column = new Chunk({ minY: -64, worldHeight: 384 })
    const put = (lx, name) => column.setBlockStateId(new Vec3(lx, -61, 0),
      registry.blocksByName[name].minStateId)
    if (x === 0) put(15, 'stone')
    else {
      put(0, 'oak_planks')
      put(1, 'stone')
    }
    client.emit('map_chunk', { x, z: 0, chunkData: column.dump() })
  }
  const snap = () => ({
    actor: { entity_id: 4, spawn_seq: 1 }, health: 20, position: bot.entity.position,
    readiness: { nearby: true }
  })
  bot.emit('inject_allowed')
  client.emit('login', level('minecraft:home_level'))
  load(0)
  load(1)
  read.confirmVisited(snap())
  assert.deepEqual(read.read(snap()), {
    level: 'minecraft:home_level', pad: [16, -60, 0], present: true, forward_clear: false
  })
  bot.entity.position = new Vec3(15.5, -60, 0.5)
  assert.equal(read.read(snap())?.forward_clear, true)
  client.emit('unload_chunk', { chunkX: 1, chunkZ: 0 })
  assert.equal(read.read(snap()), null)
  load(1)
  assert.equal(read.read(snap())?.forward_clear, true)
  client.emit('respawn', level('minecraft:other_level'))
  load(1)
  assert.equal(read.read(snap()), null)
})
