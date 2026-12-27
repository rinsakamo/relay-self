import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'
import { snapshotFromBot } from './protocol.mjs'
import { droppedObjects } from './v02_objects.mjs'

const root = createRequire(import.meta.url)
const require = createRequire(root.resolve('mineflayer/package.json'))
const registry = require('prismarine-registry')('1.21.8')
const Entity = require('prismarine-entity')(registry)
const Item = require('prismarine-item')(registry)
const index = registry.supportFeature('metadataIxOfItem')

function scene () {
  const actor = new Entity(1)
  actor.name = 'player'
  const bot = {
    registry,
    entity: actor,
    entities: { 1: actor },
    health: 20,
    food: 18,
    foodSaturation: 0,
    time: { timeOfDay: 1, day: 1, isDay: true },
    inventory: { items: () => [] }
  }
  const births = new WeakMap()
  const observer = droppedObjects(bot, entity => births.get(entity))
  const snapshot = () => snapshotFromBot(bot)
  const spawn = (id, x, since, name = 'item') => {
    const entity = new Entity(id)
    entity.name = name
    entity.entityType = registry.entitiesByName[name]?.id
    entity.position.x = x
    bot.entities[id] = entity
    if (since !== null) births.set(entity, { bornAt: since })
    return entity
  }
  const metadata = entity => observer.appliedMetadata({
    entityId: entity.id,
    metadata: [{ key: index, type: 'item_stack', value: entity.metadata[index] }]
  })
  return { bot, observer, births, spawn, snapshot, metadata }
}

test('locked item metadata qualifies only the current witnessed birth of a drop', () => {
  const { observer, births, spawn, snapshot, metadata } = scene()
  const apple = spawn(7, 3, 2)
  const read = seq => observer.read(snapshot().nearby_entities, seq)
  assert.deepEqual(read(3), [{ entity_id: 7, born_seq: 2, item: null }])
  apple.metadata[index] = Item.toNotch(new Item(registry.itemsByName.apple.id, 1))
  assert.equal(metadata(apple), true)
  assert.equal(metadata(apple), false, 'same metadata does not wake a second frame')
  apple.position.x = 4
  assert.deepEqual(read(4), [{ entity_id: 7, born_seq: 2, item: 'apple' }])
  births.set(apple, { bornAt: 6 }) // The pinned plugin can reuse its JS entity object on a new server birth.
  assert.deepEqual(read(5), [], 'a future wire birth is not yet admissible')
  assert.deepEqual(read(6), [{ entity_id: 7, born_seq: 6, item: null }])
  apple.metadata[index] = Item.toNotch(new Item(registry.itemsByName.bread.id, 1))
  assert.equal(metadata(apple), true)
  assert.deepEqual(read(7), [{ entity_id: 7, born_seq: 6, item: 'bread' }])
  apple.metadata[index] = Item.toNotch(new Item(999999, 1))
  assert.equal(metadata(apple), true)
  assert.deepEqual(read(8), [{ entity_id: 7, born_seq: 6, item: null }])
})

test('drop enrichment cannot expand the existing distance, entity cap, or birth gate', () => {
  const { observer, spawn, snapshot, metadata } = scene()
  spawn(5, 0.5, null) // In the registry but without a server-witnessed birth.
  const included = spawn(6, 1, 2)
  for (let n = 0; n < 14; n++) spawn(20 + n, n + 2, 2, 'zombie')
  const clipped = spawn(80, 16, 3)
  const far = spawn(81, 17, 3)
  const s = snapshot()
  assert.equal(s.nearby_entities_coverage.truncated, true)
  assert.equal(s.nearby_entities.length, 16)
  assert.deepEqual(observer.read(s.nearby_entities, 3), [{ entity_id: 6, born_seq: 2, item: null }])
  for (const entity of [included, clipped, far]) {
    entity.metadata[index] = Item.toNotch(new Item(registry.itemsByName.apple.id, 1))
  }
  assert.equal(metadata(clipped), false, 'would exceed the retained list')
  assert.equal(metadata(far), false, 'out of range')
  assert.equal(metadata(included), true)
})
