// Read-only C1 site witness. The real Paper visit registers the pad; every
// answer re-reads the local body and loaded footing, never MOVE or STOP.
import { clearRegistry, facing, ordinarySpeed, terrain } from './v02_route.mjs'

const axes = ['x', 'y', 'z']
const controls = ['forward', 'back', 'left', 'right', 'jump', 'sneak', 'sprint']

export function registeredPadProbe (bot, columns) {
  let visited = null
  const clear = () => { visited = null }
  for (const event of ['forcedMove', 'death', 'respawn', 'end']) bot.on(event, clear)
  bot.once('inject_allowed', () => {
    for (const event of ['login', 'respawn', 'start_configuration', 'position']) {
      bot._client.prependListener(event, clear)
    }
  })

  function current (snapshot) {
    const body = bot.entity
    const p = body?.position
    const actor = snapshot?.actor
    const level = columns.level()
    if (!level || !bot.world || bot._client.state !== 'play' ||
        bot.game?.gameMode !== 'survival' || bot.vehicle || bot.isSleeping ||
        body?.onGround !== true || body.isInLava || body.isInWater || body.elytraFlying ||
        !Number.isSafeInteger(actor?.spawn_seq) || actor.spawn_seq <= 0 ||
        !Number.isSafeInteger(body.id) || body.id !== actor.entity_id ||
        bot.entities?.[body.id] !== body || !(snapshot.health > 0) ||
        snapshot.health !== bot.health || snapshot.readiness?.nearby !== true ||
        !axes.every(k => Number.isFinite(p?.[k]) && p[k] === snapshot.position?.[k]) ||
        !Number.isSafeInteger(p.y) || Math.abs(p.y) > 2048 ||
        Math.max(Math.abs(p.x), Math.abs(p.z)) > 29999980) return null
    return { body, actor, level, p, feet: p.floored() }
  }

  function confirmVisited (snapshot) {
    // Called only for a fresh actor-bound Paper CURRENT=1 on this connection.
    try {
      const now = current(snapshot)
      if (!now) return clear()
      const map = terrain(bot, columns.has)
      const support = map.standing(now.feet)
      if (!support) return clear()
      // Only the corroborated Paper visit designates this pad. Its current
      // exact support, not a hard-coded material, qualifies repeat readback.
      visited = { body: now.body, spawn: now.actor.spawn_seq, level: now.level,
        world: bot.world, pad: now.feet, support }
    } catch { clear() }
  }

  function read (snapshot) {
    if (!visited) return null
    try {
      const now = current(snapshot)
      if (!now) return null
      if (now.body !== visited.body || now.actor.spawn_seq !== visited.spawn ||
          now.level !== visited.level || bot.world !== visited.world) {
        clear()
        return null
      }
      const pad = visited.pad
      const dx = pad.x - now.feet.x
      const dz = pad.z - now.feet.z
      const distance = Math.abs(dx) + Math.abs(dz)
      if (pad.y !== now.feet.y || distance > 1) return null
      const map = terrain(bot, columns.has)
      if (map.standing(pad) !== visited.support) return null
      const heading = facing(now.body.yaw)
      const velocity = now.body.velocity
      const forward = distance === 1 && heading?.[0] === dx && heading?.[1] === dz &&
        bot.physicsEnabled === true && ordinarySpeed(bot) && now.body.effects &&
        Object.keys(now.body.effects).length === 0 && clearRegistry(bot, now.p) &&
        velocity?.x === 0 && velocity?.z === 0 && velocity?.y >= -0.09 && velocity?.y <= 0 &&
        !bot.jumpQueued && controls.every(key => bot.getControlState(key) === false) &&
        Math.abs(now.p.x - now.feet.x - 0.5) <= 0.1 &&
        Math.abs(now.p.z - now.feet.z - 0.5) <= 0.1 &&
        map.standing(now.feet) && map.standing(pad.offset(dx, 0, dz))
      return { level: now.level, pad: [pad.x, pad.y, pad.z], present: distance === 0,
        forward_clear: Boolean(forward) }
    } catch { return null }
  }

  return { confirmVisited, read }
}
