import { readFileSync } from 'node:fs'
const data = JSON.parse(readFileSync(new URL('../../src/relay_v02/world_profiles/minecraft_food.json', import.meta.url), 'utf8'))
// Physical registry affordances, not the Self’s food classification.
export const foodItems = new Set(data.edible)
