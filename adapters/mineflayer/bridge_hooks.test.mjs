import { approachGait, createControlPulse } from './bridge_hooks.mjs'
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import test from 'node:test'

import {
  attachHealthSynchronizedSpawnListeners,
  attachInventoryUpdateListenerAfterInjection,
  entityHurtPayload,
  resolveAttackEntity
} from './bridge_hooks.mjs'

test('inventory listener waits for Mineflayer plugin injection', () => {
  const bot = new EventEmitter()
  let updateCount = 0

  attachInventoryUpdateListenerAfterInjection(bot, () => {
    updateCount += 1
  })

  assert.equal(bot.inventory, undefined)
  assert.equal(bot.listenerCount('inject_allowed'), 1)

  bot.inventory = new EventEmitter()
  bot.emit('inject_allowed')

  assert.equal(bot.listenerCount('inject_allowed'), 0)
  assert.equal(bot.inventory.listenerCount('updateSlot'), 1)

  bot.inventory.emit('updateSlot', 9)
  assert.equal(updateCount, 1)
})

test('missing inventory after injection fails explicitly', () => {
  const bot = new EventEmitter()

  attachInventoryUpdateListenerAfterInjection(bot, () => {})

  assert.throws(
    () => bot.emit('inject_allowed'),
    /inventory unavailable after inject_allowed/
  )
})

test('inventory hook validates its narrow bridge inputs', () => {
  assert.throws(
    () => attachInventoryUpdateListenerAfterInjection({}, () => {}),
    /bot must expose once/
  )

  const bot = new EventEmitter()
  assert.throws(
    () => attachInventoryUpdateListenerAfterInjection(bot, null),
    /listener must be a function/
  )
})

test('spawn observation waits for Mineflayer health initialization only', () => {
  const bot = new EventEmitter()
  const observed = []

  attachHealthSynchronizedSpawnListeners(
    bot,
    () => {
      observed.push({
        kind: 'spawn',
        health: bot.health,
        food: bot.food,
        oxygenLevel: bot.oxygenLevel
      })
    },
    () => {
      observed.push({
        kind: 'health',
        health: bot.health,
        food: bot.food,
        oxygenLevel: bot.oxygenLevel
      })
    }
  )

  bot.emit('spawn')
  assert.deepEqual(observed, [])

  bot.health = 20
  bot.food = 20
  bot.emit('health')

  assert.deepEqual(observed, [
    {
      kind: 'spawn',
      health: 20,
      food: 20,
      oxygenLevel: undefined
    }
  ])

  bot.oxygenLevel = 20
  bot.emit('breath')
  assert.equal(observed.length, 1)

  bot.health = 18
  bot.emit('health')

  assert.deepEqual(observed, [
    {
      kind: 'spawn',
      health: 20,
      food: 20,
      oxygenLevel: undefined
    },
    {
      kind: 'health',
      health: 18,
      food: 20,
      oxygenLevel: 20
    }
  ])
})

test('health before spawn remains an ordinary health event', () => {
  const bot = new EventEmitter()
  const observed = []

  attachHealthSynchronizedSpawnListeners(
    bot,
    () => observed.push('spawn'),
    () => observed.push('health')
  )

  bot.emit('health')
  assert.deepEqual(observed, ['health'])
})

test('health-synchronized spawn hook validates listeners', () => {
  assert.throws(
    () => attachHealthSynchronizedSpawnListeners({}, () => {}, () => {}),
    /bot must expose on/
  )

  const bot = new EventEmitter()
  assert.throws(
    () => attachHealthSynchronizedSpawnListeners(bot, null, () => {}),
    /spawn listener must be a function/
  )
  assert.throws(
    () => attachHealthSynchronizedSpawnListeners(bot, () => {}, null),
    /health listener must be a function/
  )
})


test('attack target resolver returns only the exact current entity id', () => {
  const zombie = { id: 7, name: 'zombie' }
  const cow = { id: 8, name: 'cow' }
  const bot = {
    entity: { id: 1 },
    entities: { 7: zombie, 8: cow }
  }

  assert.equal(resolveAttackEntity(bot, 7), zombie)
  assert.equal(resolveAttackEntity(bot, 8), cow)
})

test('attack target resolver fails closed on missing, self, or invalid ids', () => {
  const bot = {
    entity: { id: 1 },
    entities: { 7: { id: 7, name: 'zombie' } }
  }

  assert.throws(() => resolveAttackEntity(bot, 99), /entity_not_found/)
  assert.throws(() => resolveAttackEntity(bot, 1), /self_target/)
  assert.throws(() => resolveAttackEntity(bot, -1), /non-negative integer/)
  assert.throws(() => resolveAttackEntity(bot, 7.5), /non-negative integer/)
})


test('entityHurt payload preserves target and source identity', () => {
  assert.deepEqual(
    entityHurtPayload({ id: 7 }, { id: 1 }, 1),
    {
      entity_id: 7,
      source_entity_id: 1,
      actor_entity_id: 1
    }
  )
})

test('entityHurt payload preserves missing source without inventing one', () => {
  assert.deepEqual(
    entityHurtPayload({ id: 7 }, undefined, 1),
    {
      entity_id: 7,
      source_entity_id: null,
      actor_entity_id: 1
    }
  )
  assert.throws(
    () => entityHurtPayload({}, { id: 1 }, 1),
    /hurt entity must expose a non-negative integer id/
  )
})


test('entityHurt payload rejects an invalid controlled actor id', () => {
  assert.throws(
    () => entityHurtPayload({ id: 7 }, { id: 1 }, -1),
    /actorEntityId must be a non-negative integer/
  )
})

test('bounded MOVE releases once on timeout or explicit stop', () => {
  const events = []
  let fire
  const bot = { setControlState: (...args) => events.push(args) }
  const timer = createControlPulse(bot, (error) => { throw error }, (fn, ms) => {
    assert.equal(ms, 200)
    fire = fn
    return 1
  }, () => {})
  assert.equal(timer.start('forward', 200), true)
  assert.equal(timer.start('right', 200), false)
  fire()
  timer.stop()
  assert.deepEqual(events, [['forward', true], ['forward', false]])
  const stale = fire
  assert.equal(timer.start('right', 200), true)
  stale()
  assert.equal(timer.active(), true)
  timer.stop()
  fire()
  assert.deepEqual(events.slice(-2), [['right', true], ['right', false]])
})

test('Stage27m observed distances select the slower final three pulses', () => {
  // Historical context-specific DEV parameter, not a universal braking distance.
  const remaining = [5, 4.358181, 3.716362, 3.074543, 2.217374, 1.575555, 0.718385, 0.465660, 0.277182]
  assert.deepEqual(remaining.map(d => approachGait('WALK', d, 0.75)),
    [...Array(6).fill('WALK'), ...Array(3).fill('SNEAK')])
  assert.equal(approachGait('SNEAK', 3, 0.75), 'SNEAK')
  assert.equal(approachGait('WALK', 0.75, 0.75), 'SNEAK')
  assert.equal(approachGait('WALK', 0.75, 0.5), 'WALK')
  for (const unknown of [null, -1, NaN, Infinity]) {
    assert.throws(() => approachGait('WALK', unknown, 0.75), RangeError)
    assert.throws(() => approachGait('WALK', 1, unknown), RangeError)
  }
  assert.throws(() => approachGait('DASH', 3, 0.75), RangeError)
})

test('witnesses bind one checked operation to the same live body, entity and food', async () => {
  const { captureProbeWitness, admitWitnessedEffect, observedNpc } = await import('./bridge_hooks.mjs')
  const zombie = { id: 4, type: 'hostile', name: 'zombie', distance: 2, position: {} }
  const bot = {
    health: 20, food: 10, entity: { id: 1, position: { distanceTo: () => 2 } },
    entities: { 4: zombie }, heldItem: { name: 'bread' },
    count: 2, inventory: { items: () => [{ name: 'bread', count: bot.count }] }
  }
  const snapshot = () => ({ nearby_entities: [zombie], food: bot.food, inventory: bot.inventory.items() })
  let current = observedNpc(bot, snapshot(), 2, null)
  const probe = () => captureProbeWitness(bot, 'a:before', snapshot(), current)
  const admit = (w, effect, fields = {}) => admitWitnessedEffect(bot, w, { witness: 'a:before', effect, seen_since: 2, ...fields }, current)
  const first = probe()
  bot.entities[4] = { ...zombie }
  assert.throws(() => admit(first, 'attack_entity', { entity_id: 4 }), /stale_mob/)
  bot.entities[4] = zombie
  zombie.uuid = 'replacement'
  assert.throws(() => admit(first, 'attack_entity', { entity_id: 4 }), /stale_mob/)
  assert.equal(observedNpc(bot, snapshot(), 3, current).since, 3)
  delete zombie.uuid
  zombie.type = 'player'
  assert.throws(() => admit(first, 'attack_entity', { entity_id: 4 }), /stale_mob/)
  zombie.type = 'hostile'
  bot.entity.position.distanceTo = () => 4
  assert.throws(() => admit(first, 'attack_entity', { entity_id: 4 }), /stale_mob/)
  bot.entity.position.distanceTo = () => 2
  admit(first, 'attack_entity', { entity_id: 4 })
  assert.throws(() => admit(first, 'attack_entity', { entity_id: 4 }), /used_body/)
  bot.entities[4] = { ...zombie }
  current = observedNpc(bot, snapshot(), 5, current)
  assert.equal(current.since, 5)
  const newer = probe()
  assert.throws(() => admit(newer, 'attack_entity', { entity_id: 4 }), /stale_mob/)
  admit(newer, 'attack_entity', { entity_id: 4, seen_since: 5 })
  const food = probe()
  admit(food, 'equip_item', { item_name: 'bread' })
  assert.throws(() => admit(food, 'consume_held'), /stale_food/)
  food.equipped = 'bread'
  bot.heldItem.name = 'apple'
  assert.throws(() => admit(food, 'consume_held'), /stale_food/)
  bot.heldItem.name = 'bread'
  bot.food = 15
  assert.throws(() => admit(food, 'consume_held'), /stale_food/)
  bot.food = 10
  bot.count = 1
  assert.throws(() => admit(food, 'consume_held'), /stale_food/)
  bot.count = 2
  admit(food, 'consume_held')
  assert.throws(() => admit(food, 'consume_held'), /stale_food/)
  const move = probe()
  admit(move, 'set_control', { pulse_ms: 200 })
  bot.entity = { ...bot.entity }
  assert.throws(() => admit(move, 'clear_controls'), /stale_body/)
})

test('parent loss invalidates before release, always quits and does not replay', async () => {
  const { onParentLoss } = await import('./bridge_hooks.mjs')
  const actions = []
  const bot = {
    clearControlStates () { actions.push('clear'); throw new Error('no bot') },
    quit () { actions.push('quit') }
  }
  const close = onParentLoss(bot, { stop () { actions.push('stop') } }, () => actions.push('invalidate'))
  assert.throws(close, /no bot/)
  close()
  assert.deepEqual(actions, ['invalidate', 'stop', 'clear', 'quit'])
})

test('approach uses sneak until independent release, without slowing unscoped pulses', () => {
  const calls = []
  let watchdog
  const pulse = createControlPulse(
    { setControlState: (c, on) => calls.push([c, on]) },
    assert.fail,
    (fn, ms) => { assert.equal(ms, 200); watchdog = fn },
    () => {}
  )
  assert.ok(pulse.start('forward', 200, 0.65))
  watchdog()
  pulse.stop()
  assert.ok(pulse.start('forward', 200, 1.2))
  pulse.stop()
  assert.deepEqual(calls, [['sneak', true], ['forward', true], ['forward', false],
    ['sneak', false], ['forward', true], ['forward', false]])
})

function spawnFixture () {
  const bot = new EventEmitter()
  const seen = []
  bot.entity = { id: 7 }
  const hp = value => { bot.health = value; bot.emit('health') }
  attachHealthSynchronizedSpawnListeners(bot, () => seen.push(bot.health), () => {})
  bot.emit('spawn')
  hp(20)
  const die = () => { hp(0); bot.emit('death') }
  const reset = () => { die(); bot.emit('respawn') }
  return { bot, hp, seen, die, reset }
}

test('pinned health → spawn after respawn needs no second update, accepts each body once', () => {
  const { bot, hp, seen, reset } = spawnFixture()
  for (const value of [20, 19]) {
    reset()
    const size = seen.length
    hp(value)
    assert.equal(seen.length, size)
    bot.emit('spawn')
    assert.equal(seen.length, size + 1)
    bot.emit('spawn')
    hp(value - 1)
    assert.equal(seen.length, size + 1)
  }
  reset()
  bot.emit('spawn')
  assert.deepEqual(seen, [20, 20, 19])
  hp(17)
  assert.deepEqual(seen, [20, 20, 19, 17])
})

test('old, partial, invalid, foreign or pre-respawn health never opens a new body', async () => {
  for (const interrupt of ['turn', 'death', 'respawn', 'zero', 'body', 'id', 'end', 'different']) {
    const { bot, hp, seen, reset } = spawnFixture()
    reset()
    hp(20)
    if (interrupt === 'turn') await Promise.resolve()
    else if (interrupt === 'zero') hp(0)
    else if (interrupt === 'body') bot.entity = { id: 7 }
    else if (interrupt === 'id') bot.entity.id++
    else if (interrupt === 'different') bot.health = 18
    else bot.emit(interrupt)
    bot.emit('spawn')
    assert.deepEqual(seen, [20], interrupt)
  }
  const { bot, hp, seen, die } = spawnFixture()
  die()
  hp(19)
  bot.emit('respawn')
  bot.emit('spawn')
  assert.deepEqual(seen, [20])
  hp(0)
  hp(18)
  assert.deepEqual(seen, [20])
  bot.emit('spawn')
  assert.deepEqual(seen, [20, 18])
})

test('hurt observation binds the actor and target generations from the exact probe', async () => {
  const { entityBinding, captureProbeWitness, admitWitnessedEffect, scopedHurt } = await import('./bridge_hooks.mjs')
  const self = { id: 1, position: { distanceTo: () => 2 } }
  const mob = { id: 7, uuid: 'mob', name: 'zombie', type: 'hostile' }
  const bot = { entity: self, entities: { 1: self, 7: mob }, health: 20 }
  const actor = entityBinding(self, 4)
  const target = entityBinding(mob, 7)
  const probe = () => captureProbeWitness(bot, 'op:before', {}, target, actor)
  const issued = probe()
  const command = { witness: issued.id, effect: 'attack_entity', entity_id: 7, seen_since: 7 }
  admitWitnessedEffect(bot, issued, command, target)
  const hurt = (current = actor, source = bot.entity) => scopedHurt(bot, issued, current, target, mob, source)
  assert.equal(hurt().witness, issued.id)
  assert.equal(hurt(entityBinding(self, 14)).witness, undefined)
  assert.equal(hurt(actor, { ...self }).witness, undefined)
  assert.equal(hurt(actor, { id: 3 }).source_entity_id, 3)
  const pending = probe()
  self.uuid = 'replacement'
  assert.throws(() => admitWitnessedEffect(bot, pending, command, target), /stale_body/)
  assert.equal(hurt().source_entity_id, null)
  assert.equal(hurt().witness, undefined)
  delete self.uuid
  bot.entity = { ...self }
  assert.equal(hurt().witness, undefined)
  bot.entity = self
  self.id = 5
  assert.equal(hurt().witness, undefined)
})
