import { focusedEntityObservation, validRegistryPosition } from './entity_spatial.mjs'

// One selective, read-only sample of the current registry. Never a movement
// packet, target grant, all-entity inventory, or claim of complete visibility.
export const LOOK_EFFECT = 'look_at_observed'
const CONTROLS = ['forward', 'back', 'left', 'right', 'jump', 'sprint', 'sneak']
const DIRECTIONS = {forward:0,left:Math.PI/2,right:-Math.PI/2,back:Math.PI}
const WORLD = /^[a-z0-9_.:/-]{1,128}$/
const AIR = new Set(['air', 'cave_air'])

// LOOK is a read, not a route or a swim grant. In water, attest the
// presently occupied center-column cells only; never infer a safe path,
// surface clearance, or absence of other objects. Flow/unknown are not a
// stationary aquatic witness.
function observedMedium(bot, columns, position, head, inWater, grounded) {
  if (inWater === false) return grounded ? 'ground' : null
  if (inWater !== true) return null
  try {
    const foot = position.floored()
    const cells = []
    for (let y = foot.y; y <= head.y; y++) {
      const p = foot.offset(0, y - foot.y, 0)
      if (!columns.has(p)) return null
      const b = bot.blockAt(p, false)
      if (!b || !b.position?.equals(p) || !Array.isArray(b.shapes)
          || b.shapes.length !== 0 || !Number.isSafeInteger(b.stateId)) return null
      if (AIR.has(b.name)) cells.push('air')
      else if (b.name === 'water' && [0, '0'].includes(b.getProperties?.().level)) cells.push('water')
      else return null
    }
    return cells.includes('water') ? cells.join(':') : null
  } catch {
    return null
  }
}

export function nativeLook (bot, columns, incarnation, focusTerrain = () => [], directional = false) {
  let correction = 0
  let pending = null
  bot.on('forcedMove', () => { correction++; pending = null })
  const capture = () => {
    const { onGround, yaw, eyeHeight, position, velocity, isInWater, isInLava } = bot.entity ?? {}
    const level = columns.level(), epoch = columns.epoch()
    const actor = bot.entity
    if (!Number.isSafeInteger(actor?.id) || bot.entities?.[actor.id] !== actor
        || bot.vehicle || bot.isSleeping || bot.jumpQueued || isInLava !== false ||
        bot.game?.gameMode !== 'survival' || bot._client?.state !== 'play' ||
        !WORLD.test(level ?? '') || !Number.isSafeInteger(epoch) || epoch < 1 ||
        !validRegistryPosition(position) || !Number.isFinite(yaw) ||
        !Number.isFinite(eyeHeight) || eyeHeight <= 0 || eyeHeight > 2 ||
        velocity?.x !== 0 || velocity.z !== 0 || !Number.isFinite(velocity.y) ||
        (onGround === true ? velocity.y > 0 : velocity.y !== 0) ||
        !columns.has(position.floored()) ||
        typeof bot.getControlState !== 'function' || CONTROLS.some(control => bot.getControlState(control) !== false)) {
      return null
    }
    const head = position.offset(0, eyeHeight, 0).floored()
    if (!validRegistryPosition(head) || !columns.has(head)) return null
    const medium = observedMedium(bot, columns, position, head, isInWater, onGround === true)
    if (medium === null) return null
    return {
      actor, uuid: actor.uuid, position: position.clone(), rawYaw: yaw,
      yaw: Math.atan2(Math.sin(yaw), Math.cos(yaw)), eyeHeight, level, epoch, correction, medium
    }
  }
  const same = (a, b) => a && b && a.actor === b.actor && a.uuid === b.uuid &&
    a.level === b.level && a.epoch === b.epoch && a.correction === b.correction &&
    a.position.equals(b.position) && a.rawYaw === b.rawYaw && a.eyeHeight === b.eyeHeight && a.medium === b.medium
  const view = mark => mark && ({ level: mark.level, epoch: mark.epoch, yaw: mark.yaw, ...(directional ? {directional:true} : {}) })

  return {
    capture,
    clear () { pending = null },
    view () { return view(capture()) },
    arm (witness, current, markDispatched = () => {}, direction = "forward") {
      const mark = witness?.look
      if (pending || !current() || !same(mark, capture()) || !Object.hasOwn(DIRECTIONS,direction) || (!directional && direction!=="forward")) throw new Error('stale_look')
      markDispatched() // logical readback reservation is now consumed
      pending = { mark, direction, before: witness.id, after: witness.id.slice(0, -7) + ':after:0' }
    },
    read (requestId, seq, allowed, frontSurface = null) {
      const proof = pending
      pending = null // Even a mismatched or interrupted probe cannot leave it reusable.
      if (!allowed) return null
      const mark = capture()
      if (!proof || proof.after !== requestId || !same(proof.mark, mark)) return view(mark)
      const yaw=mark.yaw+DIRECTIONS[proof.direction]
      const terrain = focusTerrain({...mark,yaw})
      return {
        ...view(mark), sample: {
          witness: proof.before, ...(proof.direction!=="forward" ? {direction:proof.direction} : {}),
          entities: focusedEntityObservation(bot, mark.actor, mark.position, yaw, seq, incarnation),
          ...(frontSurface && proof.direction==="forward" ? { front_surface: frontSurface } : {}),
          ...(terrain.length ? { terrain } : {})
        }
      }
    }
  }
}
