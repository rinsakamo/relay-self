import assert from 'node:assert/strict'
import test from 'node:test'
import { snapshotFromBot } from './protocol.mjs'

const row = (id, x, y = 64, z = 0) => ({ id, uuid: 'uuid-' + id, type: 'mob', name: 'zombie', position: { x, y, z } })
function fixture () {
  const self = row(1, 0)
  const good = row(2, 3)
  const bot = { entity: self, entities: { 1: self, 2: good },
    health: 20, food: 20, foodSaturation: 5, inventory: { items: () => [] } }
  const current = new Set([good]), positioned = new Set()
  const reasons = []
  const scope = {
    handKnown: () => true, currentEntity: e => current.has(e),
    positionCurrent: e => positioned.has(e), serverBirth: e => current.has(e) ? 5 : undefined,
    nearbyDiagnostic: (known, counts) => reasons.push({ known, ...counts })
  }
  const sample = gone => snapshotFromBot(bot, gone, scope)
  return { bot, good, current, positioned, reasons, sample }
}

test('64 boundary cases: distant positioned row cannot erase positive local evidence, nearby unbound stays UNKNOWN', () => {
  for (const axis of ['x', 'y', 'z', 'diagonal']) {
    for (const sign of [-1, 1]) {
      for (const distance of [15.9, 16, 16.1, 40]) {
        for (const fresh of [false, true]) {
          const { bot, positioned, sample, reasons } = fixture()
          const e = row(7, 0)
          if (axis === 'diagonal') {
            e.position.x = sign * distance * .6
            e.position.z = sign * distance * .8
          } else e.position[axis] += sign * distance
          bot.entities[7] = e
          if (fresh) positioned.add(e)
          const result = sample()
          const far = Math.hypot(e.position.x, e.position.y - 64, e.position.z) > 16
          assert.equal(result.readiness.nearby, fresh && far)
          assert.equal(result.readiness.hand, true)
          assert.equal(result.nearby_entities[0].born_seq, 5)
          assert.equal(result.nearby_entities[0].id, 2)
          const anonymous = result.nearby_entities.find(r => r.id === 7)
          if (fresh && !far) {
            assert.equal(anonymous.born_seq, 0)
            assert.equal(anonymous.name, null)
            assert.equal(anonymous.type, null)
          } else assert.equal(anonymous, undefined)
          assert.equal(reasons.at(-1).position_unknown, Number(!fresh))
          assert.equal(reasons.at(-1).outside_unbound, Number(fresh && far))
          assert.equal(reasons.at(-1).local_unbound, Number(fresh && !far))
        }
      }
    }
  }
})

test('unlocated and malformed local rows preserve qualified rows but never prove coverage', () => {
  const { bot, current, positioned, sample } = fixture()
  const bads = [null, { id: 7 }, row(7, NaN), row(7, Infinity), row(7, 0, 3000),
    { id: 7, position: { x: 0, y: 0, z: 0 } }, row(8, 4), row(-1, 4), row(2, 4), row(1, 4)]
  for (const bad of bads) {
    bot.entities[7] = bad
    if (bad?.uuid) { current.add(bad); positioned.add(bad) }
    const result = sample()
    assert.equal(result.readiness.nearby, false)
    assert.deepEqual(result.nearby_entities.map(e => e.id), [2])
  }
  delete bot.entities[7]
  assert.equal(sample().readiness.nearby, true)
  const raw = row(7, 40)
  bot.entities[7] = raw
  assert.equal(sample().readiness.nearby, false, 'cached distant geometry has no new-body witness')
  positioned.add(raw)
  assert.equal(sample().readiness.nearby, true)
  raw.position.x = 1
  assert.equal(sample().readiness.nearby, false)
  current.add(raw)
  assert.equal(sample().readiness.nearby, true)
  assert.equal(sample().nearby_entities.find(r => r.id === 7).born_seq, 5)
  assert.equal(sample(7).nearby_entities.some(r => r.id === 7), false)
})

test('truncation and own registry identity are independent from positive row qualification', () => {
  const { bot, current, sample, reasons } = fixture()
  for (let i = 3; i < 23; i++) {
    const e = row(i, 2)
    bot.entities[i] = e
    current.add(e)
  }
  const full = sample()
  assert.equal(full.readiness.nearby, true)
  assert.equal(full.nearby_entities_coverage.truncated, true)
  assert.equal(full.nearby_entities_coverage.candidate_count, 21)
  assert.equal(reasons.at(-1).truncated, 5)
  bot.entities[1] = { ...bot.entity }
  assert.equal(sample().readiness.nearby, false)
  bot.entities = Object.assign(Object.create({ 1: bot.entity }), { 2: bot.entities[2] })
  assert.equal(sample().readiness.nearby, false)
  assert.deepEqual(sample().nearby_entities.map(e => e.id), [2])
})
