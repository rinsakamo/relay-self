import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'
import { parseArgs } from './protocol.mjs'
import { homeChannel, paperHome } from './v02_paper_home.mjs'

const require = createRequire(import.meta.url)
const own = '12345678-1234-4321-abcd-098765432100'

function fixture () {
  const bot = new EventEmitter()
  const client = bot._client = new EventEmitter()
  const wire = [], seen = []
  client.uuid = own
  client.state = 'play'
  client.write = (type, value) => wire.push({ type, ...value })
  bot.entity = { id: 4, position: { x: -0.2, y: 64, z: 9.3 } }
  let now = 1000
  let actor = {}
  paperHome(bot, () => actor, value => seen.push(value), () => now)
  bot.emit('inject_allowed')
  function tick (ms = 0) {
    now += ms
    bot.emit('physicsTick')
  }
  function source (mutate = () => {}, from = wire.at(-1)) {
    const data = Buffer.alloc(37)
    from.data.copy(data, 0, 0, 4)
    data.writeInt32BE(4, 4)
    Buffer.from(own.replaceAll('-', ''), 'hex').copy(data, 8)
    data.writeInt32BE(-1, 24)
    data.writeInt32BE(64, 28)
    data.writeInt32BE(9, 32)
    data[36] = 1
    const packet = { channel: homeChannel, data }
    mutate(packet)
    client.emit('custom_payload', packet)
  }
  return { wire, seen, bot, client, tick, source, replace: () => { actor = {} } }
}

test('Paper home mode is explicit and cannot bind a default, external or wrong-version target', () => {
  const local = ['--life-view', 'paper_home_v1', '--version', '1.21.8', '--port', '25579']
  assert.equal(parseArgs(local).life_view, 'paper_home_v1')
  assert.throws(() => parseArgs(local.slice(0, 4)))
  assert.throws(() => parseArgs([...local, '--host', '0.0.0.0']))
  assert.throws(() => parseArgs([...local, '--version', '1.21.7']))
})

test('the fixed channel reuses the pinned 1.21.8 play custom payload bytes, not Chat', () => {
  const { wire, seen, tick, source } = fixture()
  tick()
  assert.equal(wire.length, 2)
  assert.equal(wire[0].channel, 'minecraft:register')
  assert.equal(wire[0].data.toString(), homeChannel)
  assert.equal(wire[1].channel, homeChannel)
  assert.equal(wire[1].data.length, 4)
  const { createSerializer } = require('minecraft-protocol')
  const serializer = createSerializer({ state: 'play', version: '1.21.8' })
  for (const { type, channel, data } of wire) {
    const buffer = serializer.createPacketBuffer({ name: type, params: { channel, data } })
    assert.deepEqual(buffer.subarray(-data.length), data)
  }
  source()
  source() // one accepted observation only
  assert.deepEqual(seen, [true])
  tick(499)
  assert.equal(wire.length, 2)
  tick(1)
  assert.equal(wire.length, 3)
  source(packet => { packet.data[36] = 0 })
  assert.deepEqual(seen, [true, false])
})

test('no Paper evidence from a stale, foreign, malformed or incompatible acquisition', () => {
  const mutants = [
    f => f.source(p => { p.channel = 'other:home' }),
    f => f.source(p => { p.data = p.data.subarray(0, 36) }),
    f => f.source(p => { p.data.writeUInt32BE(99, 0) }),
    f => f.source(p => { p.data.writeInt32BE(2, 4) }),
    f => f.source(p => { p.data[8] = 0 }),
    f => f.source(p => { p.data.writeInt32BE(8, 32) }),
    f => f.source(p => { p.data[36] = 2 }),
    f => { f.tick(401); f.source() },
    f => { f.replace(); f.source() },
    f => { f.client.emit('respawn'); f.source() },
    f => { f.client.emit('position'); f.source() },
    f => { f.client.emit('start_configuration'); f.source() },
    f => { f.client.state = 'configuration'; f.source() },
    f => { f.bot.emit('death'); f.source() },
    f => { f.bot.emit('end'); f.source() }
  ]
  for (const mutate of mutants) {
    const f = fixture()
    f.tick()
    mutate(f)
    assert.deepEqual(f.seen, [])
  }
})

test('the first missing reply expires readback without a resend of its ticket', () => {
  const f = fixture()
  f.tick()
  f.source()
  f.tick(500)
  const departed = f.wire.at(-1)
  f.tick(401)
  f.source(() => {}, departed)
  assert.deepEqual(f.seen, [true, false])
  f.tick(99)
  assert.equal(f.wire.length, 4)
  assert.notEqual(f.wire.at(-1).data.readUInt32BE(), departed.data.readUInt32BE())
  f.source()
  assert.deepEqual(f.seen, [true, false, true])
})
