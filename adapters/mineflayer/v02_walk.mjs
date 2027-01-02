// Each short pulse needs a checked segment. A long MOVE owns one pulse and
// advances through locally verified waypoints; selecting an intent never certifies a route.
import { createHash } from 'node:crypto'
import { NEARBY_ENTITY_SOURCE_SCOPE, MAX_NEARBY_ENTITIES, MAX_NEARBY_ENTITY_DISTANCE } from './protocol.mjs'
import { ordinarySpeed, terrain } from './v02_route.mjs'
import { navigationEdge, navigationKey, planLocal } from './v02_navigation.mjs'
import { protectedMob } from './entity_spatial.mjs'
import { mobDanger } from './danger_profile.mjs'
import { controlsReleased } from './v02_body_fence.mjs'
import { swimWire,waterLane } from './v02_swim.mjs'
import { observedRouteHistory, precedingFlatCell } from './v02_route_history.mjs'

export const DESTINATION_WALK_MS = 15000
const controls = ['forward', 'left', 'right', 'back']
const movement = [...controls, 'jump', 'sneak', 'sprint']
// Body-side identity/physical observation, independent of the Self's FoodSource knowledge.
// Registryless legacy snapshots carry typed entity facts, not a species allowlist.
function trackable (bot, cue) {
  const e = bot.entities?.[cue.id]
  const name = cue.kind ?? cue.name
  if (!e || typeof name !== 'string' || !/^[a-z][a-z0-9_]{0,63}$/.test(name) ||
      name === 'unknown' || name === 'entity' || name === 'player' || e.name !== name ||
      e === bot.entity || e.type === 'player' ||
      e.isValid === false || (Number.isFinite(e.health) && e.health <= 0) ||
      protectedMob(bot, e) || mobDanger(bot, e) !== false) return false
  if (name === 'item') return true  // actual dropped stack is rechecked separately
  if (!['animal', 'mob', 'passive', 'water_creature'].includes(e.type)) return false
  const registry = bot.registry?.entities
  return !registry || registry[e.entityType]?.name === name
}

const approachMs = 20000
const radius = 0.46 // A legacy straight pulse allows up to .10 off-axis drift.
const adaptiveRadius = .325
const launchCenter = .15 // Inside the .175 half-width of the verified vertical strip.
// Adaptive control checks each physics tick. Besides the normal .30 player
// half-width, reserve .025 for the accepted .022-radian facing error over
// one grounded impulse and its qualified coast; the actual residual velocity
// is separately included in the sweep below.
const overrun = 1.47
const braking = 0.5 // Forward thrust always reserves a verified stopping strip.
// On the qualified normal ground used here, 0.6 friction × 0.91 drag
// leaves a coast below v/(1-.546). Allow margin, including at turns.
const groundCoast = velocity => 2.55 * velocity
const position = p => [p?.x, p?.y, p?.z].every(Number.isFinite)
const equal = (a, b) => position(a) && position(b) && a.x === b.x && a.y === b.y && a.z === b.z
const REFLEX_PROPOSAL_MS = 500
const FRONTIER_DISTANCE = 16
const FRONTIER_BRAKE_AT = 15.35
// A vertical edge begins slowly. Reserve a complete landing cell plus
// coast clearance; a rise or descent at the directional cap may be refused.
const FRONTIER_VERTICAL_RESERVE = 1.25
const frontierKey = (source, control = null) => `frontier:${source}:${control ? control + ':' : ''}${FRONTIER_DISTANCE}`
const subjectKey = d => `subject:${d.subject.entity_id}:${d.subject.born_seq}`
const destinationKey = d => d ? (d.frontier ? frontierKey(d.seq,d.control) : d.identity ? subjectKey(d) : `place:${d.seq}:${d.x}:${d.y}:${d.z}`) : null
const alongDrive = (p, grant) => (p.x - grant.origin.x) * grant.dx + (p.z - grant.origin.z) * grant.dz
const radial = (p, grant) => Math.hypot(p.x - grant.origin.x, p.z - grant.origin.z)
const driveArrived = (p, d, grant) => d.frontier
  ? alongDrive(p, grant) >= FRONTIER_BRAKE_AT && radial(p, grant) <= FRONTIER_DISTANCE
  : arrived(p, d)
const causes = {
  BLOCKED: 'NO_ROUTE', UNKNOWN: 'TERRAIN_UNKNOWN', INTERRUPTED: 'INTERRUPTED',
  TARGET_LOST: 'TARGET_LOST', LIMIT: 'TIME_LIMIT', NO_PROGRESS: 'CONTROL_NO_PROGRESS'
}
const centered = p => ({ x: p.x + .5, y: p.y, z: p.z + .5 })
function frontierScore (p, grant) {
  const q = centered(p), along = alongDrive(q, grant), dist = radial(q, grant)
  // Y is supplied by a verified terrain edge, not by an imagined goal height.
  // A grid centre just beyond the cap may be approached only as far as the
  // measured continuous arrival/braking boundary.
  const side = Math.abs((q.x-grant.origin.x)*grant.dz-(q.z-grant.origin.z)*grant.dx)
  return along >= FRONTIER_BRAKE_AT && side < 4 && dist <= FRONTIER_DISTANCE + .71
    ? 0 : Math.max(0, 15.65 - along) + .65 * side
}
const arrived = (p, d) => Math.floor(p.y) === d.y && (d.kind === 'item'
  ? Math.hypot(p.x - (d.actual?.x ?? d.x + .5), p.y - (d.actual?.y ?? d.y), p.z - (d.actual?.z ?? d.z + .5)) <= .8
  : d.actual ? Math.hypot(p.x-d.actual.x,p.y-d.actual.y,p.z-d.actual.z)<=3 : Math.max(Math.abs(Math.floor(p.x) - d.x), Math.abs(Math.floor(p.z) - d.z)) <= (['home','descent','step'].includes(d.kind) ? 0 : 2))
const sameWalk = (a, b) => a?.control === b?.control &&
  a?.route_only === b?.route_only &&
  a?.observed?.source === b?.observed?.source && a?.observed?.kind === b?.observed?.kind &&
  destinationKey(a?.destination) === destinationKey(b?.destination) &&
  a?.destination?.subject?.entity_id === b?.destination?.subject?.entity_id &&
  a?.destination?.subject?.born_seq === b?.destination?.subject?.born_seq &&
  a?.destination?.route_key === b?.destination?.route_key
const cellKey = p => [Math.floor(p.x), p.y, Math.floor(p.z)].join(':')

function directions (yaw) {
  // Locked prismarine-physics: yaw'=pi-yaw, strafe=right-left.
  const s = Math.sin(yaw), c = Math.cos(yaw)
  const zero = n => Math.abs(n) < 1e-15 ? 0 : n
  return [[-s, -c], [-c, s], [c, -s], [s, c]].map(([x, z], i) =>
    ({ dx: zero(x), dz: zero(z), control: controls[i] }))
}

function rectangle (p, dx, dz, reach = overrun) {
  const x = p.x + dx * reach, z = p.z + dz * reach
  return [Math.min(x, p.x) - radius, Math.max(x, p.x) + radius,
    Math.min(z, p.z) - radius, Math.max(z, p.z) + radius]
}

function occupied (entity, site, self) {
  if (entity === self) return false
  const q = entity?.position
  if (!position(q) || !Number.isSafeInteger(entity.id) || entity.id === self.id) return true
  const width = Number.isFinite(entity.width) && entity.width > 0 ? entity.width / 2 : 1
  const height = Number.isFinite(entity.height) && entity.height >= 0 ? entity.height : 3
  if (q.y > (site.entityTop ?? site.origin.y + 2) ||
      q.y + height < (site.entityBottom ?? site.origin.y - 0.1)) return false
  const [l, r, n, s] = site.bounds
  if (!(q.x + width >= l && q.x - width <= r && q.z + width >= n && q.z - width <= s)) return false
  return !site.sweep || intersectsSweep(site.sweep,q.x-width,q.x+width,q.z-width,q.z+width)

}

function registryAssessment (bot, site) {
  const all = bot.entities
  if (!all || typeof all !== 'object' || Array.isArray(all) ||
      ![null, Object.prototype].includes(Object.getPrototypeOf(all))) return 'UNKNOWN'
  let blocked = false
  let checked = 0
  for (const key in all) {
    if (++checked > 256 || !Object.hasOwn(all, key)) return 'UNKNOWN'
    const entity = all[key]
    if (String(entity?.id) !== key || !Number.isSafeInteger(entity.id) ||
        !position(entity.position)) return 'UNKNOWN'
    // Server-typed item entities have no blocking collision with the player.
    if (entity.name === 'item' && Number.isSafeInteger(bot.registry?.entitiesByName?.item?.id) &&
        entity.entityType === bot.registry.entitiesByName.item.id) continue
    if (occupied(entity, site, bot.entity)) blocked = true
  }
  return blocked ? 'BLOCKED' : 'CLEAR'
}

const registryClear = (bot, site) => registryAssessment(bot, site) === 'CLEAR'

const sweepFailureStatus = reason =>
  ['TERRAIN_UNKNOWN','MODEL_UNSUPPORTED'].includes(reason) ? 'UNKNOWN' : 'BLOCKED'

// A grounded actor may legitimately stand with part of its footprint over
// air. It may recover inward across that existing lip without inventing
// support in the neighboring column. All possible swept centres must stay
// on the supported side and the existing overlap may never increase.
function recedingLip (p,map,cell,sweep) {
  if (!sweep || !map.standing(p.floored()) ||
      map.cell(cell.offset(0,-1,0)) !== 'air' ||
      map.cell(cell) !== 'air' || map.cell(cell.offset(0,1,0)) !== 'air') return false
  const {points}=sweep
  const eps=1e-9, origin=p.floored()
  const axis = (value,index,start) => {
    // Treat only a side already overhanging air at the actual starting
    // position; a newly encountered lip must go through normal clearance.
    const edge = index===0 ? origin.offset(value-origin.x,0,0) : origin.offset(0,0,value-origin.z)
    if (map.cell(edge.offset(0,-1,0))!=='air' || map.cell(edge)!=='air' ||
        map.cell(edge.offset(0,1,0))!=='air') return false
    if (start < value && value-start <= adaptiveRadius+eps)
      return points.every(q=>q[index]<=start+eps)
    if (start > value+1 && start-value-1 <= adaptiveRadius+eps)
      return points.every(q=>q[index]>=start-eps)
    return false
  }
  return axis(cell.x,0,p.x) || axis(cell.z,1,p.z)
}

function readCells (p,map,bounds,sweep,failed) {
  const [left, right, front, back] = bounds.map(Math.floor)
  const cells = []
  for (let x = left; x <= right; x++) {
    for (let z = front; z <= back; z++) {
      if (sweep && !intersectsSweep(sweep,x,x+1,z,z+1)) continue
      const cell = p.floored().offset(x - Math.floor(p.x), 0, z - Math.floor(p.z))
      const {signature,reason} = map.assessStanding(cell)
      if (!signature && !recedingLip(p,map,cell,sweep)) {
        if (failed) failed(reason)
        return null
      }
      cells.push({ cell, signature })
    }
  }
  return { bounds,cells,...(sweep ? {sweep} : {}) }
}

function readLane (p, map, direction, reach = overrun, failed = null) {
  return readCells(p,map,rectangle(p,direction.dx,direction.dz,reach),null,failed)
}

function intersectsSweep (sweep,l,r,n,b) {
  // Minkowski expansion by the axis-aligned actor footprint, then a
  // separating-axis test against the convex centre sweep. The large
  // enclosing rectangle is just a scan bound, never a clearance claim.
  const {points,axes} = sweep
  const clearance = sweep.radius ?? adaptiveRadius
  l -= clearance; r += clearance
  n -= clearance; b += clearance
  return axes.every(([ax,az]) => {
    const values = points.map(([x,z]) => ax*x+az*z)
    const box = [l*ax+n*az,l*ax+b*az,r*ax+n*az,r*ax+b*az]
    return Math.max(...values) >= Math.min(...box)-1e-9 &&
      Math.max(...box) >= Math.min(...values)-1e-9
  })
}

function adaptiveLane (p,map,direction,reach,velocity,failed = null) {
  // At a physics tick the existing normal-ground horizontal velocity can
  // coast independently of any requested forward impulse. Count that coast
  // in the total aligned reach rather than reserving it twice, and keep its
  // entire actual lateral component. Until the next tick this is a
  // conservative parallelogram of possible centres.
  const vx = velocity.x*2.55, vz = velocity.z*2.55
  const along = Math.max(0,vx*direction.dx+vz*direction.dz)
  const impulse = Math.max(0,reach-along)
  const dx = direction.dx*impulse,dz = direction.dz*impulse
  const points = [[p.x,p.z],[p.x+dx,p.z+dz],[p.x+vx,p.z+vz],[p.x+dx+vx,p.z+dz+vz]]
  const axes = [[1,0],[0,1]]
  if (Math.hypot(dx,dz)>1e-9) axes.push([-dz,dx])
  if (Math.hypot(vx,vz)>1e-9) axes.push([-vz,vx])
  const xs = points.map(q=>q[0]), zs = points.map(q=>q[1])
  const bounds = [Math.min(...xs)-adaptiveRadius,Math.max(...xs)+adaptiveRadius,
    Math.min(...zs)-adaptiveRadius,Math.max(...zs)+adaptiveRadius]
  return readCells(p,map,bounds,{points,axes},failed)
}

function readNearby (snapshot, base, bot) {
  const objects = snapshot.observed_objects
  const drops = new Map((objects?.level === base.level && objects.epoch === base.epoch ? objects.drops : [])
    .filter(d => typeof d.item === 'string' && /^[a-z][a-z0-9_]{0,47}$/.test(d.item) && !['unknown','entity','player'].includes(d.item)).map(d => [d.entity_id,d]))
  return snapshot.nearby_entities.filter(e => position(e.position) &&
    trackable(bot,e) && (e.name !== 'item' || drops.has(e.id)))
    .map(e => ({ id: e.id, kind: e.name, ...e.position, source: 'nearby', seq: base.source, born_seq:e.born_seq,
      ...(e.name === 'item' ? {drop: drops.get(e.id)} : {}) }))
}

function blockCues (bot, rows, seq, source) {
  if (!Array.isArray(rows)) return []
  const known = bot.registry?.blocksByName
  // The observed block identity and position are kept intact. No interest
  // class, material preference or hidden registry instance is synthesized.
  return rows.filter(row => row && [row.x, row.y, row.z].every(Number.isSafeInteger) &&
    Math.abs(row.y)<=2048 &&
    typeof row.block === 'string' && /^[a-z][a-z0-9_]{0,63}$/.test(row.block) &&
    !['air', 'cave_air', 'void_air', 'unknown'].includes(row.block) && (!known || known[row.block]))
    .map(row => ({
      x: row.x + 0.5, y: row.y, z: row.z + 0.5, seq, source, kind: row.block
    }))
}

function directionCue (p, dir, cues) {
  let best = null, score = 0.5
  for (const candidate of cues) {
    const x = candidate.x - p.x, z = candidate.z - p.z
    const distance = Math.hypot(x, z)
    if (!(distance > 1e-9)) continue
    const alignment = (x * dir.dx + z * dir.dz) / distance
    if (alignment > score) {
      best = candidate
      score = alignment
    }
  }
  return { best, score: best ? score : 0 }
}

export function observedSteps (
  bot, pulse, columns, incarnation = () => null, destinations = false, approach = false,
  now = () => performance.now(), home = () => null
) {
  let status = null
  let site = null, retired = null, closed = false, last = 0, focus = null, previous = null
  let drive = null
  let qualification = null, directRefusal = null
  const qualify = (seq, reason, intents = []) => {
    qualification = Object.freeze({seq, reason, ...(intents.length ? {intents:Object.freeze(intents)} : {})})
  }
  const visits = []
  const landHistory=observedRouteHistory({cellwise:true})
  function observeLand(){
    const e=bot.entity
    if(closed||!e||bot.entities?.[e.id]!==e||!bot.world||bot.health<=0||
        bot.game?.gameMode!=='survival'||bot._client?.state!=='play'||
        !e.onGround||e.isInWater||e.isInLava||bot.vehicle||bot.isSleeping||
        !position(e.position)||!columns.has(e.position.floored())){
      landHistory.clear(bot);return
    }
    landHistory.observe(bot,columns,e.position,{start:true})
  }

  // A collection is not a location receipt or an inventory count.
  function noteCollection(fact,duplicate=false) {
    const run=drive, grant=run?.grant, dest=run?.destination, ref=grant?.approachRef
    const collector=bot.entity, proof=fact?.collection
    if (!run || closed || grant.move.stopped || !proof ||
        dest?.kind!=='item' || !dest.identity || !dest.subject || !ref ||
        (run.reason!==null && run.reason!=='ARRIVED' && run.reason!=='TARGET_LOST') ||
        fact.collector_id!==grant.id || fact.body_spawn!==grant.spawn ||
        fact.level!==grant.level || fact.epoch!==grant.epoch ||
        grant.body!==collector || collector?.id!==grant.id || collector.uuid!==grant.uuid ||
        bot.entities?.[grant.id]!==collector || bot.health<=0 ||
        grant.world!==bot.world || grant.dimension!==bot.game?.dimension ||
        grant.level!==columns.level() || grant.epoch!==columns.epoch() ||
        proof.entity_id!==dest.subject.entity_id || proof.born_seq!==dest.subject.born_seq ||
        proof.item!==ref.item || bot.entities?.[proof.entity_id]!==ref.entity ||
        incarnation(ref.entity)!==ref.birth) return
    run.collection=!duplicate && run.collection===undefined ? proof : null
  }

  function stopDrive (reason, cause = null) {
    if (!drive || drive.reason !== null) return
    drive.reason = reason
    if (drive.path && reason !== 'ARRIVED') drive.cause = cause ?? causes[reason]
    pulse?.stop()
  }
  const remember = p => {
    const key = cellKey(p)
    const index = visits.indexOf(key)
    if (index >= 0) visits.splice(index, 1)
    visits.push(key)
    if (visits.length > 16) visits.shift()
  }

  function invalidate (recoverable = false) {
    stopDrive('INTERRUPTED')
    if (site?.move) {
      // Keep an owned old grant only for its exact STOP-linked retirement.
      // A revoked short pulse can still have a proven release after scope
      // drift; it must never be reissued directly.
      retired = site
      if (!recoverable) closed = true
      if (pulse?.active()) pulse.stop()
    } else if (retired && !recoverable) {
      closed = true
    }
    site = focus = null
  }

  function close () {
    landHistory.clear(bot)
    invalidate()
    closed = true
  }

  // Called only after bridge has positively retired the previous body and
  // admitted a fresh synchronized actor with no old async effect.
  function rearm (actor) {
    if(!closed || !actor || actor.entity!==bot.entity || actor.id!==bot.entity?.id ||
        actor.uuid!==bot.entity?.uuid || !Number.isSafeInteger(actor.since) || actor.since<=last ||
        !controlsReleased(bot,pulse) || bot.health<=0 || bot._client?.state!=='play' ||
        drive?.reason===null) return false
    site=retired=focus=drive=status=previous=null
    visits.length=0
    landHistory.clear(bot)
    closed=false
    return true
  }

  function releasedScope (grant,snapshot,released) {
    return released===true && controlsReleased(bot,pulse) &&
      grant.body===bot.entity && grant.id===bot.entity?.id && grant.uuid===bot.entity?.uuid &&
      snapshot?.actor?.entity_id===grant.id && snapshot.actor.spawn_seq===grant.spawn &&
      bot.entities?.[grant.id]===bot.entity && bot.health>0 && bot._client?.state==='play' &&
      grant.world===bot.world && grant.dimension===bot.game?.dimension &&
      columns.level()===grant.level && columns.epoch()===grant.epoch
  }

  const currentScope = () => columns.level()
  function scoped (s, {yaw = s.yaw, air = false, aquatic = false} = {}) {
    const body = bot.entity
    return s.body === body && s.id === body?.id && s.uuid === body.uuid &&
      bot.entities?.[s.id] === body && bot.world === s.world && bot.game?.dimension === s.dimension &&
      currentScope() === s.level && columns.epoch() === s.epoch && body.yaw === yaw &&
      bot.game?.gameMode === 'survival' && (!bot._client || bot._client.state === 'play') &&
      bot.physicsEnabled === true && (body.onGround === true || air || aquatic) && bot.health > 0 && !bot.vehicle &&
      !bot.isSleeping && (aquatic || !body.isInWater) && !body.isInLava && !body.elytraFlying &&
      body.effects && Object.keys(body.effects).length === 0 && ordinarySpeed(bot)
  }

  function movingWithin (s) {
    const p = bot.entity.position
    if (!position(p) || p.y !== s.origin.y) return false
    const x = p.x - s.origin.x, z = p.z - s.origin.z
    const along = x * s.dx + z * s.dz
    return along >= -0.1 && along <= 1.45 && Math.abs(x * s.dz - z * s.dx) <= 0.1
  }

  // On each physical tick, an intrusion or changed cell releases only this
  // already owned pulse. The host must still observe STOP and settle the WAL.
  const currentOrigin = (s,p) => equal(s.origin,p) || (s.aquatic && position(p)
    && s.origin.x===p.x && s.origin.z===p.z && Math.floor(s.origin.y)===Math.floor(p.y)
    && Math.abs((s.aquaticAnchorY??s.origin.y)-p.y)<=.25 && bot.entity.isInWater===true
    && swimWire(bot,columns)?.submerged===false)

  function unchanged (s, map) {
    if (s.walk.route_only) {
      if (!quiet() || !currentOrigin(s,bot.entity.position)) return false
      const next = initialRoute(s.aquatic?{...s,origin:bot.entity.position}:s,map,s.walk.destination ?? {frontier:true,seq:s.source})
      return next.status === 'STEP' && sameLeg(s.firstLeg,next.leg)
    }
    return s.cells.every(({ cell, signature }) => map.standing(cell) === signature) && registryClear(bot, s)
  }

  // Target token/identity stay attached to the admission. POSITION is the
  // latest received same entity reading, not an instruction from the model.
  function navigationTarget (run) {
    const d = run.destination
    if (d.frontier) return {
      x: Math.floor(run.grant.origin.x + run.grant.dx * 15.65),
      y: Math.floor(bot.entity.position.y),
      z: Math.floor(run.grant.origin.z + run.grant.dz * 15.65)
    }
    if (d.kind === 'home' && !equal(home(), d)) return null
    if (!d.subject) return d
    const ref = run.grant.approachRef
    const entity = bot.entities?.[d.subject.entity_id]
    const p = entity?.position
    const self = bot.entity?.position
    if (!ref || entity !== ref.entity || incarnation(entity) !== ref.birth ||
        protectedMob(bot, entity) || mobDanger(bot,entity)!==false || entity.type === 'player' ||
        ref.birth.bornAt !== d.subject.born_seq || entity?.name !== d.kind ||
        entity.isValid === false || !position(p) || !position(self) ||
        Math.hypot(p.x - self.x, p.y - self.y, p.z - self.z) > (d.source === 'look' ? 40 : 16) ||
        Math.abs(p.y) > 2048 || Math.max(Math.abs(p.x), Math.abs(p.z)) > 29999980) return null
    if (d.kind === 'item' && !sameFoodDrop(entity, ref.item)) return null
    return { x: Math.floor(p.x), y: Math.floor(p.y), z: Math.floor(p.z),
      kind:d.kind,actual:p }
  }

  const pathFits = p => position(p) && Math.abs(p.y) <= 2048 &&
    Math.max(Math.abs(p.x), Math.abs(p.z)) <= 29999980
  const centerDistance = (p, t) => Math.hypot(t.x + 0.5 - p.x, t.z + 0.5 - p.z)
  const nearYaw = (a, b) => Math.cos(a - b) >= Math.cos(0.022)
  const grid = (a, b) => a.x === b.x && a.y === b.y && a.z === b.z

  // Both local planning and active flat thrust reserve this same braking
  // footprint from the actual continuous pose. Zero input is independently
  // checked using only the existing velocity envelope.
  const flatReach = (p,to,velocity=bot.entity.velocity) => Math.min(overrun,
    Math.max(braking,groundCoast(Math.hypot(velocity.x,velocity.z))+.24,centerDistance(p,to)))

  function guardedLane (map, p, direction, reach, run) {
    const lane = adaptiveLane(p, map, direction, reach, bot.entity.velocity,
      why => { run.path.failure = why })
    if (!lane) return sweepFailureStatus(run.path.failure)
    const clearance = registryAssessment(bot, { ...lane, origin: p })
    if (clearance !== 'CLEAR') {
      run.path.failure = clearance === 'UNKNOWN' ? 'ENTITY_UNKNOWN' : 'ENTITY_OCCUPIED'
      return clearance
    }
    run.path.protected = { bounds: lane.bounds, sweep: lane.sweep,
      cells: lane.cells.map(r => r.cell), bottom: p.y - 1, top: p.y + 2 }
    return 'CLEAR'
  }

  function verticalBand (from, to) {
    // Conservative two-cell vertical strip. Grounded launch and landed support
    // plus the intervening clear space are independently verified by navigationEdge.
    return { bounds: [Math.min(from.x,to.x), Math.max(from.x,to.x) + 1,
                      Math.min(from.z,to.z), Math.max(from.z,to.z) + 1],
      cells: [from, to], bottom: Math.min(from.y,to.y) - 1, top: Math.max(from.y,to.y) + 2,
      entityBottom: Math.min(from.y,to.y) - .10, entityTop: to.y > from.y ? from.y + 3.3 : from.y + 2 }
  }

  function checkedJump (map, p, leg, state) {
    const { from, to } = leg
    const band = verticalBand(from, to)
    if (!navigationEdge(map, from, to)) {
      state.failure = map.incomplete() ? 'TERRAIN_UNKNOWN' : 'JUMP_CLEARANCE'
      return map.incomplete() ? 'UNKNOWN' : 'BLOCKED'
    }
    const [l,r,f,b] = band.bounds
    // Physics is not allowed to carry a steering jump off this checked strip.
    if (p.x - adaptiveRadius < l - 1e-8 || p.x + adaptiveRadius > r + 1e-8 ||
        p.z - adaptiveRadius < f - 1e-8 || p.z + adaptiveRadius > b + 1e-8 ||
        p.y < from.y - .04 || p.y > from.y + 1.42) {
      state.failure = 'JUMP_ALIGNMENT'
      return 'INTERRUPTED'
    }
    const check = registryAssessment(bot, { ...band, origin: from })
    if (check !== 'CLEAR') {
      state.failure = check === 'UNKNOWN' ? 'ENTITY_UNKNOWN' : 'ENTITY_OCCUPIED'
      return check
    }
    state.protected = band
    return 'CLEAR'
  }

  function checkedDrop (map,p,leg,state) {
    const {from,to}=leg, band=verticalBand(from,to)
    if (!navigationEdge(map,from,to,leg.intentionalDrop === true)) {
      state.failure=map.incomplete()?'TERRAIN_UNKNOWN':'SUPPORT'
      return map.incomplete()?'UNKNOWN':'BLOCKED'
    }
    const [l,r,f,b]=band.bounds
    if (p.x-adaptiveRadius<l-1e-8 || p.x+adaptiveRadius>r+1e-8 ||
        p.z-adaptiveRadius<f-1e-8 || p.z+adaptiveRadius>b+1e-8 ||
        p.y<to.y-.04 || p.y>from.y+.04) {
      state.failure='DESCENT_ALIGNMENT'
      return 'INTERRUPTED'
    }
    const check=registryAssessment(bot,{...band,origin:from})
    if(check!=='CLEAR') {
      state.failure=check==='UNKNOWN'?'ENTITY_UNKNOWN':'ENTITY_OCCUPIED'
      return check
    }
    state.protected=band
    return 'CLEAR'
  }

  const sameLeg = (a,b) => !!a && !!b && grid(a.from,b.from) && grid(a.to,b.to) && a.jump === b.jump
  const makesLeg = (from,to,following,p) => ({ from,to,jump:to.y===from.y+1,drop:to.y<from.y,following,
    takeoff:false,airborne:false,best:centerDistance(p,to) })

  // A route-only admission uses exactly the planner's first edge. Check
  // the actual standing pose and its path to the adjacent centre, not
  // just the abstract pair of grid cells. At a jump the same verified
  // launch/landing strip is required and any inward alignment is checked
  // as a grounded sweep. No part of this proof sends controls.
  function firstEdge (map,p,from,to,intentionalDrop=false,velocity=bot.entity.velocity) {
    const leg = {...makesLeg(from,to,null,p),intentionalDrop}
    const current = {failure:null}
    let lane, band
    const aim = (t, flat = false) => {
      const x=t.x+.5-p.x,z=t.z+.5-p.z,len=Math.hypot(x,z)
      const dir=len>1e-9 ? {dx:x/len,dz:z/len} : {dx:0,dz:0}
      return adaptiveLane(p,map,dir,flat?flatReach(p,t,velocity):len,velocity,why=>{ current.failure=why })
    }
    if (leg.jump || leg.drop) {
      const check = leg.drop ? checkedDrop(map,p,leg,current) : checkedJump(map,p,leg,current)
      if (check !== 'CLEAR' && (check !== 'INTERRUPTED' || !grid(p.floored(),from))) return {status:check,cause:current.failure}
      band = verticalBand(from,to)
      const registry = registryAssessment(bot,{...band,origin:from})
      if (registry !== 'CLEAR') return {status:registry,cause:registry==='UNKNOWN'?'ENTITY_UNKNOWN':'ENTITY_OCCUPIED'}
      if (centerDistance(p,from)>launchCenter || check !== 'CLEAR') lane = aim(from)
      else lane = adaptiveLane(p,map,{dx:0,dz:0},0,velocity,why=>{ current.failure=why })
    } else lane = aim(to,true)
    if (!lane) return {status:sweepFailureStatus(current.failure),cause:current.failure}
    const registry = registryAssessment(bot,{...lane,origin:p})
    if (registry !== 'CLEAR') return {status:registry,cause:registry==='UNKNOWN'?'ENTITY_UNKNOWN':'ENTITY_OCCUPIED'}
    if (!band) return {status:'CLEAR',envelope:{...lane,bottom:p.y-1,top:p.y+2}}
    // Conservative combined protection until the actual controller installs
    // its first active grounded or airborne strip on the next physics tick.
    const [l,r,n,b] = lane.bounds,[bl,br,bn,bb] = band.bounds
    return {status:'CLEAR',envelope:{...band,
      bounds:[Math.min(l,bl),Math.max(r,br),Math.min(n,bn),Math.max(b,bb)],
      cells:[...lane.cells,...band.cells.map(cell=>({cell}))]}}
  }

  function plannedLeg (run,map,p,target,rejected=null) {
    const state = run.path, from = p.floored()
    // A fallback step also stays on exactly the selected adjacent cell.
    if(run.destination.kind==='step') {
      const to=from.offset(target.x-from.x,target.y-from.y,target.z-from.z)
      if(grid(from,to)) return {status:'ARRIVED'}
      if(!navigationEdge(map,from,to))return {status:map.incomplete()?'UNKNOWN':'BLOCKED',cause:map.incomplete()?'TERRAIN_UNKNOWN':'NO_ROUTE'}
      const proof=firstEdge(map,p,from,to)
      if(proof.status!=='CLEAR')return proof
      return {status:'STEP',leg:makesLeg(from,to,null,p),envelope:proof.envelope}
    }
    // Deep descent is a *single* exact selected neighbouring edge. Never
    // let the general planner reuse this permission on a different drop.
    if(run.destination.kind==='descent') {
      const to=from.offset(target.x-from.x,target.y-from.y,target.z-from.z)
      if(grid(from,to)) return {status:'ARRIVED'}
      if(from.y-to.y!==target.drop_height || !navigationEdge(map,from,to,true))
        return {status:map.incomplete()?'UNKNOWN':'BLOCKED',cause:map.incomplete()?'TERRAIN_UNKNOWN':'SUPPORT'}
      const proof=firstEdge(map,p,from,to,true)
      if(proof.status!=='CLEAR')return proof
      return {status:'STEP',leg:{...makesLeg(from,to,null,p),intentionalDrop:true},envelope:proof.envelope}
    }
    if (!run.destination.frontier && state.previousGoal && !grid(state.previousGoal,target)) state.visits.clear()
    state.previousGoal = {...target}
    let unknown = null, blocked = null, diagnosticUncertain = null
    const proofs = new Map()
    const velocity = bot.entity.velocity
    const moving = Math.hypot(velocity.x,velocity.z)>.018
    const coast = moving ? adaptiveLane(p,map,{dx:0,dz:0},0,velocity) : null
    const canBrake = coast && registryAssessment(bot,{...coast,origin:p})==='CLEAR'
    // An edge can be a useful route after braking even though *thrusting*
    // towards it with current lateral velocity is not yet safe. Mark it
    // conditional; the controller cannot issue thrust on that proof.
    const prove = (a,b) => {
      const current=firstEdge(map,p,a,b)
      if(current.status==='CLEAR'||!canBrake) return current
      const stationary=firstEdge(map,p,a,b,false,{x:0,z:0})
      return stationary.status==='CLEAR'?{...stationary,brake:true}:current
    }
    const result = planLocal(map,from,target,{
      avoid: state.visits,lookahead:true,
      ...(run.destination.frontier ? {score:q=>frontierScore(q,run.grant)} : {}),
      ...(['item','home','step'].includes(run.destination.kind) ? {radius:0} : run.destination.subject ? {radius:1}:{}),
      eligible: (a,b) => {
        if (run.destination.frontier &&
            (radial(centered(b),run.grant)>FRONTIER_DISTANCE+.71 ||
              (b.y!==a.y && radial(centered(b),run.grant)>FRONTIER_DISTANCE-FRONTIER_VERTICAL_RESERVE))) return false
        const clearance = registryAssessment(bot,{...verticalBand(a,b),origin:a})
        if (clearance !== 'CLEAR') {
          if (clearance==='UNKNOWN') unknown='ENTITY_UNKNOWN'
          else diagnosticUncertain ??= 'ENTITY_OCCUPIED'
          return false
        }
        if (grid(a,from)) {
          // Caller just measured this exact grounded sweep as unsafe in
          // the same observation. Exclude it from this one local query.
          if(rejected&&grid(a,rejected.from)&&grid(b,rejected.to)) return false
          const proof = prove(a,b)
          if (proof.status!=='CLEAR') {
            if (proof.status==='UNKNOWN') unknown=proof.cause
            else {
              blocked ??= proof.cause
              // The discrete edge was positively modeled. Refusing a
              // conservative continuous sweep (including its safety margin)
              // cannot establish that every actual first step is impossible.
              // Current occupied space, however, remains a physical veto.
              diagnosticUncertain ??= proof.cause ?? 'STANCE'
            }
            return false
          }
          proofs.set(navigationKey(b),proof)
        }
        return true
      }
    })
    if (result.status !== 'STEP' && !((run.destination.frontier || run.destination.kind === 'item') && result.status === 'ARRIVED')) {
      // A previously traveled flat return segment is only a fallback for
      // the same currently admitted fixed destination, never a new goal.
      if(!run.destination.frontier&&!run.destination.subject&&result.status!=='ARRIVED'){
        const to=precedingFlatCell(landHistory.get(bot,columns),p,target)
        if(to&&!state.visits.has(navigationKey(to))&&!(rejected&&grid(from,rejected.from)&&grid(to,rejected.to))&&navigationEdge(map,from,to)){
          const proof=prove(from,to)
          if(proof.status==='CLEAR')return {status:'STEP',leg:makesLeg(from,to,null,p),envelope:proof.envelope,brake:proof.brake===true}
        }
      }
      if (result.status==='ARRIVED'||result.status==='UNKNOWN'||unknown) return {status:'UNKNOWN',cause:unknown??'TERRAIN_UNKNOWN'}
      return {status:result.status,cause:result.status==='NO_PROGRESS'?'PLAN_NO_PROGRESS':blocked,
        ...(diagnosticUncertain ? {diagnosticUncertain} : {})}
    }
    const to=result.status==='ARRIVED'?from:result.next, leg=makesLeg(from,to,result.following,p)
    const proof=proofs.get(navigationKey(to)) ?? firstEdge(map,p,from,to)
    if (proof.status!=='CLEAR') return {...proof,
      ...(proof.cause!=='ENTITY_OCCUPIED' ? {diagnosticUncertain:proof.cause??'STANCE'} : {})}
    return {status:'STEP',leg,envelope:proof.envelope,brake:proof.brake===true}
  }

  // Different elevation is not itself an obstruction. Where the target
  // is currently known, check the body's standing contract in the actual
  // arrival region. This is only an existence check, not a path grant.
  // An unread column leaves the remote arrival unknown, not impossible;
  // the separate first-edge proof still owns every admitted movement.
  function arrivalFooting(p,target) {
    if(target.y===Math.floor(p.y)) return 'CLEAR'
    const map=terrain(bot,cell=>columns.has(cell),true)
    const actual=target.actual
    const radius=actual?(target.kind==='item'?.8:3):(['home','descent','item','step'].includes(target.kind)?0:2)
    const centerX=actual?.x??target.x+.5,centerZ=actual?.z??target.z+.5
    const minX=actual?Math.floor(centerX-radius):target.x-radius
    const maxX=actual?Math.floor(centerX+radius):target.x+radius
    const minZ=actual?Math.floor(centerZ-radius):target.z-radius
    const maxZ=actual?Math.floor(centerZ+radius):target.z+radius
    // For actual positions include every cell intersecting the reach disk.
    // Do not reject a boundary arrival merely because its centre is far.
    for(let x=minX;x<=maxX;x++) for(let z=minZ;z<=maxZ;z++) {
      if(actual&&Math.hypot(
        Math.max(x-centerX,centerX-x-1,0),target.y-actual.y,
        Math.max(z-centerZ,centerZ-z-1,0))>radius+1e-9) continue
      const cell=p.floored().offset(x-Math.floor(p.x),target.y-Math.floor(p.y),z-Math.floor(p.z))
      if(map.standing(cell)) return 'CLEAR'
    }
    return map.incomplete()?'UNKNOWN':'BLOCKED'
  }

  function initialRoute (grant,map,destination) {
    if(grant.aquatic) {
      if(!destination?.frontier)return {status:'UNKNOWN',cause:'STANCE'}
      const direction={dx:grant.dx,dz:grant.dz}
      const read=waterLane(bot,columns,grant.origin,direction,.65)
      if(read.status!=='CLEAR')return read
      const registry=registryAssessment(bot,{...read.envelope,origin:grant.origin})
      if(registry!=='CLEAR')return {status:registry,cause:registry==='UNKNOWN'?'ENTITY_UNKNOWN':'ENTITY_OCCUPIED'}
      const from=grant.origin.floored(),to=grant.origin.offset(grant.dx,0,grant.dz).floored()
      return {status:'STEP',leg:{from,to,jump:false},envelope:read.envelope}
    }
    // An already observed local waypoint is exactly one safe physical edge;
    // it is not a disguised long directional target and must not detour.
    if(destination?.kind==='step') {
      const from=grant.origin.floored()
      const to=from.offset(destination.x-from.x,destination.y-from.y,destination.z-from.z)
      if(!navigationEdge(map,from,to))return {status:map.incomplete()?'UNKNOWN':'BLOCKED',cause:map.incomplete()?'TERRAIN_UNKNOWN':'NO_ROUTE'}
      const proof=firstEdge(map,grant.origin,from,to)
      return proof.status==='CLEAR'?{status:'STEP',leg:makesLeg(from,to,null,grant.origin),envelope:proof.envelope}:proof
    }
    const run={grant,destination,path:{previousGoal:null,visits:new Set()}}
    const target=navigationTarget(run)
    if (!target) return {status:'UNKNOWN',cause:'TARGET_LOST'}
    if(!destination.frontier && arrivalFooting(grant.origin,target)==='BLOCKED')
      return {status:'BLOCKED',cause:'NO_ROUTE'}
    const first=plannedLeg(run,map,grant.origin,target)
    return first.brake ? {status:'UNKNOWN',cause:'STANCE'} : first
  }

  function continuePath (run) {
    const state = run.path
    const { position: p, velocity: v, onGround: ground } = bot.entity
    const stop = (reason, why = state.failure) => stopDrive(reason, why)
    state.failure = null
    const keep = (control, jump = false) => {
      if (pulse.steer(control, jump)) return true
      stop('INTERRUPTED')
      return false
    }
    const yaw = state.yaw
    if (!pathFits(p) || !position(v) || Math.hypot(v.x,v.z) > .3 ||
        Math.abs(v.y) > (state.leg?.drop && state.leg.takeoff ? (state.leg.intentionalDrop?1.6:.85) : .5) ||
        (bot.health < state.health && !(state.leg?.intentionalDrop && state.leg.airborne && ground && grid(p.floored(),state.leg.to))) ||
        !scoped(run.grant, { yaw, air: !!state.leg?.takeoff && (state.leg.jump || state.leg.drop) })) return stop('INTERRUPTED','STANCE')
    state.health = bot.health
    const target = navigationTarget(run)
    if (!target) return stop('TARGET_LOST')
    if (run.destination.frontier && radial(p,run.grant) > FRONTIER_DISTANCE)
      return stop('UNKNOWN','DISTANCE_LIMIT')
    const map = terrain(bot, cell => columns.has(cell), true)
    let leg = state.leg
    if (leg?.takeoff && leg.drop) {
      const safe=checkedDrop(map,p,leg,state)
      if(safe!=='CLEAR') return stop(safe)
      if (!ground) leg.airborne=true
      else if (leg.airborne) {
        if (p.y!==leg.to.y || !grid(p.floored(),leg.to)) return stop('BLOCKED','SUPPORT')
        // A landed player may still have residual horizontal speed. Only
        // accept a grounded stance across the ordinary braking footprint.
        const settled=guardedLane(map,p,{dx:0,dz:0},0,run)
        if (settled!=='CLEAR') return stop(settled)
        state.visits.add(navigationKey(leg.from))
        if(state.visits.size>6) state.visits.delete(state.visits.values().next().value)
        state.progressed=now()
        state.leg=leg=null
      }
      if (leg) {
        const vx=leg.to.x-leg.from.x,vz=leg.to.z-leg.from.z
        const left=(leg.to.x+.5-p.x)*vx+(leg.to.z+.5-p.z)*vz
        const velocity=v.x*vx+v.z*vz
        if (left+.04<leg.best || (leg.intentionalDrop && leg.airborne && v.y<-.02)) {leg.best=Math.min(left,leg.best);state.progressed=now()}
        if (now()-state.progressed>=1200) return stop('NO_PROGRESS')
        // Begin with ordinary grounded motion. Air thrust is controlled by
        // the remaining confirmed landing strip, never by an unverified cell.
        if (!leg.airborne) {
          // The supporting lip can hold the body until its trailing edge
          // crosses it. Brake before that boundary instead of carrying full
          // walking speed into the fall.
          if (left<.45 && velocity>.025) keep(null)
          else keep('forward')
        } else {
          const predicted=left-velocity*3
          if (predicted<-.02) keep('back')
          else if (predicted>.08) keep('forward')
          else keep(null)
        }
        return
      }
    } else if (leg?.takeoff && leg.jump) {
      const safe = checkedJump(map,p,leg,state)
      if (safe !== 'CLEAR') return stop(safe)
      if (!ground) leg.airborne = true
      else if (leg.airborne) {
        if (p.y !== leg.to.y || !grid(p.floored(),leg.to)) return stop('BLOCKED')
        // The body can land after its leading edge enters the higher cell.
        // Cross the remaining verified lip before requiring level support
        // underneath the entire braking footprint.
        if (!adaptiveLane(p,map,{dx:0,dz:0},0,v)) {
          // If the stationary footprint is already supported, adding
          // forward thrust because only the braking strip fails is unsafe.
          // Release input and settle within the verified landing.
          if (adaptiveLane(p,map,{dx:0,dz:0},0,{x:0,z:0})) { keep(null); return }
          const remaining = centerDistance(p,leg.to)
          if (remaining + .025 < leg.best) {
            leg.best = remaining
            state.progressed = now()
          }
          if (now() - state.progressed >= 1200) return stop('NO_PROGRESS')
          keep('forward',false)
          return
        }
        // The jump has fulfilled its local edge once the actual body has
        // fully supported standing clearance on the landing cell. Do not
        // walk back towards the lip merely to reach the grid centre.
        state.visits.add(navigationKey(leg.from))
        if (state.visits.size > 6) state.visits.delete(state.visits.values().next().value)
        state.progressed = now()
        state.leg = leg = null
      } else if (now() - leg.tookAt >= 250) return stop('NO_PROGRESS')
    } else if (!ground || !Number.isInteger(p.y)) return stop('INTERRUPTED')
    if (now() - state.progressed >= 1200) return stop('NO_PROGRESS')

    const speed = Math.hypot(v.x,v.z)
    if (ground && Number.isInteger(p.y) && driveArrived(p,run.destination.frontier ? run.destination : target,run.grant)) {
      const safe = guardedLane(map,p,{dx:0,dz:0},0,run)
      if (safe !== 'CLEAR') return stop(safe)
      // Let the current owner's watchdog remain armed until actual arrival
      // is stationary; then normal host STOP and two quiet windows still run.
      if (!keep(null)) return
      if (speed <= .018) stop('ARRIVED')
      else if (state.lastPosition && Math.hypot(p.x-state.lastPosition.x,p.z-state.lastPosition.z)>.035) {
        state.progressed = now()
        state.lastPosition = p.offset(0,0,0)
      }
      return
    }

    if (leg && !leg.jump && ground && grid(p.floored(),leg.to) &&
        centerDistance(p,leg.to) <= .18) {
      if (!grid(leg.from,leg.to)) {
        state.visits.add(navigationKey(leg.from))
        if (state.visits.size > 6) state.visits.delete(state.visits.values().next().value)
      }
      state.progressed = now()
      state.leg = leg = null
    }

    const brakeForReplan = () => {
      const coast = guardedLane(map,p,{dx:0,dz:0},0,run)
      if (coast !== 'CLEAR') return stop(coast)
      if (!keep(null)) return
      state.replanning = true
      state.leg = null
    }
    if (state.replanning && speed > .018) return brakeForReplan()
    state.replanning = false
    if (!leg) {
      const result = plannedLeg(run,map,p,target)
      if (result.status !== 'STEP') {
        // A moving pose can make all first-edge sweeps unsafe although its
        // actual zero-input coast is still supported. Re-evaluate once
        // stationary; never claim an unsafe coast or renew the deadline.
        if (speed > .018) return brakeForReplan()
        // Retain the physical cause only if the rejected edge still fails
        // at the settled pose. An old moving sweep is not current evidence.
        if (result.status==='NO_PROGRESS' && state.blockedEdge &&
            grid(p.floored(),state.blockedEdge.from)) {
          const checked=firstEdge(map,p,state.blockedEdge.from,state.blockedEdge.to)
          if (checked.status==='BLOCKED') return stop('BLOCKED',checked.cause)
          if (checked.status==='UNKNOWN') return stop('UNKNOWN',checked.cause)
        }
        return stop(result.status,result.cause)
      }
      if (result.brake) return brakeForReplan()
      leg = state.leg = result.leg
      state.blockedEdge = null
    }
    // A short step's lookahead may reveal that its landing is the next
    // jump take-off. Transfer to the same jump preparation once the actor is
    // within that verified launch/landing strip, before it coasts past centre.
    if (!leg.jump && !leg.drop && leg.following && leg.following.y !== leg.to.y &&
        grid(p.floored(),leg.to) && centerDistance(p,leg.to) <= .50) {
      const from = leg.to, to = leg.following
      leg = state.leg = { from,to,jump:to.y>from.y,drop:to.y<from.y,takeoff:false,airborne:false,
        best: centerDistance(p,from) }
    }
    if ((leg.jump || leg.drop) && !leg.takeoff && run.destination.frontier &&
        radial(centered(leg.to),run.grant) > FRONTIER_DISTANCE - FRONTIER_VERTICAL_RESERVE)
      return stop('LIMIT','DISTANCE_LIMIT')
    const aiming = (leg.jump || leg.drop) && !leg.takeoff && (speed > .018 || centerDistance(p,leg.from) > launchCenter)
    const dis = centerDistance(p,aiming ? leg.from : leg.to)
    if (dis + .04 < leg.best) {
      leg.best = dis
      state.progressed = now()
    }
    if (leg.jump && leg.takeoff) {
      // The original jump press is never repeated while airborne.
      const vx=leg.to.x-leg.from.x,vz=leg.to.z-leg.from.z
      const left=(leg.to.x+.5-p.x)*vx+(leg.to.z+.5-p.z)*vz
      const velocity=v.x*vx+v.z*vz
      const predicted=left-velocity*3
      // Brake towards the qualified landing centre before touching down.
      // Keep forward thrust until crossing the rise's leading edge.
      if (left>.30) keep('forward',false)
      else if (predicted<-.02) keep('back')
      else if (predicted>.08) keep('forward',false)
      else keep(null)
      return
    }
    if ((leg.jump || leg.drop) && !leg.takeoff) {
      // Slow alignment is not a regular flat leg toward the raised cell.
      // While stationary the same checked strip permits an inward correction
      // to its launch centre; never maintain thrust while braking.
      const within = leg.drop ? checkedDrop(map,p,leg,state) : checkedJump(map,p,leg,state)
      if (within !== 'CLEAR') {
        // At the rear lip the player's half-width can still overlap the last
        // flat cell. Only its normal safe envelope may carry it into the strip.
        if (within !== 'INTERRUPTED' || !grid(p.floored(),leg.from)) return stop(within)
        const rear = guardedLane(map,p,{dx:0,dz:0},0,run)
        if (rear !== 'CLEAR') return stop(rear)
        state.failure = null
      }
      if (speed > .018) { keep(null); return }
      if (centerDistance(p,leg.from) > launchCenter) {
        const desired = Math.atan2(p.x-leg.from.x-.5,p.z-leg.from.z-.5)
        if (!nearYaw(yaw,desired)) {
          keep(null)
          if (run.reason !== null) return
          const turn = bot.look(desired,bot.entity.pitch,true)
          const actual = bot.entity.yaw
          if (!Number.isFinite(actual) || !nearYaw(actual,desired)) return stop('INTERRUPTED','JUMP_ALIGNMENT')
          state.yaw = actual
          turn?.catch?.(() => { if (drive === run) stop('INTERRUPTED') })
        }
        const vx = -Math.sin(state.yaw), vz = -Math.cos(state.yaw)
        const safe = guardedLane(map,p,{dx:vx,dz:vz},.22,run)
        if (safe !== 'CLEAR') return stop(safe)
        keep('forward')
        return
      }
    }
    const toX=leg.to.x+.5-p.x,toZ=leg.to.z+.5-p.z
    const desired = (leg.jump || leg.drop) ? Math.atan2(leg.from.x-leg.to.x,leg.from.z-leg.to.z) : Math.atan2(-toX,-toZ)
    if (!nearYaw(yaw,desired)) {
      if (speed > .018) {
        const safe = guardedLane(map,p,{dx:0,dz:0},0,run)
        if (safe !== 'CLEAR') return stop(safe)
        keep(null)
        return
      }
      keep(null)
      if (run.reason !== null) return
      const turn = bot.look(desired,bot.entity.pitch,true)
      const actual = bot.entity.yaw
      // Pinned Mineflayer applies a forced requested look synchronously.
      if (!Number.isFinite(actual) || !nearYaw(actual,desired)) return stop('INTERRUPTED')
      state.yaw = actual
      turn?.catch?.(() => { if (drive === run) stop('INTERRUPTED') })
    }
    if (leg.drop) {
      const safe=checkedDrop(map,p,leg,state)
      if(safe!=='CLEAR') return stop(safe)
      if(speed>.018) {keep(null);return}
      if(centerDistance(p,leg.from)>launchCenter) return stop('INTERRUPTED','DESCENT_ALIGNMENT')
      if(keep('forward')) {leg.takeoff=true;leg.tookAt=now();leg.best=centerDistance(p,leg.to)}
      return
    }
    if (leg.jump) {
      const safe = checkedJump(map,p,leg,state)
      if (safe !== 'CLEAR') return stop(safe)
      if (speed > .018) { keep(null); return }
      if (centerDistance(p,leg.from) > launchCenter) return stop('INTERRUPTED','JUMP_ALIGNMENT')
      if (keep('forward',true)) {
        leg.takeoff = true
        leg.tookAt = now()
      }
      return
    }
    // Validate the actual normalized facing and current sweep, not just
    // the grid edge used by the planner. The braking overhang is included.
    const vx = -Math.sin(state.yaw), vz = -Math.cos(state.yaw)
    // The directional cap is checked against actual motion as well as the
    // candidate grid cell. Normal walking on qualified ground bounds the
    // remaining coast; stop early rather than issue a potentially excess step.
    if (run.destination.frontier) {
      // Check the entire convex envelope of the remaining velocity coast
      // and the next walking impulse against the horizontal disk. An inward
      // correction is permissible even at its boundary.
      const bound = Math.max(...[0,3].flatMap(k => [0,.28].map(a => radial({
        x:p.x + k*v.x + a*vx, z:p.z + k*v.z + a*vz
      },run.grant))))
      if (bound > FRONTIER_DISTANCE) {
        if (speed > .018) { keep(null); return }
        return stop('LIMIT','DISTANCE_LIMIT')
      }
    }
    const safe = guardedLane(map,p,{dx:vx,dz:vz},flatReach(p,leg.to),run)
    if (safe !== 'CLEAR') {
      const cause = state.failure
      // At the next verified cell we can also choose another first edge
      // when stopped. No assumed corner or speculative thrust is needed.
      if (speed > .018) {
        if(safe==='BLOCKED')state.blockedEdge={from:p.floored(),to:leg.to}
        if (!grid(leg.from,leg.to) && grid(p.floored(),leg.to)) {
          state.visits.add(navigationKey(leg.from))
          if (state.visits.size > 6) state.visits.delete(state.visits.values().next().value)
        }
        return brakeForReplan()
      }
      // At rest, the old leg can also have been invalidated since it was
      // planned. Query a different physically proven edge once using
      // this same pose/evidence, without retaining a blacklist.
      const actual=p.floored()
      const alternate=plannedLeg(run,map,p,target,{from:actual,to:leg.to})
      if (alternate.status==='STEP'&&!alternate.brake&&!grid(alternate.leg.to,leg.to)) {
        const coast=guardedLane(map,p,{dx:0,dz:0},0,run)
        if(coast!=='CLEAR')return stop(coast)
        if(!keep(null))return
        state.leg=alternate.leg
        state.blockedEdge=null
        return
      }
      return stop(safe,cause)
    }
    keep('forward')
  }

  function latestTrackProof (snapshot, run, p) {
    const subject = run.destination.subject
    const position = navigationTarget(run)
    if (!subject || !position || !arrived(p,position)) return null
    const seen = snapshot.nearby_entities.filter(e => e.id === subject.entity_id)
    if (seen.length !== 1 || seen[0].name !== run.destination.kind ||
        !seen[0].position || !['x','y','z'].every(k => Math.floor(seen[0].position[k]) === position[k])) return null
    return { ...subject, x:position.x, y:position.y, z:position.z }
  }

  function continueAquatic (run) {
    const path=run.path,p=bot.entity.position,v=bot.entity.velocity,grant=run.grant
    if(!pathFits(p)||!position(v)||!scoped(grant,{yaw:path.yaw,aquatic:true})||
       bot.health<path.health||radial(p,grant)>FRONTIER_DISTANCE) return stopDrive('INTERRUPTED','STANCE')
    path.health=bot.health
    if(!bot.entity.isInWater) {
      if(bot.entity.onGround!==true||!Number.isInteger(p.y)){
        // No further thrust while the body settles over previously checked
        // terrain. Re-read the coast and stay inside the prior envelope.
        if(!pulse.steer(null))return stopDrive('INTERRUPTED')
        const current=waterLane(bot,columns,p,{dx:0,dz:0},0,true), prior=path.protected?.bounds
        if(current.status!=='CLEAR'||!prior||
           current.envelope.bounds.some((value,i)=>i%2?value>prior[i]+1e-8:value<prior[i]-1e-8)||
           registryAssessment(bot,{...current.envelope,origin:p})!=='CLEAR')
          return stopDrive('UNKNOWN','STANCE')
        if(now()-path.progressed>=1200)return stopDrive('NO_PROGRESS')
        return
      }
      // The land controller plans from the actual grounded landing,
      // not from a fabricated shore height or an old water grant.
      path.aquatic=false;path.leg=null;path.progressed=now()
      return continuePath(run)
    }
    const speed=Math.hypot(v.x,v.z)
    const stopIntent=driveArrived(p,run.destination,grant)||
      Math.max(...[0,5].flatMap(k=>[0,.18].map(a=>radial({
        x:p.x+k*v.x+a*grant.dx,z:p.z+k*v.z+a*grant.dz
      },grant))))>FRONTIER_DISTANCE
    const direction=stopIntent?{dx:0,dz:0}:grant
    const read=waterLane(bot,columns,p,direction,stopIntent?0:.65)
    if(read.status!=='CLEAR')return stopDrive(read.status,read.cause)
    const clearance=registryAssessment(bot,{...read.envelope,origin:p})
    if(clearance!=='CLEAR')return stopDrive(clearance,clearance==='UNKNOWN'?'ENTITY_UNKNOWN':'ENTITY_OCCUPIED')
    path.protected={...read.envelope,cells:read.envelope.cells.map(r=>r.cell)}
    if(stopIntent){
      pulse.steer(null)
      if(speed<=.018)stopDrive(driveArrived(p,run.destination,grant)?'ARRIVED':'LIMIT')
      return
    }
    const progress=alongDrive(p,grant)
    if(progress>(path.waterProgress??0)+.035){path.waterProgress=progress;path.progressed=now()}
    if(now()-path.progressed>=1200)return stopDrive('NO_PROGRESS')
    if(!pulse.steer(grant.walk.control,true))stopDrive('INTERRUPTED')
  }

  function advanceDrive () {
    if (!drive || drive.reason !== null) return
    try {
      const s = drive.grant
      if (now() >= drive.started + DESTINATION_WALK_MS) {
        stopDrive('LIMIT')
        return
      }
      if (drive.path && pulse?.active()) return drive.path.aquatic ? continueAquatic(drive) : continuePath(drive)
      if (!pulse?.active() || !scoped(s)) {
        stopDrive('INTERRUPTED')
        return
      }
      const { position: p, velocity: v } = bot.entity
      if (!position(p) || !position(v) || p.y !== s.origin.y ||
          Math.max(Math.abs(p.x), Math.abs(p.z)) > 29999980 || Math.hypot(v.x, v.z) > 0.3 ||
          Math.abs((p.x - s.origin.x) * s.dz - (p.z - s.origin.z) * s.dx) > 0.1) {
        stopDrive('INTERRUPTED')
        return
      }
      const atDestination = driveArrived(p, drive.destination, s)
      const map = terrain(bot, cell => columns.has(cell), true)
      const lane = readLane(p, map, s, atDestination ? braking : overrun)
      if (!lane) { stopDrive(map.incomplete() ? 'UNKNOWN' : 'BLOCKED'); return }
      const clearance = registryAssessment(bot, { ...lane, origin: p })
      if (clearance !== 'CLEAR') { stopDrive(clearance); return }
      // Arrival releases after rechecking the braking strip; Host still settles and confirms.
      if (atDestination) { stopDrive('ARRIVED'); return }
      // Non-tick invalidation listeners must inspect the current strip too.
      s.cells = lane.cells
      s.bounds = lane.bounds
      // Keep the initial validated direction. A turn would need a new grant.
      // Legacy transport fixtures can still exercise an unsteerable fixed
      // place. Direction and tracked destinations never enter this branch.
      const distance = Math.hypot(drive.destination.x + 0.5 - p.x, drive.destination.z + 0.5 - p.z)
      if (distance < drive.best - 0.05) {
        drive.best = distance
        drive.progressed = now()
      } else if (now() - drive.progressed >= 1200) stopDrive('NO_PROGRESS')
    } catch { stopDrive('UNKNOWN') }
  }

  function driveStatus (request) {
    if (!drive || typeof request !== 'string' || !request.startsWith(drive.grant.move.id + ':watch:') ||
        !/^(0|[1-9]\d{0,2})$/.test(request.slice(drive.grant.move.id.length + 7)) ||
        Number(request.slice(drive.grant.move.id.length + 7)) > 127) return null
    // Only physics ticks can issue adaptive local controls, never a host watch.
    if (!drive.path) advanceDrive()
    else if (drive.reason === null && now() >= drive.started + DESTINATION_WALK_MS) stopDrive('LIMIT')
    return drive.reason === null ? null : { target: destinationKey(drive.destination), status: drive.reason,
      ...(drive.cause ? { cause: drive.cause } : {}) }
  }

  if (pulse) {
    bot.once('inject_allowed', () => {
      bot._client.on('start_configuration', close)
      bot._client.on('position', () => { landHistory.clear(bot);invalidate() })
      bot._client.on('player_rotation', () => invalidate())
      bot._client.on('entity_velocity', packet => { if (site?.id === packet.entityId && !site.directRead) invalidate() })
    })
    bot.on('forcedMove', () => { landHistory.clear(bot);invalidate() })
    bot.on('death', () => { landHistory.clear(bot);invalidate() })
    bot.on('respawn', () => landHistory.clear(bot))
    bot.on('game', () => { if (site && (drive?.path ? !scoped(site, { yaw: drive.path.yaw, air: !!drive.path.leg?.takeoff, aquatic:!!drive.path.aquatic }) : site.directRead ? !reflexScope(site) : !scoped(site))) invalidate() })
    bot.on('entityAttributes', entity => {
      if (site && !site.directRead && bot.entity === entity && !ordinarySpeed(bot)) invalidate()
    })
    bot.on('entityEffect', entity => { if (site && !site.directRead && entity === bot.entity) invalidate() })
    for (const event of ['entityMoved', 'entitySpawn']) {
      bot.on(event, entity => { if (site && !site.directRead && occupied(entity, drive?.path?.protected ? { ...drive.path.protected, origin: bot.entity.position } : site, bot.entity)) invalidate(true) })
    }
    bot.on('chunkColumnUnload', corner => {
      const protectedCells = drive?.path?.protected?.cells ?? site?.cells.map(r => r.cell)
      if (site && (!position(corner) || protectedCells.some(cell =>
        Math.floor(cell.x / 16) === Math.floor(corner.x / 16) &&
        Math.floor(cell.z / 16) === Math.floor(corner.z / 16)))) invalidate(true)
    })
    bot.on('blockUpdate', (old, fresh) => {
      const p = fresh?.position ?? old?.position
      const envelope = drive?.path?.protected
      const protectedCells = envelope?.cells ?? site?.cells.map(r => r.cell)
      if (site && (!position(p) || (p.y >= (envelope?.bottom ?? site.origin.y - 1) &&
          p.y <= (envelope?.top ?? site.origin.y + 1) &&
          protectedCells.some(cell => cell.x === p.x && cell.z === p.z)))) invalidate(true)
    })
    bot.on('physicsTick', () => {
      observeLand()
      if (drive) { advanceDrive(); return }
      if (closed || !site?.move || !pulse.active()) return
      try {
        if(site.directRead) {
          if(!reflexScope(site))invalidate()
          else if(reflexUnsafe(site))invalidate(true)
        }
        else if (!scoped(site) || !movingWithin(site)) invalidate()
        else if (!unchanged(site, terrain(bot, p => columns.has(p), true))) invalidate(true)
      } catch { invalidate() }
    })
  }

  function stance (snapshot, seq, observing = false) {
    const body = bot.entity, p = body?.position, actor = snapshot?.actor
    const coverage = snapshot?.nearby_entities_coverage
    const level = currentScope(), epoch = columns.epoch()
    if (!body || !position(p) || !equal(p, snapshot.position) || !Number.isFinite(body.yaw) ||
        (!observing && !Number.isSafeInteger(p.y) && !(body.isInWater===true && swimWire(bot,columns)?.submerged===false)) || Math.abs(p.y) > 2048 ||
        Math.max(Math.abs(p.x), Math.abs(p.z)) > 29999980 || !bot.world || !bot.game?.dimension ||
        typeof level !== 'string' || !level || !Number.isSafeInteger(epoch) || epoch < 1 ||
        body.type !== 'player' || !Number.isSafeInteger(actor?.spawn_seq) ||
        actor.spawn_seq < 1 || actor.spawn_seq > seq || actor.entity_id !== body.id ||
        snapshot.health !== bot.health || !snapshot.time || snapshot.readiness?.nearby !== true ||
        !Array.isArray(snapshot.nearby_entities) || coverage?.source_scope !== NEARBY_ENTITY_SOURCE_SCOPE ||
        coverage.truncated !== false || coverage.candidate_count !== snapshot.nearby_entities.length ||
        coverage.max_distance !== MAX_NEARBY_ENTITY_DISTANCE || coverage.max_entities !== MAX_NEARBY_ENTITIES) return null
    const value = {
      origin: p.offset(0, 0, 0), yaw: body.yaw, source: seq, body, id: body.id, uuid: body.uuid,
      spawn: actor.spawn_seq, world: bot.world, dimension: bot.game.dimension, level, epoch,
      aquatic: body.isInWater===true && swimWire(bot,columns)?.submerged===false
    }
    return scoped(value,{aquatic:value.aquatic}) ? value : null
  }

  function quiet () {
    const v = bot.entity.velocity
    return position(v) && v.x === 0 && v.z === 0 && (bot.entity.isInWater ? Math.abs(v.y)<=.18 : v.y >= -0.09 && v.y <= 0) &&
      !bot.jumpQueued && movement.every(control => bot.getControlState(control) === false)
  }

  // Reflex input is not a walking grant. Physics owns collision and motion;
  // only the present, independently released body may accept a short pulse.
  function reflexScope(s) {
    const b=bot.entity
    return !!b && s.body===b && s.id===b.id && s.uuid===b.uuid &&
      bot.entities?.[s.id]===b && bot.world===s.world && bot.game?.dimension===s.dimension &&
      currentScope()===s.level && columns.epoch()===s.epoch &&
      position(b.position) && position(b.velocity) && Math.abs(b.position.y)<=2048 &&
      Math.max(Math.abs(b.position.x),Math.abs(b.position.z))<=29999980 && b.yaw===s.yaw &&
      bot.game?.gameMode==='survival' && bot._client?.state==='play' &&
      bot.physicsEnabled===true && bot.health>0 && !bot.vehicle && !bot.isSleeping && !b.elytraFlying
  }

  function reflexBody(snapshot,seq) {
    const b=bot.entity,p=b?.position,a=snapshot?.actor
    const level=currentScope(),epoch=columns.epoch()
    if(!b || !position(p) || !equal(p,snapshot?.position) || !Number.isFinite(b.yaw) ||
        b.type!=='player' || a?.entity_id!==b.id || !Number.isSafeInteger(a.spawn_seq) ||
        a.spawn_seq<1 || a.spawn_seq>seq || !bot.world || !bot.game?.dimension ||
        typeof level!=='string' || !level || !Number.isSafeInteger(epoch) || epoch<1 ||
        snapshot.health!==bot.health || !controlsReleased(bot,pulse)) return null
    const s={body:b,id:b.id,uuid:b.uuid,spawn:a.spawn_seq,origin:p.offset(0,0,0),yaw:b.yaw,
      source:seq,world:bot.world,dimension:bot.game.dimension,level,epoch}
    return reflexScope(s)?s:null
  }

  // Only positively observed immediate severe geometry vetoes an input.
  // Unknown cells, partial collision shapes, airborne/swimming posture and
  // existing momentum remain physics facts, not a route approval obligation.
  function reflexUnsafe(s) {
    const body=bot.entity,p=body.position,v=body.velocity
    const map=terrain(bot,c=>columns.has(c),true,true)
    const here=p.floored()
    // Approximate short (200ms / four physics ticks) input sweep, with
    // observed forward momentum and actual body footprint, rather than
    // looking at fixed distant points. Reassess on every owned physics tick.
    // This is not a predicted safe path, and unobserved geometry stays unknown.
    const speedToward=Math.max(0,v.x*s.dx+v.z*s.dz)
    const distance=Math.min(1.15,.55+2.55*speedToward)
    const radius=Number.isFinite(body.width)&&body.width>0 ? Math.min(.5,body.width/2+.025) : adaptiveRadius
    const far=p.offset(s.dx*distance,0,s.dz*distance)
    const sweep={points:[[p.x,p.z],[far.x,far.z]],axes:[[1,0],[0,1],[-s.dz,s.dx]],radius}
    let obstruction=false,drop=false
    const top=Math.floor(p.y+(Number.isFinite(body.height)&&body.height>0?Math.min(2,body.height):1.8)-1e-8)
    for(let x=Math.floor(Math.min(p.x,far.x)-radius);x<=Math.floor(Math.max(p.x,far.x)+radius);x++){
      for(let z=Math.floor(Math.min(p.z,far.z)-radius);z<=Math.floor(Math.max(p.z,far.z)+radius);z++){
        if(!intersectsSweep(sweep,x,x+1,z,z+1))continue
        // Being in an existing cell or moving away from existing contact
        // must not prevent escape. Only additional overlap in the input
        // direction counts; there is no route qualification or pose gate.
        if(x===here.x&&z===here.z)continue
        if((x+.5-p.x)*s.dx+(z+.5-p.z)*s.dz<=0)continue
        const q=here.offset(x-here.x,0,z-here.z)
        for(let y=here.y;y<=top;y++){
          const proof=map.profile(q.offset(0,y-here.y,0))
          if(proof?.mode==='CONTACT_HAZARD')return 'KNOWN_HAZARD'
          if(proof?.fullCube)obstruction=true
        }
        const floor=map.profile(q.offset(0,-1,0))
        if(body.onGround===true&&floor?.name==='magma_block')return 'KNOWN_HAZARD'
        // A confirmed unsupported drop is a *risk*, not a wall. The
        // normal deliberate-descent skill retains its own cost/landing rules.
        if(body.onGround===true&&!body.isInWater&&map.fullCube(here.offset(0,-1,0))&&
            [-1,-2,-3].every(dy=>map.cell(q.offset(0,dy,0))==='air'))drop=true
      }
    }
    return drop ? 'FALL_RISK' : obstruction ? 'OBSTRUCTED' : null
  }

  const sameBody = (a, b) => a.body === b.body && a.id === b.id && a.uuid === b.uuid &&
    a.spawn === b.spawn && a.world === b.world && a.dimension === b.dimension &&
    a.level === b.level && a.epoch === b.epoch && a.yaw === b.yaw

  function sameFoodDrop (entity, item) {
    try { return typeof item === 'string' && entity.getDroppedItem()?.name === item } catch { return false }
  }

  function subjectObservation (cue, timestamp) {
    const entity = bot.entities?.[cue.id]
    const birth = entity && incarnation(entity)
    if (!birth || !trackable(bot,cue) || entity.name !== cue.kind || !equal(entity.position, cue) ||
        !Number.isSafeInteger(birth.bornAt) || birth.bornAt < 1 || birth.bornAt > cue.seq ||
        (cue.born_seq !== undefined && birth.bornAt !== cue.born_seq) ||
        (cue.kind === 'item' && (birth.bornAt !== cue.drop?.born_seq || !sameFoodDrop(entity,cue.drop?.item)))) return null
    return { entity, birth, timestamp, item: cue.drop?.item }
  }

  function subjectCurrent (candidate, seq, snapshot) {
    const ref = candidate.approachRef
    if (candidate.walk.destination?.kind === 'home' && !equal(home(),candidate.walk.destination)) return false
    if (!ref) return true
    const d = candidate.walk.destination
    // The ordinary primary may retain a lane, but never a subject which
    // the current independent-approach predicate has withdrawn.
    return !!currentSubject(snapshot,{...candidate,source:seq,origin:bot.entity.position},
      {dest:d,ref}).dest
  }

  // Recognition belongs to the current observation (or a still-valid LOOK).
  // The following geometry only determines whether an approach is suitable;
  // it says nothing about the existence/identity of the target itself.
  function subjectCues(snapshot, base) {
    const nearby=readNearby(snapshot,base,bot)
    const far=focus && sameBody(focus,base) && equal(focus.origin,base.origin) ? focus.cues : []
    return [...nearby,...far]
  }

  function subjectCandidate(cue, base) {
    const p=base.origin
    const ref=subjectObservation(cue,now())
    if (!ref) return {reason:'SUBJECT_OBSERVATION_CHANGED'}
    if (cue.source==='look' && (!cue.approachRef ||
        ref.birth!==cue.approachRef.birth || ref.entity!==cue.approachRef.entity ||
        base.source<cue.seq || now()<cue.approachRef.timestamp ||
        now()-cue.approachRef.timestamp>approachMs)) return {reason:'SUBJECT_OBSERVATION_EXPIRED'}
    if (!position(cue) || Math.abs(cue.y)>2048 ||
        Math.max(Math.abs(cue.x),Math.abs(cue.z))>29999980 ||
        Math.hypot(cue.x-p.x,cue.y-p.y,cue.z-p.z)>(cue.source==='look'?40:16))
      return {reason:'SUBJECT_OUT_OF_RANGE'}
    const dest={seq:base.source,x:Math.floor(cue.x),y:Math.floor(cue.y),z:Math.floor(cue.z),
      source:cue.source,kind:cue.kind,subject:{entity_id:cue.id,born_seq:ref.birth.bornAt}}
    if(arrived(p,{...dest,actual:cue})) return {reason:'SUBJECT_ALREADY_REACHED'}
    return {dest:Object.freeze(dest),ref}
  }

  function observedSubjects(snapshot, base) {
    const out = new Map()
    if (!approach || !destinations || typeof pulse?.steer !== 'function' || typeof bot.look !== 'function') return out
    for (const cue of subjectCues(snapshot,base)) {
      const row=subjectCandidate(cue,base)
      if (!row.dest) continue
      const key=subjectKey(row.dest)
      if (!out.has(key)) out.set(key,row)
    }
    return out
  }

  // START re-binds only the selected, prior physically offered incarnation.
  // A registry object alone is not a current observation. Distinguish a
  // missing observation, changed identity and an ineligible approach so a
  // physical rejection is never diagnosed as a lost subject.
  function currentSubject(snapshot, base, selected) {
    const {dest,ref}=selected
    const id=dest.subject.entity_id
    const entity=bot.entities?.[id]
    if (!entity) return {reason:'SUBJECT_MISSING'}
    if (entity!==ref.entity || incarnation(entity)!==ref.birth ||
        ref.birth.bornAt!==dest.subject.born_seq || entity.name!==dest.kind)
      return {reason:'SUBJECT_REPLACED'}
    if (!trackable(bot,{id,kind:dest.kind}) ||
        (dest.kind==='item' && !sameFoodDrop(entity,ref.item)))
      return {reason:'SUBJECT_INELIGIBLE'}
    let reason='SUBJECT_OBSERVATION_MISSING'
    for (const cue of subjectCues(snapshot,base)) {
      if (cue.id!==id) continue
      const row=subjectCandidate(cue,base)
      if (row.dest && row.ref.entity===ref.entity && row.ref.birth===ref.birth) return row
      reason=row.reason ?? 'SUBJECT_REPLACED'
    }
    return {reason}
  }

  // A subject observation is not a movement qualification. Re-use the same
  // bounded initial-route proof as START; unknown terrain or an unproved
  // first edge never enters the execution options. Each subject owns an
  // independent map budget and is reconsidered on fresh world evidence.
  function subjectFirst(base, dest, ref) {
    try {
      const map=terrain(bot,p=>columns.has(p),true)
      const first=initialRoute({...base,approachRef:ref},map,dest)
      if(first.status!=='STEP') return first
      const xyz=c=>[c.x,c.y,c.z]
      const rows=first.envelope.cells.map(({cell,signature})=>
        JSON.stringify([...xyz(cell),signature??map.standing(cell)]))
      const material=[xyz(first.leg.from),xyz(first.leg.to),[...new Set(rows)].sort()]
      return {...first,route_key:createHash('sha256').update(JSON.stringify(material)).digest('hex')}
    } catch { return {status:'UNKNOWN',cause:'TERRAIN_UNKNOWN'} }
  }

  function observedApproaches(snapshot, base, onUncertain=null) {
    const result=new Map()
    for (const [key,row] of observedSubjects(snapshot,base)) {
      const first=subjectFirst(base,row.dest,row.ref)
      if(first.status==='STEP') result.set(key,{...row,dest:Object.freeze({...row.dest,route_key:first.route_key}),first})
      else if(first.status==='UNKNOWN'||first.status==='NO_PROGRESS')onUncertain?.(true)
      if(result.size>=16) break
    }
    return result
  }

  // Optional ordering for the single legacy adjacent offer only. The same
  // body registry and its nearest classified entity supply relative geometry,
  // not a subjective risk radius, inferred attacker, or movement prohibition.
  function nearestHazardHint(snapshot) {
    return snapshot.nearby_entities.filter(row=>
      mobDanger(bot,row)===true && position(row.position))
      .sort((a,b)=>a.distance-b.distance || a.id-b.id)[0]
  }

  function outwardDirection(p,d,hint) {
    if (!hint) return false
    const x=p.x-hint.position.x,z=p.z-hint.position.z
    return x*d.dx+z*d.dz>Math.abs(x*d.dz-z*d.dx)/3+1e-8
  }

  // Reuse only within one synchronous current observation; never across
  // frames or the independent START recheck. A fixed route does not depend
  // on the primary lane's heading or the cue's sequence label.
  function fixedFirst(base,dest,proofs) {
    const key=JSON.stringify([dest.x,dest.y,dest.z,dest.kind,dest.source,dest.drop_height??null])
    if(proofs?.has(key))return proofs.get(key)
    let first
    try { first=initialRoute(base,terrain(bot,q=>columns.has(q),true),dest) }
    catch { first={status:'UNKNOWN',cause:'TERRAIN_UNKNOWN'} }
    proofs?.set(key,first)
    return first
  }

  function choose (snapshot, base, map, excluded = null, destination = null, observation = null, fixedProofs=null) {
    if (!quiet()) {
      observation?.(true)
      return null
    }
    const p = base.origin
    const far = focus && sameBody(focus, base) && equal(focus.origin, p)
      ? focus.cues.filter(row => {
        const entity = bot.entities[row.id]
        return entity?.name === row.kind && equal(entity.position, row) &&
          incarnation(entity)?.bornAt === row.born_seq &&
          (!approach || !trackable(bot,row) || (
            row.approachRef && entity === row.approachRef.entity &&
            incarnation(entity) === row.approachRef.birth &&
            base.source >= row.seq &&
            now() >= row.approachRef.timestamp && now() - row.approachRef.timestamp <= approachMs))
      }) : []
    const objects = snapshot?.observed_objects
    const localBlocks = destinations && objects?.level === base.level && objects.epoch === base.epoch
      ? blockCues(bot, objects.blocks, base.source, 'nearby') : []
    const farBlocks = destinations && focus && sameBody(focus, base) && equal(focus.origin, p)
      ? focus.blocks : []
    const cues = destination ? [] : [...readNearby(snapshot, base, bot), ...far, ...localBlocks, ...farBlocks]
    let uncertain = false
    const distance = dest => Math.hypot(dest.x + 0.5 - p.x, dest.z + 0.5 - p.z)
    const d0 = destination ? distance(destination) : 0
    const hint=destination ? null : nearestHazardHint(snapshot)
    const ranked = []
    fixedProofs??=new Map()
    for (const direction of directions(base.yaw)) {
      if (direction.control === excluded) continue
      const { control, dx, dz } = direction
      // The proposed controls can take only a local step; reject a direction
      // that cannot get measurably closer to the same fixed site.
      const gain = destination
        ? d0 - Math.hypot(destination.x + 0.5 - p.x - dx, destination.z + 0.5 - p.z - dz) : 0
      if (destination && gain < 0.05) continue
      const lane = readLane(p, map, direction)
      const { best, score } = directionCue(p, direction, cues)
      const seen = destination ?? best
      const observed = seen ? { source: seen.source, kind: seen.kind } : null
      let dest = destination, approachRef = null
      if (!dest && destinations && best && Math.abs(best.y)<=2048 &&
          Math.hypot(best.x - p.x, best.y - p.y, best.z - p.z) <= (best.source === 'look' ? 40 : 16) + 1e-9 &&
          Math.max(Math.abs(best.x), Math.abs(best.z)) <= 29999980) {
        const point = { seq: best.seq, x: Math.floor(best.x), y: Math.floor(best.y), z: Math.floor(best.z),
          source: best.source, kind: best.kind }
        const x = best.kind === 'item' ? best.x : point.x + .5
        const z = best.kind === 'item' ? best.z : point.z + .5
        if (!arrived(p, trackable(bot,best) ? {...point,actual:best}:point) && Math.hypot(x-p.x,z-p.z) -
            Math.hypot(x-p.x-dx,z-p.z-dz) >= 0.05) {
          if (approach && trackable(bot,best)) {
            approachRef = best.source === 'look' ? best.approachRef : subjectObservation(best, now())
            if (approachRef) dest = {
              ...point, subject: Object.freeze({ entity_id: best.id, born_seq: approachRef.birth.bornAt })
            }
          } else dest = point
        }
      }
      if (!destination && dest?.subject) {
        const first=subjectFirst({...base,dx,dz},dest,approachRef)
        if(first.status!=='STEP') { dest=null; approachRef=null }
        else dest={...dest,route_key:first.route_key}
      } else if(!destination&&dest&&typeof pulse?.steer==='function'&&typeof bot.look==='function') {
        if(fixedFirst(base,dest,fixedProofs).status!=='STEP') dest=null
      }
      const choice = { ...base, ...(lane ?? {}), dx, dz,
        walk: { control, observed, ...(dest ? { destination: dest } : {}) }, approachRef, move: null }
      const clearance = lane ? registryAssessment(bot,choice) : 'BLOCKED'
      if (clearance === 'UNKNOWN') uncertain = true
      const direct = clearance === 'CLEAR'
      if (!direct && (typeof pulse?.steer !== 'function' || typeof bot.look !== 'function')) continue
      const already = visits.includes(cellKey(p.offset(dx, 0, dz)))
      const reverse = previous && dx * previous.dx + dz * previous.dz < -0.5
      ranked.push({ choice, direct, rank: destination ? [-gain, controls.indexOf(control)]
        : [Number(!(direct&&outwardDirection(p,direction,hint))), Number(already), Number(!!reverse), -score, controls.indexOf(control)] })
    }
    ranked.sort((a, b) => a.rank.reduce((order, rank, i) => order || rank - b.rank[i], 0))
    let choice = null
    for (const option of ranked) {
      if (option.direct) { choice=option.choice; break }
      const grant=option.choice
      const dest=grant.walk.destination
      const route=dest&&!dest.subject?fixedFirst(grant,dest,fixedProofs):
        initialRoute(grant,map,dest??{frontier:true,seq:grant.source})
      if (route.status==='UNKNOWN'||route.status==='NO_PROGRESS') uncertain=true
      if (route.status!=='STEP') continue
      choice={...grant,...route.envelope,firstLeg:route.leg,
        walk:{...grant.walk,route_only:true}}
      break
    }
    if (destination && !choice) report(destination, uncertain || map.incomplete() ? 'UNKNOWN' : 'BLOCKED')
    observation?.(uncertain || map.incomplete())
    return choice
  }

  function report (dest, result, subject = null, cause = null, nextWalk = null, collection = null) {
    status = Object.freeze({ target: destinationKey(dest), status: result, ...(subject ? {subject} : {}),
      ...(cause && result !== 'ARRIVED' ? {cause} : {}), ...(nextWalk ? {next_walk:nextWalk} : {}),
      ...(collection ? {collection} : {}) })
  }

  // These independent initial-route proofs are only opportunities. The
  // ordinary primary (fixed site, subject, or retreat) remains unchanged.
  // Directional intent evidence describes this bounded physical attempt,
  // not a permit to move. In particular the ordinary walking model does
  // not describe all actual Minecraft movement modes and collision shapes.
  // Keep the stable material key private (hash), scoped, and independent of
  // observation tick or an unrelated entity's movement.
  const intentReasons = new Set(['MODEL_UNSUPPORTED','TERRAIN_UNKNOWN','PLAN_NO_PROGRESS',
    'NO_ROUTE','ENTITY_UNKNOWN','ENTITY_OCCUPIED','SUPPORT','FOOT_CLEARANCE','HEAD_CLEARANCE',
    'STANCE','JUMP_CLEARANCE','JUMP_ALIGNMENT','DESCENT_ALIGNMENT'])
  function directionIntent(base,direction,first,map) {
    // A search failure is not evidence of directional impossibility. The
    // same start or entity intersection can reject every queried heading.
    // Only a positively observed local enclosure proves every immediate
    // ordinary horizontal exit closed. Do not invent a wall from a model
    // refusal, missing support or the planner's bounded search.
    let confirmedEnclosure=false, startStanding=true
    try {
      const from=base.origin.floored()
      startStanding=!!map.standing(from)
      if(first.status==='BLOCKED'&&!first.diagnosticUncertain&&startStanding)
        confirmedEnclosure=[[1,0],[-1,0],[0,1],[0,-1]].every(([dx,dz])=>
          [0,1,2].every(dy=>map.fullCube(from.offset(dx,dy,dz))))
    } catch { startStanding=false }
    const {unsupported,material}=map.diagnosis()
    let reason=first.diagnosticUncertain ?? first.cause
    if(first.status==='BLOCKED'&&!first.diagnosticUncertain) {
      reason=confirmedEnclosure?'FOOT_CLEARANCE':!startStanding?'STANCE':
        intentReasons.has(reason)&&reason!=='NO_ROUTE'?reason:'PLAN_NO_PROGRESS'
    }
    if(!intentReasons.has(reason))reason='TERRAIN_UNKNOWN'
    // A positive endpoint/edge grant is still produced only by the original
    // admission path; these rows must never enter the native grant maps.
    // Whole-query flags qualify a search-level diagnosis, not an exact
    // local obstruction or a positively proved enclosure.
    if (!confirmedEnclosure && (!first.diagnosticUncertain &&
        (!first.cause || ['NO_ROUTE','PLAN_NO_PROGRESS'].includes(first.cause)))) {
      if(map.incomplete())reason='TERRAIN_UNKNOWN'
      else if(unsupported)reason='MODEL_UNSUPPORTED'
    }
    const status=confirmedEnclosure&&reason==='FOOT_CLEARANCE'?'BLOCKED':'UNKNOWN'
    const {x,y,z}=base.origin
    const evidence=createHash('sha256').update(JSON.stringify([
      base.level,base.epoch,base.dimension,base.id,base.spawn,
      [x,y,z].map(v=>Math.round(v*20)),
      [direction.dx,direction.dz].map(v=>Math.round(v*1000)),
      status,reason,material,
    ])).digest('hex')
    return Object.freeze({...direction,status,reason,evidence})
  }

  // A grounded fractionally positioned body (e.g. on a partial block)
  // can have a synchronized observation but not an ordinary walking-model
  // stance. Its intentions are read-only diagnostics, no projected footing.
  function unsupportedStanceIntents(s) {
    if(!s||s.aquatic||!destinations||typeof pulse?.steer!=='function'||
        typeof bot.look!=='function'||!quiet())return []
    const from=s.origin.floored()
    return directions(s.yaw).map(direction=>{
      const map=terrain(bot,p=>columns.has(p),true,true)
      // Observe the occupied column and the first adjacent column(s) of
      // the presented direction. Do not infer safe full-height support.
      const dx=Math.round(direction.dx), dz=Math.round(direction.dz)
      for(const [x,z] of [[0,0],[dx,dz]])for(let dy=-1;dy<=2;dy++)
        map.cell(from.offset(x,dy,z))
      return directionIntent(s,direction,{status:'UNKNOWN',cause:'MODEL_UNSUPPORTED'},map)
    })
  }

  function frontierOffers (snapshot,s,selectedControl=null,onUncertain=null,observed=null) {
    const result = new Map()
    if (!destinations || typeof pulse?.steer !== 'function' ||
        typeof bot.look !== 'function' || !quiet()) return result
    for (const direction of directions(s.yaw)) {
      const {control,dx,dz} = direction
      if (selectedControl && control!==selectedControl) continue
      const dest = {frontier:true,seq:s.source,control}
      // Copy only the body/source scope, not prior offers: otherwise every
      // repeated projection retains a chain of old grant maps.
      const {origin,yaw,source,body,id,uuid,spawn,world,dimension,level,epoch,aquatic,aquaticAnchorY}=s
      const grant = {origin,yaw,source,body,id,uuid,spawn,world,dimension,level,epoch,aquatic,
        ...(aquatic?{aquaticAnchorY:aquaticAnchorY??origin.y}:{}),dx,dz,walk:{control,observed:null},approachRef:null,move:null}
      // Each independent opportunity gets its normal bounded local map;
      // exhausting one direction's read budget cannot erase the others.
      let first
      const map=terrain(bot,p=>columns.has(p),true,!!observed&&!s.aquatic)
      try { first = initialRoute(grant,map,dest) }
      catch { first={status:'UNKNOWN',cause:'TERRAIN_UNKNOWN'} }
      if(first.status!=='STEP'&&observed&&!s.aquatic) {
        // Reuse this direction's original proof reads; no second search.
        const row=directionIntent(s,direction,first,map)
        observed.push(row)
        if(row.status==='UNKNOWN')onUncertain?.(true)
      }
      if (first.status === 'UNKNOWN'||first.status==='NO_PROGRESS') onUncertain?.(true)
      if (first.status !== 'STEP') continue
      result.set(control,{direction,grant,first})
    }
    return result
  }

  // Primary preference must not turn a bounded read failure into a physical
  // no-route claim. Each alternate uses an independent map budget and its
  // own live first-edge proof, exactly as the ordinary candidate projection.
  function freshChoice (snapshot,s,map,onUncertain=null,fixedProofs=null,observed=null) {
    let primary=null
    try { if(!s.aquatic) primary=choose(snapshot,s,map,null,null,onUncertain,fixedProofs) }
    catch { onUncertain?.(true) }
    if (primary) return primary
    const alt=frontierOffers(snapshot,s,null,onUncertain,observed).values().next().value
    if(alt) return {...alt.grant,...alt.first.envelope,
      firstLeg:alt.first.leg,walk:{...alt.grant.walk,route_only:true}}
    // A physically qualified independent target must not disappear merely
    // because its route was not the primary cue or a long frontier.
    const fixed=fixedOffers(snapshot,s,fixedProofs,onUncertain).values().next().value
    const selected=fixed??observedApproaches(snapshot,s,onUncertain).values().next().value
      ??localStepOffers(s,onUncertain,fixedProofs).values().next().value
    if(!selected)return null
    const direction=directions(s.yaw)[0]
    return {...s,...direction,...selected.first.envelope,firstLeg:selected.first.leg,
      ...(selected.ref?{approachRef:selected.ref}:{}),local_steps:!s.aquatic,
      walk:{control:direction.control,route_only:true,observed:{source:selected.dest.source,kind:selected.dest.kind},destination:selected.dest},move:null}

  }

  // Independent current fixed places: the Body exposes location and a
  // bounded viable first route, never a preference for food, home, or day.
  function descentOffers(base,onUncertain=null) {
    const result=new Map()
    if(base.aquatic || !destinations || typeof pulse?.steer!=='function' || typeof bot.look!=='function' || !quiet())return result
    const from=base.origin.floored()
    // The 16-cell scan is an observation bound, not a danger threshold.
    // Only the first supporting surface of each cardinal column may be
    // nominated. Unknown cells or obstructions prevent deeper inference.
    for(const [dx,dz] of [[1,0],[-1,0],[0,1],[0,-1]]) {
      try {
        const map=terrain(bot,q=>columns.has(q),true)
        for(let height=1;height<=16;height++) {
          const to=from.offset(dx,-height,dz)
          const support=map.cell(to.offset(0,-1,0))
          if(support===null || support===undefined) { onUncertain?.(true); break }
          if(support==='air')continue
          if(height>3 && navigationEdge(map,from,to,true)) {
            const dest={seq:base.source,x:to.x,y:to.y,z:to.z,kind:'descent',source:'nearby',drop_height:height}
            const first=initialRoute(base,map,dest)
            if(first.status==='STEP')result.set(destinationKey(dest),{dest:Object.freeze(dest),first})
            if(first.status==='UNKNOWN') onUncertain?.(true)
          }
          if(map.incomplete()) onUncertain?.(true)
          break
        }
      } catch { onUncertain?.(true); continue }
    }
    return result
  }

  // One existing fixed-location MOVE per cardinal exit. The destination is a
  // positively checked standing cell, not a predicted resource or full route.
  // Each edge owns a fresh bounded map and the same swept-body admission proof.
  function localStepOffers(base,onUncertain=null,proofs=null) {
    const out=new Map()
    if(base.aquatic || !destinations || typeof pulse?.steer!=='function' || typeof bot.look!=='function' || !quiet())return out
    const from=base.origin.floored()
    for(const [dx,dz] of [[1,0],[-1,0],[0,1],[0,-1]]) {
      for(const dy of [0,1,-1,-2,-3]) {
        const to=from.offset(dx,dy,dz)
        const dest={seq:base.source,x:to.x,y:to.y,z:to.z,source:'nearby',kind:'step'}
        const first=fixedFirst(base,dest,proofs)
        if(first.status==='STEP') {out.set(destinationKey(dest),{dest:Object.freeze(dest),first});break}
        if(first.status==='UNKNOWN'||first.status==='NO_PROGRESS')onUncertain?.(true)
      }
    }
    return out
  }

  function fixedOffers(snapshot, base, proofs=null, onUncertain=null) {
    const out = new Map()
    if (!destinations || typeof pulse?.steer !== 'function' || typeof bot.look !== 'function' || !quiet()) return out
    const p=base.origin
    const objects=snapshot.observed_objects
    const local=objects?.level===base.level && objects.epoch===base.epoch
      ? blockCues(bot, objects.blocks,base.source,'nearby') : []
    const far=focus && sameBody(focus,base) && equal(focus.origin,p) ? focus.blocks : []
    const h=home()
    const cues=[...local,...far,...(h ? [{...h,kind:'home',source:'nearby'}]:[])]
    // Deterministic geometry ordering with a separate bounded home slot;
    // no useful/food/material ordering, and all independently rechecked.
    const unique=new Map()
    for(const cue of cues) {
      if (!position(cue) || Math.abs(cue.y)>2048 ||
          Math.hypot(cue.x-p.x,cue.y-p.y,cue.z-p.z)>(cue.source==='look'?40:16) ||
          Math.max(Math.abs(cue.x),Math.abs(cue.z))>29999980) continue
      const dest={seq:base.source,x:Math.floor(cue.x),y:Math.floor(cue.y),z:Math.floor(cue.z),
        source:cue.source,kind:cue.kind}
      if (!arrived(p,dest)) unique.set(destinationKey(dest),dest)
    }
    const ordered=[...unique.values()].sort((a,b)=>
      Math.hypot(a.x-p.x,a.z-p.z)-Math.hypot(b.x-p.x,b.z-p.z)||a.x-b.x||a.y-b.y||a.z-b.z)
    const drops=descentOffers(base,onUncertain)
    const steps=base.local_steps ? localStepOffers(base,onUncertain,proofs) : new Map()
    // The input observations are already bounded (nearby and LOOK).
    // Count a slot only after its own current physical route proof.
    const ordinaryLimit=Math.max(0,7-steps.size-drops.size)
    let qualified=0
    for(const dest of ordered) {
      if(dest.kind!=='home'&&qualified>=ordinaryLimit) continue
      const first=fixedFirst(base,dest,proofs)
      if(first.status==='STEP') {
        out.set(destinationKey(dest),{dest:Object.freeze(dest),first})
        if(dest.kind!=='home') qualified++
      } else if(first.status==='UNKNOWN'||first.status==='NO_PROGRESS')onUncertain?.(true)
    }
    for(const [key,drop] of drops)out.set(key,drop)
    // A true observed fixed target retains its identity on same-cell collision.
    // Keep the wire bound, reserving the existing home slot.
    for(const [key,step] of steps)if(!out.has(key)&&out.size<8)out.set(key,step)
    return out
  }

  function projection (s) {
    return Object.freeze({
      source_seq: s.source, dx: s.dx, dz: s.dz, issued: s.move !== null,
      walk: Object.freeze({ control: s.walk.control,
        observed: s.walk.observed && Object.freeze({ ...s.walk.observed }),
        ...(s.walk.route_only ? {route_only:true} : {}),
        ...(s.walk.destination ? { destination: Object.freeze({ ...s.walk.destination }) } : {}),
        // Candidate observations are live, not part of a consumed direct
        // step. While an operation owns the witness, unrelated moving
        // subjects must not publish stale cells as new unselected offers.
        ...(!s.move && s.frontiers instanceof Map ? {frontiers:Object.freeze([...s.frontiers.values()].map(row=>Object.freeze({...row.direction})))}: {}),
        ...(!s.move && s.fixed?.size ? {fixed_destinations:Object.freeze([...s.fixed.values()].map(a=>a.dest))}: {}),
        ...(!s.move && s.approaches?.size ? {approaches:Object.freeze([...s.approaches.values()].map(a=>a.dest))}: {}) })
    })
  }

  function checked (snapshot, seq, fast = false) {
    const s = stance(snapshot, seq)
    const map = terrain(bot, p => columns.has(p), true)
    if (!s || (site && (!sameBody(site, s)||site.aquatic!==s.aquatic))) {
      if (site || retired) invalidate()
      if (closed || !s || fast) {
        if (!fast) {
          // The observation-side pose check does not confer a walking grant.
          // Only a present synchronized grounded pose unsupported by the
          // ordinary height model can disclose directions here.
          const observed=!closed&&!retired&&!site&&!s&&
              !Number.isSafeInteger(bot.entity?.position?.y) ? stance(snapshot,seq,true) : null
          const intents=unsupportedStanceIntents(observed)
          qualify(seq, closed ? 'CLOSED' : intents.length?'ROUTE_UNKNOWN':'STANCE_UNCONFIRMED',intents)
        }
        return null
      }
    } else if (site && !unchanged(site, map) &&
        !(site.approachRef && !site.move && typeof pulse?.steer === 'function' && typeof bot.look === 'function')) {
      invalidate(true)
      if (retired || fast) {
        if (!fast) qualify(seq, 'RETIRED')
        return null
      }
    }
    if (retired) { if (!fast) qualify(seq,'RETIRED'); return null }
    if (site?.move) {
      if (!movingWithin(site)) { invalidate(); if (!fast) qualify(seq,'OWNED_MOVE_INVALID'); return null }
      if (!fast) qualify(seq,'OWNED_MOVE')
      return site
    }
    let renewed = false
    if (site && !subjectCurrent(site, seq, snapshot)) {
      // This is an unowned proposal. Withdraw it without retiring the body;
      // requalify ordinary directions from the current independent map.
      invalidate()
      if (fast) return null
      renewed = true
    }
    if (fast) {
      if (!site || !quiet() || !currentOrigin(site,s.origin)) return null
      if (site.walk.destination?.subject) {
        const first=subjectFirst(site,site.walk.destination,site.approachRef)
        if(first.status!=='STEP'||first.route_key!==site.walk.destination.route_key) return null
      }
      return site
    }
    if (!quiet()) { if(site) invalidate(); qualify(seq,'QUIET_UNCONFIRMED'); return null }
    const fixedProofs=new Map()
    const pinnedFirst=site?.walk.destination?.subject && equal(site.origin,s.origin)
      ? subjectFirst(site,site.walk.destination,site.approachRef) : null
    const pinnedFixed=site?.walk.destination&&!site.walk.destination.subject&&equal(site.origin,s.origin)&&
      typeof pulse?.steer==='function'&&typeof bot.look==='function'
      ? fixedFirst(s,site.walk.destination,fixedProofs):null
    const pin = site && equal(site.origin,s.origin) && site.walk.destination &&
      (site.walk.destination.subject ? pinnedFirst?.status==='STEP' &&
        pinnedFirst.route_key===site.walk.destination.route_key : !pinnedFixed||pinnedFixed.status==='STEP')
    // Never mutate the material primary route witness at a retained source.
    // A changed first edge is rebuilt from the current observation, with a
    // new source; a lost subject cannot veto unrelated current directions.
    let uncertain=false
    const intents=[]
    let next
    if(pin && site.walk.destination.kind!=='home') next=site
    else if(pinnedFirst?.status==='STEP' && site?.walk.destination?.subject) {
      const {dx,dz}=site, control=site.walk.control
      const lane=readLane(s.origin,map,{dx,dz})
      const direct=lane && registryAssessment(bot,{...s,...lane,dx,dz})==='CLEAR'
      next={...s,...(direct?lane:pinnedFirst.envelope),dx,dz,
        ...(direct?{}:{firstLeg:pinnedFirst.leg}),approachRef:site.approachRef,move:null,
        walk:{control,observed:site.walk.observed,...(direct?{}:{route_only:true}),
          destination:{...site.walk.destination,route_key:pinnedFirst.route_key}}}
    } else next=freshChoice(snapshot,s,map,value=>{uncertain ||= value},fixedProofs,intents)
    if (!site || !next || !currentOrigin(site,s.origin) ||
        site.dx !== next.dx || site.dz !== next.dz || !sameWalk(site.walk,next.walk) ||
        (site.walk.route_only && !sameLeg(site.firstLeg,next.firstLeg))) {
      renewed ||= !!site
      site = next
    }
    if(site) {
      if(site.aquatic)site.origin=s.origin  // current qualified pose, unchanged horizontal authority
      site.approaches=site.aquatic?new Map():observedApproaches(snapshot,s)
      // A confirmed lane doesn't make a different unconfirmed heading
      // impossible or remove its intention. Reuse the four ordinary
      // frontier probes, collecting only those without an independent grant.
      const unconfirmed=[]
      site.frontiers=destinations && typeof pulse?.steer==='function' &&
        typeof bot.look==='function' ? frontierOffers(snapshot,site,null,null,unconfirmed) : undefined
      if(!site.aquatic && !site.frontiers?.size)site.local_steps=true
      site.fixed=site.aquatic?new Map():fixedOffers(snapshot,site,fixedProofs)
      qualify(seq,renewed?'REQUALIFIED':'CANDIDATE',unconfirmed)
    } else {
      // Positive no-route is narrower than absent footing: do not report
      // physical closure for unsupported providers, an unproven map, or
      // any independently feasible fixed/subject opportunity.
      const adaptive=destinations&&typeof pulse?.steer==='function'&&typeof bot.look==='function'
      const other=adaptive&&!s.aquatic&&(observedApproaches(snapshot,s).size||fixedOffers(snapshot,s,fixedProofs).size)
      qualify(seq,!adaptive||uncertain||other?'ROUTE_UNKNOWN':'NO_LANE',intents)
    }
    return site
  }

  // A correlated direct read is an independent, unowned one-step
  // qualification. It never inherits the ordinary exploration primary,
  // an adaptive route, or an earlier body's permission.
  function directedStep(snapshot, seq, request, direction) {
    if (closed || drive || retired || site?.move || pulse?.active()) {
      directRefusal={seq,request,reason:'BODY_UNAVAILABLE'}
      return null
    }
    site = null
    const base = reflexBody(snapshot, seq)
    if (!base) {directRefusal={seq,request,reason:'BODY_UNAVAILABLE'};return null}
    const ranked = directions(base.yaw).map(d => ({
      ...d, alignment: d.dx * direction[0] + d.dz * direction[1]
    })).filter(d => d.alignment >= -1e-8).sort((a,b) => b.alignment - a.alignment)
    const refusalReasons=new Set()
    for (const d of ranked) {
      const next={...base,cells:[],dx:d.dx,dz:d.dz,walk:{control:d.control,observed:null},
        move:null,directRead:request,proposedAt:now()}
      const reason=reflexUnsafe(next)
      if(reason){refusalReasons.add(reason);continue}
      site=next
      return site
    }
    directRefusal={seq,request,reason:refusalReasons.size===1?[...refusalReasons][0]:'MIXED_BLOCKED'}
    return null
  }

  function freshReflexProposal(s) {
    const age=now()-s.proposedAt
    return age>=0&&age<=REFLEX_PROPOSAL_MS
  }

  function captureReflex(input,request) {
    if(!input||site?.directRead!==request||site.move||site.source!==input.source_seq||
        site.walk.control!==input.control||site.dx!==input.dx||site.dz!==input.dz)return null
    const {body,id,uuid,spawn,world,dimension,level,epoch,directRead,source}=site
    return Object.freeze({body,id,uuid,spawn,world,dimension,level,epoch,directRead,source})
  }

  function reflexInput(seq,request) {
    return site?.directRead===request && site.source===seq && !site.move && freshReflexProposal(site) ?
      Object.freeze({source_seq:site.source,control:site.walk.control,dx:site.dx,dz:site.dz}) : null
  }

  function project (snapshot, seq, request, settled, destinationId = undefined, released = false,
    retreatDirection = undefined, directReleased = false) {
    status = null
    if (!Number.isSafeInteger(seq) || seq <= last) return null
    last = seq
    directRefusal=null
    qualify(seq,drive?'OWNED_MOVE':closed?'CLOSED':'NOT_ORDINARY')
    if (retreatDirection !== undefined) {
      if(settled!==undefined || typeof request!=='string' || !request.endsWith(':before') ||
          !Array.isArray(retreatDirection) || retreatDirection.length!==2 ||
          !retreatDirection.every(Number.isFinite) || Math.abs(Math.hypot(...retreatDirection)-1)>1e-8)
        return null
      try {directedStep(snapshot,seq,request,retreatDirection)}
      catch {directRefusal={seq,request,reason:'BODY_UNAVAILABLE'}}
      return null
    }
    // The input receipt is completed by the independently proved STOP
    // read, not by a route/stance/arrival or an ordinary :next witness.
    const direct=site??retired
    if(direct?.directRead && settled===undefined &&
        request===direct.directRead.slice(0,-7)+':after:0' &&
        (!direct.move || direct.move.stopped) && releasedScope(direct,snapshot,directReleased)){
      site=retired=focus=null
      closed=false
      return null
    }
    if (drive) {
      const grant = drive.grant
      if (grant.move.stopped && settled === grant.source && destinationId === destinationKey(drive.destination) &&
          request === grant.move.id + ':next' && !pulse?.active()) {
        const final = drive.destination
        const releasedBody=releasedScope(grant,snapshot,released)
        let result = drive.reason ?? 'INTERRUPTED'
        let subject = null, nextWalk = null, cause = drive.cause
        try {
          const s = !closed && stance(snapshot, seq)
          const p = s?.origin
          const checked = drive.path ? { ...grant, yaw: drive.path.yaw } : grant
          if (s && sameBody(checked, s) && position(p) && (drive.path || p.y === grant.origin.y) && quiet()) {
            remember(grant.origin)
            remember(p)
            previous = { dx: grant.dx, dz: grant.dz }
            if (result === 'ARRIVED') {
              const map = terrain(bot, cell => columns.has(cell), true)
              const water = s.aquatic ? waterLane(bot,columns,p,{dx:0,dz:0},0) : null
              const lane = s.aquatic ? water.status==='CLEAR'?water.envelope:null : drive.path ? adaptiveLane(p,map,{dx:0,dz:0},0,bot.entity.velocity) : readLane(p,map,grant,0)
              if (final.kind === 'home' && !equal(home(), final)) {
                // Arriving at the coordinates is not proof of a currently
                // usable home. A late bed loss or read gap never confers it.
                result = 'UNKNOWN'; cause = 'TARGET_LOST'
              } else if (drive.path && final.subject) {
                subject = latestTrackProof(snapshot,drive,p)
                if (!subject) result = navigationTarget(drive) ? 'UNKNOWN' : 'TARGET_LOST'
              } else if (!driveArrived(p, final, grant)) { result = 'UNKNOWN'; cause = 'STANCE' }
              if (!lane || !registryClear(bot, { ...lane, origin: p })) result = 'UNKNOWN'
            }
          } else if (drive.path) {
            // An adaptive drive may have stopped in the air. A separately
            // proven controls-off release permits only UNKNOWN retirement,
            // never arrival or a co-published new grant. Without that proof
            // preserve the former HOLD/closed boundary.
            if (!releasedBody) { closed = true; return null }
            // Keep the observed stop cause; losing the subsequent stance is
            // not evidence for a different failure or a physical closure.
            result='UNKNOWN'; cause=cause ?? 'STANCE'
          } else if (result === 'ARRIVED') result = 'UNKNOWN'
        } catch {
          if (drive.path && !releasedBody) { closed = true; return null }
          result = 'UNKNOWN'; cause=cause ?? 'STANCE'
        }
        if (drive.path) {
          // One diagnostic preview of the newly settled stance. No new
          // authority is co-published with the terminal. The next independent
          // observation performs admission from scratch.
          try {
            const s = stance(snapshot,seq)
            const map = terrain(bot,p => columns.has(p),true)
            focus = null
            let uncertain = false
            const ready=s && quiet()
            nextWalk = ready && freshChoice(snapshot,s,map,value => { uncertain ||= value },null,[]) ? 'CANDIDATE' :
              ready && !uncertain ? 'NO_LANE' : 'UNKNOWN'
          } catch { nextWalk = 'UNKNOWN' }
        }
        report(final, result, result === 'ARRIVED' ? subject : null,
          drive.path ? cause ?? causes[result] : null,nextWalk,releasedBody ? drive.collection : null)
        drive = site = retired = focus = null
        if(releasedBody)closed=false
      }
      return null
    }
    if (closed) {
      const old=retired
      if(old?.move?.stopped && !old.move.nextRead && settled===old.source &&
          request===old.move.id+':next' &&
          (destinationId===undefined || destinationId===destinationKey(old.walk.destination)) &&
          releasedScope(old,snapshot,released)) {
        if(destinationId!==undefined)report(old.walk.destination,'UNKNOWN')
        site=retired=focus=null
        closed=false
      }
      return null
    }
    try {
      const view = snapshot?.look_focus
      const sample = view?.sample
      if (sample && typeof sample.witness === 'string' && sample.witness.endsWith(':before') &&
          Array.isArray(sample.entities) && request === sample.witness.slice(0, -7) + ':after:0') {
        const s = stance(snapshot, seq)
        focus = s && view.level === s.level && view.epoch === s.epoch && Number.isFinite(view.yaw) &&
          Math.abs(Math.sin(s.yaw - view.yaw)) < 1e-9 && Math.cos(s.yaw - view.yaw) > 0
          ? { ...s, cues: sample.entities.filter(e => trackable(bot,e) && position(e))
            .map(e => ({ ...e, source: 'look', seq }))
            .map(cue => approach && trackable(bot,cue)
              ? { ...cue, approachRef: subjectObservation(cue, now()) } : cue),
            blocks: blockCues(bot, [...(Array.isArray(sample.terrain) ? sample.terrain : []), sample.front_surface],
              seq, 'look') } : null
      }
      if (settled === undefined) {
        if (site?.directRead && !site.move) {
          if(request===undefined&&reflexScope(site)&&freshReflexProposal(site))return null
          site=null
        }
        if(site?.directRead&&site.move)return null
        const result = checked(snapshot, seq)
        return result ? projection(result) : null
      }
      // A correlated STOP release can follow an uncertain rejected START
      // that never admitted a drive. In that case the retained site is
      // only an unowned proposal, not the old writer. Withdraw it at the
      // exact linked release read so a later ordinary observation can
      // publish a fresh source; never certify motion or co-publish a grant.
      if (site && !site.move && !retired && Number.isSafeInteger(settled) && settled > 0 &&
          settled <= site.source && typeof request === 'string' && request.endsWith(':next') &&
          (!site.directRead||request===site.directRead.slice(0,-7)+':next'&&settled===site.source) &&
          releasedScope(site,snapshot,released)) {
        site = null
        return null
      }
      const old = site ?? retired
      if (!old?.move?.stopped || old.move.nextRead || settled !== old.source ||
          request !== old.move.id + ':next' || pulse?.active()) return null
      // A legacy inspection can consume this same safe step as step:<seq>.
      // It settles once without pinning the suggested place. Only an explicit
      // matching destination may continue the same route.
      const destination = destinationId === undefined ? null : old.walk.destination
      if (destinationId !== undefined && destinationId !== destinationKey(destination)) return null
      if(old.directRead&&!releasedScope(old,snapshot,released))return null
      old.move.nextRead = true
      const wasCurrent = retired === null
      // A confirmed stopped short grant is spent even if no fresh lane is
      // available on this exact read. Do not wedge ordinary later observations.
      if (!destination) site = retired = null
      if(old.directRead)return null
      const s = stance(snapshot, seq)
      if (!s || !sameBody(old, s) || !movingWithin(old) || !quiet()) {
        if (destination) {
          report(destination, s ? 'INTERRUPTED' : 'UNKNOWN')
          site = retired = focus = null
        }
        return null
      }
      const map = terrain(bot, p => columns.has(p), true)
      const validOld = wasCurrent && unchanged(old, map)
      const p = s.origin
      if (destination && !validOld) {
        report(destination, 'INTERRUPTED')
        site = retired = focus = null
        return null
      }
      if (destination && arrived(p, destination)) {
        report(destination, 'ARRIVED')
        site = retired = focus = null
        return null
      }
      if (validOld && (p.x - old.origin.x) * old.dx + (p.z - old.origin.z) * old.dz < 0.3) {
        if (destination) {
          report(destination, 'BLOCKED')
          site = retired = focus = null
        }
        return null
      }
      remember(old.origin)
      remember(p)
      previous = { dx: old.dx, dz: old.dz }
      // A revoked lane may not auto-retry in the same direction, even if
      // the intruding entity has already left. Only a different safe route
      // through this exact linked read admits a new ordinary decision.
      const result = choose(snapshot, s, map, validOld ? null : old.walk.control, destination)
      if (!result) {
        if (destination) site = retired = focus = null
        return null
      }
      retired = null
      site = result
      return projection(result)
    } catch {
      invalidate()
      return null
    }
  }

  // Keep only the identity/pose of the direct lane in the exact :before
  // witness, never the cached clearance or an independently usable grant.
  // A later native event can withdraw site before the WAL-backed START.
  function captureMove (footing) {
    if (!site || site.directRead || site.move || !footing || footing.issued ||
        footing.source_seq !== site.source || footing.dx !== site.dx || footing.dz !== site.dz ||
        !sameWalk(footing.walk, site.walk)) return null
    const {source,origin,yaw,body,id,uuid,spawn,world,dimension,level,epoch,dx,dz,aquatic} = site
    return Object.freeze({source,origin:origin.offset(0,0,0),yaw,body,id,uuid,spawn,world,dimension,level,epoch,dx,dz,aquatic})
  }

  function captureDirect (footing) {
    return !site || site.aquatic || site.walk.route_only ? null : captureMove(footing)
  }

  // Reaffirm the original direct intention, at its exact WAL origin, using
  // an independent current physical proof. No replacement direction, new
  // destination, old swept map, or speculative movement after displacement.
  function reaffirmDirect (snapshot, witness, command) {
    const prior = witness.directBefore, footing = witness.footing
    if (command.destination !== undefined || !prior || !footing.walk || footing.walk.route_only ||
        prior.source !== footing.source_seq || prior.dx !== footing.dx || prior.dz !== footing.dz ||
        command.control !== footing.walk.control) return {reason:'SITE_WITHDRAWN'}
    const s = stance(snapshot,last)
    if (!s || s.aquatic || !sameBody(prior,s) || !equal(prior.origin,s.origin) || !quiet())
      return {reason:'DIRECT_STANCE_CHANGED'}
    const direction = directions(s.yaw).find(row=>row.control===command.control)
    if (!direction || direction.dx!==prior.dx || direction.dz!==prior.dz)
      return {reason:'DIRECT_DIRECTION_CHANGED'}
    const lane = readLane(s.origin,terrain(bot,p=>columns.has(p),true),direction)
    if (!lane || !registryClear(bot,{...s,...lane})) return {reason:'DIRECT_CLEARANCE_CHANGED'}
    // Offer lists and old subject approach authority are not movement
    // permissions for this direct command. Preserve only the issued primary
    // projection's identity/metadata for exactly correlated STOP/readback.
    return {grant:{...s,...lane,source:prior.source,dx:direction.dx,dz:direction.dz,
      walk:{control:footing.walk.control,observed:footing.walk.observed,
        ...(footing.walk.destination ? {destination:footing.walk.destination} : {})},
      move:null}}
  }

  let admissionFailure = null
  function admit (snapshot, witness, command) {
    admissionFailure = null
    const reject = code => { admissionFailure = code; return false }
    try {
      const multi = controls.includes(command.control) && typeof command.destination==='string' &&
        command.destination===frontierKey(command.step_seq,command.control)
      if (closed || drive || retired || site?.move || pulse?.active()) return reject("BODY_OR_OWNER_UNAVAILABLE")
      if(witness?.reflexInput || site?.directRead) {
        const r=witness?.reflexInput
        if(!r||!site?.directRead||witness.id!==site.directRead||command.witness!==witness.id||
            command.action_id!==witness.id.slice(0,-7)+':start'||command.step_seq!==site.source||
            r.source_seq!==site.source||command.control!==r.control||r.control!==site.walk.control||
            r.dx!==site.dx||r.dz!==site.dz||command.destination!==undefined||
            command.pulse_ms!==200||command.state!==true||command.remaining!==1)
          return reject('WITNESS_MISMATCH')
        if(!freshReflexProposal(site))return reject('DIRECT_INPUT_EXPIRED')
        const current=reflexBody(snapshot,last)
        if(!current||!sameBody(site,current)||reflexUnsafe(site))return reject('DIRECT_INPUT_UNAVAILABLE')
        site.origin=current.origin
        site.move={id:witness.id.slice(0,-7),stopped:false}
        return true
      }
      if (!witness?.footing || witness.footing.issued || witness.id !== command.witness ||
          !witness.id.endsWith(':before') || command.action_id !== witness.id.slice(0, -7) + ':start' ||
          command.step_seq !== witness.footing.source_seq) return reject("WITNESS_MISMATCH")
      if (command.pulse_ms !== 200 || command.state !== true || !Number.isFinite(command.remaining) ||
          Math.abs(command.remaining - 1) > 1e-8) return reject("DIRECT_COMMAND_MISMATCH")
      let reaffirmed = false
      if (!site) {
        const result = reaffirmDirect(snapshot,witness,command)
        if (!result.grant) return reject(result.reason)
        site = result.grant
        reaffirmed = true
      }
      if (command.step_seq !== site.source) return reject("SITE_SOURCE_CHANGED")
      if (!multi && command.control !== site.walk.control) return reject("SITE_CONTROL_CHANGED")
      // An explicitly selected independent route is not vetoed by stale
      // geometry or a disappeared subject on the unrelated primary. Actor,
      // origin, quiet stance and the exact prior offered route remain mandatory;
      // its own current physical route is rechecked below.
      const fixed=site.fixed?.get(command.destination)
      const selected=typeof command.destination==='string' && command.destination.startsWith('subject:')
        ? site.approaches?.get(command.destination) : null
      const independent=multi || fixed!==undefined || selected!=null
      const body = independent ? stance(snapshot,last) : null
      if ((independent ? !body || !sameBody(site,body) || !currentOrigin(site,body.origin) || !quiet()
        : !reaffirmed && !checked(snapshot,last,true)) || site.dx !== witness.footing.dx ||
          site.dz !== witness.footing.dz || !sameWalk(site.walk, witness.footing.walk)) return reject("CURRENT_STANCE_OR_PRIMARY_CHANGED")
      let selectedGrant=site, selectedFirst=null
      let dest = command.destination === frontierKey(site.source)
        ? { frontier: true, seq: site.source } : site.walk.destination
      if (multi) {
        const offered = witness.footing.walk.frontiers?.find(d=>d.control===command.control)
        const prior = site.frontiers?.get(command.control)
        const current = frontierOffers(snapshot,site.aquatic?{...site,origin:body.origin}:site,command.control).get(command.control)
        if (!offered || !prior || !current ||
            offered.dx!==current.direction.dx || offered.dz!==current.direction.dz ||
            prior.direction.dx!==current.direction.dx || prior.direction.dz!==current.direction.dz) return reject("FRONTIER_NO_CURRENT_MATCH")
        dest={frontier:true,seq:site.source,control:command.control}
        selectedGrant=current.grant
        selectedFirst=current.first
      } else if (fixed) {
        const offered=witness.footing.walk.fixed_destinations?.find(d=>destinationKey(d)===command.destination)
        const current=fixedOffers(snapshot,site).get(command.destination)
        if (!offered || !current || offered.kind!==current.dest.kind || offered.source!==current.dest.source ||
            fixed.dest.kind!==current.dest.kind || fixed.dest.source!==current.dest.source || offered.drop_height!==current.dest.drop_height || fixed.dest.drop_height!==current.dest.drop_height) return reject("FIXED_NO_CURRENT_MATCH")
        dest=current.dest
        selectedFirst=current.first
      } else if (selected) {
        const offered=witness.footing.walk.approaches?.find(d=>subjectKey(d)===command.destination)
        if (!offered || offered.kind!==selected.dest.kind) return reject('SUBJECT_NOT_WITNESSED')
        const current=currentSubject(snapshot,{...body,source:last},selected)
        if (!current.dest) return reject(current.reason)
        // A new coherent coordinate is not enough on its own: explicitly
        // prove the current first edge before granting this exact subject.
        const first=subjectFirst({...site,origin:body.origin},current.dest,current.ref)
        if(first.status!=='STEP') return reject(first.status==='BLOCKED'?'ROUTE_BLOCKED':first.status==='UNKNOWN'?'ROUTE_UNKNOWN':'ROUTE_UNCONFIRMED')
        dest={...current.dest,route_key:first.route_key,identity:true}
        selectedGrant={...site,origin:body.origin,approachRef:current.ref}
        selectedFirst=first
      } else if (typeof command.destination==='string' && command.destination.startsWith('subject:')) return reject('SUBJECT_NOT_OFFERED')
      if (dest?.kind==='descent' && (!fixed || command.destination!==destinationKey(dest)))return reject('FIXED_NO_CURRENT_MATCH')
      if (dest?.kind === 'home' && !equal(home(),dest)) return reject('HOME_UNCONFIRMED')
      const adaptive = typeof pulse?.steer === 'function' && typeof bot.look === 'function'
      // An adaptive destination may re-plan a stale first leg, but a direct
      // one-step command still has only its original checked physical lane.
      if (command.destination === undefined && !unchanged(site, terrain(bot,p=>columns.has(p),true))) return reject("DIRECT_CLEARANCE_CHANGED")
      if (site.walk.route_only && (command.destination === undefined || !adaptive ||
          (!fixed && !selected && !multi && command.destination !== destinationKey(site.walk.destination ?? {frontier:true,seq:site.source})))) return reject("ROUTE_ONLY_TARGET_MISMATCH")
      if (command.destination !== undefined &&
          (!pulse || !dest || ((dest.frontier || dest.subject) && !adaptive) ||
            driveArrived(site.origin, dest.subject ? {...dest,actual:selectedGrant.approachRef?.entity?.position}:dest, site) || command.destination !== destinationKey(dest))) return reject("DESTINATION_OR_ALREADY_REACHED")
      let first=null
      if(site.aquatic&&!multi) selectedGrant={...site,origin:bot.entity.position.offset(0,0,0)}
      if (command.destination!==undefined && adaptive) {
        first=selectedFirst ?? initialRoute(selectedGrant,terrain(bot,p=>columns.has(p),true),dest)
        if (first.status!=='STEP') return reject(first.status==='BLOCKED'?'ROUTE_BLOCKED':first.status==='UNKNOWN'?'ROUTE_UNKNOWN':'ROUTE_UNCONFIRMED')
        if (site.walk.route_only && !fixed && !selected && !multi && !site.approachRef && !sameLeg(site.firstLeg,first.leg)) return reject('FIRST_LEG_CHANGED')
      }
      if(multi || site.aquatic) site=selectedGrant
      if(selected) site.approachRef=selectedGrant.approachRef
      site.move = { id: witness.id.slice(0, -7), stopped: false }
      if (command.destination !== undefined) {
        const { x, z } = site.origin
        const started = now()
        drive = { grant: site, destination: dest, started, progressed: started,
          best: dest.frontier ? FRONTIER_DISTANCE : Math.hypot(dest.x + 0.5 - x, dest.z + 0.5 - z), reason: null,
          path: adaptive
            ? { yaw: site.yaw, health: bot.health, leg: first.leg, progressed: started, aquatic: !!site.aquatic,
              lastPosition:site.origin, protected:{...first.envelope,cells:first.envelope.cells.map(r=>r.cell)},
              previousGoal:null,visits:new Set() } : null }
      }
      return true
    } catch {
      invalidate()
      return reject("NATIVE_CHECK_UNKNOWN")
    }
  }

  function noteStop (command) {
    const old = drive?.grant ?? site ?? retired
    if (old?.move && !pulse?.active() && command.action_id === old.move.id + ':stop' &&
        command.witness === old.move.id + ':before') {
      old.move.stopped = true
      if (drive) stopDrive('INTERRUPTED')
    }
  }

  // A certified no-effect refusal must not leave an unissued projection
  // pinned forever. Never retire a different or already-owned physical body.
  function retireUnissued(witness,command) {
    if(witness?.reflexInput){
      const r=witness.reflexInput,prior=witness.reflexBefore
      if(closed||drive||retired||pulse?.active()||site?.move||!prior||
          command.witness!==witness.id||prior.directRead!==witness.id||
          command.action_id!==witness.id.slice(0,-7)+':start'||command.step_seq!==r.source_seq||
          r.source_seq!==prior.source||prior.body!==bot.entity||prior.id!==bot.entity?.id||
          prior.uuid!==bot.entity?.uuid||bot.entities?.[prior.id]!==bot.entity||
          prior.world!==bot.world||prior.dimension!==bot.game?.dimension||
          prior.level!==currentScope()||prior.epoch!==columns.epoch()||
          !controlsReleased(bot,pulse))return false
      // A newer unowned observation is not the old writer. Never clear it.
      if(site?.directRead===witness.id&&site.source===r.source_seq)site=null
      return true
    }
    const footing=witness?.footing
    if(closed || drive || retired || pulse?.active() || site?.move ||
        !footing || footing.issued!==false || witness.id!==command.witness ||
        command.action_id!==witness.id.slice(0,-7)+':start' ||
        footing.source_seq!==command.step_seq) return false
    const prior = witness.moveBefore ?? witness.directBefore
    // Absence of a site isn't proof that an old body/world was released.
    // Production :before captures this identity even for route-only offers.
    if(prior && (prior.source!==footing.source_seq || prior.body!==bot.entity ||
        prior.id!==bot.entity.id || prior.uuid!==bot.entity.uuid ||
        bot.entities?.[prior.id]!==bot.entity || prior.world!==bot.world ||
        prior.dimension!==bot.game?.dimension || prior.level!==currentScope() ||
        prior.epoch!==columns.epoch())) return false
    if(site && (site.source!==command.step_seq || site.dx!==footing.dx || site.dz!==footing.dz ||
          !sameWalk(site.walk,footing.walk))) {
      // A proven unissued START can lose its original offer to a newer
      // unowned projection during the WAL wait. The exact old command is
      // refused; this does not certify another body's or writer's release.
      const walk = footing.walk
      if(!prior || prior.source!==footing.source_seq || prior.dx!==footing.dx ||
          prior.dz!==footing.dz || !walk || site.source<=prior.source ||
          !sameBody(prior,site) || !scoped(site, {aquatic:!!site.aquatic}) ||
          !currentOrigin(site,bot.entity.position) || !quiet()) return false
      const dest = command.destination
      const independent = typeof dest==='string' && dest===frontierKey(prior.source,command.control) &&
        walk.frontiers?.some(d=>d.control===command.control)
      const primary = command.control===walk.control && (dest===undefined ? !walk.route_only :
        dest===frontierKey(prior.source) ||
        [walk.destination,...(walk.fixed_destinations??[]),...(walk.approaches??[])]
          .some(d=>d && (d.subject ? subjectKey(d) : destinationKey(d))===dest))
      if(!independent && !primary) return false
      // Withdraw only this same-body unowned projection. The ordinary
      // next observation must independently generate a genuinely new source;
      // keep neither the old token nor another writer's authority.
    }
    site=null
    return true
  }

  return { project, admit, close, rearm, noteStop, noteCollection, driveStatus, retireUnissued, captureDirect, captureMove, captureReflex, reflexInput, reflexRefusal: (seq,request) => directRefusal?.seq===seq&&directRefusal.request===request?directRefusal.reason:null, qualification: () => qualification, admissionFailure: () => admissionFailure, destinationStatus: () => status }
}
