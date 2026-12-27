import assert from 'node:assert/strict'
import test from 'node:test'
import minecraftData from 'minecraft-data'
import { dangerousMob, mobDanger } from './danger_profile.mjs'
import { nearbyEntityObservation } from './entity_spatial.mjs'

const registry = minecraftData('1.21.8')
const risk = ['ender_dragon', 'ghast', 'hoglin', 'magma_cube', 'phantom', 'shulker', 'slime']
const noRisk = ['pig', 'cow', 'sheep', 'chicken', 'rabbit', 'wolf', 'bee', 'goat', 'iron_golem', 'strider', 'end_crystal', 'player']
test('pinned registry missing species are avoidance risks; nonaggressive and ordinary species are not', () => {
  for (const name of risk) assert.equal(mobDanger({}, registry.entitiesByName[name]), true, name)
  for (const name of noRisk) assert.equal(mobDanger({}, registry.entitiesByName[name]), false, name)
  for (const entity of [{ name: 'unknown', type: 'other' }, { name: 'pig', type: null }, {name:'pig',type:'unknown'}, {}])
    assert.equal(mobDanger({}, entity), null)
  assert.equal(mobDanger({}, { name: 'zombie', type: 'mob' }), true)
  assert.equal(mobDanger({}, { name: 'otherSelf', type: 'player' }), false)
})
test('actual nearby registry projection preserves species, original type and birth; same predicate works on wire rows', () => {
  const actor = {id: 1000, position: {x: 0, y: 64, z: 0}}
  const bot = {entity: actor, registry, entities: {1000: actor}}
  for (const [i, name] of [...risk, ...noRisk.slice(0, 6)].entries()) {
    const species = registry.entitiesByName[name]
    const entity = {id:i+1, name, type:species.type, position:{x:2, y:64, z:0}}
    bot.entities[entity.id] = entity
  }
  const scope = {currentEntity: () => true, serverBirth: () => 1}
  const result = nearbyEntityObservation(bot, undefined, scope, (_, n) => n)
  assert.equal(result.known, true)
  assert.equal(result.coverage.truncated, false)
  assert.equal(result.entities.length, risk.length + 6)
  for (const row of result.entities) {
    assert.equal(row.born_seq, 1)
    assert.equal(row.type, registry.entitiesByName[row.name].type)
    assert.equal(dangerousMob(bot, bot.entities[row.id]), risk.includes(row.name))
    assert.equal(dangerousMob(bot, row), risk.includes(row.name))
  }
})

test('objective registry classification is independent of distance and attack authority', () => {
  for (const name of ['zombie','creeper','skeleton','stray','bogged','pillager','blaze','ghast','shulker']) {
    for (const distance of [2,5,10,15]) {
      assert.equal(mobDanger({}, {...registry.entitiesByName[name],distance}),true,name)
    }
  }
  assert.equal(mobDanger({},registry.entitiesByName.pig),false)
  assert.equal(mobDanger({},{name:'unknown',type:'other'}),null)
})
