import { MAX_NEARBY_ENTITY_DISTANCE, protectedMob, validRegistryPosition } from './entity_spatial.mjs'
import { foodItems } from './food_profile.mjs'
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
  const directions = new Set(['forward', 'back', 'left', 'right'])
  let current = null

  function stop () {
    const pulse = current
    if (pulse === null) return
    current = null
    unschedule(pulse.timer)
    const errors = []
    // For a steerable pulse, release every key which may still be asserted,
    // including a write that changed state and then threw. A release fault
    // must not prevent release of the remaining motion controls.
    const keys = pulse.steerable
      ? [...pulse.held].sort((a, b) => (a === 'sneak') - (b === 'sneak'))
      : pulse.slow ? [pulse.control, 'sneak'] : [pulse.control]
    for (const key of keys) {
      try {
        bot.setControlState(key, false)
      } catch (error) {
        errors.push(error)
      } finally {
        // Mineflayer queues a jump independently of the control flag.
        if (pulse.steerable && key === 'jump') bot.jumpQueued = false
      }
    }
    for (const error of errors) onError(error)
  }

  function assertControl (pulse, key) {
    // Record first, so an exception cannot hide a partially applied write.
    pulse.held.add(key)
    bot.setControlState(key, true)
  }

  function start (control, ms, remaining = undefined, steerable = false) {
    if (current !== null || typeof steerable !== 'boolean') return false
    if (steerable && (!directions.has(control) || !Number.isFinite(ms) || ms <= 0)) return false
    const slow = remaining !== undefined && approachGait('WALK', remaining, 0.75) === 'SNEAK'
    const pulse = { control: steerable ? null : control, slow, steerable, held: new Set(), timer: null }
    current = pulse
    pulse.timer = schedule(() => {
      if (current === pulse) stop()
    }, ms)
    // Destination steering owns the first checked physical edge. An
    // accepted route arms the watchdog, not the direction in its proposal.
    if (steerable) return true
    try {
      if (slow) assertControl(pulse, 'sneak')
      assertControl(pulse, control)
    } catch (error) {
      stop()
      throw error
    }
    return true
  }

  // Only the native continuous MOVE controller may adjust its admitted pulse.
  // No new timer, wire authority, or ability to steer a short/legacy pulse.
  function steer (control, jump = false) {
    const pulse = current
    if (!pulse?.steerable || typeof jump !== 'boolean' ||
        (control === null ? jump : !directions.has(control))) return false
    const desired = new Set(control === null ? [] : [
      ...(pulse.slow ? ['sneak'] : []), control, ...(jump ? ['jump'] : [])
    ])
    try {
      // Disable the prior direction before acquiring a replacement. Retain
      // jump only when requested; callers end the jump pulse on the next tick.
      for (const key of pulse.held) {
        if (!desired.has(key) || (key === 'jump' && control !== pulse.control)) {
          bot.setControlState(key, false)
          if (key === 'jump') bot.jumpQueued = false
          pulse.held.delete(key)
        }
      }
      for (const key of desired) if (!pulse.held.has(key)) assertControl(pulse, key)
      pulse.control = control
      return true
    } catch (error) {
      try {
        stop()
      } finally {
        onError(error)
      }
      return false
    }
  }

  return { start, stop, steer, active: () => current !== null }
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

export function attackableMob (bot, entity) {
  return !!entity && entity !== bot.entity && entity.id !== bot.entity?.id &&
    typeof entity.name === 'string' && entity.name.trim() !== '' &&
    !['unknown', 'entity', 'player'].includes(entity.name) &&
    ['hostile', 'animal', 'mob', 'passive', 'water_creature'].includes(entity.type) &&
    entity.isValid !== false && !(Number.isFinite(entity.health) && entity.health <= 0) &&
    (!bot.registry?.entities || bot.registry.entities[entity.entityType]?.name === entity.name) &&
    !protectedMob(bot, entity)
}

export function observedMobs (bot, snapshot, seq, previous = new Map()) {
  const bindings = new Map()
  if (snapshot.readiness?.nearby === false) return bindings
  for (const fact of snapshot.nearby_entities) {
    const entity = bot.entities?.[fact.id]
    if (fact.protected || fact.distance > 3 || !attackableMob(bot, entity) ||
        fact.name !== entity.name || fact.type !== entity.type) continue
    const since = fact.born_seq ?? seq // absent only on legacy fixture snapshots
    if (!Number.isSafeInteger(since) || since < 1 || since > seq) continue
    const prior = previous.get(fact.id)
    bindings.set(fact.id, sameEntity(prior, entity) && prior.kind === fact.name && prior.type === fact.type &&
      (fact.born_seq === undefined || since === prior.since) ? prior
      : Object.freeze({ ...entityBinding(entity, since), kind: fact.name, type: fact.type }))
  }
  return bindings
}

// Positive, published entity observations, not a melee-attack allowlist.
export function observedDamageSubjects (bot, snapshot, seq, actor, serverBirth) {
  const subjects = new Map()
  if (!actor || !bot.entity || !sameEntity(actor, bot.entity) ||
      (snapshot.actor && (snapshot.actor.entity_id !== actor.id || snapshot.actor.spawn_seq !== actor.since))) return subjects
  // An independently bound positive subject can explain observed damage even
  // when some unrelated registry coverage is incomplete. This is not attack
  // authority; observedMobs and all execution witness checks remain unchanged.
  for (const fact of snapshot.nearby_entities) {
    const entity = bot.entities?.[fact.id]
    const birth = fact.born_seq
    if (!entity || entity === bot.entity || entity.id !== fact.id || entity.isValid === false ||
        !Number.isSafeInteger(birth) || birth < actor.since || birth > seq ||
        serverBirth(entity) !== birth || fact.name !== (entity.name ?? null) ||
        fact.type !== (entity.type ?? null)) continue
    const binding=entityBinding(entity,birth)
    // Only the already published position may seed the first subsequent move.
    subjects.set(fact.id,validRegistryPosition(fact.position)?Object.freeze({...binding,
      sampled_position:Object.freeze({x:fact.position.x,y:fact.position.y,z:fact.position.z}),
      sampled_at:performance.now()}):binding)
  }
  return subjects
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
  return foodItems.has(item) && Number.isInteger(expected) &&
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
    const current = npc instanceof Map ? npc.get(target.id) : npc
    const captured = witness.npc instanceof Map ? witness.npc.get(target.id) : witness.npc
    if (!sameEntity(current, target) || current !== captured || current.since !== command.seen_since ||
        !attackableMob(bot, target) || (current.kind !== undefined && current.kind !== target.name) ||
        (current.type !== undefined && current.type !== target.type) ||
        !(bot.entity.position.distanceTo(target.position) <= 3)) throw new Error('stale_mob')
    witness.npc = current
  } else if (action === 'equip_item') {
    if (!sameFood(bot, witness, command.item_name)) throw new Error('stale_food')
  } else if (!['craft_oak_planks', 'place_oak_plank', 'equip_head', 'unequip_head', 'equip_armor', 'unequip_armor', 'look_at_observed'].includes(action) &&
      (action !== 'set_control' || command.pulse_ms !== 200)) {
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
      const { actor, npc, subjects } = live
      const cause = packet.sourceCauseId, direct = packet.sourceDirectId
      const validId = value => Number.isSafeInteger(value) && value > 0 && value <= 2 ** 31
      let attributed = null
      if (sameEntity(actor, bot.entity) && bot.entities?.[actor.id] === bot.entity &&
          validId(cause) && validId(direct) && cause - 1 !== actor.id &&
          packet.sourcePosition == null) {
        const subject = subjects instanceof Map ? subjects.get(cause - 1) : npc
        const source = bot.entities?.[cause - 1]
        const born = serverBirth(source)
        // A separate direct entity must positively exist in the current
        // received registry. Its ID is not the identity of the causing actor.
        const directEntity = bot.entities?.[direct - 1]
        const directBirth = serverBirth(directEntity)
        const directKnown = direct === cause || (subjects instanceof Map &&
          direct - 1 !== actor.id && directEntity?.id === direct - 1 &&
          directEntity.isValid !== false && Number.isSafeInteger(directBirth) &&
          directBirth >= actor.since)
        if (subject?.id === cause - 1 && sameEntity(subject, source) && source.isValid !== false &&
            directKnown && Number.isSafeInteger(born) &&
            (subjects instanceof Map ? subject.since === born && born >= actor.since
              : cause === direct && subject.since >= born)) attributed = subject
      }
      report({
        actor: { entity_id: actor.id, spawn_seq: actor.since },
        source_entity_id: attributed?.id ?? null,
        source_seen_since: attributed?.since ?? null
      })
    })
  })
}

// A visible arm swing is only an animation occurrence, not an attack verdict.
export function attachAttackCue (bot, current, serverBirth, report) {
  bot.on('entitySwingArm', entity => {
    const live = current()
    if (!live || !entity || entity.id === live.actor.id) return
    const { actor, subjects } = live
    const subject = subjects?.get(entity.id)
    if (!sameEntity(actor, bot.entity) || bot.entities?.[actor.id] !== bot.entity ||
        !sameEntity(subject, entity) || bot.entities?.[entity.id] !== entity ||
        entity.isValid === false || serverBirth(entity) !== subject.since ||
        subject.since < actor.since || !validRegistryPosition(bot.entity.position) ||
        !validRegistryPosition(entity.position) || Math.hypot(
          entity.position.x - bot.entity.position.x,
          entity.position.y - bot.entity.position.y,
          entity.position.z - bot.entity.position.z) > MAX_NEARBY_ENTITY_DISTANCE) return
    // Horizontal bearing only, not the target of the swing. Use the observed
    // entity's body yaw (Mineflayer forward is -sin(yaw), -cos(yaw)).
    const dx = bot.entity.position.x - entity.position.x
    const dz = bot.entity.position.z - entity.position.z
    const length = Math.hypot(dx, dz)
    let toward = null
    if (Number.isFinite(entity.yaw) && length > 1e-8) {
      const cosine = (-Math.sin(entity.yaw) * dx - Math.cos(entity.yaw) * dz) / length
      // Same positive cone as nearby focus; a sideways pose does not prove
      // the swing aimed at us or away.
      if (cosine >= Math.sqrt(3) / 2 - 1e-9) toward = true
      else if (cosine < -1e-9) toward = false
    }
    report({
      actor: { entity_id: actor.id, spawn_seq: actor.since },
      source_entity_id: subject.id, source_seen_since: subject.since, signal: 'SWING',
      toward_self: toward
    })
  })
}

// Applied position changes from Mineflayer are observations, not predicted
// trajectories or attack verdicts. Require source displacement toward a
// fixed Self position, avoiding false cues from Self walking toward a static row.
export function attachIncomingCue (bot, current, serverBirth, report, now=()=>performance.now()) {
  let prior=new WeakMap()
  for(const event of ['death','respawn','end'])bot.on(event,()=>{prior=new WeakMap()})
  bot.on('entityMoved',entity=>{
    const live=current()
    if(!live||!entity||entity.id===live.actor.id)return
    const {actor,subjects,scope}=live
    const subject=subjects?.get(entity.id)
    if(!sameEntity(actor,bot.entity)||bot.entities?.[actor.id]!==bot.entity||
       !sameEntity(subject,entity)||bot.entities?.[entity.id]!==entity||
       entity.isValid===false||serverBirth(entity)!==subject.since||
       subject.since<actor.since||!validRegistryPosition(entity.position)||
       !validRegistryPosition(bot.entity.position)){
      prior.delete(entity);return
    }
    const position={x:entity.position.x,y:entity.position.y,z:entity.position.z}
    const origin=bot.entity.position
    const distance=p=>Math.hypot(p.x-origin.x,p.y-origin.y,p.z-origin.z)
    let old=prior.get(entity);const stamp=now()
    if(!Number.isFinite(stamp))return
    if(!old||old.actor!==actor||old.scope!==scope||old.birth!==subject.since){
      const qualified=validRegistryPosition(subject.sampled_position)&&
        Number.isFinite(subject.sampled_at)&&stamp>=subject.sampled_at&&stamp-subject.sampled_at<=1000
      old={actor,scope,birth:subject.since,position:qualified?subject.sampled_position:position,
        stamp:qualified?subject.sampled_at:stamp,spent:false}
      prior.set(entity,old)
      if(!qualified)return
    }
    if(stamp<old.stamp||stamp-old.stamp>1000){
      old.position=position;old.stamp=stamp;return
    }
    const displacement=Math.hypot(position.x-old.position.x,position.y-old.position.y,position.z-old.position.z)
    // Accumulate small applied deltas rather than reacting to packet jitter.
    if(displacement<.25)return
    const closing=distance(old.position)-distance(position)
    old.position=position;old.stamp=stamp
    if(closing<-.5||distance(position)>MAX_NEARBY_ENTITY_DISTANCE/2)old.spent=false
    if(old.spent||distance(position)>MAX_NEARBY_ENTITY_DISTANCE/2||
       closing<.25||closing/displacement<.7)return
    old.spent=true
    report({actor:{entity_id:actor.id,spawn_seq:actor.since},
      source_entity_id:subject.id,source_seen_since:subject.since,
      signal:entity.type==='projectile'?'INCOMING_OBJECT':'INCOMING_MOTION',toward_self:true})
  })
}

// A validated shutdown is terminal input, not a job for the effect queue.
export function queueBridgeCommands (decode, handle, open, shutdown, fail, cancelDig = null, cancelDrop = null, cancelEquipment = null, cancelAgro = null) {
  let queue = Promise.resolve()
  let stopped = false
  const current = () => !stopped && open()
  return line => {
    if (!current()) return
    const command = decode(line)
    if (command.type === 'shutdown') {
      stopped = true
      try {
        shutdown()
      } catch (error) {
        fail(error)
      }
      return
    }
    const cancel = command.type === 'cancel_dig' ? cancelDig
      : command.type === 'cancel_drop' ? cancelDrop
      : command.type === 'cancel_equipment' ? cancelEquipment
      : command.type === 'cancel_agro' ? cancelAgro : null
    if (cancel !== null) {
      // Only request-bound cancellation may pass an awaited effect.
      try {
        cancel(command)
      } catch (error) {
        fail(error)
      }
      return
    }
    queue = queue.then(() => {
      if (current()) return handle(command)
    }).catch(error => {
      if (current()) fail(error)
    })
  }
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
export function attachRestoreInventoryGate (bot, admit, refreshHand = () => {}, onLoss = () => {},
  nextSequence = null, onOxygenChange = () => {}, onNearbyDiagnostic = () => {}, onNearbyChange = () => {}) {
  // Pin once at the server login. Neither an old bot.entity reference nor
  // a synthetic self entitySpawn can replace this connection's own actor.
  let identity
  let pending = null
  let hand = false
  let entities = new WeakMap()
  let positions = new WeakMap()
  let nearbyDiagnosticKey = null
  let birthScope = new WeakMap()
  let bodyFloor = 0
  let wireSpawn = null
  let oxygenScopeOpen = false
  let oxygen = null
  function clearOxygen () {
    oxygenScopeOpen = false
    oxygen = null
  }
  function clearEntityEvidence () {
    wireSpawn = null
    entities = new WeakMap()
    positions = new WeakMap()
    nearbyDiagnosticKey = null
    birthScope = new WeakMap()
  }
  function clear () {
    clearOxygen()
    clearEntityEvidence()
    pending = null
    hand = false
    bodyFloor = 0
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
  function localScope() {
    return { registry: bot.entities, world: bot.world, dimension: bot.game?.dimension }
  }
  function currentScope(observed) {
    return observed.registry === bot.entities && observed.world === bot.world &&
      observed.dimension === bot.game?.dimension
  }
  bot.on('entitySpawn', entity => {
    const seen = { id: entity.id, uuid: entity.uuid, ...localScope() }
    entities.set(entity, seen)
    if (wireSpawn && wireSpawn.id === entity.id && wireSpawn.uuid === entity.uuid) wireSpawn.seen = seen
  })
  bot.on('entityGone', entity => {
    if (identity && identity.id === entity.id) lost()
    else { entities.delete(entity); positions.delete(entity) }
  })

  function bind () { return pending && currentSelf() }
  function complete () {
    if (!bind() || !pending.spawned || !pending.window || pending.window !== bot.inventory ||
        !currentInventory(bot.inventory, bot.registry) ||
        !pending.position || pending.position !== bot.entity.position ||
        !Number.isFinite(bot.health) || bot.health <= 0) return
    const returning = pending.returning
    pending = null
    oxygenScopeOpen = true
    admit(returning)
  }

  function observeOxygen (packet) {
    // Mineflayer 4.39.0's named-metadata handler updates the global
    // oxygenLevel even for other entities. Use the applied own packet only.
    if (!oxygenScopeOpen || !identity || packet?.entityId !== identity.id || !currentSelf()) return
    const keys = bot.registry?.entitiesByName?.player?.metadataKeys
    const key = Array.isArray(keys) ? keys.indexOf('air_supply') : -1
    if (key < 0 || !Array.isArray(packet.metadata)) return
    const rows = packet.metadata.filter(row => row?.key === key)
    if (rows.length === 0) return // Partial metadata: no new air evidence.
    const ticks = rows[0].value
    const next = rows.length === 1 && rows[0].type === 'int' && Number.isInteger(ticks) &&
      ticks >= -2147483648 && ticks <= 2147483647 && bot.entity.metadata?.[key] === ticks
      ? Math.max(0, ticks) / 15 : null
    if (next === oxygen) return
    oxygen = next
    // Publish only a change of the applied own scoped sample, after updating
    // the cache. Mineflayer's generic breath event can precede this handler
    // and can refer to another entity. No unrelated event is needed.
    onOxygenChange()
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
        positions.delete(bot.entities?.[entityId])
        wireSpawn = typeof objectUUID === 'string' && objectUUID.length !== 0
          ? { id: entityId, uuid: objectUUID, seq: nextSequence() }
          : null
      })
    }
    // Pinned entities.js also emits a synthetic self entitySpawn on a
    // normal health/spawn. Only a *server* spawn packet replaces the ID.
    bot._client?.on('spawn_entity', packet => {
      const e = bot.entities?.[packet.entityId]
      const seen = wireSpawn?.seen
      if (seen && seen === entities.get(e)) seen.bornAt = wireSpawn.seq
      rememberPosition(packet)
      wireSpawn = null
      if (identity && packet.entityId === identity.id) lost()
      // The Mineflayer entitySpawn callback runs before bornAt is applied.
      // Publish the actual generation once, after the server packet handler.
      else if (e && seenEntity(e)?.bornAt !== undefined && relativeClass(e.position) === true) onNearbyChange()
    })
    // An independently applied absolute position can restore geometric
    // relevance without inventing an entity birth/identity. A relative delta
    // alone, a synthetic callback, or cached respawn coordinates cannot.
    function relativeClass(p) {
      const origin = bot.entity?.position
      if (!validRegistryPosition(origin) || !validRegistryPosition(p)) return null
      const dx = p.x - origin.x, dy = p.y - origin.y, dz = p.z - origin.z
      return Math.sqrt(dx * dx + dy * dy + dz * dz) <= MAX_NEARBY_ENTITY_DISTANCE
    }
    function recordPosition(e) {
      const prior = positionEvidence(e)
      const p = { x: e.position.x, y: e.position.y, z: e.position.z }
      positions.set(e, { id: e.id, uuid: e.uuid, p, ...localScope() })
      // This only changes the observation projection for unbound entities.
      // The prior and new positions are compared against the same own origin.
      if (!seenEntity(e) && (!prior || relativeClass(prior.p) !== relativeClass(p))) onNearbyChange()
    }
    function losePosition(e) {
      if (positionEvidence(e)) {
        positions.delete(e)
        if (!seenEntity(e)) onNearbyChange()
      }
    }
    function rememberPosition(packet) {
      if (bot.version !== '1.21.8' || !currentSelf()) return
      const e = bot.entities?.[packet.entityId]
      if (!e || e === bot.entity || seenEntity(e) ||
          !Number.isSafeInteger(e.id) || e.id !== packet.entityId) return
      if (e.isValid !== false && validRegistryPosition(packet) && validRegistryPosition(e.position) &&
          ['x', 'y', 'z'].every(k => packet[k] === e.position[k])) recordPosition(e)
      else losePosition(e)
    }
    if (bot.version === '1.21.8') {
      for (const event of ['entity_teleport', 'sync_entity_position']) {
        bot._client?.on(event, rememberPosition)
      }
      for (const event of ['rel_entity_move', 'entity_move_look']) {
        bot._client?.on(event, packet => {
          // A delta can update a previously witnessed base, never invent one.
          const e = bot.entities?.[packet.entityId]
          const prior = positionEvidence(e)
          if (!prior || !currentSelf()) return
          if (e.isValid !== false && validRegistryPosition(e.position) &&
              ['x', 'y', 'z'].every(k => {
                const d = packet['d' + k.toUpperCase()]
                return Number.isInteger(d) && d >= -32768 && d <= 32767 &&
                  prior.p[k] + d / 4096 === e.position[k]
              })) recordPosition(e)
          else losePosition(e)
        })
      }
    }
    bot._client?.on('entity_destroy', packet => {
      if (identity && packet.entityIds?.includes(identity.id)) lost()
    })
    bot._client?.prependListener('start_configuration', () => {
      clearOxygen()
      clearEntityEvidence()
    })
    bot._client?.prependListener('respawn', clearOxygen)
    bot._client?.on('entity_metadata', observeOxygen)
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
    return seen && seen.id === entity.id && seen.uuid === entity.uuid && currentScope(seen) &&
      bot.entities?.[entity.id] === entity ? seen : undefined
  }

  function positionEvidence(entity) {
    const observed = positions.get(entity)
    return observed && observed.id === entity.id && observed.uuid === entity.uuid &&
      currentScope(observed) && bot.entities?.[entity.id] === entity ? observed : undefined
  }
  function scopedBirth(entity) {
    const seen = seenEntity(entity)
    if (seen?.bornAt === undefined) return undefined
    if (!bodyFloor) return seen
    if (!birthScope.has(seen)) birthScope.set(seen, Object.freeze({
      ...seen, bornAt: Math.max(bodyFloor, seen.bornAt)
    }))
    return birthScope.get(seen)
  }

  return {
    admitBody(sequence) {
      if (!Number.isSafeInteger(sequence) || sequence < 1) throw new Error('invalid body birth scope')
      bodyFloor = sequence
      birthScope = new WeakMap()
      nearbyDiagnosticKey = null
    },
    ready () {
      if (!bind()) return
      pending.spawned = true
      complete()
    },
    currentSelf,
    oxygenLevel: () => oxygenScopeOpen && oxygen !== null && currentSelf() ? oxygen : null,
    handKnown: () => hand && currentSelf() && Number.isInteger(bot.quickBarSlot) &&
      bot.quickBarSlot >= 0 && bot.quickBarSlot < 9,
    currentEntity: entity => !!seenEntity(entity),
    positionCurrent(entity) {
      const observed = positionEvidence(entity)
      if (!observed) return false
      if (validRegistryPosition(entity.position) &&
          ['x', 'y', 'z'].every(k => observed.p[k] === entity.position[k])) return true
      // This observation itself already sees the invalidation. Retire the
      // witness so a later exact server position is a meaningful new change.
      positions.delete(entity)
      return false
    },
    nearbyDiagnostic(known, reasons) {
      // Emit scope/reason transitions only, not every perception or count
      // change, with no target IDs, names or positions. Bounded counter data.
      const key = JSON.stringify([known, ...Object.values(reasons).map(n => n > 0)])
      if (key === nearbyDiagnosticKey) return
      nearbyDiagnosticKey = key
      onNearbyDiagnostic({ known, body_spawn_seq: bodyFloor || null,
        reasons: Object.fromEntries(Object.entries(reasons).map(([k, n]) => [k, Math.min(n, 65535)])) })
    },
    // Use one admitted-body-relative sequence for both approaches and hits.
    // Unknown stays unknown; the WeakMap key is the exact raw server incarnation.
    serverBirth: entity => scopedBirth(entity)?.bornAt,
    serverIncarnation: scopedBirth
  }
}
