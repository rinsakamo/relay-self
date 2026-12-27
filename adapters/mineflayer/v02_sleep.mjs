// Isolated 1.21.8 survival only. No movement or camera commands.
import { normalHome } from './v02_normal_home.mjs'
import { visibleBed } from './v02_bed.mjs'
import { sameEntity } from './bridge_hooks.mjs'
import { snapshotFromBot } from './protocol.mjs'

const xyz = ['x', 'y', 'z']
const footOffsets = new Map([
  ['north', [0, 1]], ['south', [0, -1]], ['west', [1, 0]], ['east', [-1, 0]]
])
const calm = new Map([
  ['animal', new Set(['cow', 'pig', 'sheep', 'chicken', 'rabbit', 'horse', 'donkey', 'mule'])],
  ['passive', new Set(['villager', 'wandering_trader', 'squid', 'glow_squid'])],
  ['ambient', new Set(['bat'])],
  ['other', new Set(['item', 'experience_orb'])],
  ['orb', new Set(['experience_orb'])]
])
const movement = ['forward', 'back', 'left', 'right', 'jump', 'sprint', 'sneak']
const activeHazards = ['Poison', 'Wither', 'InstantDamage', 'Levitation']
const position = p => p && xyz.every((axis, i) => Number.isSafeInteger(p[axis]) &&
  Math.abs(p[axis]) <= (i === 1 ? 2048 : 29999980)) ? xyz.map(axis => p[axis]) : null
const sameCell = (a, b) => a !== null && b !== null && a.every((v, i) => v === b[i])

export function observedSleep (bot, columns, currentActor, inventory, report) {
  const find = visibleBed(bot, columns)
  let overworldBedsWork = false
  let pose = null
  let at = null
  let active = null
  const home = normalHome(bot, columns, currentActor)

  const clear = () => { pose = at = active = null; home.clear() }
  bot.once('inject_allowed', () => {
    const client = bot._client
    client.on('registry_data', raw => {
      const packet = raw.codec || raw
      if (packet.id !== 'minecraft:dimension_type') return
      const entries = packet.entries?.filter(e => e.key === 'minecraft:overworld')
      const value = entries?.length === 1 ? entries[0].value?.value?.bed_works : null
      overworldBedsWork = value?.type === 'byte' && value.value === 1
    })
    client.prependListener('login', clear)
    client.prependListener('respawn', clear)
    // Read the current actor's applied metadata, not Mineflayer's local isSleeping
    // default or another player's bed occupancy. The version is pinned upstream.
    client.on('entity_metadata', packet => {
      const actor = currentActor()
      if (!actor || packet.entityId !== actor.id || !sameEntity(actor, bot.entity)) return
      const keys = bot.registry.entitiesByName.player.metadataKeys
      const entries = packet.metadata || []
      const poses = entries.filter(m => keys[m.key] === 'pose')
      const beds = entries.filter(m => keys[m.key] === 'sleeping_pos')
      if (!poses.length && !beds.length) return
      if (poses.length) {
        const row = poses[0]
        pose = poses.length === 1 && row.type === 'pose' &&
          bot.entity.metadata[row.key] === row.value
          ? row.value === 2 ? true : row.value === 0 ? false : null
          : null
        if (pose !== true) at = null
      }
      if (beds.length) {
        const row = beds[0]
        if (beds.length !== 1 || row.type !== 'optional_block_pos' ||
            bot.entity.metadata[row.key] !== row.value ||
            (row.value != null && !position(row.value))) {
          pose = at = null
        } else at = position(row.value)
      }
      if (active && sameCell(active.cell, at) && pose === true) active.seen = true
      if (active?.seen && pose === false && at === null) {
        home.completed(active.home)
        active = null
      }
      report()
    })
  })

  function safe (snapshot) {
    // Unknown/truncated entity registry cannot establish a calm bed. Treat
    // unclassified entities and animals that can become hostile as hazards.
    const cover = snapshot?.nearby_entities_coverage
    const rows = snapshot?.nearby_entities
    const effects = bot.entity.effects
    const registry = bot.registry.effectsByName
    return !bot.entity.isInWater && !bot.entity.isInLava && !!effects &&
      activeHazards.every(name => registry[name] && !effects[registry[name].id]) &&
      snapshot?.readiness?.nearby === true && cover?.truncated === false &&
      cover.candidate_count === rows.length &&
      new Set(rows.map(row => row.id)).size === rows.length &&
      rows.every(row => row.type === 'player' || calm.get(row.type)?.has(row.name))
  }

  function stationary () {
    const { onGround, velocity, vehicle, isInWater, isInLava } = bot.entity
    // Grounded prismarine physics may already have applied next-tick gravity.
    return onGround === true && !vehicle && !bot.vehicle && !isInWater && !isInLava &&
      !movement.some(control => bot.controlState[control]) &&
      xyz.every(axis => Number.isFinite(velocity?.[axis])) &&
      Math.hypot(velocity.x, velocity.z) <= 0.01 &&
      -0.09 <= velocity.y && velocity.y <= 0.01
  }

  function candidate (snapshot) {
    if (!overworldBedsWork || columns.level() !== 'minecraft:overworld' ||
        bot.game.dimension !== 'overworld' || bot.game.gameMode !== 'survival' ||
        !snapshot?.time || !(12541 <= snapshot.time.time_of_day && snapshot.time.time_of_day <= 23458) ||
        !safe(snapshot) || active || pose === true || at !== null ||
        (pose === null && bot.isSleeping !== false) ||
        !inventory.handKnown() || bot.heldItem != null || !stationary()) return null
    const hit = find()
    if (!hit || !position(hit.position) || !bot.canDigBlock(hit)) return null
    const facing = hit.getProperties().facing
    const offset = footOffsets.get(facing)
    if (!offset) return null
    const footAt = hit.position.offset(offset[0], 0, offset[1])
    if (!columns.has(footAt)) return null
    const foot = bot.blockAt(footAt)
    const properties = foot?.getProperties()
    return foot?.name === hit.name && properties?.part === 'foot' &&
      properties.facing === facing && properties.occupied === false ? hit : null
  }

  function view (snapshot) {
    const hit = candidate(snapshot)
    return {
      bed: hit ? position(hit.position) : null,
      sleeping: pose === true && at !== null ? true : pose === false && at === null ? false : null,
      at: pose === true ? at : null,
      safe: safe(snapshot)
    }
  }

  function apply (command, witness, current, moveActive, markDispatched = () => {}) {
    const actor = currentActor()
    if (!actor || !sameEntity(actor, bot.entity) || !witness ||
        witness.id !== command.witness || witness.actor !== actor ||
        witness.stage !== 'ready' || moveActive) throw new Error('stale_sleep_witness')
    if (command.effect === 'sleep_at_bed') {
      const hit = candidate(current)
      if (!hit || !sameCell(command.bed, witness.sleep?.bed ?? null) ||
          !sameCell(command.bed, position(hit.position)) ||
          !xyz.every(axis => witness.sleepPosition?.[axis] === current.position[axis]) ||
          !(current.health >= witness.sleepHealth)) throw new Error('bed_unconfirmed')
      if (!command.witness.endsWith(':before') ||
          command.action_id !== command.witness.slice(0, -7) + ':sleep_at_bed') {
        throw new Error('sleep_request_mismatch')
      }
      witness.stage = 'sleep_at_bed'
      active = { actor, cell: command.bed, start: command.action_id, seen: false, released: false, home: home.capture(hit) }
      // Same on-wire use as the pinned Mineflayer activateBlock, without a
      // lookAt await between the last gate and the gameplay packet. Empty
      // confirmed hand prevents turning a race into item placement.
      markDispatched()
      bot._client.write('block_place', {
        location: hit.position, direction: 1, hand: 0,
        cursorX: 0.5, cursorY: 0.5625, cursorZ: 0.5,
        insideBlock: false, worldBorderHit: false, sequence: 0
      })
    } else {
      if (command.effect !== 'wake_self' || !active?.seen || active.released ||
          active.actor !== actor || command.action_id !== active.start.replace(/:sleep_at_bed$/, ':wake_self') ||
          !sameCell(at, active.cell) || !sameCell(witness.sleep?.at ?? null, active.cell) ||
          pose !== true) throw new Error('wake_unconfirmed')
      witness.stage = 'wake_self'
      active.released = true
      markDispatched()
      bot._client.write('entity_action', { entityId: actor.id, actionId: 'leave_bed', jumpBoost: 0 })
    }
  }

  return {
    clear, view, apply, home: home.current,
    blocksEffects: () => active !== null || pose === true || at !== null,
    snapshot: () => snapshotFromBot(bot, undefined, inventory)
  }
}
