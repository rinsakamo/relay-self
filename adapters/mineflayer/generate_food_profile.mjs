// Generate registry-backed edible/initial known food and source knowledge.
// Run with the existing Mineflayer package-lock installation; --check is read-only.
import { readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import assert from 'node:assert/strict'

const require = createRequire(import.meta.url)
const registry = require('minecraft-data')('1.21.8')
const lock = JSON.parse(readFileSync(new URL('./package-lock.json', import.meta.url), 'utf8'))
assert.equal(require('minecraft-data/package.json').version, lock.packages['node_modules/minecraft-data'].version)
assert.equal(registry.version.minecraftVersion, '1.21.8')
const target = new URL('../../src/relay_v02/world_profiles/minecraft_food.json', import.meta.url)
const danger = JSON.parse(readFileSync(new URL('../../src/relay_v02/world_profiles/minecraft_danger.json', import.meta.url), 'utf8'))

// FoodsArray describes nutrition, not adverse effects. These explicit
// Minecraft knowledge facts supplement that incomplete registry field.
// Raw chicken is ordinary food despite its possible Hunger effect.
// These other foods have known adverse or unpredictable effects; physical
// edibility remains registered, but they are not innately chosen Food.
const risky = [
  'chicken', 'chorus_fruit', 'poisonous_potato', 'pufferfish',
  'rotten_flesh', 'spider_eye', 'suspicious_stew'
]
const withheld = new Set(risky.filter(name => name !== 'chicken'))
const edible = registry.foodsArray
  .filter(row => Number.isFinite(row.foodPoints) && row.foodPoints > 0 && registry.itemsByName[row.name])
  .map(row => row.name).sort()
assert.equal(new Set(edible).size, edible.length)
assert.ok(risky.every(name => edible.includes(name)))
const food = edible.filter(name => !withheld.has(name))
const known = new Set(food)
const reliable = []
for (const loot of registry.entityLootArray) {
  const entity = registry.entitiesByName[loot.entity]
  // Initial reliable provisioning knowledge, not a hunting permission:
  // passive land and water creatures with a verified positive normal-food
  // item drop, relying on registry category rather than a species list.
  if (!entity || entity.category !== 'Passive mobs' ||
      !['animal', 'water_creature'].includes(entity.type) ||
      danger.additional_risk_species.includes(entity.name)) continue
  for (const drop of loot.drops)
    if (known.has(drop.item) && drop.dropChance === 1 &&
        Array.isArray(drop.stackSizeRange) && drop.stackSizeRange[0] > 0)
      reliable.push([entity.name, drop.item])
}
reliable.sort((a,b)=>a.join(':').localeCompare(b.join(':'),'en'))
const food_source = [...new Set(reliable.map(pair => pair[0]))].sort()
const v2_additions = ['carrot','potato','beetroot']
const previous = new Set(['apple','bread','porkchop','beef','mutton',...v2_additions,'pig','cow','sheep'])
assert.ok([...previous].every(name => food.includes(name) || food_source.includes(name)))
const source_keys = food_source.map(name => edible.includes(name) ? 'entity:'+name : name)
const v3_additions = [...food, ...source_keys].filter(name => !previous.has(name)).sort()
const data = {edible, food, food_source, food_source_loot: reliable, risky_food: risky.sort(), v2_additions, v3_additions}
const encoded = JSON.stringify(data,null,2)+'\n'
if (process.argv.includes('--check')) assert.equal(readFileSync(target,'utf8'),encoded)
else writeFileSync(target,encoded)
console.log(JSON.stringify({edible:edible.length,food:food.length,food_source:food_source.length,v3_additions:v3_additions.length}))
