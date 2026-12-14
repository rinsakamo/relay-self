// WB-D3 DEV: rememberFooting is only a proposal; adjacentOnce is a separate,
// opt-in front-cell guard. Neither grants a home, safety or proof of movement.
// Neither accepts target coordinates or starts controls.
import { MAX_NEARBY_ENTITIES, MAX_NEARBY_ENTITY_DISTANCE, NEARBY_ENTITY_SOURCE_SCOPE } from './protocol.mjs'

const cardinal = [[1, 0], [0, 1], [-1, 0], [0, -1]]
const solid = new Set(['stone', 'dirt', 'grass_block', 'cobblestone', 'oak_planks', 'deepslate'])
const empty = new Set(['air', 'cave_air'])
const key = p => [p.x, p.y, p.z].join(':')
const valid = p => [p?.x, p?.y, p?.z].every(Number.isFinite)
const same = (a, b) => valid(a) && valid(b) && a.x === b.x && a.y === b.y && a.z === b.z

function clearRegistry (bot, p) {
  // snapshotFromBot deliberately skips malformed entities for general observation.
  // A missing position or changed registry is not clearance for a proposed route.
  const all = bot.entities
  if (!all || typeof all !== 'object' || Array.isArray(all) ||
      ![null, Object.prototype].includes(Object.getPrototypeOf(all))) return false
  let checked = 0
  for (const key in all) {
    if (++checked > 64 || !Object.hasOwn(all, key)) return false
    const entity = all[key]
    if (entity === bot.entity) continue
    const q = entity?.position
    if (!Number.isSafeInteger(entity?.id) || entity.id === bot.entity.id || !valid(q) ||
        Math.hypot(q.x - p.x, q.y - p.y, q.z - p.z) <= MAX_NEARBY_ENTITY_DISTANCE) return false
  }
  return true
}

function occupied (bot, row) {
  const body = bot?.entity
  const p = body?.position
  const s = row?.snapshot
  const coverage = s?.nearby_entities_coverage
  if (row?.type !== 'observation' || row.kind !== 'probe' ||
      typeof row.session_id !== 'string' || !row.session_id.trim() ||
      !Number.isSafeInteger(row.seq) || row.seq <= 0 || body?.onGround !== true ||
      !Number.isSafeInteger(body.id) || body.id < 0 ||
      !same(p, s?.position) || !Number.isSafeInteger(p.y) ||
      !Number.isFinite(s.health) || s.health <= 0 || s.health !== bot.health ||
      s.readiness?.nearby === false ||
      coverage?.source_scope !== NEARBY_ENTITY_SOURCE_SCOPE || coverage.truncated !== false ||
      coverage.candidate_count !== 0 || coverage.max_distance !== MAX_NEARBY_ENTITY_DISTANCE ||
      coverage.max_entities !== MAX_NEARBY_ENTITIES || !clearRegistry(bot, p) ||
      !Array.isArray(s.nearby_entities) || s.nearby_entities.length !== 0) return null
  const feet = p.floored()
  // Outside this narrow centered stance or with other occupants, do not
  // infer collision clearance from a grid path.
  if (![feet.x, feet.y, feet.z].every(Number.isSafeInteger) ||
      Math.max(Math.abs(feet.x), Math.abs(feet.z)) > 30000000 ||
      Math.abs(p.x - feet.x - 0.5) > 0.18 || Math.abs(p.z - feet.z - 0.5) > 0.18) return null
  return feet
}

function terrain (bot) {
  // Fresh cache for one synchronous calculation. Unknown, partial, fluid and
  // hazardous blocks are never supports. No scaffold, even with a full inventory.
  const cache = new Map()
  let unknown = false
  function at (p) {
    const id = key(p)
    if (cache.has(id)) return cache.get(id)
    if (cache.size >= 768) throw new RangeError('local route work limit')
    const b = bot.blockAt(p, false)
    let cell = null
    if (b && same(p, b.position) && Number.isSafeInteger(b.stateId) && b.stateId >= 0 &&
        Array.isArray(b.shapes)) {
      if (empty.has(b.name) && b.shapes.length === 0) cell = 'air'
      else if (solid.has(b.name) && b.shapes.length === 1 && Array.isArray(b.shapes[0]) &&
        b.shapes[0].length === 6 && [0, 0, 0, 1, 1, 1].every((v, i) => b.shapes[0][i] === v)) {
        cell = b.name + ':' + b.stateId
      } else cell = 'blocked'
    } else unknown = true
    cache.set(id, cell)
    return cell
  }
  const air = (p, y) => at(p.offset(0, y, 0)) === 'air'
  function standing (p) {
    const below = at(p.offset(0, -1, 0))
    return below && below !== 'blocked' && below !== 'air' && air(p, 0) && air(p, 1) ? below : null
  }
  function edge (p, dx, dz) {
    const level = p.offset(dx, 0, dz)
    if (standing(level)) return level
    // One full block up, with overhead clearance for the jump on both sides.
    const high = level.offset(0, 1, 0)
    if (standing(high) && air(p, 2) && air(p, 3) && air(level, 3)) return high
    const low = level.offset(0, -1, 0)
    if (standing(low) && air(level, 1)) return low
    return null
  }
  return { standing, edge, incomplete: () => unknown }
}

function search (map, start, goal) {
  const seen = new Set([key(start)])
  const queue = [{ p: start, steps: 0, next: null }]
  let limited = false
  for (let i = 0; i < queue.length; i++) {
    const { p, steps, next } = queue[i]
    if (same(p, goal)) return steps === 0 ? { status: 'AT_VISIT' } : { status: 'PLAN_ONLY', steps, next }
    if (steps === 8) { limited = true; continue }
    for (const [dx, dz] of cardinal) {
      const q = map.edge(p, dx, dz)
      if (q === null || seen.has(key(q))) continue
      if (queue.length === 96) { limited = true; continue }
      seen.add(key(q))
      queue.push({ p: q, steps: steps + 1, next: next ?? { dx, dy: q.y - p.y, dz } })
    }
  }
  return { status: limited ? 'SEARCH_LIMIT' : map.incomplete() ? 'UNKNOWN' : 'NO_PATH' }
}

// Site and scope originate only from the native body and its current envelope.
// A caller must pass the actual body epoch; a respawn can reuse an entity object.
export function rememberFooting (bot, row, epoch) {
  try {
    const goal = occupied(bot, row)
    const world = bot?.world
    const dimension = bot?.game?.dimension
    const body = bot?.entity
    if (!goal || !world || typeof dimension !== 'string' || !dimension ||
        !Number.isSafeInteger(epoch) || epoch < 0) return null
    const support = terrain(bot).standing(goal)
    if (!support) return null
    const session = row.session_id
    const bodyId = body.id
    let last = row.seq
    return (fresh, currentEpoch) => {
      if (fresh?.session_id !== session || currentEpoch !== epoch || bot.entity !== body ||
          body.id !== bodyId || bot.world !== world || bot.game?.dimension !== dimension ||
          !Number.isSafeInteger(fresh.seq) || fresh.seq <= last) return { status: 'STALE' }
      last = fresh.seq
      try {
        const start = occupied(bot, fresh)
        const map = terrain(bot)
        if (!start || !map.standing(start)) return { status: 'UNKNOWN' }
        if (map.standing(goal) !== support) return { status: 'SITE_UNCONFIRMED' }
        return search(map, start, goal)
      } catch { return { status: 'UNKNOWN' } }
    }
  } catch { return null }
}

// A separate opt-in DIRECT operation. Bind the *first* observed front cell;
// never turn the proposal-only search above into a route or safety grant.
const controls = ['forward', 'back', 'left', 'right', 'jump', 'sneak', 'sprint']

function facing (yaw) {
  if (!Number.isFinite(yaw)) return null
  // prismarine-physics applyHeading: speed along (-sin(yaw), -cos(yaw)).
  return cardinal.find(([x, z]) => Math.hypot(Math.sin(yaw) + x, Math.cos(yaw) + z) <= 1e-6)
}

function ordinarySpeed (bot) {
  const physics = bot.physics
  if (physics && physics.playerSpeed !== 0.1) return false
  // The 1.21.8 protocol and prismarine-physics use different names.
  const keys = ['generic.movement_speed', 'minecraft:movement_speed', physics?.movementSpeedAttribute]
  const attrs = bot.entity.attributes
  return keys.every(key => {
    if (!key || !attrs || !Object.hasOwn(attrs, key)) return true
    const speed = attrs[key]
    return Number.isFinite(speed?.value) && speed.value > 0 && speed.value <= 0.100001 &&
      Array.isArray(speed.modifiers) && speed.modifiers.length === 0
  })
}

export function adjacentOnce (bot, pulse = null) {
  let site = null
  let issued = false
  let closed = false
  let last = 0

  function close () {
    if (closed) return
    closed = true
    // Immediate local release is not a replacement for STOP or quiet proof.
    if (issued) pulse?.stop()
  }

  function retireBound () {
    if (site) close()
  }

  if (pulse) {
    bot.once('inject_allowed', () => {
      bot._client.on('start_configuration', close)
      bot._client.on('position', retireBound)
      bot._client.on('player_rotation', retireBound)
      bot._client.on('entity_velocity', packet => {
        if (site?.id === packet.entityId) close()
      })
    })
    bot.on('forcedMove', retireBound)
    bot.on('game', () => {
      if (site && (bot.game?.gameMode !== 'survival' ||
          bot.game.dimension !== site.dimension || bot.world !== site.world)) close()
    })
    // A missing column can suspend physicsTick, even during an active pulse.
    bot.on('chunkColumnUnload', corner => {
      if (site && (!valid(corner) || site.lane.some(cell =>
        Math.floor(cell.x / 16) === Math.floor(corner.x / 16) &&
        Math.floor(cell.z / 16) === Math.floor(corner.z / 16)))) close()
    })
    bot.on('entityMoved', entity => {
      if (!site || closed || entity === bot.entity) return
      const p = entity?.position
      const q = bot.entity?.position
      if (!valid(p) || !valid(q) ||
          Math.hypot(q.x - p.x, q.y - p.y, q.z - p.z) <= MAX_NEARBY_ENTITY_DISTANCE) close()
    })
    bot.on('entityAttributes', entity => {
      if (site && !closed && entity === bot.entity && !ordinarySpeed(bot)) close()
    })
    bot.on('entityEffect', entity => { if (site && entity === bot.entity) close() })
    bot.on('blockUpdate', (old, fresh) => {
      if (!site || closed) return
      const p = fresh?.position ?? old?.position
      if (!valid(p) || (Math.abs(p.y - site.start.y) <= 1 &&
          site.lane.some(cell => cell.x === p.x && cell.z === p.z))) close()
    })
    bot.on('physicsTick', () => {
      if (!site || closed || !pulse.active()) return
      try {
        const map = terrain(bot)
        if (site.lane.some((p, i) => map.standing(p) !== site.cells[i]) ||
            !clearRegistry(bot, bot.entity.position)) close()
      } catch { close() }
    })
  }

  function inspect (snapshot, seq) {
    const body = bot.entity
    const p = body?.position
    const actor = snapshot?.actor
    const scope = snapshot?.nearby_entities_coverage
    const heading = facing(body?.yaw)
    if (!heading || !bot.world || bot.game?.gameMode !== 'survival' ||
        (bot._client && bot._client.state !== 'play') || !ordinarySpeed(bot) ||
        !bot.game.dimension || bot.vehicle || bot.isSleeping || bot.physicsEnabled !== true ||
        !Number.isSafeInteger(actor?.spawn_seq) || actor.spawn_seq <= 0 || actor.spawn_seq > seq ||
        !Number.isSafeInteger(actor.entity_id) || actor.entity_id !== body.id ||
        body.type !== 'player' || bot.entities?.[body.id] !== body ||
        body.onGround !== true || !same(p, snapshot.position) ||
        !Number.isSafeInteger(p.y) || Math.abs(p.y) > 2048 ||
        Math.max(Math.abs(p.x), Math.abs(p.z)) > 29999980 ||
        body.isInWater || body.isInLava || body.elytraFlying ||
        !body.effects || Object.keys(body.effects).length !== 0 ||
        !snapshot.time || !(snapshot.health > 0) || snapshot.health !== bot.health ||
        snapshot.readiness?.nearby !== true || !clearRegistry(bot, p) ||
        scope?.source_scope !== NEARBY_ENTITY_SOURCE_SCOPE || scope.truncated !== false ||
        scope.candidate_count !== 0 || scope.max_entities !== MAX_NEARBY_ENTITIES ||
        scope.max_distance !== MAX_NEARBY_ENTITY_DISTANCE || snapshot.nearby_entities.length) return null
    const [dx, dz] = heading
    const start = site?.start ?? p.floored()
    if (!issued) {
      if (!valid(body.velocity) || body.velocity.x !== 0 || body.velocity.z !== 0 ||
          body.velocity.y < -0.09 || body.velocity.y > 0 || bot.jumpQueued ||
          controls.some(key => bot.getControlState(key) !== false) ||
          Math.abs(p.x - start.x - 0.5) > 0.1 || Math.abs(p.z - start.z - 0.5) > 0.1 ||
          (site && !same(site.origin, p))) return null
    } else {
      // During settling the feet may be between the two cells. No progress
      // or arrival attribution outside the same unobstructed lane.
      const x = p.x - start.x - 0.5
      const z = p.z - start.z - 0.5
      const along = x * dx + z * dz
      if (p.y !== start.y || along < -0.1 || along > 1.45 ||
          Math.abs(x * dz - z * dx) > 0.1) return null
    }

    const map = terrain(bot)
    // Re-read all three supports, feet and head now, including overrun.
    const lane = [0, 1, 2].map(n => start.offset(dx * n, 0, dz * n))
    const cells = lane.map(map.standing)
    if (!cells.every(Boolean)) return null
    if (!site) {
      site = {
        start, origin: { x: p.x, y: p.y, z: p.z }, cells, lane, world: bot.world,
        dimension: bot.game.dimension, body, id: body.id, uuid: body.uuid,
        spawn: actor.spawn_seq, yaw: body.yaw, source: seq
      }
    }
    if (site.world !== bot.world || site.dimension !== bot.game.dimension ||
        site.body !== body || site.id !== body.id || site.uuid !== body.uuid ||
        site.spawn !== actor.spawn_seq || site.yaw !== body.yaw ||
        !cells.every((cell, i) => cell === site.cells[i])) return null
    return Object.freeze({ source_seq: site.source, dx, dz, issued })
  }

  function checked (snapshot, seq) {
    let view
    try { view = inspect(snapshot, seq) } catch { view = null }
    if (!view && site) close() // no retarget or rearm on a later frame
    return view
  }

  function project (snapshot, seq) {
    if (closed || !Number.isSafeInteger(seq) || seq <= last) return null
    last = seq
    return checked(snapshot, seq)
  }

  function admit (snapshot, witness, command) {
    // Never learn a destination from a control command. The current body
    // probe and its synchronous pre-write read must still certify one site.
    if (closed || issued || !site || !witness?.footing || witness.footing.issued ||
        witness.id !== command.witness || !witness.id.endsWith(':before') ||
        command.action_id !== witness.id.slice(0, -7) + ':start' ||
        command.step_seq !== site.source || command.step_seq !== witness.footing.source_seq ||
        command.control !== 'forward' || command.pulse_ms !== 200 || command.state !== true ||
        !Number.isFinite(command.remaining)) return false
    const current = checked(snapshot, last)
    if (!current || current.dx !== witness.footing.dx || current.dz !== witness.footing.dz ||
        Math.abs(command.remaining - Math.hypot(
          site.start.x + 0.5 + current.dx - site.origin.x,
          site.start.z + 0.5 + current.dz - site.origin.z
        )) > 1e-9) return false
    issued = true // a failing control call consumes this grant too
    return true
  }
  return { project, admit, close }
}
