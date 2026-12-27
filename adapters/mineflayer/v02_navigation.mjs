// Local, CPU-only navigation proposes one adjacent waypoint using currently
// loaded, shape-qualified terrain. No coordinate grant or control authority.
const cardinal = [[1, 0], [-1, 0], [0, 1], [0, -1]]
const limit = 64
const depth = 8
const cell = p => p && [p.x, p.y, p.z].every(Number.isSafeInteger) &&
  Math.abs(p.x) <= 29999980 && Math.abs(p.z) <= 29999980 && Math.abs(p.y) <= 2048
export const navigationKey = p => [p.x, p.y, p.z].join(':')

export function navigationEdge (map, from, to, intentionalDrop = false) {
  if (!cell(from) || !cell(to) || !map?.cell || !map?.standing ||
      !from.offset || !to.offset ||
      Math.abs(from.x - to.x) + Math.abs(from.z - to.z) !== 1) return false
  const dy = to.y - from.y
  if (dy < (intentionalDrop === true ? -16 : -3) || dy > 1) return false
  if (!map.standing(from) || !map.standing(to)) return false
  if (dy === 0) return true
  if (dy < 0) {
    // Entire destination-column fall strip is observed clear, with ordinary
    // landing and launch support. Never infer a floor beneath unknown air.
    for (let y = to.y; y <= from.y + 2; y++) {
      if (map.cell(to.offset(0,y-to.y,0)) !== 'air') return false
    }
    return true
  }
  // Full standing projection at the landing (support / feet / head), plus
  // clear source launch and both high swept head cells. The real driver must
  // remain inside the centered two-cell strip and recheck this during the jump.
  return map.cell(from.offset(0, 2, 0)) === 'air' &&
    map.cell(from.offset(0, 3, 0)) === 'air' &&
    map.cell(to.offset(0, 2, 0)) === 'air'
}

function distance (p, goal, radius) {
  return Math.max(0, Math.abs(p.x - goal.x) - radius) +
    Math.max(0, Math.abs(p.z - goal.z) - radius) + 2 * Math.abs(p.y - goal.y)
}

// The heuristic does not prove that remote cells are clear. Each considered
// edge is local and qualified; the returned edge still needs current physical
// entity clearance from the owner. Detours may start away from the goal.
// Bounded confirmed descents only; no mining, bridge-building or speculative unloaded edges.
export function planLocal (map, start, goal, {
  radius = 2, avoid = new Set(), eligible = () => true, score = null, lookahead = false
} = {}) {
  if (!cell(start) || !cell(goal) || !start.offset ||
      !Number.isSafeInteger(radius) || radius < 0 || radius > 2 ||
      typeof eligible !== 'function' || !(avoid instanceof Set) ||
      (score !== null && typeof score !== 'function')) return { status: 'UNKNOWN' }
  try {
    if (!map.standing(start)) return { status: map.incomplete() ? 'UNKNOWN' : 'BLOCKED' }
    const metric = score ?? (p => distance(p, goal, radius))
    const initial = metric(start)
    if (initial === 0) return { status: 'ARRIVED' }
    const seen = new Set([navigationKey(start)])
    const queue = [{ at: start, first: null, following: null, steps: 0 }]
    let best = null
    let hadEdge = false
    let excluded = false
    for (let cursor = 0; cursor < queue.length; cursor++) {
      const row = queue[cursor]
      const value = metric(row.at)
      if (row.first && value < initial &&
          (best === null || value < best.score || value === best.score && row.steps < best.steps)) {
        best = { score:value, steps: row.steps, next: row.first, following: row.following }
      }
      if (value === 0) break // BFS: first verified arrival has shortest unit-edge length.
      if (row.steps >= depth || queue.length >= limit) continue
      const successors = cardinal.flatMap(([dx,dz]) => [0,1,-1,-2,-3].map(dy => row.at.offset(dx,dy,dz)))
      // For directional goals, visit equally short paths in their preferred
      // direction first. Otherwise cardinal insertion order can keep taking
      // the same axis until all the remaining radius is on the wrong side.
      if (score !== null) successors.sort((a,b) => metric(a)-metric(b))
      for (const next of successors) {
        const key = navigationKey(next)
        if (seen.has(key) || queue.length >= limit || !navigationEdge(map, row.at, next)) continue
        if (!eligible(row.at, next)) continue
        hadEdge = true
        if (avoid.has(key)) { excluded = true; continue }
        seen.add(key)
        queue.push({ at: next, first: row.first ?? next,
          following: row.first ? row.following ?? next : null, steps: row.steps + 1 })
      }
    }
    if (best) {
      return { status: 'STEP', next: best.next, jump: best.next.y === start.y + 1,
        ...(lookahead ? { following: best.following } : {}) }
    }
    if (map.incomplete()) return { status: 'UNKNOWN' }
    return { status: hadEdge || excluded || queue.length > 1 ? 'NO_PROGRESS' : 'BLOCKED' }
  } catch {
    return { status: 'UNKNOWN' }
  }
}
