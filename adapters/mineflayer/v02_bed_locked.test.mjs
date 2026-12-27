// Exact Mineflayer 4.39 geometry and chunk handlers, without a Minecraft connection.
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'
import { observeBed } from './v02_bed.mjs'

const require = createRequire(import.meta.url)
const registry = require('prismarine-registry')('1.21.8')
const { Vec3 } = require('vec3')
const Chunk = require('prismarine-chunk')(registry)

test('loaded visible bed is read-only and a new level must reload both columns', () => {
  const bot = new EventEmitter()
  const client = bot._client = new EventEmitter()
  client.write = () => assert.fail('bed observation must not write to Minecraft')
  bot.registry = registry
  bot.supportFeature = registry.supportFeature
  bot.game = { dimension: 'overworld', minY: -64, height: 384 }
  bot.entity = { id: 4, position: new Vec3(15.5, 63.625, 0.5), height: 1.62, yaw: -Math.PI / 2, pitch: -0.1 }
  for (const plugin of ['blocks', 'ray_trace', 'bed', 'digging']) {
    require('mineflayer/lib/plugins/' + plugin)(bot, { version: '1.21.8', respawn: true })
  }
  const capture = observeBed(bot)
  const level = name => ({ worldState: { name, dimension: 0 } })
  const bed = registry.blocksByName.red_bed.minStateId
  const load = (x, state) => {
    const column = new Chunk({ minY: -64, worldHeight: 384 })
    if (state !== undefined) column.setBlockStateId(new Vec3(0, 65, 0), state)
    client.emit('map_chunk', { x, z: 0, chunkData: column.dump() })
  }
  assert.equal(capture(), null)
  bot.emit('inject_allowed')
  client.emit('login', level('test:a'))
  load(0)
  load(1)
  assert.equal(capture(), null)
  load(1, bed + 2)
  assert.equal(capture(), true)
  load(1, bed)
  assert.equal(capture(), null) // foot
  load(1, bed + 3)
  assert.equal(capture(), null) // occupied
  load(1, bed + 2)
  assert.equal(capture(), true)
  client.emit('respawn', level('test:b'))
  assert.equal(capture(), null)
  load(1, bed + 2)
  assert.equal(capture(), null) // stale eye column
  load(0)
  assert.equal(capture(), true)
  client.emit('unload_chunk', { chunkX: 0, chunkZ: 0 })
  assert.equal(capture(), null)
  load(0)
  assert.equal(capture(), true)
  load(1, registry.blocksByName.stone.minStateId)
  assert.equal(capture(), null)
})
