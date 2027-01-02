import assert from 'node:assert/strict'
import test from 'node:test'
import { terrain } from './v02_route.mjs'
import { planLocal, navigationEdge, navigationKey } from './v02_navigation.mjs'
class P {
  constructor (x, y, z) { Object.assign(this, { x, y, z }) }
  offset (x, y, z) { return new P(this.x + x, this.y + y, this.z + z) }
}
const start = new P(0, 0, 0)
const pos = p => [p.x, p.y, p.z]
const fixture = () => {
  const changed = new Map()
  const unread = new Set()
  const registry = { blocksByStateId: {
    0: { name: 'air', shapes: [] },
    1: { name: 'stone', shapes: [[0, 0, 0, 1, 1, 1]] },
    2: { name: 'water', shapes: [] }
  } }
  const put = (p, id) => changed.set(navigationKey(p), id)
  const bot = { registry, blockAt (p) {
    const id = changed.get(navigationKey(p)) ?? (p.y === -1 ? 1 : 0)
    return { ...registry.blocksByStateId[id], stateId: id, position: p }
  } }
  return { put, unread, map: () => terrain(bot, p => !unread.has(navigationKey(p)), true) }
}
test('diagonal fixed destination plans changing cardinal legs without retargeting', () => {
  const f = fixture()
  let p = start
  const goal = new P(3, 0, -3)
  let steps = 0
  const visited = new Set()
  for (; steps < 9; steps++) {
    const result = planLocal(f.map(), p, goal, { radius: 0, avoid: visited })
    if (result.status === 'ARRIVED') break
    assert.equal(result.status, 'STEP')
    assert(navigationEdge(f.map(), p, result.next))
    visited.add(navigationKey(p)); p = result.next
  }
  assert.equal(steps, 6)
  assert.deepEqual(pos(p), pos(goal))
})
test('first leg can move away to detour a two-high wall', () => {
  const f = fixture()
  for (const y of [0, 1]) f.put(new P(1, y, 0), 1)
  const result = planLocal(f.map(), start, new P(3, 0, 0), { radius: 0 })
  assert.equal(result.status, 'STEP')
  assert.equal(result.next.x, 0)
  assert.equal(Math.abs(result.next.z), 1)
  const seen = new Set()
  let p = start
  for (let i = 0; i < 5; i++) {
    const r = planLocal(f.map(), p, new P(3, 0, 0), { radius: 0, avoid: seen })
    assert.equal(r.status, 'STEP')
    seen.add(navigationKey(p)); p = r.next
  }
  assert.deepEqual(pos(p), [3, 0, 0])
})
test('one full block up requires a stable landing and both high headroom columns', () => {
  const f = fixture()
  const landing = new P(1, 1, 0)
  f.put(new P(1, 0, 0), 1)
  assert(navigationEdge(f.map(), start, landing))
  const r = planLocal(f.map(), start, landing, { radius: 0 })
  assert.equal(r.status, 'STEP')
  assert.equal(r.jump, true)
  assert.deepEqual(pos(r.next), pos(landing))
  for (const ceiling of [new P(0, 2, 0), new P(0, 3, 0), new P(1, 3, 0)]) {
    f.put(ceiling, 1)
    assert(!navigationEdge(f.map(), start, landing))
    f.put(ceiling, 0)
  }
  f.put(new P(1, 0, 0), 2)
  assert(!navigationEdge(f.map(), start, landing))
})
test('unknown target cells cannot authorize a jump or walking edge', () => {
  const f = fixture()
  for (const [x, z] of [[-1,0],[1,0],[0,-1],[0,1]]) {
    f.unread.add(navigationKey(new P(x, -1, z)))
    f.unread.add(navigationKey(new P(x, 0, z)))
  }
  assert.equal(planLocal(f.map(), start, new P(10, 0, 0), { radius: 0 }).status, 'UNKNOWN')
  f.unread.clear()
  for (const [x,z] of [[-1,0],[1,0],[0,-1],[0,1]]) {
    f.put(new P(x, -1, z), 0)
    f.put(new P(x, 0, z), 0)
  }
  assert.equal(planLocal(f.map(), start, new P(10, 0, 0), { radius: 0 }).status, 'BLOCKED')
})
test('bounded avoidance and owner clearance cannot authorize blocked edge', () => {
  const f = fixture()
  const avoided = new Set([navigationKey(new P(1, 0, 0))])
  const choose = () => planLocal(f.map(), start, new P(5, 0, 0), {
    radius: 0, avoid: avoided, eligible: (_from, to) => to.z >= 0
  })
  const r = choose()
  assert.equal(r.status, 'STEP')
  assert.deepEqual(pos(r.next), [0, 0, 1])
  assert.deepEqual(pos(choose().next), pos(r.next))
  assert.notEqual(planLocal(f.map(), start, new P(0, 1, 0)).status, 'ARRIVED')
  assert.equal(planLocal(f.map(), start, new P(1, 0, 1)).status, 'ARRIVED')
})

test('bounded extension finds an improving waypoint after a long verified U detour', () => {
  const f = fixture()
  const path = new Set(['0:0', '-1:0', '-2:0', '-3:0', '-4:0', '-4:1', '-4:2',
    '-3:2', '-2:2', '-1:2', '0:2', '1:2', '1:1'])
  for (let x = -6; x <= 3; x++) for (let z = -3; z <= 5; z++) {
    if (!path.has(x + ':' + z)) f.put(new P(x, -1, z), 0)
  }
  const goal = new P(1,0,1)
  const options = {radius:0, lookahead:true}
  const checks = new Set()
  const r = planLocal(f.map(), start, goal, {...options, eligible: (from,to) => {
    const edge = navigationKey(from) + '>' + navigationKey(to)
    assert(!checks.has(edge), 'detour must not requalify a previously tested edge')
    checks.add(edge)
    return true
  }})
  assert.equal(r.status,'STEP')
  assert.deepEqual(pos(r.next),[-1,0,0])
  assert.deepEqual(pos(r.following),[-2,0,0])
  assert(navigationEdge(f.map(),start,r.next))
  // The same target and geometric path, but the current first edge is
  // rejected by the owner's physical proof. No detour grants it.
  assert.notEqual(planLocal(f.map(), start, goal, {
    ...options, eligible: (from,to) => from !== start || to.x !== -1
  }).status,'STEP')
  // And missing remote evidence never enables the improving waypoint.
  f.unread.add(navigationKey(new P(1,-1,2)))
  assert.equal(planLocal(f.map(),start,goal,options).status,'UNKNOWN')
})

test('standing and local reason refer to one exact column, not prior unrelated reads', () => {
  const f = fixture()
  const other = start.offset(10,0,0)
  f.unread.add(navigationKey(other))
  f.put(start,1)
  const map = f.map()
  assert.equal(map.cell(other),null)
  assert.equal(map.incomplete(),true)
  assert.deepEqual(map.assessStanding(start),{signature:null,reason:'FOOT_CLEARANCE'})
  assert.equal(map.standing(start),null)
  f.put(start,2)
  assert.deepEqual(f.map().assessStanding(start),{signature:null,reason:'MODEL_UNSUPPORTED'})
  f.put(start,0)
  assert.deepEqual(f.map().assessStanding(start),{signature:'stone:1',reason:null})
})
