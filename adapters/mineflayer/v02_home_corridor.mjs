// An isolated one-corridor witness. This object never STARTs or STOPs a
// transaction; local emergency release is through the bridge's sole pulse.
import { clearRegistry, facing, ordinarySpeed, terrain } from './v02_route.mjs'
import { MAX_NEARBY_ENTITIES, MAX_NEARBY_ENTITY_DISTANCE, NEARBY_ENTITY_SOURCE_SCOPE } from './protocol.mjs'

const legs = ['enter', 'leave', 'return']
const controls = ['forward', 'back', 'left', 'right', 'jump', 'sneak', 'sprint']
const xyz = ['x', 'y', 'z']
const same = (a, b) => xyz.every(key => a?.[key] === b?.[key])
const finite = pos => xyz.every(key => Number.isFinite(pos?.[key]))

export function homeCorridor (bot, columns, pulse) {
  let site = null, offer = null, issued = null, closed = false, last = 0

  function retire () {
    if (!site || closed) return
    closed = true
    if (issued && !issued.stopped) pulse.stop()
  }

  for (const event of ['forcedMove', 'death', 'respawn', 'end']) bot.on(event, retire)
  bot.once('inject_allowed', () => {
    for (const key of ['position', 'player_rotation', 'login', 'respawn', 'start_configuration']) {
      bot._client.prependListener(key, retire)
    }
    bot._client.on('entity_velocity', packet => {
      if (site && packet.entityId === site.body.id) retire()
    })
  })
  // Explicit release on changing observations within the capped pulse. The
  // watchdog is still armed even if a chunk invalidation stops physics ticks.
  for (const key of ['physicsTick', 'blockUpdate', 'chunkColumnUnload', 'entityMoved', 'game']) {
    bot.on(key, () => {
      if (issued && !issued.stopped && !safe(() => current())) retire()
    })
  }

  function current (snapshot) {
    const body = bot.entity
    const p = body?.position, velocity = body?.velocity
    const level = columns.level()
    const heading = facing(body?.yaw)
    if (!heading || !level || !bot.world || bot._client.state !== 'play' ||
        !Number.isSafeInteger(body.id) || body.type !== 'player' ||
        bot.entities?.[body.id] !== body || bot.game?.gameMode !== 'survival' ||
        !finite(p) || !Number.isSafeInteger(p.y) || Math.abs(p.y) > 2048 ||
        Math.max(Math.abs(p.x), Math.abs(p.z)) > 29999980 ||
        !(bot.health > 0) || body.onGround !== true || bot.vehicle || bot.isSleeping ||
        body.isInLava || body.isInWater || body.elytraFlying || !bot.physicsEnabled ||
        !ordinarySpeed(bot) || !body.effects || Object.keys(body.effects).length ||
        !clearRegistry(bot, p)) return null
    if (snapshot) {
      const a = snapshot.actor, scope = snapshot.nearby_entities_coverage
      if (!Number.isSafeInteger(a?.spawn_seq) || a.spawn_seq <= 0 || a.entity_id !== body.id ||
          (site && a.spawn_seq !== site.spawn) || !same(p, snapshot.position) ||
          snapshot.health !== bot.health || !snapshot.time || snapshot.readiness?.nearby !== true ||
          scope?.source_scope !== NEARBY_ENTITY_SOURCE_SCOPE || scope.truncated !== false ||
          scope.max_entities !== MAX_NEARBY_ENTITIES || scope.max_distance !== MAX_NEARBY_ENTITY_DISTANCE ||
          scope.candidate_count !== 0 || snapshot.nearby_entities?.length !== 0) return null
    }
    const feet = p.floored()
    const start = site?.start ?? feet
    const [dx, dz] = heading
    if (site && (site.body !== body || site.level !== level || site.world !== bot.world ||
        site.uuid !== body.uuid || site.yaw !== body.yaw)) return null
    const x = p.x - start.x - 0.5, z = p.z - start.z - 0.5
    const along = x * dx + z * dz
    const cell = same(feet, start) ? 0 : same(feet, start.offset(dx, 0, dz)) ? 1 : null
    if (cell === null || Math.abs(x * dz - z * dx) > 0.10) return null
    const ready = finite(velocity) && velocity.x === 0 && velocity.z === 0 &&
      velocity.y >= -0.09 && velocity.y <= 0 && !bot.jumpQueued &&
      controls.every(key => bot.getControlState(key) === false)
    if (!site && (!ready || Math.abs(along) > 0.10)) return null
    const map = terrain(bot, columns.has)
    const floor = [-1, 0, 1, 2].map(i => map.standing(start.offset(i * dx, 0, i * dz)))
    if (!floor.every(Boolean) || (site && floor.some((value, i) => value !== site.floor[i]))) return null
    return { site: site ?? { body, uuid: body.uuid, yaw: body.yaw, world: bot.world, level,
      spawn: snapshot.actor.spawn_seq, start, dx, dz, floor }, ready, cell, p }
  }

  function safe (fn) {
    try { return fn() } catch { return null }
  }

  function qualified (access, present) {
    if (access?.level !== site?.level || access.present !== present) return false
    const pad = site.start.offset(site.dx, 0, site.dz)
    return xyz.every((key, index) => pad[key] === access.pad[index])
  }

  function candidate (now, access, seq) {
    const index = issued ? legs.indexOf(issued.step.leg) + 1 : 0
    if (!now.ready || (issued && !issued.stopped) || index >= legs.length ||
        (index === 1 && (now.cell !== 1 || !qualified(access, true))) ||
        (index === 2 && (now.cell !== 0 || !qualified(access, false)))) return null
    if (!issued && now.cell !== 0) return null
    if (!offer) {
      const sign = index === 1 ? -1 : 1
      offer = Object.freeze({ source_seq: seq, dx: sign * site.dx, dz: sign * site.dz,
        issued: false, leg: legs[index] })
    }
    return offer
  }

  function project (snapshot, seq, request, access) {
    if (closed || !Number.isSafeInteger(seq) || seq <= last) return null
    last = seq
    const now = safe(() => current(snapshot))
    if (!now) { retire(); return null }
    site = now.site
    if (issued && request?.startsWith(issued.id + ':after:')) {
      return { ...issued.step, issued: true }
    }
    if (request?.includes(':after:')) return null
    const step = candidate(now, access, seq)
    return step ?? (issued ? { ...issued.step, issued: true } : null)
  }

  function admit (snapshot, access, witness, command) {
    if (closed || !offer || witness?.footing !== offer ||
        witness.id !== command.witness || !witness.id.endsWith(':before') ||
        command.action_id !== witness.id.slice(0, -7) + ':start' ||
        command.step_seq !== offer.source_seq || command.pulse_ms !== 200 ||
        command.state !== true || command.control !== (offer.leg === 'leave' ? 'back' : 'forward')) return false
    const now = safe(() => current(snapshot))
    if (!now || candidate(now, access, last) !== offer) return false
    const i = offer.leg === 'leave' ? 0 : 1
    const goal = site.start.offset(i * site.dx, 0, i * site.dz)
    const remaining = Math.hypot(goal.x + 0.5 - now.p.x, goal.z + 0.5 - now.p.z)
    if (!Number.isFinite(command.remaining) || Math.abs(command.remaining - remaining) > 1e-9) return false
    issued = { step: offer, id: witness.id.slice(0, -7), stopped: false }
    offer = null
    return true
  }

  function noteStop (command) {
    if (issued && command.action_id === issued.id + ':stop' &&
        command.witness === issued.id + ':before') issued.stopped = true
  }

  function retireUnissued(witness,command) {
    if(closed || pulse.active() || (issued && !issued.stopped) || !offer ||
        witness?.footing!==offer || offer.issued!==false || witness.id!==command.witness ||
        command.action_id!==witness.id.slice(0,-7)+':start' ||
        command.step_seq!==offer.source_seq) return false
    offer=null
    return true
  }
  return { project, admit, noteStop, retire, retireUnissued }
}
