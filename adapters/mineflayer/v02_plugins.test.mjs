// Optional npm run test:locked after installing the exact lockfile.
// Real Mineflayer plugins, fake EventEmitter transport only. No client/server.
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'
import { adjacentOnce } from './v02_route.mjs'
import { attachHealthSynchronizedSpawnListeners, attachRestoreInventoryGate, attachSelfDamage, createControlPulse, entityBinding } from './bridge_hooks.mjs'
import { publicChat } from './v02_chat.mjs'
import { snapshotFromBot } from './protocol.mjs'

const require = createRequire(import.meta.url)
assert.equal(require('mineflayer/package.json').version, '4.39.0')
const own = '12345678-1234-4321-abcd-098765432100'
const other = '12345678-1234-4321-abcd-098765432101'

function fixture () {
  const registry = require('prismarine-registry')('1.21.8')
  registry.loadDimensionCodec(registry.loginPacket.dimensionCodec['minecraft:chat_type'])
  const bot = new EventEmitter()
  bot.registry = registry
  bot.supportFeature = registry.supportFeature
  bot._client = new EventEmitter()
  bot.player = { uuid: own }
  bot.entity = { id: 1, type: 'player' }
  return bot
}

test('pinned health plugin initializes once and restores on the first positive packet after each death', () => {
  const bot = fixture()
  bot._client.write = () => {}
  require('mineflayer/lib/plugins/health')(bot, { respawn: true })
  const events = []
  const ready = []
  for (const name of ['health', 'spawn', 'death', 'respawn']) bot.on(name, () => events.push(name))
  attachHealthSynchronizedSpawnListeners(bot, () => ready.push(bot.health), () => {})
  const update = health => bot._client.emit('update_health', { health, food: 16, foodSaturation: 1 })
  update(20)
  assert.deepEqual(events.splice(0), ['spawn', 'health'])
  for (const health of [19, 18]) {
    update(0)
    bot._client.emit('respawn', {})
    update(health)
    assert.deepEqual(events.splice(0), ['health', 'death', 'respawn', 'health', 'spawn'])
  }
  assert.deepEqual(ready, [20, 19, 18])
})

test('pinned chat plugin recognizes public registry data and exact echo, not private or ambiguous types', () => {
  const bot = fixture()
  const sends = []
  const seen = []
  bot._client.chat = text => sends.push(text)
  require('mineflayer/lib/plugins/chat')(bot, { defaultChatPatterns: false })
  const channel = publicChat(bot, 'reply_public', (type, fields) => seen.push({ type, ...fields }), () => true, () => 100)
  const types = bot.registry.chatFormattingById
  function line (text, name = 'minecraft:chat', sender = other, extras = {}) {
    const id = Object.keys(types).find(k => types[k].name === name)
    assert.ok(id)
    bot._client.emit('playerChat', {
      plainMessage: text, type: { chatType: Number(id) }, sender,
      senderName: JSON.stringify({ text: 'Friend' }), targetName: JSON.stringify({ text: 'Team' }),
      verified: false, ...extras
    })
  }
  line('こんにちは　今どこ？')
  line('private', 'minecraft:msg_command_incoming')
  line('team', 'minecraft:team_msg_command_incoming')
  line('decorated', 'minecraft:chat', other, { unsignedContent: JSON.stringify({ text: 'modified' }) })
  line('disguised', 'minecraft:chat', null)
  line('prefix', 'minecraft:chat', other, { formattedMessage: JSON.stringify({ text: 'prefix', extra: [{ text: 'tail' }] }) })
  assert.deepEqual(seen, [{ type: 'public_speech', text: 'こんにちは 今どこ？', sender: other }])
  channel.reply({ input_seq: 1, request_id: 'one', text: '近くだよ！', expires_at: 850 })
  line('近くだよ！', 'minecraft:msg_command_incoming', own)
  assert.equal(seen.length, 1)
  line('近くだよ！', 'minecraft:chat', own)
  assert.deepEqual(sends, ['近くだよ！'])
  assert.equal(seen.at(-1).status, 'SENT')
  const privateFormat = bot.registry.chatFormattingByName['minecraft:msg_command_incoming']
  privateFormat.formatString = bot.registry.chatFormattingByName['minecraft:chat'].formatString
  line('ambiguous', privateFormat.name)
  line('unsafe', 'minecraft:chat')
  assert.equal(seen.length, 2)
})

test('pinned health, all 46 applied slots and server position are independent of selected hand', () => {
  for (const inventoryFirst of [false, true]) {
    for (const keep of [false, true]) {
      const bot = fixture()
      bot.version = '1.21.8'
      bot.entity.equipment = []
      const { Vec3 } = require('vec3')
      bot.entity.position = new Vec3(0, 0, 0)
      bot.entity.velocity = new Vec3(0, 0, 0)
      bot.entities = { 1: bot.entity }
      bot._client.write = () => {}
      require('mineflayer/lib/plugins/health')(bot, { respawn: true })
      require('mineflayer/lib/plugins/inventory')(bot, { hideErrors: true })
      require('mineflayer/lib/plugins/simple_inventory')(bot)
      require('mineflayer/lib/plugins/physics')(bot, { physicsEnabled: false })
      const release = []
      const gate = attachRestoreInventoryGate(bot, () => {
        release.push(bot.inventory.items().map(item => [item.slot, item.name, item.count]))
      })
      attachHealthSynchronizedSpawnListeners(bot, gate.ready, () => {})
      bot.emit('inject_allowed')
      bot._client.emit('login', { entityId: 1 })
      const update = health => bot._client.emit('update_health', { health, food: 10, foodSaturation: 1 })
      const item = (name, count) => ({ itemCount: count, itemId: bot.registry.itemsByName[name].id, components: [], removeComponents: [] })
      const empty = Array.from({ length: 46 }, () => ({ itemCount: 0 }))
      const previous = [...empty]
      previous[9] = item('bread', 3)
      previous[36] = item('wooden_pickaxe', 1)
      const sync = (items, windowId = 0) => bot._client.emit('window_items', { windowId, items, stateId: 1 })
      const position = (x, flags = { _value: 0, x: false, y: false, z: false }) =>
        bot._client.emit('position', { teleportId: 1, x, y: 64, z: 7, yaw: 0, pitch: 0, flags })
      assert.equal(gate.handKnown(), false)
      bot._client.emit('held_item_slot', { slot: 0 })
      position(20)
      sync(previous)
      update(20)
      assert.deepEqual(release, [[[9, 'bread', 3], [36, 'wooden_pickaxe', 1]]])
      const mob = { id: 7, uuid: 'old', name: 'zombie', type: 'hostile', position: new Vec3(31, 64, 6) }
      bot.entities[7] = mob
      bot.emit('entitySpawn', mob)
      assert.ok(gate.currentEntity(mob))
      update(0)
      sync(previous) // old window, before the respawn marker
      bot._client.emit('respawn', {})
      assert.equal(bot.heldItem.name, 'wooden_pickaxe') // pinned plugin retained the old object
      assert.equal(gate.currentEntity(mob), false)
      if (!inventoryFirst) update(20)
      position(0, { x: true, y: false, z: false })
      position(0, { _value: 1, x: false, y: false, z: false })
      bot.emit('forcedMove')
      if (inventoryFirst) position(31)
      for (const n of [0, 1, 9]) sync(empty.slice(0, n))
      bot._client.emit('set_slot', { windowId: 0, slot: 11, item: empty[0], stateId: 2 })
      sync(empty, 2)
      bot.emit('setWindowItems:0')
      assert.equal(release.length, 1)
      assert.equal(gate.handKnown(), false)
      if (!inventoryFirst) {
        sync(previous)
        assert.equal(release.length, 1)
        sync(empty.slice(0, 45))
        position(31)
      }
      for (const invalid of [
        { ...item('bread', 1), itemId: 123456 },
        { ...item('bread', 1), itemId: 0 },
        item('bread', 65)
      ]) {
        const bad = [...empty]
        bad[9] = invalid
        sync(bad)
        assert.equal(release.length, 1)
      }
      sync(keep ? previous : empty)
      if (inventoryFirst) {
        assert.equal(release.length, 1)
        // A later single-slot update can change the previously applied object.
        bot._client.emit('set_slot', { windowId: 0, slot: 9, item: item('bread', 65), stateId: 2 })
        update(20)
        assert.equal(release.length, 1)
        sync(keep ? previous : empty)
      }
      assert.equal(release.length, 2)
      assert.equal(bot.entity.position.x, 31)
      const current = () => snapshotFromBot(bot, undefined, gate)
      assert.deepEqual(current().readiness, { hand: false, nearby: false })
      assert.deepEqual(current().nearby_entities, [])
      mob.uuid = 'new'
      bot.emit('entitySpawn', mob)
      assert.ok(gate.currentEntity(mob))
      assert.deepEqual(current().readiness, { hand: false, nearby: true })
      assert.equal(current().nearby_entities[0].id, 7)
      mob.uuid = 'changed'
      assert.equal(gate.currentEntity(mob), false)
      assert.deepEqual(release[1], keep ? release[0] : [])
      assert.equal(gate.handKnown(), false)
      bot._client.emit('held_item_slot', { slot: 0 })
      assert.equal(gate.handKnown(), true)
      sync(empty)
      assert.equal(release.length, 2)
    }
  }
})

test('pending join/restore cannot adopt an absent or re-created controlled actor', () => {
  for (const returning of [false, true]) {
    for (const change of ['none', 'destroy', 'reuse', 'removed', 'mutated', 'replaced']) {
      const bot = fixture()
      bot.version = '1.21.8'
      bot._client.write = () => {}
      require('mineflayer/lib/plugins/entities')(bot, {})
      require('mineflayer/lib/plugins/health')(bot, { respawn: true })
      require('mineflayer/lib/plugins/inventory')(bot, { hideErrors: true })
      require('mineflayer/lib/plugins/simple_inventory')(bot)
      let admitted = 0
      const gate = attachRestoreInventoryGate(bot, () => { admitted++ })
      attachHealthSynchronizedSpawnListeners(bot, gate.ready, () => {})
      bot.emit('inject_allowed')
      const send = (kind, fields) => bot._client.emit(kind, fields)
      const health = n => send('update_health', { health: n, food: 10, foodSaturation: 2 })
      send('login', { entityId: 1 })
      function sync () {
        bot.entity.position.set(2, 64, 0)
        send('position', { x: 2, y: 64, z: 0, flags: { x: false, y: false, z: false } })
        send('window_items', { windowId: 0, items: Array.from({ length: 46 }, () => ({ itemCount: 0 })) })
        send('held_item_slot', { slot: 0 })
        health(20)
      }
      if (returning) {
        sync()
        assert.equal(admitted, 1)
        health(0)
        send('respawn', {})
      }
      if (change === 'destroy') send('entity_destroy', { entityIds: [1] })
      if (change === 'reuse') {
        send('spawn_entity', {
          entityId: 1, objectUUID: other, type: bot.registry.entitiesByName.zombie.internalId,
          x: 2, y: 64, z: 0, yaw: 0, pitch: 0
        })
      }
      if (change === 'removed') delete bot.entities[1]
      if (change === 'mutated') bot.entity.uuid = other
      if (change === 'replaced') bot.entity = bot.entities[1] = { ...bot.entity }
      sync()
      assert.equal(admitted, Number(returning) + Number(change === 'none'), change)
      assert.equal(gate.handKnown(), change === 'none', change)
    }
  }
})

test('pinned physics can grant a single grounded adjacent step from normal spawn, with no prior MOVE', () => {
  const bot = fixture()
  bot.version = '1.21.8'
  bot._client.write = () => {} // No network transport.
  bot._client.username = 'RelayTest'
  bot._client.state = 'play'
  bot.world = {}
  bot.game = { gameMode: 'survival', dimension: 'overworld' }
  bot.time = { timeOfDay: 100, day: 0, isDay: true }
  const Block = require('prismarine-block')(bot.registry)
  const { Physics, PlayerState } = require('prismarine-physics')
  const physics = Physics(bot.registry, {})
  bot.blockAt = point => {
    const p = point.floored()
    const type = bot.registry.blocksByName[p.y === 63 ? 'stone' : 'air']
    const block = Block.fromStateId(type.defaultState, 0)
    block.position = p
    return block
  }
  require('mineflayer/lib/plugins/entities')(bot)
  require('mineflayer/lib/plugins/health')(bot, { respawn: true })
  require('mineflayer/lib/plugins/inventory')(bot, { hideErrors: true })
  require('mineflayer/lib/plugins/simple_inventory')(bot)
  require('mineflayer/lib/plugins/physics')(bot, { physicsEnabled: true })
  let ready = false
  const gate = attachRestoreInventoryGate(bot, () => { ready = true })
  attachHealthSynchronizedSpawnListeners(bot, gate.ready, () => {})
  bot.emit('inject_allowed')
  bot._client.emit('login', { entityId: 1 })
  bot._client.emit('position', {
    teleportId: 1, x: 0.5, y: 64, z: 0.5, yaw: 0, pitch: 0,
    flags: { _value: 0, x: false, y: false, z: false }
  })
  bot._client.emit('window_items', { windowId: 0, items: Array.from({ length: 46 }, () => ({ itemCount: 0 })), stateId: 1 })
  bot._client.emit('update_health', { health: 20, food: 20, foodSaturation: 1 })
  assert.equal(ready, true)
  assert.equal(gate.currentSelf(), true)
  const step = adjacentOnce(bot)
  const sample = () => ({
    ...snapshotFromBot(bot, undefined, gate),
    actor: { entity_id: 1, spawn_seq: 1 }
  })
  const tick = () => physics.simulatePlayer(new PlayerState(bot, bot.controlState), { getBlock: bot.blockAt }).apply(bot)
  assert.equal(step.project(sample(), 1), null) // position packet alone is not grounding
  for (let n = 0; n < 5; n++) tick()
  assert.deepEqual(sample().position, { x: 0.5, y: 64, z: 0.5 })
  const first = step.project(sample(), 2)
  assert.deepEqual(first, { source_seq: 2, dx: 0, dz: 1, issued: false })
  const probe = { id: 'first:before', footing: step.project(sample(), 3) }
  const command = {
    action_id: 'first:start', control: 'forward', witness: probe.id, step_seq: 2,
    state: true, remaining: 1, pulse_ms: 200
  }
  assert.equal(step.admit(sample(), probe, command), true)
  const pulse = createControlPulse(bot, assert.fail, () => 1, () => {})
  assert.equal(pulse.start(command.control, command.pulse_ms, command.remaining), true)
  for (let n = 0; n < 3; n++) tick()
  pulse.stop()
  for (let n = 0; n < 45; n++) tick()
  assert.equal(bot.getControlState('forward'), false)
  assert.equal(sample().position.y, 64)
  assert.ok(Math.abs(sample().position.z - 1.5) < 0.45)
  assert.deepEqual(step.project(sample(), 4), { ...first, issued: true })
  assert.equal(step.admit(sample(), probe, command), false)
  bot.emit('end')
})

test('locked Self damage keeps unknown source and fences recycled entity generations', () => {
  const bot = fixture()
  bot.version = '1.21.8'
  bot._client.write = () => assert.fail('observation cannot write')
  require('mineflayer/lib/plugins/entities')(bot)
  const protocol = require('minecraft-protocol')
  const config = { version: bot.version, state: 'play' }
  const serialize = protocol.createSerializer({ ...config, isServer: true })
  const deserialize = protocol.createDeserializer(config)
  let next = 2
  let npc = null
  let actor = null
  let active = true
  const seen = []
  const gate = attachRestoreInventoryGate(bot, () => {}, undefined, undefined, () => next)
  attachSelfDamage(bot, () => active && gate.currentSelf() ? { actor, npc } : null,
    gate.serverBirth, damage => {
      seen.push(damage)
      next++ // one bridge envelope per damage occurrence
    })
  bot.emit('inject_allowed')
  bot._client.emit('login', { entityId: 1 })
  actor = entityBinding(bot.entity, 1)

  function spawn (entityId = 7, uuid = other) {
    bot._client.emit('spawn_entity', {
      entityId, objectUUID: uuid, type: bot.registry.entitiesByName.zombie.internalId,
      x: 1, y: 64, z: 0, yaw: 0, pitch: 0
    })
    return entityBinding(bot.entities[entityId], next++)
  }
  function damage (overrides = {}) {
    const fields = {
      entityId: 1, sourceTypeId: 0, sourceCauseId: 8, sourceDirectId: 8, ...overrides
    }
    const data = serialize.createPacketBuffer({ name: 'damage_event', params: fields })
    const packet = deserialize.parsePacketBuffer(data).data
    assert.equal(packet.name, 'damage_event')
    bot._client.emit(packet.name, packet.params)
  }
  function assertOccurrence (send, source) {
    const cursor = seen.length
    send()
    assert.deepEqual(seen.slice(cursor), [{
      actor: { entity_id: actor.id, spawn_seq: actor.since },
      source_entity_id: source?.id ?? null,
      source_seen_since: source?.since ?? null
    }])
  }

  npc = spawn()
  const object = bot.entities[7]
  bot._client.emit('entity_status', { entityId: 1, entityStatus: 2 })
  bot.emit('entityHurt', bot.entity, object)
  damage({ entityId: 7 })
  assert.deepEqual(seen, [])

  spawn(8, '12345678-1234-4321-abcd-098765432999')
  for (const fields of [
    { sourceCauseId: 0 }, { sourceDirectId: 0 }, { sourceDirectId: 9 },
    { sourceCauseId: 9, sourceDirectId: 9 }, { sourceCauseId: 2, sourceDirectId: 2 },
    { sourcePosition: { x: 0, y: 64, z: 0 } }
  ]) assertOccurrence(() => damage(fields), null)
  assertOccurrence(damage, npc)

  // Repeat the raw spawn with unchanged object, UUID and numeric ID. The
  // old projected candidate cannot attest the source of a later packet.
  bot.once('entitySpawn', entity => {
    const previous = npc
    npc = entityBinding(entity, next)
    assertOccurrence(damage, null) // Public listener, before the raw spawn has completed.
    npc = previous
  })
  const replacement = spawn()
  assert.equal(replacement.entity, object)
  assert.equal(replacement.uuid, npc.uuid)
  assertOccurrence(damage, null)
  npc = replacement
  assertOccurrence(damage, npc)

  bot.on('entityGone', entity => {
    if (entity.id === 7) assertOccurrence(damage, null) // Before registry deletion.
  })
  bot._client.emit('entity_destroy', { entityIds: [7] })
  bot._client.emit('entity_status', { entityId: 7, entityStatus: 2 }) // Placeholder only.
  assert.notEqual(bot.entities[7], object)
  npc = entityBinding(bot.entities[7], next++)
  bot.emit('entitySpawn', bot.entities[7]) // Not a server spawn.
  assertOccurrence(damage, null)

  npc = spawn()
  active = false
  const cursor = seen.length
  damage()
  bot.emit('death')
  assert.equal(gate.serverBirth(npc.entity), undefined)
  damage()
  bot.emit('respawn')
  damage()
  assert.equal(seen.length, cursor)
  actor = entityBinding(bot.entity, next++)
  active = true
  assertOccurrence(damage, null)
  npc = spawn()
  assertOccurrence(damage, npc)
  bot.emit('end')
  damage()
  assert.equal(seen.length, cursor + 2)
})
