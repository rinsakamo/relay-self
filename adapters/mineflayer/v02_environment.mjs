import { digQualification } from './v02_gather.mjs'
import { seedPlants } from './materials_profile.mjs'
import { isBenignSmallFlower } from './v02_flora.mjs'
import { terrainDiggable, terrainWall } from './v02_terrain_wall.mjs'

// C3 sensory projection only. Each ray stops at its first non-air cell or unknown.
const RANGE = 5
const MAX_CELLS = 13
const MAX_FEATURES = 3
const SPREAD = Math.PI / 8
export const SIGHT_DROP = Math.PI / 9
const BOX = [[0, 0, 0, 1, 1, 1]]
// Conservative interior of confirmed source water, not a rendered-fluid model.
const SOURCE_WATER_BOX = [[0.25, 0, 0.25, 0.75, 0.5, 0.75]]
const FLOWER_BOX = [[0.25, 0, 0.25, 0.75, 0.55, 0.75]]
const AIR = new Set(['air', 'cave_air', 'void_air'])
const emptyBlock = block => block != null && (block.name === 'air' || block.name === 'cave_air') &&
  block.shapes?.length === 0
const sameCell = (a, b) => a != null && b != null && a.x === b.x && a.y === b.y && a.z === b.z

function hitWithinRange (ray, shapes, p) {
  const hit = ray.intersect(shapes, p)
  if (!hit) return null
  const delta = hit.pos.minus(ray.pos)
  const distance = delta.norm()
  return delta.dot(ray.dir) >= 0 && distance <= RANGE + 1e-9 ? { ...hit, distance } : null
}

function sample (eye, direction, Iterator, at, observeAir) {
  const ray = new Iterator(eye, direction, RANGE)
  let cell = ray.block
  for (let n = 0; n < MAX_CELLS && cell; n++, cell = ray.next()) {
    const p = eye.scaled(0).offset(cell.x, cell.y, cell.z)
    const block = at(p)
    if (block === null) return null
    if (AIR.has(block.name)) {
      if (emptyBlock(block)) observeAir(ray, p)
      continue
    }
    const flower = isBenignSmallFlower(block.name)
    const fluid = block.name === 'water'
    if (fluid && block.getProperties?.()?.level !== '0') return {}
    const shapes = flower ? FLOWER_BOX : fluid ? SOURCE_WATER_BOX : block.shapes
    const hit = hitWithinRange(ray, shapes, p)
    // Do not look behind unclassified or partially filled cells.
    if (!hit) return {}
    return { block, top: Math.abs(hit.pos.y - (p.y + 1)) < 1e-8, hitDistance: hit.distance,
      distance: Math.min(RANGE, Math.max(1, Math.ceil(hit.distance))) }
  }
  return cell ? null : {}
}

// A shape observation, not a safe standing grant or a preferred terrain type.
const fullCube = block => block != null && !AIR.has(block.name) &&
  !['water', 'lava', 'unknown', 'entity', 'player'].includes(block.name) && !block.missingStateShape &&
  block.shapes.length === 1 && BOX[0].every((value, i) => value === block.shapes[0][i])
const blockKind = name => {
  if (name === 'water') return 'water'
  if (name === 'chest' || name === 'trapped_chest') return 'chest'
  if (/(?:_log|_leaves)$/.test(name)) return 'tree_part'
  if (isBenignSmallFlower(name)) return 'flower'
  return null
}

function featureKind ({ block, top }, baseline) {
  if (!block) return null
  return blockKind(block.name) ?? (
    top && baseline !== null && block.position.y !== baseline && fullCube(block) ? 'height_change' : null
  )
}

function loadedReader (bot, columns) {
  const cache = new Map()
  return p => {
    const key = `${p.x}:${p.y}:${p.z}`
    if (!cache.has(key)) {
      const b = columns.has(p) ? bot.blockAt(p, false) : null
      cache.set(key, b && b.position?.equals(p) && typeof b.name === 'string' &&
        Array.isArray(b.shapes) ? b : null)
    }
    return cache.get(key)
  }
}

// A few received columns, not a continuous map, sight ray, or route grant.
function focusTerrain (bot, columns, mark) {
  if (!mark || columns.level() !== mark.level || columns.epoch() !== mark.epoch) return []
  try {
    const { position, yaw } = mark
    const floor = Math.floor(position.y) - 1
    if (floor - 2 < -2048 || floor + 2 > 2048) return []
    const at = loadedReader(bot, columns)
    const cell = (x, y, z) => position.scaled(0).offset(x, y, z)
    const under = position.floored().offset(0, -1, 0)
    const reference = Number.isInteger(position.y) && fullCube(at(under))
    const forwardX = -Math.sin(yaw), forwardZ = -Math.cos(yaw)
    const distance = (x, z) => Math.hypot(x + 0.5 - position.x, z + 0.5 - position.z)
    const inFront = (x, z, r) => r <= 12 + 1e-9 &&
      (x + 0.5 - position.x) * forwardX + (z + 0.5 - position.z) * forwardZ >= r * Math.sqrt(3) / 2 - 1e-9
    const found = []
    const visited = new Set()
    for (const radius of [6.5, 9, 11.25]) {
      for (const offset of [0, SPREAD, -SPREAD]) {
        const x = Math.floor(position.x - Math.sin(yaw + offset) * radius)
        const z = Math.floor(position.z - Math.cos(yaw + offset) * radius)
        const r = distance(x, z)
        const key = `${x}:${z}`
        if (visited.has(key) || r < 6 - 1e-9 || !inFront(x, z, r) ||
            Math.abs(x) > 30000000 || Math.abs(z) > 30000000) continue
        visited.add(key)
        const band = [-2, -1, 0, 1, 2].map(dy => at(cell(x, floor + dy, z)))
        const [deep, low, base, foot, head] = band
        const add = (kind, block) => found.push({
          r, row: { kind, x, y: block.position.y, z, block: block.name }
        })
        // At most two additional reads; test only the immediate inward,
        // cardinal neighbor for a dry top face shared with a wet/open cell.
        function inwardDry (y) {
          const dx = position.x - x - 0.5, dz = position.z - z - 0.5
          const nx = x + (Math.abs(dx) >= Math.abs(dz) ? Math.sign(dx) : 0)
          const nz = z + (Math.abs(dx) < Math.abs(dz) ? Math.sign(dz) : 0)
          return inFront(nx, nz, distance(nx, nz)) &&
            fullCube(at(cell(nx, y, nz))) && emptyBlock(at(cell(nx, y + 1, nz)))
        }
        const wet = [foot, base, low, deep].find(b =>
          b?.name === 'water' && b.getProperties?.()?.level === '0')
        if (wet) {
          const edge = emptyBlock(band[band.indexOf(wet) + 1]) && inwardDry(wet.position.y)
          add(edge ? 'water_edge' : 'water', wet)
        }
        if (reference) {
          if (fullCube(foot) && emptyBlock(head)) add('rise', foot)
          else if (emptyBlock(base) && emptyBlock(foot)) {
            if (fullCube(low)) add('descent', low)
            else if (emptyBlock(low) && fullCube(deep)) add('descent', deep)
            else if (!wet && emptyBlock(low) && emptyBlock(deep) && inwardDry(floor)) {
              add('drop_opening', base)
            }
          }
        }
        for (const block of band) {
          if (!block || !/^[a-z][a-z0-9_]{0,47}$/.test(block.name)) continue
          // Use the same bounded positive column sample for any concrete object
          // above the reference ground. Geometry and actual name are facts;
          // the Body does not prefer a tree, chest, or any other class.
          if (block.position.y > floor && !AIR.has(block.name) &&
              !['unknown', 'entity', 'water', 'lava'].includes(block.name) && block.shapes.length) {
            add('block', block)
          }
        }
      }
    }
    const kinds = new Set(), cells = new Set(), rows = []
    for (const { row, r: _r } of found.sort((a, b) => a.r - b.r)) {
      const key = `${row.x}:${row.y}:${row.z}`
      const fact = row.kind === 'block' ? 'block:' + row.block : row.kind
      if (kinds.has(fact) || cells.has(key)) continue
      kinds.add(fact)
      cells.add(key)
      rows.push(row)
      if (rows.length === 6) break
    }
    return rows
  } catch {
    return []
  }
}

// null: no positive result and at least one unreadable ray. []: the sampled rays
// were readable but yielded no listed feature. Positive results never certify coverage.
function observeEnvironment (bot, columns, Iterator, watch, emptied, look, collect=false) {
  const unknownView = { features: null, cells: [], blocks: [], adjacentWalls: [], digGrants: [], digDenials: [], watchedEmpty: false }
  try {
    const { position, yaw, pitch, eyeHeight, onGround } = bot.entity
    const level = columns.level()
    if (!level || ![position.x, position.y, position.z, yaw, pitch, eyeHeight]
      .every(Number.isFinite) || eyeHeight <= 0 || eyeHeight > 2 || Math.abs(pitch) > Math.PI / 2) {
      return unknownView
    }
    const ep = columns.epoch()
    let flower = null, newlyEmpty = null, stillEmpty = null
    const cell = (p, kind) => ({ level, epoch: ep, x: p.x, y: p.y, z: p.z, kind })
    const observeAir = (ray, p) => {
      const lost = sameCell(watch, p)
      if (!(lost || sameCell(emptied, p)) || !hitWithinRange(ray, FLOWER_BOX, p)) return
      if (lost) newlyEmpty = cell(p, 'air')
      else stillEmpty = cell(p, 'air')
    }
    const eye = position.offset(0, eyeHeight, 0)
    const baseline = onGround === true && Number.isInteger(position.y) ? position.y - 1 : null
    const at = loadedReader(bot, columns)
    const found = new Map()
    const blocks = new Map()
    const general = new Map()
    let unknown = false
    let centerReadable = false
    let gaze = null
    let below = null
    let frontSurface = null
    for (const [bearing, offset] of [['front', 0], ['left', SPREAD], ['right', -SPREAD]]) {
      for (const depth of [0, SIGHT_DROP]) {
        const elevation = Math.max(-Math.PI / 2, pitch - depth)
        const cos = Math.cos(elevation)
        const direction = position.scaled(0).offset(
          -Math.sin(yaw + offset) * cos, Math.sin(elevation), -Math.cos(yaw + offset) * cos
        )
        const hit = sample(eye, direction, Iterator, at, observeAir)
        if (depth === 0 && bearing === 'front') centerReadable = hit !== null
        if (hit === null) { unknown = true; continue }
        const kind = featureKind(hit, baseline)
        const name = hit.block?.name
        // Reuse the positive, center sight ray only. The lower ray describes
        // footing separately; a top-face hit is not a wall-like surface here.
        if (bearing === 'front' && depth === 0 && !hit.top &&
            kind !== 'flower' && kind !== 'water' &&
            typeof name === 'string' && /^[a-z][a-z0-9_]{0,47}$/.test(name) &&
            name !== 'unknown' && !AIR.has(name) && Number.isInteger(hit.distance) &&
            hit.distance >= 1 && hit.distance <= RANGE) {
          const { x, y, z } = hit.block.position
          if ([x, y, z].every(Number.isSafeInteger) &&
              Math.abs(x) <= 30000000 && Math.abs(y) <= 2048 && Math.abs(z) <= 30000000) {
            frontSurface = { block: name, x, y, z, distance: hit.distance }
          }
        }
        if (hit.block && typeof name === 'string' && /^[a-z][a-z0-9_]{0,47}$/.test(name) &&
            !['unknown', 'entity', 'player'].includes(name) && !AIR.has(name) &&
            // Ordinary supporting ground is background, not a new object.
            !(hit.top && hit.block.position.y === baseline && fullCube(hit.block))) {
          const { x, y, z } = hit.block.position
          if ([x, y, z].every(Number.isSafeInteger) && Math.abs(x) <= 30000000 &&
              Math.abs(y) <= 2048 && Math.abs(z) <= 30000000) {
            const row = { distance: hit.hitDistance, cell: { x, y, z, block: name } }
            if (!general.has(name) || general.get(name).distance > hit.hitDistance) general.set(name, row)
            // Gaze is actual geometry, not a special item class or intent.
            // Retain exact observed center/lower identity during deliberate LOOK.
            if (look && bearing === 'front' && onGround === true) {
              if (depth === 0) gaze = { object: name, row, bearing: 'front' }
              else if (elevation > -Math.PI / 2 + 0.003) below = { object: name, row, bearing: 'lower' }
            }
          }
        }
        if (kind === 'flower') {
          const p = hit.block.position
          const tracked = sameCell(watch, p)
          if (tracked || !flower || (!sameCell(watch, flower.cell) && hit.distance < flower.distance)) {
            flower = { distance: hit.distance, cell: cell(p, 'flower') }
          }
        }
        if (kind && (!found.has(kind) || hit.distance < found.get(kind).distance)) {
          found.set(kind, { kind, bearing, distance: hit.distance })
        }
      }
    }
    // Four grounded neighboring cells and loaded sight rays. This is an
    // observed plant, never a promise of the probabilistic seed drop.
    if(collect&&baseline!==null) {
      const origin=position.floored()
      for(const [dx,dz] of [[-1,0],[0,-1],[0,1],[1,0]]){
        const p=origin.offset(dx,0,dz), block=at(p)
        if(!block||!Object.hasOwn(seedPlants,block.name))continue
        const endpoint=p.offset(.5,.25,.5), delta=endpoint.minus(eye), distance=delta.norm()
        if(!(distance>0&&distance<=4))continue
        const ray=new Iterator(eye,delta.scaled(1/distance),distance+1e-6)
        let reached=false
        for(let i=0,step=ray.block;step&&i<9;i++,step=ray.next()){
          const cell=eye.scaled(0).offset(step.x,step.y,step.z)
          if(cell.equals(p)){reached=true;break}
          if(!emptyBlock(at(cell)))break
        }
        if (reached && (!general.has(block.name) || general.get(block.name).distance > distance)) {
          general.set(block.name, { distance, cell: { x: p.x, y: p.y, z: p.z, block: block.name } })
        }
      }
    }
    // A bounded local survey, independent of the actual gaze. Keep the
    // ordinary three-block/feature projection unchanged: exact adjacent
    // wall faces are a separate physical observation, not an intent to dig.
    const adjacentWalls = []
    if (collect && baseline !== null) {
      const origin = position.floored()
      for (const [dx, dz] of [[-1, 0], [0, -1], [0, 1], [1, 0]]) {
        for (const dy of [0, 1]) {
          const p = origin.offset(dx, dy, dz)
          if (![p.x, p.y, p.z].every(Number.isSafeInteger) || Math.abs(p.x) > 30000000 ||
              Math.abs(p.y) > 2048 || Math.abs(p.z) > 30000000) continue
          const block = at(p)
          if (!terrainWall(bot, columns, p, at) || !terrainDiggable(bot,block)) continue
          // Aim just inside the near face. A ray that hits another cell,
          // unknown terrain or geometry is never a positive wall witness.
          const endpoint = p.offset(.5 - .49 * dx, .5, .5 - .49 * dz)
          const delta = endpoint.minus(eye), distance = delta.norm()
          if (!(distance > 0 && distance <= 4)) continue
          const hit = sample(eye, delta.scaled(1 / distance), Iterator, at, () => {})
          if (!sameCell(hit?.block?.position, p) || hit.block.name !== block.name) continue
          adjacentWalls.push({ x: p.x, y: p.y, z: p.z, block: block.name })
        }
      }
    }
    if (centerReadable && !gaze) gaze = below
    if (gaze) blocks.set(gaze.object, gaze.row) // Retain the exact observed cell, not a same-kind neighbor.
    for (const [key, row] of [...general].sort((a, b) => a[1].distance - b[1].distance)) {
      if (blocks.size >= 3) break
      if (!blocks.has(key)) blocks.set(key, row)
    }
    if (frontSurface && [...blocks.values()].some(({ cell }) =>
      cell.block === frontSurface.block && sameCell(cell, frontSurface))) frontSurface = null
    const digGrants = [], digDenials = []
    const digChecked = collect && onGround === true && bot.game?.gameMode === 'survival'
    if (digChecked) {
      const rows = [...blocks.values()].map(({ cell }) => cell)
      for (const row of [...rows, ...adjacentWalls]) {
        if (digGrants.some(grant => sameCell(grant, row))) continue
        const at = position.scaled(0).offset(row.x,row.y,row.z)
        let reason
        const qualified = digQualification(bot, columns, at, row.block,
          adjacentWalls.some(wall => sameCell(wall, row)), code => { reason = code })
        if (qualified) digGrants.push({...row, signature:qualified.signature})
        // Unknown column, unsafe/unreadable upper, and state identity mismatch
        // do not prove a material loss. Explicit finite negative qualification does.
        else if (['reach', 'can_dig_block', 'duration'].includes(reason) &&
                 !digDenials.some(denial => sameCell(denial,row))) digDenials.push(row)
      }
    }
    return {
      digGrants, digDenials,
      ...(frontSurface ? { frontSurface } : {}),
      ...(gaze ? { gaze: { bearing: gaze.bearing, block: gaze.row.cell } } : {}),
      features: found.size || !unknown
        ? [...found.values()].sort((a, b) => a.distance - b.distance).slice(0, MAX_FEATURES)
        : null,
      cells: [flower?.cell, newlyEmpty ?? stillEmpty].filter(Boolean),
      blocks: [...blocks.values()].map(({ cell }) => cell),
      adjacentWalls,
      watchedEmpty: newlyEmpty !== null
    }
  } catch {
    // Optional perception cannot interrupt the body or confer a capability.
    return unknownView
  }
}

// One current flower watch and one rechecked empty cell keep a later flower
// eligible without dropping a still-visible witness for a pending QUESTION.
export function environmentObserver (bot, columns, Iterator, look = false, collect = false) {
  let watch = null, emptied = null
  const current = cell => cell?.level === columns.level() && cell?.epoch === columns.epoch()
    ? cell : null
  return {
    read () {
      const view = observeEnvironment(bot, columns, Iterator, current(watch), current(emptied), look, collect)
      for (const cell of view.cells) {
        if (cell.kind === 'flower') watch = cell
        else {
          if (sameCell(watch, cell)) watch = null
          emptied = cell
        }
      }
      return view
    },
    focus (mark) { return focusTerrain(bot, columns, mark) },
    gaze () { return look ? observeEnvironment(bot, columns, Iterator, null, null, look).gaze : undefined },
    reset () { watch = emptied = null },
    needsObservation (block) {
      return emptyBlock(block) && sameCell(current(watch), block.position)
    }
  }
}
