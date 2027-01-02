// Positive pickup packet for a currently bound drop. Neither absence from
// the registry nor a changed inventory alone establishes this causal fact.
export function collectedDrop(bot, packet, actorId, binding, incarnation) {
  const d = binding?.entity
  if (!d || packet?.collectorEntityId !== actorId || packet.collectedEntityId !== d.id ||
      !Number.isSafeInteger(packet.pickupItemCount) || packet.pickupItemCount <= 0 ||
      packet.pickupItemCount > 64 || !binding.birth ||
      bot.entities?.[d.id] !== d || incarnation(d) !== binding.birth) return null
  try {
    if (typeof binding.item !== 'string' || d.getDroppedItem()?.name !== binding.item) return null
  } catch { return null }
  return {entity_id:d.id,born_seq:binding.birth.bornAt,count:packet.pickupItemCount}
}

// Exactly one receive point per Native bridge. The existing incarnation
// object is the de-dup key; nothing is retained once its current entity
// incarnation is gone. A repeated packet never emits a second fact.
export function observeCollections(bot, incarnation, scope, consume, currentItem) {
  const seen=new WeakMap()
  bot.once('inject_allowed',()=>bot._client.on('collect',packet=>{
    const s=scope(), entity=bot.entities?.[packet?.collectedEntityId]
    if (!s || s.actor!==bot.entity || bot.entities?.[s.actor.id]!==s.actor ||
        !entity || entity.name!=='item' || entity===s.actor || entity.isValid===false ||
        typeof s.level!=='string' || !s.level || !Number.isSafeInteger(s.epoch) || s.epoch<1 ||
        !Number.isSafeInteger(s.body_spawn) || !Number.isSafeInteger(s.sequence) ||
        s.body_spawn<1 || s.sequence<=s.body_spawn) return
    const birth=incarnation(entity)
    if (!birth || !Number.isSafeInteger(birth.bornAt) || birth.bornAt<s.body_spawn ||
        birth.bornAt>=s.sequence) return
    let item
    try { item=currentItem(entity) } catch { return }
    if (typeof item!=='string' || !bot.registry?.itemsByName?.[item]) return
    const proof=collectedDrop(bot,packet,s.actor.id,{entity,birth,item},incarnation)
    if (!proof) return
    if (seen.has(birth)) {
      consume(seen.get(birth),true)
      return
    }
    const fact=Object.freeze({collector_id:s.actor.id,body_spawn:s.body_spawn,
      level:s.level,epoch:s.epoch,collection:Object.freeze({...proof,item})})
    seen.set(birth,fact)
    consume(fact,false)
  }))
}
