import { menuEffects, admitMenuCommand } from './v02_menu_physical.mjs'
import { nearbyEntityObservation } from './entity_spatial.mjs'
import { admitsAgro, agroEffects } from './v02_agro.mjs'
import { admitCreationCommand, creationEffects } from './v02_creation.mjs'
import { DROP_EFFECT, isDropBinding } from "./v02_release.mjs"
import { admitEquipmentCancel, admitEquipmentCommand, equipmentEffects } from './v02_equipment.mjs'
import { LOOK_EFFECT } from './v02_look.mjs'
import { BRACE_EFFECT } from './v02_defense.mjs'
const SWIM_EFFECT = 'swim_escape'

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
  LOOK_EFFECT,
  'attack_entity',
  ...creationEffects,
  ...menuEffects,
  ...equipmentEffects,
  ...agroEffects,
  'dig_block', DROP_EFFECT, SWIM_EFFECT, BRACE_EFFECT
])

export { MAX_NEARBY_ENTITY_DISTANCE, MAX_NEARBY_ENTITIES, NEARBY_ENTITY_SOURCE_SCOPE } from './entity_spatial.mjs'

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

function validWalkDestination (value, settled) {
  if (typeof value !== 'string' || value.length > 50) return false
  const frontier = /^frontier:([1-9][0-9]*):16$/.exec(value)
  if (frontier) return Number.isSafeInteger(settled) && Number(frontier[1]) === settled &&
    value === `frontier:${settled}:16`
  const directional = /^frontier:([1-9][0-9]*):(forward|left|right|back):16$/.exec(value)
  if (directional) return Number.isSafeInteger(settled) && Number(directional[1]) === settled &&
    value === `frontier:${settled}:${directional[2]}:16`
  const subject = /^subject:(0|[1-9][0-9]*):([1-9][0-9]*)$/.exec(value)
  if (subject) {
    const [id, born] = subject.slice(1).map(Number)
    // A retained Body walking witness may predate a newly observed subject.
    // This validates syntax only; current admitted actor, witness, observed
    // incarnation and the selected subject's local route are checked by Body.
    return Number.isSafeInteger(settled) && settled > 0 &&
      [id, born].every(Number.isSafeInteger) && value === `subject:${id}:${born}`
  }
  const match = /^place:([1-9][0-9]*):(-?(?:0|[1-9][0-9]*)):(-?(?:0|[1-9][0-9]*)):(-?(?:0|[1-9][0-9]*))$/.exec(value)
  if (!match) return false
  const [seq, x, y, z] = match.slice(1).map(Number)
  return [seq, x, y, z].every(Number.isSafeInteger) && seq <= settled &&
    Math.max(Math.abs(x), Math.abs(z)) <= 29999980 && Math.abs(y) <= 2048 &&
    value === `place:${seq}:${x}:${y}:${z}`
}

function requireFiniteNumber (name, value) {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new Error(name + ' must be a finite number')
  }
  return value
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
    } else if (key === '--auth') {
      if(config.auth!==undefined||!['offline','microsoft'].includes(value))throw new Error('invalid explicit authentication mode')
      config.auth=value
    } else if (key === '--chat') {
      if (config.chat !== undefined || !['receive', 'reply_public'].includes(value)) {
        throw new Error('invalid chat mode')
      }
      config.chat = value
    } else if (key === '--move') {
      if (config.move !== undefined || !['adjacent_once', 'observed_steps', 'home_corridor'].includes(value)) throw new Error('invalid move mode')
      config.move = value
    } else if (key === '--release') {
      if (config.release !== undefined || value !== 'on') throw new Error('invalid DROP mode')
      config.release = true
    } else if (key === '--menu') {
      if(config.menu!==undefined||!['observed','extended'].includes(value))throw new Error('invalid menu mode')
      config.menu=true
      if(value==='extended')config.menu_extended=true
    } else if (key === '--creation') {
      if (config.creation !== undefined || !['craft', 'place', 'both'].includes(value)) throw new Error('invalid creation mode')
      config.creation = value
    } else if (key === '--agro') {
      if (config.agro !== undefined || value !== 'on') throw new Error('invalid agriculture mode')
      config.agro = true
    } else if (key === '--gather') {
      if (config.gather !== undefined || !['dig', 'acquire', 'both'].includes(value)) {
        throw new Error('invalid gather mode')
      }
      config.gather = value
    } else if (key === '--equipment') {
      if (config.equipment !== undefined || !['head', 'armor'].includes(value)) throw new Error('invalid equipment mode')
      config.equipment = true
    } else if (key === '--life-view') {
      if (config.life_view !== undefined || !['v1', 'paper_home_v1', 'paper_home_return_v1'].includes(value)) throw new Error('invalid life view')
      config.life_view = value
    } else if (key === '--look') {
      if (config.look !== undefined || value !== 'observed') throw new Error('invalid LOOK mode')
      config.look = true
    } else if (key === '--sleep') {
      if (config.sleep !== undefined || value !== 'observed') throw new Error('invalid sleep mode')
      config.sleep = true
    } else if (key === '--version') {
      config.version = requireText('version', value)
    } else {
      throw new Error('unknown argument: ' + key)
    }
  }

  if(config.auth==='microsoft'&&(config.host!=='127.0.0.1'||config.port<1024||
    config.port===25565||config.version!=='1.21.8'||!/^[A-Za-z0-9_]{3,16}$/.test(config.username)||
    config.life_view==='paper_home_return_v1'))throw new Error('Microsoft mode requires isolated local Java profile and no legacy return binding')

  if ((config.chat || config.gather) && (config.host !== '127.0.0.1' || config.port === 25565 || config.version !== '1.21.8')) {
    throw new Error('chat and gather require a dedicated loopback DEV world')
  }
  if (config.move && (config.host !== '127.0.0.1' || config.port === 25565 || config.version !== '1.21.8')) {
    throw new Error('adjacent_once requires a dedicated loopback DEV world')
  }
  if (config.life_view && (config.host !== '127.0.0.1' || config.port === 25565 || config.version !== '1.21.8')) {
    throw new Error('life view requires a dedicated loopback DEV world')
  }
  if (config.release && (config.host !== '127.0.0.1' || config.port === 25565 ||
      config.version !== '1.21.8' || config.life_view === 'paper_home_return_v1')) {
    throw new Error('DROP requires a dedicated loopback DEV world')
  }
  if(config.menu && (config.host!=='127.0.0.1'||config.port===25565||config.version!=='1.21.8'||config.life_view==='paper_home_return_v1'))throw new Error('menu requires isolated Paper')
  if (config.creation && (config.host !== '127.0.0.1' || config.port === 25565 ||
      config.version !== '1.21.8' || config.life_view === 'paper_home_return_v1')) {
    throw new Error('creation requires a dedicated loopback DEV world')
  }
  if (config.equipment && (config.host !== '127.0.0.1' || config.port === 25565 ||
      config.version !== '1.21.8' || config.life_view === 'paper_home_return_v1')) {
    throw new Error('equipment requires a dedicated loopback DEV world')
  }
  if (config.agro && (config.host !== '127.0.0.1' || config.port === 25565 ||
      config.version !== '1.21.8' || config.life_view === 'paper_home_return_v1')) {
    throw new Error('agriculture requires a dedicated loopback DEV world')
  }
  if (config.move === 'home_corridor' && config.life_view !== 'paper_home_return_v1') {
    throw new Error('home corridor requires current Paper readback')
  }
  if (config.life_view === 'paper_home_return_v1' &&
      (config.chat || config.gather || (config.move && config.move !== 'home_corridor'))) {
    throw new Error('return view cannot use separate MOVE or chat controls')
  }
  if (config.look && (config.host !== '127.0.0.1' || config.port === 25565 ||
      config.version !== '1.21.8' || config.life_view === 'paper_home_return_v1')) {
    throw new Error('LOOK requires a dedicated loopback DEV world')
  }
  if (config.sleep && !['v1', 'paper_home_v1'].includes(config.life_view)) {
    throw new Error('sleep requires the isolated life view')
  }
  return Object.freeze(config)
}

export function parseCommand (raw, mode = undefined, creation = undefined, capabilities = {}) {
  const { release = false, equipment = false, look = false, agro = false } = capabilities
  const value = requireObject('command', raw)
  requireText('command type', value.type)

  // Optional host-issued body incarnation, independent of queue decode time.
  // Legacy local DEV commands remain accepted; v0.2 NativeChannel always
  // stamps its correlated read/effect with the exact admitted actor.
  if (Object.hasOwn(value, 'body_actor')) {
    if (!['effect','observe'].includes(value.type) ||
        (value.type==='observe' && !Object.hasOwn(value,'request_id')))
      throw new Error('body binding requires correlated command')
    const actor= requireObject('body_actor',value.body_actor)
    requireExactKeys('body_actor',actor,['entity_id','spawn_seq'])
    if (!Number.isSafeInteger(actor.entity_id) || actor.entity_id<0 ||
        !Number.isSafeInteger(actor.spawn_seq) || actor.spawn_seq<=0)
      throw new Error('invalid body_actor')
    const {body_actor,...command}=value
    return Object.freeze({...parseCommand(command,mode,creation,capabilities),
      body_actor:Object.freeze({...body_actor})})
  }

  if(value.type==='effect'&&menuEffects.has(value.effect)){
    requireExactKeys('menu command',value,['type','action_id','effect','witness','target'])
    requireProbeRequestId(value.action_id);requireProbeRequestId(value.witness)
    if(!admitMenuCommand(value,capabilities.menu))throw new Error('unconfirmed menu command')
    return Object.freeze({...value})
  }
  if (value.type === 'chat_reply') {
    requireExactKeys('chat reply', value, ['type', 'request_id', 'input_seq', 'expires_at', 'text'])
    requireProbeRequestId(value.request_id)
    if (!Number.isSafeInteger(value.input_seq) || value.input_seq <= 0 ||
        !Number.isSafeInteger(value.expires_at) || value.expires_at <= 0 ||
        typeof value.text !== 'string') throw new Error('invalid chat reply')
    return Object.freeze({ ...value })
  }

  if (value.type === 'cancel_drop' || (value.type === 'effect' && value.effect === DROP_EFFECT)) {
    const fields = ['type', 'action_id', 'witness']
    if (value.type === 'effect') {fields.push('effect'); if(value.target!==undefined) fields.push('target')}
    requireExactKeys('DROP command', value, fields)
    requireProbeRequestId(value.action_id)
    requireProbeRequestId(value.witness)
    if (release !== true || !isDropBinding(value)) throw new Error('unconfirmed DROP command')
    return Object.freeze({ ...value })
  }

  if (value.type === 'cancel_agro' || (value.type === 'effect' && agroEffects.has(value.effect))) {
    const fields = ['type', 'action_id', 'witness']
    if (value.type === 'effect') {fields.push('effect'); if(value.target!==undefined)fields.push('target')}
    requireExactKeys('agriculture command', value, fields)
    if(value.target!==undefined && (typeof value.target!=='string'||value.target.length<1||value.target.length>250))throw new Error('invalid agriculture target')
    requireProbeRequestId(value.action_id)
    requireProbeRequestId(value.witness)
    if (agro !== true || !admitsAgro(value)) throw new Error('unconfirmed agriculture command')
    return Object.freeze({ ...value })
  }

  if (value.type === 'cancel_equipment') {
    requireExactKeys('cancel equipment', value, ['type', 'action_id', 'witness'])
    requireProbeRequestId(value.witness)
    if (!admitEquipmentCancel(value, equipment)) throw new Error('unconfirmed equipment cancellation')
    return Object.freeze({ ...value })
  }

  if (value.type === 'cancel_dig') {
    requireExactKeys('cancel dig', value, ['type', 'action_id', 'witness'])
    requireProbeRequestId(value.action_id)
    requireProbeRequestId(value.witness)
    return Object.freeze({ ...value })
  }

  if (value.type === 'effect') {
    requireText('action_id', value.action_id)
    requireText('effect', value.effect)
    if (value.effect === 'sleep_at_bed' || value.effect === 'wake_self') {
      const fields = ['type', 'action_id', 'effect', 'witness']
      if (value.effect === 'sleep_at_bed') fields.push('bed')
      requireExactKeys('sleep effect', value, fields)
      requireProbeRequestId(value.action_id)
      requireProbeRequestId(value.witness)
      if (value.effect === 'sleep_at_bed' &&
          (!Array.isArray(value.bed) || value.bed.length !== 3 ||
           !value.bed.every((n, i) => Number.isSafeInteger(n) &&
             Math.abs(n) <= (i === 1 ? 2048 : 29999980)))) throw new Error('invalid bed cell')
      if (value.bed) Object.freeze(value.bed)
      return Object.freeze({ ...value })
    }
    if (!EFFECTS.has(value.effect)) {
      throw new Error('unsupported effect: ' + value.effect)
    }

    if (value.effect === BRACE_EFFECT) {
      requireExactKeys('defensive item use', value, ['type', 'action_id', 'effect', 'witness'])
      requireProbeRequestId(value.witness)
      requireProbeRequestId(value.action_id)
      if (!value.witness.endsWith(':before') || value.action_id !== value.witness.slice(0,-7)+':'+BRACE_EFFECT)
        throw new Error('unconfirmed defensive item use')
      return Object.freeze({...value})
    }
    if (equipmentEffects.has(value.effect)) {
      requireExactKeys('equipment command', value, ['type', 'action_id', 'effect', 'witness', ...(value.target === undefined ? [] : ['target'])])
      requireProbeRequestId(value.witness)
      if (!admitEquipmentCommand(value, equipment)) throw new Error('unconfirmed equipment command')
      return Object.freeze({ ...value })
    }
    if (value.effect === SWIM_EFFECT) {
      requireExactKeys('aquatic MOVE',value,['type','action_id','effect','witness','target',...(Object.hasOwn(value,'emergency')?['emergency']:[])])
      requireProbeRequestId(value.witness)
      if(mode!=='observed_steps'||!['surface','shore'].includes(value.target)||
         (Object.hasOwn(value,'emergency')&&(value.emergency!==true||value.target!=='surface'))||
         !value.witness.endsWith(':before')||value.action_id!==value.witness.slice(0,-7)+':'+SWIM_EFFECT)
        throw new Error('unconfirmed aquatic MOVE')
      return Object.freeze({...value})
    }
    if (value.effect === LOOK_EFFECT) {
      requireExactKeys('observed LOOK', value, ['type', 'action_id', 'effect', 'witness', ...(Object.hasOwn(value,'direction')?['direction']:[])])
      requireProbeRequestId(value.witness)
      if (look !== true || (Object.hasOwn(value,'direction') && !['left','right','back'].includes(value.direction)) || !value.witness.endsWith(':before') ||
          value.action_id !== value.witness.slice(0, -7) + ':' + LOOK_EFFECT) {
        throw new Error('unconfirmed LOOK command')
      }
      return Object.freeze({ ...value })
    }

    if (creationEffects.has(value.effect)) {
      requireExactKeys('creation command', value, ['type', 'action_id', 'effect', 'witness', ...(Object.hasOwn(value,'target')?['target']:[])])
      requireProbeRequestId(value.witness)
      if (!admitCreationCommand(value, creation)) throw new Error('unconfirmed creation command')
      return Object.freeze({ ...value })
    }
    // A bare dig command has no legacy/unwitnessed interpretation.
    if (value.effect === 'dig_block') {
      requireExactKeys('dig block', value, ['type', 'action_id', 'effect', 'witness', 'cell'])
      requireProbeRequestId(value.witness)
      if (!Array.isArray(value.cell) || value.cell.length !== 3 ||
          !value.cell.every((n, i) => Number.isSafeInteger(n) &&
            Math.abs(n) <= (i === 1 ? 2048 : 30000000))) throw new Error('invalid dig cell')
      return Object.freeze({ ...value, cell: Object.freeze([...value.cell]) })
    }

    if (Object.hasOwn(value, 'witness')) {
      const { witness, remaining, seen_since: since, step_seq: step, destination, ...original } = value
      const command = parseCommand(original, mode, creation, capabilities)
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
        if (!Number.isSafeInteger(step) || step <= 0 || !(scoped.control === 'forward' ||
            (mode === 'home_corridor' && scoped.control === 'back') ||
            (mode === 'observed_steps' && ['left', 'right', 'back'].includes(scoped.control))) ||
            scoped.remaining === undefined) throw new Error('invalid adjacent MOVE binding')
        scoped.step_seq = step
      }
      if (Object.hasOwn(value, 'destination')) {
        if (mode !== 'observed_steps' || scoped.effect !== 'set_control' || scoped.pulse_ms !== 200 ||
            scoped.step_seq === undefined || !validWalkDestination(destination, scoped.step_seq) ||
            (/^frontier:[0-9]+:(forward|left|right|back):16$/.test(destination) &&
              destination !== `frontier:${scoped.step_seq}:${scoped.control}:16`) ||
            !scoped.witness.endsWith(':before') || scoped.action_id !== scoped.witness.slice(0, -7) + ':start') {
          throw new Error('invalid continuous MOVE binding')
        }
        scoped.destination = destination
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
      if (look) throw new Error('unwitnessed look unavailable in observed LOOK mode')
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
      const fields = ['type', 'request_id']
      const observe = { type: 'observe', request_id: requireProbeRequestId(value.request_id) }
      if (Object.hasOwn(value, 'settled_step')) {
        if (mode !== 'observed_steps' || !observe.request_id.endsWith(':next') ||
            !Number.isSafeInteger(value.settled_step) || value.settled_step <= 0) {
          throw new Error('invalid settled step observation')
        }
        fields.push('settled_step')
        observe.settled_step = value.settled_step
      }
      if (Object.hasOwn(value, 'destination')) {
        if (observe.settled_step === undefined || !validWalkDestination(value.destination, observe.settled_step)) {
          throw new Error('invalid settled MOVE destination')
        }
        fields.push('destination')
        observe.destination = value.destination
      }
      if (Object.hasOwn(value, 'retreat_direction')) {
        const d = value.retreat_direction
        if (mode !== 'observed_steps' || !observe.request_id.endsWith(':before') ||
            observe.settled_step !== undefined || observe.destination !== undefined ||
            !Array.isArray(d) || d.length !== 2 || !d.every(Number.isFinite) ||
            Math.abs(Math.hypot(...d) - 1) > 1e-8) {
          throw new Error('invalid directional MOVE before observation')
        }
        fields.push('retreat_direction')
        observe.retreat_direction = Object.freeze([...d])
      }
      requireExactKeys('correlated observe command', value, fields)
      return Object.freeze(observe)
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
  time,
  previousLifeTick = undefined
) {
  if (
    !time ||
    !Number.isFinite(time.day) ||
    typeof time.isDay !== 'boolean'
  ) return false

  const boundary = time.day !== previousDay || time.isDay !== previousIsDay
  if (previousLifeTick === undefined) return boundary
  const tick = time.timeOfDay
  return Number.isSafeInteger(tick) && tick >= 0 && tick < 24000 &&
    time.isDay === (tick < 13000) &&
    (boundary || previousLifeTick === null ||
      Math.floor(tick / 200) !== Math.floor(previousLifeTick / 200))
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

export function snapshotFromBot (bot, goneId = undefined, scope = undefined) {
  if (!bot || !bot.entity || !bot.entity.position) {
    throw new Error('bot position is unavailable before spawn')
  }

  const nearby = nearbyEntityObservation(bot, goneId, scope, requireFiniteNumber)
  const oxygen = scope?.oxygenLevel?.()
  return {
    health: requireFiniteNumber('bot.health', bot.health),
    food: requireFiniteNumber('bot.food', bot.food),
    food_saturation: requireFiniteNumber(
      'bot.foodSaturation',
      bot.foodSaturation
    ),
    oxygen_level: Number.isFinite(oxygen) && oxygen >= 0 ? oxygen : null,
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
