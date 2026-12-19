export function attachInventoryUpdateListenerAfterInjection (
  bot,
  listener
) {
  if (!bot || typeof bot.once !== 'function') {
    throw new TypeError('bot must expose once(event, listener)')
  }
  if (typeof listener !== 'function') {
    throw new TypeError('inventory update listener must be a function')
  }

  bot.once('inject_allowed', () => {
    if (!bot.inventory || typeof bot.inventory.on !== 'function') {
      throw new Error(
        'Mineflayer inventory unavailable after inject_allowed'
      )
    }
    bot.inventory.on('updateSlot', listener)
  })
}

export function attachHealthSynchronizedSpawnListeners (
  bot,
  spawnListener,
  healthListener
) {
  if (!bot || typeof bot.on !== 'function') {
    throw new TypeError('bot must expose on(event, listener)')
  }
  if (typeof spawnListener !== 'function') {
    throw new TypeError('spawn listener must be a function')
  }
  if (typeof healthListener !== 'function') {
    throw new TypeError('health listener must be a function')
  }

  // Mineflayer 4.39.0 health.js: the first update emits spawn,health.
  // After a respawn, the same positive update emits health,spawn instead.
  // Do not accept a cached health property or a new spawn signal on its own.
  let phase = 'initial'
  let spawn = null
  let health = null
  const mark = () => ({ body: bot.entity, id: bot.entity?.id, hp: bot.health })
  const sameBody = m => m && m.body === bot.entity && m.id === bot.entity?.id
  const positive = () => Number.isFinite(bot.health) && bot.health > 0
  function reset (next) {
    phase = next
    spawn = health = null
  }
  function ready () {
    reset('live')
    spawnListener()
  }

  bot.on('death', () => reset('dead'))
  bot.on('respawn', () => reset(phase === 'dead' || phase === 'resync' ? 'resync' : 'blocked'))
  bot.on('end', () => reset('blocked'))
  bot.on('spawn', () => {
    if (phase !== 'initial' && phase !== 'resync') return
    if (sameBody(health) && positive() && bot.health === health.hp) return ready()
    health = null
    spawn = mark()
  })

  bot.on('health', () => {
    health = null
    if (!positive()) spawn = null
    else if (sameBody(spawn)) return ready()
    else if (phase === 'resync') {
      const fresh = health = mark()
      // The two events originate in the same synchronous packet handler.
      // Never pair an earlier packet's HP with a delayed or unrelated spawn.
      queueMicrotask(() => { if (health === fresh) health = null })
    }
    healthListener()
  })
}


export function resolveAttackEntity (bot, entityId) {
  if (!bot || !bot.entity || !Number.isInteger(bot.entity.id)) {
    throw new TypeError('bot must expose an integer entity id')
  }
  if (!Number.isInteger(entityId) || entityId < 0) {
    throw new TypeError('entityId must be a non-negative integer')
  }
  if (entityId === bot.entity.id) {
    throw new Error('self_target')
  }
  const entity = bot.entities && bot.entities[entityId]
  if (!entity) {
    throw new Error('entity_not_found')
  }
  return entity
}


export function entityHurtPayload (entity, source, actorEntityId) {
  if (!entity || !Number.isInteger(entity.id) || entity.id < 0) {
    throw new TypeError('hurt entity must expose a non-negative integer id')
  }
  if (!Number.isInteger(actorEntityId) || actorEntityId < 0) {
    throw new TypeError('actorEntityId must be a non-negative integer')
  }
  const sourceId = (
    source && Number.isInteger(source.id) && source.id >= 0
      ? source.id
      : null
  )
  return {
    entity_id: entity.id,
    source_entity_id: sourceId,
    actor_entity_id: actorEntityId
  }
}

// Timed control is self-releasing inside the child, including when Python disappears.
export function createControlPulse (bot, onError, schedule = setTimeout, unschedule = clearTimeout) {
  let current = null
  function stop () {
    const pulse = current
    if (pulse === null) return
    current = null
    unschedule(pulse.timer)
    for (const key of pulse.slow ? [pulse.control, 'sneak'] : [pulse.control]) {
      try {
        bot.setControlState(key, false)
      } catch (error) {
        onError(error)
      }
    }
  }
  function start (control, ms, remaining = undefined) {
    if (current !== null) return false
    const slow = remaining !== undefined && approachGait('WALK', remaining, 0.75) === 'SNEAK'
    const pulse = { control, slow, timer: null }
    current = pulse
    pulse.timer = schedule(() => {
      if (current === pulse) stop()
    }, ms)
    try {
      if (slow) bot.setControlState('sneak', true)
      bot.setControlState(control, true)
    } catch (error) {
      stop()
      throw error
    }
    return true
  }
  return { start, stop, active: () => current !== null }
}

// WB05 DEV policy for a checked target-directed pulse.
// The upper bound on approach speed is chosen locally, never an extra L1 Action.
export function approachGait (requested, remaining, slowRadius) {
  if (!['WALK', 'SNEAK'].includes(requested) ||
      !Number.isFinite(remaining) || remaining < 0 ||
      !Number.isFinite(slowRadius) || slowRadius <= 0) {
    throw new RangeError('invalid approach evidence')
  }
  return remaining <= slowRadius ? 'SNEAK' : requested
}

// entities.js can assign a fresh UUID to the same object and numeric ID.
export function entityBinding (entity, since) {
  return Object.freeze({ entity, id: entity.id, uuid: entity.uuid, since })
}

export function sameEntity (binding, entity) {
  return !!binding && binding.entity === entity && binding.id === entity.id &&
    binding.uuid === entity.uuid
}

export function observedNpc (bot, snapshot, seq, previous) {
  if (snapshot.readiness?.nearby === false) return null
  const fact = snapshot.nearby_entities.find(e =>
    e.name === 'zombie' && ['mob', 'hostile'].includes(e.type) && e.distance <= 3)
  const entity = fact && bot.entities[fact.id]
  if (!entity) return null
  return sameEntity(previous, entity) ? previous : entityBinding(entity, seq)
}

export function captureProbeWitness (bot, id, snapshot, npc = null, actor = entityBinding(bot.entity, 0)) {
  return {
    id, actor, stage: 'ready', equipped: null,
    food: snapshot.food, inventory: snapshot.inventory, npc
  }
}

function sameFood (bot, witness, item) {
  const count = items => items.filter(i => i.name === item).reduce((n, i) => n + i.count, 0)
  const expected = count(witness.inventory)
  return ['bread', 'apple'].includes(item) && Number.isInteger(expected) &&
    expected > 0 && expected <= 64 && count(bot.inventory.items()) === expected &&
    Number.isInteger(bot.food) && bot.food >= 0 && bot.food < 20 && bot.food === witness.food
}

export function admitWitnessedEffect (bot, witness, command, npc = null) {
  if (!witness || witness.id !== command.witness || !sameEntity(witness.actor, bot.entity) ||
      !(bot.health > 0)) throw new Error('stale_body_witness')
  const action = command.effect
  if (action === 'clear_controls' && witness.stage === 'set_control') {
    witness.stage = 'done'
    return
  }
  if (action === 'consume_held') {
    if (witness.stage !== 'equip_item' || !witness.equipped ||
        bot.heldItem?.name !== witness.equipped || !sameFood(bot, witness, witness.equipped)) throw new Error('stale_food')
    witness.stage = 'done'
    return
  }
  if (witness.stage !== 'ready') throw new Error('used_body_witness')
  if (action === 'attack_entity') {
    const target = resolveAttackEntity(bot, command.entity_id)
    if (!sameEntity(npc, target) || npc !== witness.npc || npc.since !== command.seen_since ||
        target.name !== 'zombie' || !['hostile', 'mob'].includes(target.type) ||
        !(bot.entity.position.distanceTo(target.position) <= 3)) throw new Error('stale_mob')
  } else if (action === 'equip_item') {
    if (!sameFood(bot, witness, command.item_name)) throw new Error('stale_food')
  } else if (action !== 'set_control' || command.pulse_ms !== 200) {
    throw new Error('unsupported_witnessed_effect')
  }
  witness.stage = action
}

// A raw game damage event is not a receipt. Attribute it to the issued
// operation only while both identities and the exact spawn are still current.
// No game UUID or player name crosses the wire.
export function scopedHurt (bot, issued, actor, npc, entity, source) {
  const scoped = issued && issued.npc?.id === entity.id
  const verified = scoped && issued.actor === actor && issued.npc === npc &&
    sameEntity(actor, bot.entity) && sameEntity(actor, source) && sameEntity(npc, entity) &&
    bot.entities?.[actor.id] === source && bot.entities?.[npc.id] === entity
  const ambiguous = scoped && !verified && source?.id === bot.entity.id
  const result = entityHurtPayload(entity, ambiguous ? null : source, bot.entity.id)
  if (verified) result.witness = issued.id
  return result
}

// 1.21.8's pinned damage_event identifies a victim and ID+1 for both
// the direct and causing entity. The generic entityHurt hook is also driven
// by animations and status packets; it cannot establish this attribution.
export function attachSelfDamage (bot, current, serverBirth, report) {
  bot.once('inject_allowed', () => {
    if (bot.version !== '1.21.8') return
    bot._client.on('damage_event', packet => {
      const live = current()
      if (!live || live.actor.id !== packet.entityId) return
      const { actor, npc } = live
      const cause = packet.sourceCauseId
      const source = npc && bot.entities?.[npc.id]
      const bornAt = serverBirth(source)
      const attributed = Number.isSafeInteger(cause) && cause > 0 &&
        cause === packet.sourceDirectId && packet.sourcePosition == null &&
        cause - 1 !== actor.id && npc?.id === cause - 1 && sameEntity(npc, source) &&
        bornAt !== undefined && npc.since >= bornAt
      report({
        actor: { entity_id: actor.id, spawn_seq: actor.since },
        source_entity_id: attributed ? npc.id : null,
        source_seen_since: attributed ? npc.since : null
      })
    })
  })
}

// Best effort only. Losing the parent never produces a shutdown ACK or a WAL proof.
export function onParentLoss (bot, pulse, invalidate) {
  let stopped = false
  return () => {
    if (stopped) return
    stopped = true
    invalidate()
    try {
      pulse.stop()
    } finally {
      try {
        bot.clearControlStates()
      } finally {
        bot.quit('RelaySelf parent connection lost')
      }
    }
  }
}

// Pinned inventory.js retains the old slots through respawn. Its
// setWindowItems:0 notification also fires for a short packet. Require the
// complete applied player window, not one updateSlot or a cached held item.
function currentInventory (window, registry) {
  if (window?.id !== 0 || !Array.isArray(window.slots) || window.slots.length !== 46) return false
  for (let i = 0; i < 46; i++) {
    const slot = window.slots[i]
    if (slot === null) continue
    const item = registry?.items?.[slot?.type]
    if (!item || item.name === 'air' || slot.slot !== i || slot.name !== item.name ||
        !Number.isSafeInteger(slot.count) || slot.count <= 0 || !(slot.count <= item.stackSize)) return false
  }
  return true
}

function appliedInventory (packet, window, registry) {
  if (packet.windowId !== 0 || !currentInventory(window, registry) ||
      !Array.isArray(packet.items) || packet.items.length !== 46) return false
  for (let i = 0; i < 46; i++) {
    const wire = packet.items[i]
    const slot = window.slots[i]
    if (!wire || !Number.isSafeInteger(wire.itemCount) || wire.itemCount < 0) return false
    if (wire.itemCount === 0) {
      if (slot !== null) return false
    } else if (!Number.isSafeInteger(wire.itemId) || wire.itemId <= 0 ||
               slot?.type !== wire.itemId || slot.count !== wire.itemCount) return false
  }
  return true
}

// 1.21.8 PositionUpdateRelatives carries x/y/z flags and a raw _value.
// A move callback, cached position or a relative delta is not a fresh origin.
function appliedAbsolutePosition (packet, position) {
  const flags = packet?.flags
  const absolute = Number.isInteger(flags)
    ? flags >= 0 && flags <= 31 && (flags & 7) === 0
    : flags?.x === false && flags.y === false && flags.z === false &&
      (flags._value === undefined || (Number.isInteger(flags._value) &&
       flags._value >= 0 && flags._value <= 511 && (flags._value & 7) === 0))
  return absolute && ['x', 'y', 'z'].every(k =>
    Number.isFinite(packet[k]) && position?.[k] === packet[k])
}

// One join/respawn barrier. A full current inventory does not imply a selected
// hand. A fresh position does not refresh the old body's entity registry.
export function attachRestoreInventoryGate (bot, admit, refreshHand = () => {}, onLoss = () => {}, nextSequence = null) {
  // Pin once at the server login. Neither an old bot.entity reference nor
  // a synthetic self entitySpawn can replace this connection's own actor.
  let identity
  let pending = null
  let hand = false
  let entities = new WeakMap()
  let wireSpawn = null
  function clear () {
    wireSpawn = pending = null
    hand = false
    entities = new WeakMap()
  }
  function lost () {
    identity = null
    clear()
    onLoss()
  }
  function currentSelf () {
    if (!identity) return false
    if (sameEntity(identity, bot.entity) && bot.entity.type === 'player' &&
        bot.entities?.[identity.id] === bot.entity) return true
    lost()
    return false
  }
  bot.on('death', clear)
  bot.on('end', () => { identity = null; clear() })
  bot.on('respawn', () => {
    clear()
    if (currentSelf()) pending = { returning: true }
  })
  bot.on('entitySpawn', entity => {
    const seen = { id: entity.id, uuid: entity.uuid }
    entities.set(entity, seen)
    if (wireSpawn && wireSpawn.id === entity.id && wireSpawn.uuid === entity.uuid) wireSpawn.seen = seen
  })
  bot.on('entityGone', entity => {
    if (identity && identity.id === entity.id) lost()
    else entities.delete(entity)
  })

  function bind () { return pending && currentSelf() }
  function complete () {
    if (!bind() || !pending.spawned || !pending.window || pending.window !== bot.inventory ||
        !currentInventory(bot.inventory, bot.registry) ||
        !pending.position || pending.position !== bot.entity.position ||
        !Number.isFinite(bot.health) || bot.health <= 0) return
    const returning = pending.returning
    pending = null
    admit(returning)
  }

  // plugin_loader registered its inject_allowed handler first. Check the
  // actual applied values, not an early updateSlot or a delayed forcedMove.
  bot.once('inject_allowed', () => {
    bot._client?.on('login', packet => {
      if (identity !== undefined || !Number.isSafeInteger(packet.entityId) ||
          packet.entityId < 0 || packet.entityId !== bot.entity?.id) return lost()
      identity = entityBinding(bot.entity, 0)
      if (currentSelf()) pending = { returning: false }
    })
    // The pinned plugin handles a wire spawn synchronously between handlers.
    // Record its first possible observation sequence even for same-ID/UUID reuse.
    if (nextSequence && bot.version === '1.21.8') {
      bot._client.prependListener('spawn_entity', ({ entityId, objectUUID }) => {
        entities.delete(bot.entities?.[entityId])
        wireSpawn = typeof objectUUID === 'string' && objectUUID.length !== 0
          ? { id: entityId, uuid: objectUUID, seq: nextSequence() }
          : null
      })
    }
    // Pinned entities.js also emits a synthetic self entitySpawn on a
    // normal health/spawn. Only a *server* spawn packet replaces the ID.
    bot._client?.on('spawn_entity', packet => {
      const seen = wireSpawn?.seen
      if (seen && seen === entities.get(bot.entities?.[packet.entityId])) seen.bornAt = wireSpawn.seq
      wireSpawn = null
      if (identity && packet.entityId === identity.id) lost()
    })
    bot._client?.on('entity_destroy', packet => {
      if (identity && packet.entityIds?.includes(identity.id)) lost()
    })
    bot._client?.on('position', packet => {
      if (!bind()) return
      const pos = bot.entity.position
      pending.position = appliedAbsolutePosition(packet, pos) ? pos : null
      complete()
    })
    bot._client?.on('window_items', packet => {
      if (!bind() || packet?.windowId !== 0) return
      pending.window = appliedInventory(packet, bot.inventory, bot.registry) ? bot.inventory : null
      complete()
    })
    bot._client?.on('held_item_slot', packet => {
      if (!currentSelf()) return
      const prior = hand
      hand = Number.isInteger(packet?.slot) && packet.slot >= 0 &&
        packet.slot < 9 && packet.slot === bot.quickBarSlot
      if (hand !== prior && !pending) refreshHand()
    })
  })

  function seenEntity (entity) {
    const seen = entities.get(entity)
    return seen && seen.id === entity.id && seen.uuid === entity.uuid ? seen : undefined
  }

  return {
    ready () {
      if (!bind()) return
      pending.spawned = true
      complete()
    },
    currentSelf,
    handKnown: () => hand && currentSelf() && Number.isInteger(bot.quickBarSlot) &&
      bot.quickBarSlot >= 0 && bot.quickBarSlot < 9,
    currentEntity: entity => !!seenEntity(entity),
    serverBirth: entity => seenEntity(entity)?.bornAt
  }
}
