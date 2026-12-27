export const MAX_NEARBY_ENTITY_DISTANCE = 16
export const MAX_NEARBY_ENTITIES = 16
export const NEARBY_ENTITY_SOURCE_SCOPE = 'mineflayer_entity_registry'

const KIND = /^[a-z][a-z0-9_]{0,47}$/
const profiles = {
  nearby: { maxDistance: MAX_NEARBY_ENTITY_DISTANCE, maxEntities: MAX_NEARBY_ENTITIES },
  focus: { minDistance: MAX_NEARBY_ENTITY_DISTANCE, maxDistance: 40,
    halfConeCos: Math.sqrt(3) / 2, maxEntities: 16 }
}

export const validRegistryPosition = p => Number.isFinite(p?.x) && Number.isFinite(p.y) && Number.isFinite(p.z) &&
  Math.abs(p.x) <= 30_000_000 && Math.abs(p.y) <= 2_048 && Math.abs(p.z) <= 30_000_000

function recognize (bot, origin, profile, project, skip) {
  const rows = []
  const seen = new Set()
  for (const [key, entity] of Object.entries(bot.entities || {})) {
    if (skip(entity)) continue
    const row = project(entity, key)
    if (!row) continue
    const { x, y, z } = row.position
    const dx = x - origin.x, dy = y - origin.y, dz = z - origin.z
    const radius = Math.sqrt(dx * dx + dy * dy + dz * dz)
    const distance = profile.distance ? profile.distance(radius) : radius
    if (profile.coordinate) {
      row.position = Object.fromEntries(['x', 'y', 'z'].map(axis => [axis, profile.coordinate(axis, row.position[axis])]))
    }
    if (profile.halfConeCos) {
      const horizontal = Math.hypot(dx, dz)
      if (distance <= profile.minDistance + 1e-9 || distance > profile.maxDistance + 1e-9 ||
          horizontal <= 1e-9 || dx * profile.forwardX + dz * profile.forwardZ < horizontal * profile.halfConeCos - 1e-9 ||
          seen.has(row.id)) continue
      seen.add(row.id)
    } else if (distance > profile.maxDistance) continue
    rows.push({ ...row, distance })
  }
  rows.sort((a, b) => a.distance - b.distance || a.id - b.id)
  return { rows: rows.slice(0, profile.maxEntities), count: rows.length }
}

export function protectedMob (bot, entity) {
  if (entity?.tamed === true || entity?.isTamed === true || entity?.ownerUUID != null) return true
  const keys = bot.registry?.entitiesByName?.[entity?.name]?.metadataKeys
  if (!Array.isArray(keys) || !entity?.metadata) return false
  for (const key of ['tameable_flags', 'tamed_flags']) {
    const index = keys.indexOf(key)
    if (index >= 0 && Number.isInteger(entity.metadata[index]) && (entity.metadata[index] & 4)) return true
  }
  for (const key of ['owner_uuid', 'owner']) {
    const index = keys.indexOf(key)
    if (index >= 0 && entity.metadata[index] != null) return true
  }
  return false
}

export function nearbyEntityObservation (bot, goneId, scope, requireFiniteNumber) {
  let known = !!bot.entities && typeof bot.entities === 'object' && !Array.isArray(bot.entities) &&
    bot.entities[bot.entity.id] === bot.entity
  const profile = {
    ...profiles.nearby, distance: n => requireFiniteNumber('entity distance', n),
    coordinate: (axis, n) => requireFiniteNumber('entity.position.' + axis, n)
  }
  const { rows, count } = recognize(bot, bot.entity.position, profile, entity => {
    if (!Number.isInteger(entity?.id) || !entity.position ||
        (scope && (entity.id === bot.entity.id || !scope.currentEntity(entity)))) {
      known = false
      return null
    }
    if (entity.id === bot.entity.id) return null
    return {
      id: entity.id,
      name: typeof entity.name === 'string' && entity.name.trim() !== '' ? entity.name : null,
      type: typeof entity.type === 'string' && entity.type.trim() !== '' ? entity.type : null,
      ...(protectedMob(bot, entity) ? { protected: true } : {}),
      ...(typeof scope?.serverBirth === 'function' ? { born_seq: scope.serverBirth(entity) ?? 0 } : {}),
      position: entity.position
    }
  }, entity => entity === bot.entity || (goneId !== undefined && entity?.id === goneId))
  return {
    known,
    entities: rows.map(({ position, distance, ...row }) => ({ ...row, distance, position })),
    coverage: {
      source_scope: NEARBY_ENTITY_SOURCE_SCOPE,
      max_distance: profile.maxDistance,
      max_entities: profile.maxEntities,
      candidate_count: count,
      truncated: count > profile.maxEntities
    }
  }
}

// A focus sample is positive registry evidence, never a visibility or path assertion.
export function focusedEntityObservation (bot, actor, origin, yaw, seq, incarnation) {
  const profile = { ...profiles.focus, forwardX: -Math.sin(yaw), forwardZ: -Math.cos(yaw) }
  const { rows } = recognize(bot, origin, profile, (entity, key) => {
    if (!entity || entity.isValid === false || !Number.isSafeInteger(entity.id) ||
        entity.id < 0 || entity.id > 2 ** 31 - 1 || String(entity.id) !== key ||
        !validRegistryPosition(entity.position)) return null
    const born = incarnation(entity)?.bornAt
    if (!Number.isSafeInteger(born) || born < 1 || born > seq) return null
    const kind = entity.type === 'player' ? 'player' : entity.name
    if (typeof kind !== 'string' || !KIND.test(kind) || ['unknown', 'entity'].includes(kind) ||
        (kind === 'player' ? entity.type !== 'player' : bot.registry?.entities?.[entity.entityType]?.name !== kind)) return null
    return { id: entity.id, kind, position: entity.position, born_seq: born }
  }, entity => entity === actor || entity?.id === actor.id)
  return rows.map(({ id, kind, position: { x, y, z }, born_seq }) => ({ id, kind, x, y, z, born_seq }))
}
