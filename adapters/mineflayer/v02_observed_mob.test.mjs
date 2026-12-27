import assert from 'node:assert/strict'
import test from 'node:test'
import { observedMobs, captureProbeWitness, admitWitnessedEffect, scopedHurt } from './bridge_hooks.mjs'

function scene () {
  const actor = { id: 10, uuid: 'self', position: { distanceTo: p => p.distance } }
  const pig = { id: 7, uuid: 'pig-a', name: 'pig', type: 'animal', position: { distance: 2 } }
  const cow = { id: 8, uuid: 'cow-a', name: 'cow', type: 'animal', position: { distance: 1 } }
  const bot = { entity: actor, health: 20, entities: { 10: actor, 7: pig, 8: cow } }
  const snapshot = () => ({ nearby_entities: Object.values(bot.entities)
    .filter(e => e !== actor).map(e => ({ id: e.id, name: e.name, type: e.type, distance: e.position.distance })),
    readiness: { nearby: true } })
  return { actor, pig, cow, bot, snapshot }
}

test('witness binds selected non-nearest animal, not another observed target', () => {
  const { bot, pig, cow, snapshot } = scene()
  const mobs = observedMobs(bot, snapshot(), 2)
  assert.equal(mobs.size, 2)
  const witness = captureProbeWitness(bot, 'p:before', snapshot(), mobs)
  admitWitnessedEffect(bot, witness, { effect: 'attack_entity', witness: 'p:before', entity_id: 7, seen_since: 2 }, mobs)
  assert.equal(witness.npc.entity, pig)
  assert.equal(scopedHurt(bot, witness, witness.actor, mobs.get(cow.id), cow, bot.entity).witness, undefined)
  assert.equal(scopedHurt(bot, witness, witness.actor, mobs.get(pig.id), pig, bot.entity).witness, 'p:before')
})

test('stale incarnation, range, protection, player, unknown and non-mob never admitted', () => {
  for (const change of [
    (bot, pig) => { bot.entities[7] = { ...pig, uuid: 'pig-b' } },
    (_, pig) => { pig.position.distance = 4 },
    (_, pig) => { pig.tamed = true },
    (_, pig) => { pig.type = 'player' },
    (_, pig) => { pig.type = 'other' },
    (_, pig) => { pig.name = 'unknown' }
  ]) {
    const { bot, pig, snapshot } = scene()
    const mobs = observedMobs(bot, snapshot(), 2)
    const witness = captureProbeWitness(bot, 'p:before', snapshot(), mobs)
    change(bot, pig)
    assert.throws(() => admitWitnessedEffect(bot, witness,
      { effect: 'attack_entity', witness: 'p:before', entity_id: 7, seen_since: 2 }, mobs), /stale_mob/)
  }
})

test('server birth survives range loss and unrelated renewal, but not reuse or unverified birth', () => {
  const { bot, pig, cow, snapshot } = scene()
  let births = {7:2, 8:3}
  const sample = () => ({ ...snapshot(), nearby_entities:snapshot().nearby_entities.map(e=>({...e,born_seq:births[e.id]})) })
  let mobs=observedMobs(bot,sample(),4)
  assert.equal(mobs.get(7).since,2)
  pig.position.distance=5
  mobs=observedMobs(bot,sample(),5,mobs)
  assert.equal(mobs.has(7),false)
  pig.position.distance=2
  mobs=observedMobs(bot,sample(),6,mobs)
  assert.equal(mobs.get(7).since,2)
  bot.entities[8]={...cow,uuid:'renewed'}
  births[8]=7
  mobs=observedMobs(bot,sample(),8,mobs)
  assert.equal(mobs.get(7).since,2)
  assert.equal(mobs.get(8).since,7)
  bot.entities[7]={...pig,uuid:'new'}
  births[7]=0
  mobs=observedMobs(bot,sample(),9,mobs)
  assert.equal(mobs.has(7),false)
  births[7]=9
  mobs=observedMobs(bot,sample(),10,mobs)
  assert.equal(mobs.get(7).since,9)
})
