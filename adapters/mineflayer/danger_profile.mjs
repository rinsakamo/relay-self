import { readFileSync } from 'node:fs'

const profile = JSON.parse(readFileSync(new URL('../../src/relay_v02/world_profiles/minecraft_danger.json', import.meta.url), 'utf8'))
const riskSpecies = new Set(profile.additional_risk_species)
const nonAggressive = new Set(profile.non_aggressive_species)
const knownTypes = new Set(profile.known_types)

// A species-level avoidance risk, not an aggression observation or attack grant.
// Keep original hostile classification; augment the pinned registry's exceptions.
export function mobDanger (_bot, entity) {
  const { name, type } = entity ?? {}
  if (type === 'player') return false
  if (typeof name !== 'string' || !name || name === 'unknown' || !knownTypes.has(type)) return null
  if (nonAggressive.has(name)) return false
  return type === 'hostile' || riskSpecies.has(name)
}

export function dangerousMob (bot, entity) {
  return mobDanger(bot, entity) === true
}
