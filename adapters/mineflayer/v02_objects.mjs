// Positive observations from the existing bounded registry, not item visibility or coverage.
const itemName = /^[a-z][a-z0-9_]{0,47}$/

export function droppedObjects (bot, serverIncarnation) {
  const metadata = new WeakMap()
  let retained = new Set()
  function birth (entity) {
    const itemType = bot.registry?.entitiesByName?.item?.id
    if (entity?.name !== 'item' || !Number.isSafeInteger(itemType)
        || entity.entityType !== itemType || bot.entities?.[entity.id] !== entity) return null
    const incarnation = serverIncarnation(entity)
    const seq = incarnation?.bornAt
    return Number.isSafeInteger(seq) && seq > 0 ? incarnation : null
  }

  function itemKind (entity) {
    try {
      const stack = entity.getDroppedItem()
      if (Number.isSafeInteger(stack?.count) && stack.count > 0
          && typeof stack.name === 'string' && itemName.test(stack.name) && stack.name !== 'unknown'
          && bot.registry?.items?.[stack.type]?.name === stack.name) return stack.name
    } catch {
      // Unsupported or missing metadata is UNKNOWN, not a fabricated food item.
    }
    return null
  }

  return {
    // The broad itemDrop event accepts unrelated item_stack slots. Bind the
    // exact item slot that the entity plugin has just applied, to this raw birth.
    appliedMetadata (packet) {
      if (!Number.isSafeInteger(packet?.entityId) || !Array.isArray(packet.metadata)) return false
      const entity = bot.entities?.[packet.entityId]
      const incarnation = birth(entity)
      if (incarnation === null) return false
      const slot = bot.registry?.supportFeature?.('metadataIxOfItem')
      if (!Number.isSafeInteger(slot)) return false
      const fields = packet.metadata.filter(field => field?.key === slot)
      if (fields.length === 0) return false
      const [field] = fields
      const value = fields.length === 1 && field.type === 'item_stack' && field.value != null
        && entity.metadata?.[slot] === field.value ? field.value : null
      const inScope = retained.has(entity)
      const item = value === null ? null : inScope ? itemKind(entity) : undefined
      const prior = metadata.get(entity)
      metadata.set(entity, { incarnation, slot, value, item })
      return inScope && (prior?.incarnation !== incarnation || prior?.item !== item)
    },

    read (rows, seq) {
      const drops = []
      retained = new Set()
      for (const row of rows) {
        if (row.name !== 'item') continue
        const entity = bot.entities?.[row.id]
        if (entity?.name !== 'item' || entity.id !== row.id) continue
        retained.add(entity)
        const incarnation = birth(entity)
        if (incarnation === null || incarnation.bornAt > seq) continue
        const known = metadata.get(entity)
        let item = null
        if (known?.incarnation === incarnation && known.value !== null
            && entity.metadata?.[known.slot] === known.value) {
          if (known.item === undefined) known.item = itemKind(entity)
          item = known.item
        }
        drops.push({ entity_id: row.id, born_seq: incarnation.bornAt, item })
      }
      return drops
    }
  }
}
