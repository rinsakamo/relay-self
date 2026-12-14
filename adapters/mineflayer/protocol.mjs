const CONTROLS = new Set([
  'forward',
  'back',
  'left',
  'right',
  'jump',
  'sprint',
  'sneak'
])

const EFFECTS = new Set([
  'set_control',
  'clear_controls',
  'equip_item',
  'consume_held',
  'look',
  'attack_entity'
])

export const MAX_NEARBY_ENTITY_DISTANCE = 16
export const MAX_NEARBY_ENTITIES = 16
export const NEARBY_ENTITY_SOURCE_SCOPE = 'mineflayer_entity_registry'

function requireObject (name, value) {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error(name + ' must be an object')
  }
  return value
}

function requireExactKeys (name, value, keys) {
  const actual = Object.keys(value).sort()
  const expected = [...keys].sort()
  if (actual.length !== expected.length || actual.some((key, i) => key !== expected[i])) {
    throw new Error(
      name + ' fields are invalid; expected=' + expected.join(',') +
      ' actual=' + actual.join(',')
    )
  }
}

function requireText (name, value) {
  if (typeof value !== 'string' || value.trim() === '') {
    throw new Error(name + ' must be a non-empty string')
  }
  return value
}

function requireProbeRequestId (value) {
  if (
    typeof value !== 'string' || value.length < 1 || value.length > 128 ||
    !/^[A-Za-z0-9]/.test(value) || /[^A-Za-z0-9._:-]/.test(value)
  ) {
    throw new Error('probe request_id must be 1..128 ASCII identifier characters')
  }
  return value
}

function requireFiniteNumber (name, value) {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new Error(name + ' must be a finite number')
  }
  return value
}

function optionalFiniteNumber (name, value) {
  if (value === undefined || value === null) return null
  return requireFiniteNumber(name, value)
}


function requireNonNegativeInteger (name, value) {
  if (!Number.isInteger(value) || value < 0) {
    throw new Error(name + ' must be a non-negative integer')
  }
  return value
}

function parsePort (value) {
  const port = Number(value)
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error('port must be an integer in 1..65535')
  }
  return port
}

export function parseArgs (argv) {
  const config = {
    host: '127.0.0.1',
    port: 25565,
    username: 'RelaySelf',
    version: null
  }

  for (let index = 0; index < argv.length; index += 2) {
    const key = argv[index]
    const value = argv[index + 1]
    if (value === undefined) {
      throw new Error('missing value for ' + key)
    }

    if (key === '--host') {
      config.host = requireText('host', value)
    } else if (key === '--port') {
      config.port = parsePort(value)
    } else if (key === '--username') {
      config.username = requireText('username', value)
    } else if (key === '--chat') {
      if (config.chat !== undefined || !['receive', 'reply_public'].includes(value)) {
        throw new Error('invalid chat mode')
      }
      config.chat = value
    } else if (key === '--move') {
      if (config.move !== undefined || value !== 'adjacent_once') throw new Error('invalid move mode')
      config.move = value
    } else if (key === '--version') {
      config.version = requireText('version', value)
    } else {
      throw new Error('unknown argument: ' + key)
    }
  }

  if (config.chat && (config.host !== '127.0.0.1' || config.port === 25565 || config.version !== '1.21.8')) {
    throw new Error('chat requires a dedicated loopback DEV world')
  }
  if (config.move && (config.host !== '127.0.0.1' || config.port === 25565 || config.version !== '1.21.8')) {
    throw new Error('adjacent_once requires a dedicated loopback DEV world')
  }
  return Object.freeze(config)
}

export function parseCommand (raw) {
  const value = requireObject('command', raw)
  requireText('command type', value.type)

  if (value.type === 'chat_reply') {
    requireExactKeys('chat reply', value, ['type', 'request_id', 'input_seq', 'expires_at', 'text'])
    requireProbeRequestId(value.request_id)
    if (!Number.isSafeInteger(value.input_seq) || value.input_seq <= 0 ||
        !Number.isSafeInteger(value.expires_at) || value.expires_at <= 0 ||
        typeof value.text !== 'string') throw new Error('invalid chat reply')
    return Object.freeze({ ...value })
  }

  if (value.type === 'effect') {
    requireText('action_id', value.action_id)
    requireText('effect', value.effect)
    if (!EFFECTS.has(value.effect)) {
      throw new Error('unsupported effect: ' + value.effect)
    }

    if (Object.hasOwn(value, 'witness')) {
      const { witness, remaining, seen_since: since, step_seq: step, ...original } = value
      const command = parseCommand(original)
      if (!['set_control', 'clear_controls', 'equip_item', 'consume_held', 'attack_entity'].includes(command.effect)) {
        throw new Error('unsupported witnessed effect')
      }
      const scoped = { ...command, witness: requireProbeRequestId(witness) }
      if (command.effect === 'attack_entity') {
        if (!Number.isSafeInteger(since) || since < 0) throw new Error('missing NPC generation')
        scoped.seen_since = since
      } else if (Object.hasOwn(value, 'seen_since')) {
        throw new Error('unexpected NPC generation')
      }
      if (Object.hasOwn(value, 'remaining')) {
        if (command.effect !== 'set_control' || command.pulse_ms !== 200 ||
            !Number.isFinite(remaining) || remaining < 0) throw new Error('invalid approach distance')
        scoped.remaining = remaining
      }
      if (Object.hasOwn(value, 'step_seq')) {
        if (!Number.isSafeInteger(step) || step <= 0 || scoped.control !== 'forward' ||
            scoped.remaining === undefined) throw new Error('invalid adjacent MOVE binding')
        scoped.step_seq = step
      }
      return Object.freeze(scoped)
    }

    if (value.effect === 'set_control') {
      const fields = ['type', 'action_id', 'effect', 'control', 'state']
      const timed = Object.hasOwn(value, 'pulse_ms')
      if (timed) fields.push('pulse_ms')
      requireExactKeys('set_control command', value, fields)
      if (!CONTROLS.has(value.control)) {
        throw new Error('unsupported control: ' + String(value.control))
      }
      if (typeof value.state !== 'boolean') {
        throw new Error('set_control state must be boolean')
      }
      if (timed && (value.pulse_ms !== 200 || !value.state ||
          !['forward', 'back', 'left', 'right'].includes(value.control))) {
        throw new Error('timed MOVE requires a 200 ms directional start')
      }
      const command = {
        type: 'effect', action_id: value.action_id, effect: value.effect,
        control: value.control, state: value.state
      }
      if (timed) command.pulse_ms = value.pulse_ms
      return Object.freeze(command)
    }

    if (value.effect === 'equip_item') {
      requireExactKeys(
        'equip_item command',
        value,
        ['type', 'action_id', 'effect', 'item_name']
      )
      return Object.freeze({
        type: 'effect',
        action_id: value.action_id,
        effect: value.effect,
        item_name: requireText('item_name', value.item_name)
      })
    }

    if (value.effect === 'look') {
      requireExactKeys(
        'look command',
        value,
        ['type', 'action_id', 'effect', 'yaw', 'pitch']
      )
      return Object.freeze({
        type: 'effect',
        action_id: value.action_id,
        effect: value.effect,
        yaw: requireFiniteNumber('yaw', value.yaw),
        pitch: requireFiniteNumber('pitch', value.pitch)
      })
    }

    if (value.effect === 'attack_entity') {
      requireExactKeys(
        'attack_entity command',
        value,
        ['type', 'action_id', 'effect', 'entity_id']
      )
      return Object.freeze({
        type: 'effect',
        action_id: value.action_id,
        effect: value.effect,
        entity_id: requireNonNegativeInteger('entity_id', value.entity_id)
      })
    }

    requireExactKeys(
      value.effect + ' command',
      value,
      ['type', 'action_id', 'effect']
    )
    return Object.freeze({
      type: 'effect',
      action_id: value.action_id,
      effect: value.effect
    })
  }

  if (value.type === 'observe') {
    if (Object.hasOwn(value, 'request_id')) {
      requireExactKeys('correlated observe command', value, ['type', 'request_id'])
      return Object.freeze({ type: 'observe', request_id: requireProbeRequestId(value.request_id) })
    }
    requireExactKeys('observe command', value, ['type'])
    return Object.freeze({ type: 'observe' })
  }

  if (value.type === 'shutdown') {
    requireExactKeys('shutdown command', value, ['type'])
    return Object.freeze({ type: 'shutdown' })
  }

  throw new Error('unsupported command type: ' + value.type)
}

export function shouldEmitTimeObservation (
  previousDay,
  previousIsDay,
  time
) {
  if (
    !time ||
    !Number.isFinite(time.day) ||
    typeof time.isDay !== 'boolean'
  ) return false

  return time.day !== previousDay || time.isDay !== previousIsDay
}

function timeSnapshot (bot) {
  if (
    !bot.time ||
    !Number.isFinite(bot.time.timeOfDay) ||
    !Number.isFinite(bot.time.day) ||
    typeof bot.time.isDay !== 'boolean'
  ) {
    return null
  }
  return {
    time_of_day: requireNonNegativeInteger(
      'bot.time.timeOfDay',
      bot.time.timeOfDay
    ),
    day: requireNonNegativeInteger('bot.time.day', bot.time.day),
    is_day: bot.time.isDay
  }
}

function inventorySnapshot (bot) {
  if (!bot.inventory || typeof bot.inventory.items !== 'function') {
    throw new Error('bot inventory is unavailable')
  }
  return bot.inventory.items()
    .map((item) => ({
      name: requireText('inventory item name', item.name),
      count: requireNonNegativeInteger('inventory item count', item.count),
      slot: requireNonNegativeInteger('inventory item slot', item.slot)
    }))
    .sort((a, b) => a.slot - b.slot || a.name.localeCompare(b.name))
}

function distance (a, b) {
  const dx = a.x - b.x
  const dy = a.y - b.y
  const dz = a.z - b.z
  return Math.sqrt(dx * dx + dy * dy + dz * dz)
}

function nearbyEntityObservation (bot, goneId, scope) {
  const origin = bot.entity.position
  let known = !!bot.entities && typeof bot.entities === 'object' && !Array.isArray(bot.entities) &&
    bot.entities[bot.entity.id] === bot.entity
  const candidates = Object.values(bot.entities || {})
    .filter(entity => {
      if (entity === bot.entity || (goneId !== undefined && entity?.id === goneId)) return false
      if (!Number.isInteger(entity?.id) || !entity.position ||
          (scope && (entity.id === bot.entity.id || !scope.currentEntity(entity)))) {
        known = false
        return false
      }
      return entity.id !== bot.entity.id
    })
    .map((entity) => {
      const entityDistance = distance(origin, entity.position)
      return {
        id: entity.id,
        name: typeof entity.name === 'string' && entity.name.trim() !== ''
          ? entity.name
          : null,
        type: typeof entity.type === 'string' && entity.type.trim() !== ''
          ? entity.type
          : null,
        distance: requireFiniteNumber('entity distance', entityDistance),
        position: {
          x: requireFiniteNumber('entity.position.x', entity.position.x),
          y: requireFiniteNumber('entity.position.y', entity.position.y),
          z: requireFiniteNumber('entity.position.z', entity.position.z)
        }
      }
    })
    .filter((entity) => entity.distance <= MAX_NEARBY_ENTITY_DISTANCE)
    .sort((a, b) => a.distance - b.distance || a.id - b.id)

  return {
    known,
    entities: candidates.slice(0, MAX_NEARBY_ENTITIES),
    coverage: {
      source_scope: NEARBY_ENTITY_SOURCE_SCOPE,
      max_distance: MAX_NEARBY_ENTITY_DISTANCE,
      max_entities: MAX_NEARBY_ENTITIES,
      candidate_count: candidates.length,
      truncated: candidates.length > MAX_NEARBY_ENTITIES
    }
  }
}

export function snapshotFromBot (bot, goneId = undefined, scope = undefined) {
  if (!bot || !bot.entity || !bot.entity.position) {
    throw new Error('bot position is unavailable before spawn')
  }

  const nearby = nearbyEntityObservation(bot, goneId, scope)
  return {
    health: requireFiniteNumber('bot.health', bot.health),
    food: requireFiniteNumber('bot.food', bot.food),
    food_saturation: requireFiniteNumber(
      'bot.foodSaturation',
      bot.foodSaturation
    ),
    oxygen_level: optionalFiniteNumber('bot.oxygenLevel', bot.oxygenLevel),
    position: {
      x: requireFiniteNumber('position.x', bot.entity.position.x),
      y: requireFiniteNumber('position.y', bot.entity.position.y),
      z: requireFiniteNumber('position.z', bot.entity.position.z)
    },
    time: timeSnapshot(bot),
    inventory: inventorySnapshot(bot),
    nearby_entities: nearby.entities,
    nearby_entities_coverage: nearby.coverage,
    // Counts cover only confirmed rows. Unknown coverage never proves absence.
    ...(scope ? { readiness: { hand: scope.handKnown(), nearby: nearby.known } } : {})
  }
}

// Ported from the original MOVE witness path (Draft #1080), not an effect grant.
export function admitProbeRequestId (seen, requestId) {
  if (!(seen instanceof Set)) throw new Error('probe request ledger must be a Set')
  requireProbeRequestId(requestId)
  if (seen.has(requestId)) return false
  seen.add(requestId)
  return true
}

export function makeProbePayload (snapshot, requestId = undefined) {
  requireObject('probe snapshot', snapshot)
  if (requestId === undefined) return { kind: 'probe', snapshot }
  return { kind: 'probe', snapshot, request_id: requireProbeRequestId(requestId) }
}

export function makeEnvelope (sessionId, seq, type, payload = {}) {
  requireText('session_id', sessionId)
  if (!Number.isInteger(seq) || seq < 0) {
    throw new Error('seq must be a non-negative integer')
  }
  requireText('message type', type)
  requireObject('payload', payload)
  return {
    type,
    session_id: sessionId,
    seq,
    ...payload
  }
}
