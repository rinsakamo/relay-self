// Optional npm run test:locked after installing the exact lockfile.
// Real Mineflayer plugins, fake EventEmitter transport only. No client/server.
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'
import { adjacentOnce } from './v02_route.mjs'
import { attachHealthSynchronizedSpawnListeners, attachRestoreInventoryGate, attachSelfDamage, attachAttackCue, attachIncomingCue, createControlPulse, entityBinding, observedDamageSubjects } from './bridge_hooks.mjs'
import { publicChat } from './v02_chat.mjs'
import { droppedObjects } from './v02_objects.mjs'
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

function oxygenFixture (onOxygenChange = () => {}) {
  const bot = fixture()
  bot.version = '1.21.8'
  bot._client.write = () => {}
  require('mineflayer/lib/plugins/entities')(bot, {})
  require('mineflayer/lib/plugins/breath')(bot)
  require('mineflayer/lib/plugins/health')(bot, { respawn: true })
  require('mineflayer/lib/plugins/inventory')(bot, { hideErrors: true })
  require('mineflayer/lib/plugins/simple_inventory')(bot)
  let admitted = 0
  const gate = attachRestoreInventoryGate(bot, () => { admitted++ }, undefined, undefined, null,
    () => onOxygenChange(snapshotFromBot(bot, undefined, gate)))
  attachHealthSynchronizedSpawnListeners(bot, gate.ready, () => {})
  const send = (kind, fields) => bot._client.emit(kind, fields)
  const health = n => send('update_health', { health: n, food: 10, foodSaturation: 2 })
  bot.emit('inject_allowed')
  send('login', { entityId: 1 })
  const sync = () => {
    bot.entity.position.set(2, 64, 3)
    send('position', { x: 2, y: 64, z: 3, flags: { x: false, y: false, z: false } })
    send('window_items', { windowId: 0, items: Array.from({ length: 46 }, () => ({ itemCount: 0 })) })
    send('held_item_slot', { slot: 0 })
    health(20)
  }
  const airKey = bot.registry.entitiesByName.player.metadataKeys.indexOf('air_supply')
  assert.equal(bot.registry.entitiesByName.zombie.metadataKeys.indexOf('air_supply'), airKey)
  const entry = (value, type = 'int') => ({ key: airKey, type, value })
  const air = (id, ticks, type) => send('entity_metadata', { entityId: id, metadata: [entry(ticks, type)] })
  const snapshot = () => snapshotFromBot(bot, undefined, gate)
  bot.entities[2] = { id: 2, name: 'zombie', type: 'hostile', metadata: [] }
  return { bot, gate, send, health, sync, air, entry, snapshot, admits: () => admitted }
}

test('pinned Mineflayer peer air cannot replace the admitted Self air reading', () => {
  const { bot, gate, sync, air, snapshot } = oxygenFixture()
  air(1, 300) // Existing Mineflayer cache predates this body's admission.
  sync()
  assert.equal(bot.oxygenLevel, 20)
  assert.equal(snapshot().oxygen_level, null)
  air(2, -12)
  assert.equal(bot.oxygenLevel, -1)
  assert.equal(snapshot().oxygen_level, null)

  air(1, 240)
  const known = snapshot()
  assert.equal(known.oxygen_level, 16)
  air(2, -12)
  assert.equal(bot.oxygenLevel, -1)
  assert.deepEqual(snapshot(), known)
  air(2, 300)
  assert.equal(bot.oxygenLevel, 20)
  assert.deepEqual(snapshot(), known)
  assert.equal(gate.handKnown(), true)
  assert.equal(known.health, 20)
  assert.deepEqual(known.position, { x: 2, y: 64, z: 3 })
})

test('only genuine own depletion is zero; malformed observations leave other fields intact', () => {
  const { sync, air, send, entry, snapshot } = oxygenFixture()
  sync()
  air(1, 1)
  let expected = snapshot()
  assert.equal(expected.oxygen_level, 1 / 15)
  send('entity_metadata', { entityId: 1, metadata: [] })
  assert.deepEqual(snapshot(), expected)
  air(1, 0)
  assert.deepEqual(snapshot(), { ...expected, oxygen_level: 0 })
  air(1, -12)
  assert.deepEqual(snapshot(), { ...expected, oxygen_level: 0 })
  air(1, 15, 'byte')
  assert.deepEqual(snapshot(), { ...expected, oxygen_level: null })
  for (const invalid of [NaN, Infinity, 1.5, '300', 2147483648, -2147483649]) {
    air(1, 45)
    assert.equal(snapshot().oxygen_level, 3)
    air(1, invalid)
    assert.deepEqual(snapshot(), { ...expected, oxygen_level: null })
  }
  send('entity_metadata', { entityId: 1, metadata: [entry(90), entry(120)] })
  assert.deepEqual(snapshot(), { ...expected, oxygen_level: null })
  air(1, 300)
  assert.deepEqual(snapshot(), { ...expected, oxygen_level: 20 })
})

test('applied own oxygen changes publish a stationary body sample immediately', () => {
  const observations = []
  const { bot, send, sync, health, air, entry, snapshot } = oxygenFixture(row => observations.push(row))
  air(1, 300) // pre-admission, no fabricated full oxygen
  sync()
  assert.deepEqual(observations, [])
  const initial = { ...bot.entity.position }
  air(2, 30) // peer triggers the pinned plugin's global breath, never our publication
  assert.deepEqual(observations, [])
  air(1, 240)
  assert.equal(observations.length, 1)
  assert.equal(observations.at(-1).oxygen_level, 16)
  air(1, 240) // identical applied row is not a new observation
  send('entity_metadata', { entityId: 1, metadata: [] })
  air(2, 300)
  assert.equal(observations.length, 1)
  air(1, 150) // alone, without health, move, inventory, or other callbacks
  assert.equal(observations.length, 2)
  assert.equal(observations.at(-1).oxygen_level, 10)
  assert.deepEqual({ ...bot.entity.position }, initial)
  assert.deepEqual(observations.at(-1), snapshot())
  // A contradictory own sample invalidates an earlier value, but duplicate
  // invalid/unknown rows do not flood the ordinary observation stream.
  send('entity_metadata', { entityId: 1, metadata: [entry(45), entry(60)] })
  air(1, 45, 'byte')
  assert.deepEqual(observations.map(row => row.oxygen_level), [16, 10, null])
  air(1, 0)
  air(1, -12) // same normalized zero
  health(0)
  air(1, 300)
  send('respawn', {})
  air(1, 225)
  sync()
  assert.deepEqual(observations.map(row => row.oxygen_level), [16, 10, null, 0])
  assert.equal(snapshot().oxygen_level, null)
  air(1, 75)
  assert.equal(observations.at(-1).oxygen_level, 5)
  send('start_configuration', {})
  air(1, 60)
  send('entity_destroy', { entityIds: [1] })
  air(1, 15)
  assert.deepEqual(observations.map(row => row.oxygen_level), [16, 10, null, 0, 5])
})

test('own air is invalidated by death, same-ID respawn, configuration and actor loss', () => {
  const { bot, gate, send, health, sync, air, snapshot, admits } = oxygenFixture()
  sync()
  const actor = bot.entity
  air(1, 150)
  assert.equal(snapshot().oxygen_level, 10)
  health(0)
  air(1, 300)
  assert.equal(snapshot().oxygen_level, null)
  send('respawn', {})
  air(1, 225)
  sync()
  assert.equal(admits(), 2)
  assert.equal(bot.entity, actor)
  assert.equal(bot.oxygenLevel, 15)
  assert.equal(snapshot().oxygen_level, null)
  air(1, 60)
  assert.equal(snapshot().oxygen_level, 4)
  send('start_configuration', {})
  air(1, 300)
  assert.equal(snapshot().oxygen_level, null)
  assert.equal(gate.handKnown(), true) // No change to the unrelated hand gate.
  health(0)
  send('respawn', {})
  sync()
  assert.equal(admits(), 3)
  assert.equal(snapshot().oxygen_level, null)
  air(1, 75)
  assert.equal(snapshot().oxygen_level, 5)
  send('entity_destroy', { entityIds: [1] })
  assert.equal(gate.currentSelf(), false)
  assert.equal(gate.oxygenLevel(), null)
  air(1, 300)
  assert.equal(gate.oxygenLevel(), null)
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

test('pinned drop packets publish fresh item type only after the same server birth', () => {
  const bot = fixture()
  bot.version = '1.21.8'
  bot._client.write = () => {}
  bot.health = 20
  bot.food = 18
  bot.foodSaturation = 0
  bot.time = { timeOfDay: 100, day: 0, isDay: true }
  bot.inventory = { items: () => [] }
  require('mineflayer/lib/plugins/entities')(bot)
  let next = 2
  const gate = attachRestoreInventoryGate(bot, () => {}, () => {}, () => {}, () => next)
  const observer = droppedObjects(bot, gate.serverIncarnation)
  const read = () => observer.read(snapshotFromBot(bot, undefined, gate).nearby_entities, next++)
  const rows = []
  let live = false
  bot.on('entitySpawn', entity => {
    if (live && entity.name === 'item') rows.push(read()) // Like the ordinary bridge observation.
  })
  bot.once('inject_allowed', () => {
    bot._client.on('entity_metadata', packet => {
      if (observer.appliedMetadata(packet) && live) rows.push(read())
    })
  })
  bot.emit('inject_allowed')
  bot._client.emit('login', { entityId: 1 })
  bot.entity.position.set(0, 64, 0)
  const spawn = () => bot._client.emit('spawn_entity', {
    entityId: 7, objectUUID: other, type: bot.registry.entitiesByName.item.internalId,
    x: 1, y: 64, z: 0, yaw: 0, pitch: 0
  })
  const Item = require('prismarine-item')(bot.registry)
  const slot = bot.registry.supportFeature('metadataIxOfItem')
  const metadata = (name, key = slot) => bot._client.emit('entity_metadata', {
    entityId: 7,
    metadata: [{
      key, type: 'item_stack',
      value: Item.toNotch(new Item(bot.registry.itemsByName[name].id, 1))
    }]
  })
  spawn()
  const firstEntity = bot.entities[7], firstBirth = gate.serverIncarnation(firstEntity)
  metadata('apple')
  spawn()
  const secondBirth = gate.serverIncarnation(bot.entities[7])
  assert.equal(bot.entities[7], firstEntity)
  assert.notEqual(firstBirth, secondBirth)
  assert.equal(firstBirth.bornAt, secondBirth.bornAt, 'readiness prevented any sequence advance')
  assert.equal(firstEntity.getDroppedItem().name, 'apple', 'pinned plugin retains the old slot')
  assert.deepEqual(rows, [])
  live = true
  assert.deepEqual(read(), [{ entity_id: 7, born_seq: 2, item: null }],
    'the unobserved replacement did not inherit the item even with exactly the same wire seq')
  metadata('apple')
  assert.deepEqual(rows.at(-1), [{ entity_id: 7, born_seq: 2, item: 'apple' }])
  metadata('apple')
  assert.equal(rows.length, 1, 'no duplicate metadata observation')
  const priorEntity = bot.entities[7], replacement = next
  spawn()
  assert.equal(bot.entities[7], priorEntity)
  assert.deepEqual(rows.at(-1), [])
  assert.deepEqual(read(), [{ entity_id: 7, born_seq: replacement, item: null }])
  const waiting = rows.length
  metadata('bread', slot + 1) // Mineflayer emits broad itemDrop for this too.
  assert.equal(rows.length, waiting)
  assert.equal(bot.entities[7].getDroppedItem().name, 'apple')
  assert.deepEqual(read(), [{ entity_id: 7, born_seq: replacement, item: null }],
    'the unrelated slot did not revalidate the old item')
  metadata('bread')
  assert.deepEqual(rows.at(-1), [{ entity_id: 7, born_seq: replacement, item: 'bread' }])
  bot._client.emit('entity_metadata', {
    entityId: 7, metadata: [{ key: slot, type: 'varint', value: 0 }]
  })
  assert.deepEqual(rows.at(-1), [{ entity_id: 7, born_seq: replacement, item: null }],
    'an unsupported overwrite of the actual slot invalidates the previously confirmed name')
  bot.emit('death')
  assert.deepEqual(read(), [])
})

test('actor admission scopes early confirmed births exactly once and separates new incarnations', () => {
  const bot = new EventEmitter()
  bot._client = new EventEmitter()
  bot.version = '1.21.8'
  bot.entity = {id:1,uuid:'self',type:'player'}
  bot.entities = {1:bot.entity}
  let seq=2
  const raw = (id,uuid) => {
    bot.entities[id] = {id,uuid}
    bot.emit('entitySpawn',bot.entities[id])
  }
  bot._client.on('spawn_entity', p=>raw(p.entityId,p.objectUUID))
  const gate=attachRestoreInventoryGate(bot,()=>{},undefined,undefined,()=>seq)
  bot.emit('inject_allowed')
  bot._client.emit('login',{entityId:1})
  bot._client.emit('spawn_entity',{entityId:7,objectUUID:'pig'})
  const early=bot.entities[7]
  assert.equal(gate.serverBirth(early),2)
  seq=6
  gate.admitBody(seq)
  const scope=gate.serverIncarnation(early)
  assert.equal(scope.bornAt,6)
  seq=15
  assert.equal(gate.serverBirth(early),6)
  assert.equal(gate.serverIncarnation(early),scope)
  bot._client.emit('spawn_entity',{entityId:7,objectUUID:'pig2'})
  const curr=bot.entities[7]
  assert.notEqual(gate.serverIncarnation(curr),scope)
  assert.equal(gate.serverBirth(curr),15)
  bot.entities[9]={id:9,uuid:'unknown'}
  bot.emit('entitySpawn',bot.entities[9])
  assert.equal(gate.serverBirth(bot.entities[9]),undefined)
  gate.admitBody(20)
  assert.equal(gate.serverBirth(curr),20)
  assert.notEqual(gate.serverIncarnation(curr),scope)
})

test('generic packet causation is distinct from melee candidacy and requires a published subject', () => {
  const bot = fixture()
  bot.version = '1.21.8'
  bot._client.write = () => assert.fail('observation cannot write')
  require('mineflayer/lib/plugins/entities')(bot)
  const protocol = require('minecraft-protocol')
  const config = { version: bot.version, state: 'play' }
  const serialize = protocol.createSerializer({ ...config, isServer: true })
  const deserialize = protocol.createDeserializer(config)
  let seq = 2, actor, subjects = new Map()
  const seen = []
  const gate = attachRestoreInventoryGate(bot, () => {}, undefined, undefined, () => seq)
  attachSelfDamage(bot, () => gate.currentSelf() ? { actor, subjects } : null,
    gate.serverBirth, row => { seen.push(row);seq++ })
  bot.emit('inject_allowed')
  bot._client.emit('login', { entityId: 1 })
  actor = entityBinding(bot.entity, 1)

  function spawn(entityId, name, uuid=other) {
    bot._client.emit('spawn_entity', {
      entityId, objectUUID:uuid, type:bot.registry.entitiesByName[name].internalId,
      x:10,y:64,z:0,yaw:0,pitch:0
    })
    seq++
    return bot.entities[entityId]
  }
  function publish(entities, ready=true) {
    subjects = observedDamageSubjects(bot, {
      readiness:{nearby:ready},
      nearby_entities:entities.map(e=>({id:e.id,name:e.name??null,type:e.type??null,born_seq:gate.serverBirth(e)}))
    },seq,actor,gate.serverBirth)
    seq++
  }
  function damage(cause,direct,expected=null,extra={}) {
    const fields={entityId:1,sourceTypeId:0,sourceCauseId:cause,sourceDirectId:direct,...extra}
    const data=serialize.createPacketBuffer({name:'damage_event',params:fields})
    bot._client.emit('damage_event',deserialize.parsePacketBuffer(data).data.params)
    assert.equal(seen.at(-1).source_entity_id,expected?.id??null)
    assert.equal(seen.at(-1).source_seen_since,expected?gate.serverBirth(expected):null)
  }
  let skeleton=spawn(7,'skeleton')
  const arrow=spawn(8,'arrow','12345678-1234-4321-abcd-098765432999')
  damage(8,9) // Received registry alone is not an observed causal subject.
  publish([skeleton])
  assert.equal(subjects.size,1)
  damage(8,9,skeleton) // Causal subject, not direct projectile or melee candidate.
  damage(8,8,skeleton)
  damage(8,0)
  damage(8,10)
  damage(8,9,null,{sourcePosition:{x:1,y:64,z:0}})
  damage(9,9) // Arrow was not a published causal subject.
  publish([arrow])
  damage(8,9)
  publish([skeleton],false)
  damage(8,9,skeleton) // Positive subject survives partial neighborhood coverage.
  const partial = { readiness: { nearby: false },
    nearby_entities: [{id: skeleton.id, name: skeleton.name, type: skeleton.type, born_seq: 0}] }
  assert.equal(observedDamageSubjects(bot, partial, seq, actor, gate.serverBirth).size, 0)
  partial.nearby_entities[0].born_seq = gate.serverBirth(skeleton)
  assert.equal(observedDamageSubjects(bot, partial, seq, entityBinding({...bot.entity}, actor.since), gate.serverBirth).size, 0)
  assert.equal(observedDamageSubjects(bot, {...partial, actor: {entity_id: actor.id, spawn_seq: seq+1}},
    seq, actor, gate.serverBirth).size, 0)
  publish([skeleton])
  // Same numeric ID and UUID reused: prior published birth is not authority.
  skeleton=spawn(7,'skeleton')
  damage(8,9)
  publish([skeleton])
  damage(8,9,skeleton)
  bot._client.emit('entity_destroy',{entityIds:[8]})
  damage(8,9) // Direct entity has vanished, so keep cause unknown.
  damage(8,8,skeleton)
  bot.emit('death')
  assert.equal(gate.serverBirth(skeleton),undefined)
})

test('positive positional recovery of a retained unbound entity never mints a new incarnation', () => {
  const bot = fixture()
  bot.version = '1.21.8'
  bot._client.write = () => assert.fail('CPU positional observation cannot write')
  require('mineflayer/lib/plugins/entities')(bot)
  bot.health = 20
  bot.food = 20
  bot.foodSaturation = 5
  bot.inventory = { items: () => [] }
  const diagnostics = [], changes = []
  let seq = 1
  const gate = attachRestoreInventoryGate(bot, () => {}, undefined, undefined, () => seq,
    undefined, row => diagnostics.push(row), () => changes.push(snapshotFromBot(bot, undefined, gate)))
  bot.emit('inject_allowed')
  bot._client.emit('login', { entityId: 1 })
  bot.entity.position.set(0, 64, 0)
  gate.admitBody(seq)
  const spawn = (id, x) => bot._client.emit('spawn_entity', {
    entityId: id, objectUUID: other, type: bot.registry.entitiesByName.zombie.internalId,
    x, y: 64, z: 0, yaw: 0, pitch: 0
  })
  const sync = (id, x) => bot._client.emit('sync_entity_position', {
    entityId: id, x, y: 64, z: 0, dx: 0, dy: 0, dz: 0, yaw: 0, pitch: 0
  })
  const snapshot = () => snapshotFromBot(bot, undefined, gate)
  spawn(7, 40)
  assert.equal(changes.length, 0, 'far already bound birth has no local generation to republish')
  const previous = bot.entities[7]
  assert.equal(gate.serverBirth(previous), 1)
  assert.equal(snapshot().readiness.nearby, true)
  bot.emit('death')
  bot.emit('respawn')
  seq = 100
  gate.admitBody(seq)
  assert.equal(gate.currentEntity(previous), false)
  assert.equal(gate.positionCurrent(previous), false)
  assert.equal(gate.serverBirth(previous), undefined)
  assert.equal(snapshot().readiness.nearby, false)
  const count = diagnostics.length
  for (let i = 0; i < 100; i++) snapshot()
  assert.equal(diagnostics.length, count, 'unchanged observation gap does not spray diagnostics')
  bot._client.emit('rel_entity_move', { entityId: 7, dX: 4096, dY: 0, dZ: 0, onGround: false })
  assert.equal(gate.positionCurrent(previous), false)
  assert.equal(snapshot().readiness.nearby, false)
  assert.equal(changes.length, 0, 'delta cannot mint fresh geometry')
  sync(7, 40)
  assert.equal(changes.length, 1)
  assert.equal(changes.at(-1).readiness.nearby, true)
  for (let i = 0; i < 100; i++) sync(7, 40)
  assert.equal(changes.length, 1, 'unchanged server position cannot spray cognition wakes')
  assert.equal(gate.positionCurrent(previous), true)
  assert.equal(snapshot().readiness.nearby, true)
  assert.equal(gate.currentEntity(previous), false)
  assert.equal(gate.serverBirth(previous), undefined)
  assert.deepEqual(snapshot().nearby_entities, [])
  previous.position.x = 39
  assert.equal(gate.positionCurrent(previous), false)
  assert.equal(snapshot().readiness.nearby, false)
  sync(7, 40)
  assert.equal(gate.positionCurrent(previous), true)
  sync(7, 17)
  assert.equal(changes.length, 2, 'sync after lost witness reopens once, outside change does not')
  bot._client.emit('rel_entity_move', { entityId: 7, dX: -8192, dY: 0, dZ: 0, onGround: false })
  assert.equal(changes.length, 3, 'fresh-bound relative step crosses local relevance boundary')
  assert.equal(changes.at(-1).readiness.nearby, false)
  bot._client.emit('entity_teleport', { entityId: 7, x: 3, y: 64, z: 0, yaw: 0, pitch: 0 })
  assert.equal(changes.length, 3)
  assert.equal(snapshot().readiness.nearby, false)
  assert.deepEqual(snapshot().nearby_entities.map(r => [r.id, r.name, r.type, r.born_seq]), [[7, null, null, 0]])
  sync(7, 40)
  assert.equal(snapshot().readiness.nearby, true)
  // The same raw object may survive a World handoff, without its coordinates.
  bot.world = {}
  assert.equal(gate.positionCurrent(previous), false)
  assert.equal(snapshot().readiness.nearby, false)
  sync(7, 40)
  assert.equal(snapshot().readiness.nearby, true)
  bot.entities = { ...bot.entities }
  assert.equal(gate.positionCurrent(previous), false)
  assert.equal(snapshot().readiness.nearby, false)
  sync(7, 40)
  assert.equal(snapshot().readiness.nearby, true)
  seq++
  const beforeSpawn = changes.length
  spawn(7, 3)
  assert.equal(changes.length, beforeSpawn + 1)
  assert.deepEqual(changes.at(-1).nearby_entities.map(r => [r.id, r.born_seq]), [[7, 101]])
  assert.equal(snapshot().readiness.nearby, true)
  assert.deepEqual(snapshot().nearby_entities.map(r => [r.id, r.born_seq]), [[7, 101]])
  assert.deepEqual(diagnostics.at(-1).reasons, { registry: 0, position_unknown: 0,
    local_unbound: 0, local_identity: 0, outside_unbound: 0, truncated: 0 })
  bot._client.emit('start_configuration')
  assert.equal(gate.currentEntity(bot.entities[7]), false)
  assert.equal(gate.positionCurrent(bot.entities[7]), false)
  assert.equal(snapshot().readiness.nearby, false)
})

test('arm swing only emits a positive published incarnation without implying damage', () => {
  const bot = new EventEmitter()
  bot.entity = {id:1, uuid:'own', position:{x:0,y:64,z:0}}
  const actor = entityBinding(bot.entity,1)
  const source = {id:7, uuid:'other', position:{x:1,y:64,z:0}}
  bot.entities = {1:bot.entity, 7:source}
  let live = true
  let subjects = new Map()
  const rows=[]
  attachAttackCue(bot,()=>live?{actor,subjects}:null,e=>e===source?2:1,e=>rows.push(e))
  bot.emit('entitySwingArm',source)
  subjects.set(7,entityBinding(source,2))
  bot.emit('entitySwingArm',bot.entity)
  bot.emit('entitySwingArm',{...source})
  bot.emit('entitySwingArm',source)
  const expected = {actor:{entity_id:1,spawn_seq:1},source_entity_id:7,source_seen_since:2,signal:'SWING'}
  assert.deepEqual(rows,[{...expected,toward_self:null}])
  source.yaw=Math.PI/2
  bot.emit('entitySwingArm',source)
  source.yaw=-Math.PI/2
  bot.emit('entitySwingArm',source)
  source.yaw=0
  bot.emit('entitySwingArm',source)
  assert.deepEqual(rows,[null,true,false,null].map(toward_self=>({...expected,toward_self})))
  source.position.x=0
  bot.emit('entitySwingArm',source)
  assert.equal(rows.at(-1).toward_self,null)
  source.position.x=17
  bot.emit('entitySwingArm',source)
  source.position.x=1
  live=false
  bot.emit('entitySwingArm',source)
  assert.equal(rows.length,5)
})

test('incoming cues require applied source displacement and exact published actor, not own approach or stationary danger',()=>{
  const bot=new EventEmitter()
  bot.entity={id:1,uuid:'own',position:{x:0,y:64,z:0}}
  const actor=entityBinding(bot.entity,1)
  const source={id:7,uuid:'s',type:'hostile',position:{x:8,y:64,z:0}}
  bot.entities={1:bot.entity,7:source}
  const subjects=new Map([[7,entityBinding(source,2)]])
  const rows=[]; let scope='one', tick=0,birth=2
  attachIncomingCue(bot,()=>({actor,subjects,scope}),e=>e===source?birth:1,e=>rows.push(e),()=>tick+=20)
  const move=(x,z=0)=>{source.position.x=x;source.position.z=z;bot.emit('entityMoved',source)}
  move(8);bot.entity.position.x=2;move(8);assert.equal(rows.length,0)
  move(8,1);assert.equal(rows.length,0) // sideways
  move(7,1);assert.equal(rows[0].signal,'INCOMING_MOTION')
  move(6,1);assert.equal(rows.length,1) // same episode
  move(12,1);move(9,1);assert.equal(rows.length,2) // observed withdrawal then new approach
  scope='two';move(8,1);assert.equal(rows.length,2)
  birth=3;move(7,1);assert.equal(rows.length,2) // stale published incarnation
  subjects.set(7,entityBinding(source,3));source.type='projectile'
  move(6,1);move(5,1);assert.equal(rows.at(-1).signal,'INCOMING_OBJECT')
  assert.equal(rows.at(-1).source_seen_since,3)
  bot.emit('death');move(4,1);assert.equal(rows.length,3)
})
