import { randomUUID } from 'node:crypto'
import { createRequire } from 'node:module'
import readline from 'node:readline'
import { publicChat } from './v02_chat.mjs'
import { adjacentOnce } from './v02_route.mjs'

import {
  attachHealthSynchronizedSpawnListeners,
  attachInventoryUpdateListenerAfterInjection,
  createControlPulse,
  attachRestoreInventoryGate,
  onParentLoss,
  captureProbeWitness,
  observedNpc,
  entityBinding,
  admitWitnessedEffect,
  scopedHurt,
  attachSelfDamage,
  resolveAttackEntity
} from './bridge_hooks.mjs'
import {
  admitProbeRequestId,
  makeEnvelope,
  makeProbePayload,
  parseArgs,
  parseCommand,
  shouldEmitTimeObservation,
  snapshotFromBot
} from './protocol.mjs'

const EXPECTED_MINEFLAYER_VERSION = '4.39.0'
const require = createRequire(import.meta.url)
const mineflayer = require('mineflayer')
const mineflayerPackage = require('mineflayer/package.json')

if (mineflayerPackage.version !== EXPECTED_MINEFLAYER_VERSION) {
  process.stderr.write(
    'expected mineflayer ' + EXPECTED_MINEFLAYER_VERSION +
    ' but loaded ' + String(mineflayerPackage.version) + '\n'
  )
  process.exit(2)
}

let config
try {
  config = parseArgs(process.argv.slice(2))
} catch (error) {
  process.stderr.write('invalid adapter arguments: ' + String(error.message || error) + '\n')
  process.exit(2)
}

const sessionId = randomUUID()
let seq = 0
let spawned = false
let closing = false
let ended = false
let parentGone = false
let inputReader = null
let witness = null
let currentNpc = null
let issuedNpc = null
let actor = null
let lastObservedDay = null
let lastObservedIsDay = null
const seenActionIds = new Set()
const seenProbeRequestIds = new Set()

function emit (type, payload = {}) {
  if (parentGone) return
  const message = makeEnvelope(sessionId, seq, type, payload)
  seq += 1
  process.stdout.write(JSON.stringify(message) + '\n')
  return message.seq
}

function emitAdapterError (error) {
  const message = String(error && error.message ? error.message : error)
  process.stderr.write(message + '\n')
  emit('adapter_error', { message })
}

function emitObservation (kind, requestId = undefined, goneId = undefined) {
  try {
    if (spawned && !freshInventory.currentSelf()) return
    const snapshot = snapshotFromBot(bot, goneId, freshInventory)
    if (spawned) snapshot.actor = { entity_id: actor.id, spawn_seq: actor.since }
    if (step) snapshot.footing = spawned && pulseReady ? step.project(snapshot, seq) : null
    currentNpc = pulseReady ? observedNpc(bot, snapshot, seq, currentNpc) : null
    if (kind === 'probe') {
      witness = requestId === undefined ? null : captureProbeWitness(bot, requestId, snapshot, currentNpc, actor)
      if (step && witness) witness.footing = snapshot.footing
    }
    emit('observation', kind === 'probe'
      ? makeProbePayload(snapshot, requestId)
      : { kind, snapshot })
  } catch (error) {
    step?.close()
    emitAdapterError(error)
  }
}

const options = {
  host: config.host,
  port: config.port,
  username: config.username,
  auth: 'offline',
  logErrors: false,
  respawn: true
}
if (config.version !== null) {
  options.version = config.version
}

emit('adapter_started', {
  mineflayer_version: mineflayerPackage.version,
  config
})

const bot = mineflayer.createBot(options)
let pulseReady = false
const chat = publicChat(bot, config.chat, emit, () =>
  spawned && pulseReady && !closing && !ended && bot.health > 0 && freshInventory.currentSelf())
const movePulse = createControlPulse(bot, (error) => {
  pulseReady = false
  emitAdapterError(error)
  bot.quit('timed movement release failed')
})

const step = config.move === 'adjacent_once' ? adjacentOnce(bot, movePulse) : null
const freshInventory = attachRestoreInventoryGate(bot, returning => {
  if (closing || ended || parentGone) return
  // Keep old coordinates and slots off the wire even on the lifecycle marker.
  if (returning) emitObservation('respawn')
  spawned = true
  chat.reset()
  currentNpc = issuedNpc = null
  pulseReady = true
  witness = null
  actor = entityBinding(bot.entity, seq)
  emitObservation('spawn')
}, () => {
  if (spawned && pulseReady) emitObservation('inventory')
}, actorLost, config.version === '1.21.8' ? () => seq : null)

if (config.version === '1.21.8') {
  attachSelfDamage(bot, () =>
    spawned && pulseReady && !closing && !ended && bot.health > 0 &&
    freshInventory.currentSelf() ? { actor, npc: currentNpc } : null,
  freshInventory.serverBirth, damage => emit('self_damage', damage))
}

attachHealthSynchronizedSpawnListeners(
  bot,
  freshInventory.ready,
  () => {
    if (spawned) emitObservation('health')
  }
)

bot.on('time', () => {
  if (!spawned) return
  if (
    !bot.time ||
    !Number.isFinite(bot.time.day) ||
    typeof bot.time.isDay !== 'boolean'
  ) return

  if (!shouldEmitTimeObservation(
    lastObservedDay,
    lastObservedIsDay,
    bot.time
  )) return

  lastObservedDay = bot.time.day
  lastObservedIsDay = bot.time.isDay
  emitObservation('time')
})

attachInventoryUpdateListenerAfterInjection(bot, () => {
  if (spawned) emitObservation('inventory')
})

function actorLost () {
  if (!spawned) return
  step?.close()
  spawned = pulseReady = false
  witness = currentNpc = issuedNpc = actor = null
  chat.reset()
  try {
    movePulse.stop()
    bot.clearControlStates()
  } finally {
    emitAdapterError(new Error('current_body_replaced'))
  }
}

bot.on('entitySpawn', (entity) => {
  if (!spawned || entity.id === bot.entity.id) return
  const replaced = currentNpc?.id === entity.id
  if (replaced) currentNpc = null
  emitObservation(replaced ? 'entity_renewed' : 'entities')
})

bot.on('entityGone', (entity) => {
  // Mineflayer may notify before removing the object from its registry.
  if (currentNpc?.id === entity.id) currentNpc = null
  if (spawned && entity.id !== bot.entity.id) emitObservation('entities', undefined, entity.id)
})

bot.on('entityHurt', (entity, source) => {
  if (!spawned) return
  try {
    if (!freshInventory.currentSelf()) return
    emit('entity_hurt', scopedHurt(bot, issuedNpc, actor, currentNpc, entity, source))
  } catch (error) {
    emitAdapterError(error)
  }
})

bot.on('move', () => {
  if (spawned) emitObservation('move')
})

bot.on('forcedMove', () => {
  if (spawned) emitObservation('forcedMove')
})

bot.on('death', () => {
  step?.close()
  chat.reset()
  witness = null
  pulseReady = false
  movePulse.stop()
  if (spawned) emitObservation('death')
  spawned = false
})

bot.on('respawn', () => {
  step?.close()
  chat.reset()
  witness = null
  pulseReady = false
  movePulse.stop()
  // A lifecycle marker is not a body grant, even for legacy untimed commands.
  spawned = false
})

bot.on('error', (error) => {
  emitAdapterError(error)
})

bot.on('end', (reason) => {
  ended = true
  chat.reset()
  witness = null
  pulseReady = false
  movePulse.stop()
  spawned = false
  emit('connection_end', { reason: String(reason || 'connection ended') })
  if (inputReader !== null) inputReader.close()
  process.exitCode = closing && !parentGone ? 0 : 3
})

function emitEffectResult (command, result, error = null) {
  emit('effect_result', {
    action_id: command.action_id,
    effect: command.effect,
    result,
    error
  })
}

async function handleEffect (command) {
  if (seenActionIds.has(command.action_id)) {
    emitEffectResult(command, 'rejected', 'duplicate_action_id')
    return
  }
  seenActionIds.add(command.action_id)

  if (spawned) freshInventory.currentSelf()
  if (!spawned) {
    emitEffectResult(command, 'rejected', 'not_spawned')
    return
  }

  try {
    if (!freshInventory.handKnown() && ['equip_item', 'consume_held', 'attack_entity'].includes(command.effect)) {
      emitEffectResult(command, 'rejected', 'selected_slot_unconfirmed')
      return
    }
    const starting = command.effect === 'set_control' && command.state
    const current = starting || command.effect === 'attack_entity'
      ? snapshotFromBot(bot, undefined, freshInventory)
      : null
    if (current && !current.readiness.nearby) {
      emitEffectResult(command, 'rejected', 'nearby_scope_unconfirmed')
      return
    }
    if (!step && command.step_seq !== undefined) throw new Error('adjacent_mode_unavailable')
    if (command.witness !== undefined) {
      if (!pulseReady || closing) throw new Error('body_unavailable')
      admitWitnessedEffect(bot, witness, command, currentNpc)
    }
    if (command.effect === 'set_control') {
      if (step && starting) {
        current.actor = { entity_id: actor.id, spawn_seq: actor.since }
        if (!step.admit(current, witness, command)) throw new Error('unconfirmed_adjacent_step')
      }
      if (command.pulse_ms !== undefined) {
        if (!pulseReady || closing || !movePulse.start(command.control, command.pulse_ms, command.remaining)) {
          emitEffectResult(command, 'rejected', 'timed_control_unavailable')
          return
        }
      } else {
        if (movePulse.active()) {
          emitEffectResult(command, 'rejected', 'timed_control_active')
          return
        }
        bot.setControlState(command.control, command.state)
      }
      emitEffectResult(command, 'applied')
      return
    }

    if (command.effect === 'clear_controls') {
      movePulse.stop()
      bot.clearControlStates()
      emitEffectResult(command, 'applied')
      return
    }

    if (command.effect === 'equip_item') {
      const item = bot.inventory.items().find(
        (candidate) => candidate.name === command.item_name
      )
      if (!item) {
        emitEffectResult(command, 'rejected', 'item_not_found')
        return
      }
      await bot.equip(item, 'hand')
      if (command.witness !== undefined) {
        if (witness?.id !== command.witness) throw new Error('stale_equip')
        witness.equipped = item.name
      }
      emitEffectResult(command, 'applied')
      return
    }

    if (command.effect === 'consume_held') {
      if (!bot.heldItem) {
        emitEffectResult(command, 'rejected', 'no_held_item')
        return
      }
      await bot.consume()
      emitEffectResult(command, 'applied')
      return
    }

    if (command.effect === 'look') {
      await bot.look(command.yaw, command.pitch)
      emitEffectResult(command, 'applied')
      return
    }

    if (command.effect === 'attack_entity') {
      const target = resolveAttackEntity(bot, command.entity_id)
      issuedNpc = command.witness !== undefined ? witness : null
      await bot.attack(target)
      emitEffectResult(command, 'applied')
      return
    }

    emitEffectResult(command, 'rejected', 'unsupported_effect')
  } catch (error) {
    emitEffectResult(
      command,
      'rejected',
      String(error && error.message ? error.message : error)
    )
  }
}

function handleShutdown () {
  chat.reset()
  witness = null
  closing = true
  pulseReady = false
  movePulse.stop()
  if (spawned) {
    bot.clearControlStates()
  }
  emit('shutdown_ack')
  if (inputReader !== null) inputReader.close()
  bot.quit('RelaySelf adapter shutdown')
}

async function handleLine (line) {
  if (closing || ended) return
  let raw
  try {
    raw = JSON.parse(line)
  } catch (error) {
    emit('command_error', { message: 'invalid_json' })
    return
  }

  let command
  try {
    command = parseCommand(raw)
  } catch (error) {
    emit('command_error', {
      message: String(error && error.message ? error.message : error)
    })
    return
  }

  if (command.type === 'chat_reply') {
    chat.reply(command)
    return
  }
  if (command.type === 'effect') {
    await handleEffect(command)
    return
  }

  if (command.type === 'observe') {
    if (!spawned) {
      emit('command_error', { message: 'observe_before_spawn' })
      return
    }
    if (command.request_id !== undefined &&
        !admitProbeRequestId(seenProbeRequestIds, command.request_id)) {
      emit('command_error', { message: 'duplicate_probe_request_id' })
      return
    }
    emitObservation('probe', command.request_id)
    return
  }

  if (command.type === 'shutdown') {
    handleShutdown()
  }
}

inputReader = readline.createInterface({
  input: process.stdin,
  crlfDelay: Infinity
})

let commandQueue = Promise.resolve()
const lostParent = onParentLoss(bot, movePulse, () => {
  closing = parentGone = true
  chat.reset()
  pulseReady = false
  witness = null
  process.exitCode = 3
})
function disconnectParent () {
  if (!closing && !ended) lostParent()
}
inputReader.on('close', disconnectParent)
process.stdout.on('error', disconnectParent)
inputReader.on('line', (line) => {
  commandQueue = commandQueue
    .then(() => handleLine(line))
    .catch((error) => {
      emitAdapterError(error)
    })
})
