// A shield use is a bounded input, not proof of blocking a hit. Only applied
// own-body server metadata can corroborate shield activation and server-side
// inactivity; the local physical writer has a separate, fresh release boundary.
export const BRACE_EFFECT = 'brace_item'

export function nativeDefense(bot, identity, handKnown, changed = () => {}, wait = ms => new Promise(r => setTimeout(r, ms))) {
  let observation = null, serial = 0, terminal = null, generation = 0
  const same = (a, b) => a && b && a.actor === b.actor && a.world === b.world &&
    a.level === b.level && a.epoch === b.epoch
  const own = () => {
    const b = identity()
    return b && b.actor?.id === bot.entity?.id && b.actor.entity === bot.entity &&
      bot.entities?.[b.actor.id] === bot.entity ? b : null
  }
  const shield = slot => slot?.name === 'shield'
  function hands() {
    if (!own() || !handKnown() || !Array.isArray(bot.inventory?.slots) ||
        !Number.isInteger(bot.quickBarSlot) || bot.quickBarSlot < 0 || bot.quickBarSlot > 8) return null
    const main = bot.inventory.slots[36 + bot.quickBarSlot], off = bot.inventory.slots[45]
    if (main === undefined || off === undefined || (bot.heldItem ?? null) !== main) return null
    return [main, off]
  }
  function flags() {
    const body = own()
    if (!same(observation?.body, body)) return null
    // A sample predating our release is no longer a current use-state claim.
    const t = terminal
    if (same(t?.body, body) && t.released !== null && observation.serial <= t.released) return null
    return observation.flags
  }
  function selected() {
    const h = hands()
    return !h ? null : shield(h[1]) ? 1 : -1
  }
  function read() {
    const h = hands(), f = flags()
    return {
      defense_available: h ? shield(h[1]) : null,
      defense_active: f === null ? null : (f & 1) === 0 ? false :
        h ? shield(h[(f & 2) === 0 ? 0 : 1]) : null
    }
  }
  bot.once('inject_allowed', () => {
    if (bot.version !== '1.21.8') return
    bot._client.on('entity_metadata', packet => {
      const body = own()
      if (!body || packet?.entityId !== body.actor.id) return
      const keys = bot.registry?.entitiesByName?.player?.metadataKeys
      const key = Array.isArray(keys) ? keys.indexOf('living_entity_flags') : -1
      if (key < 0 || !Array.isArray(packet.metadata)) return
      const rows = packet.metadata.filter(row => row?.key === key)
      if (!rows.length) return
      const value = rows[0].value
      serial++
      observation = rows.length === 1 && rows[0].type === 'byte' && Number.isInteger(value) &&
        value >= -128 && value <= 127 && bot.entity.metadata?.[key] === value
        ? {body, flags: value & 255, serial} : null
      const t = terminal
      if (t && same(t.body, body) && observation && serial > t.started &&
          t.released === null && selected() === t.hand && (observation.flags & 1) !== 0 &&
          ((observation.flags & 2) !== 0 ? 1 : 0) === t.hand) t.used = true
      changed()
    })
  })
  function releaseCurrent(command) {
    const t = terminal, f = flags()
    // Successful synchronous deactivate, an exact live body, and a fresh
    // readback of no local use writer. No missing server metadata is promoted
    // to an idle observation. A newly observed active state still blocks.
    return !!t && t.id === command.action_id && t.generation === generation &&
      t.ended && same(t.body, own()) && bot.usingHeldItem === false &&
      (f === null || (f & 1) === 0)
  }
  function serverReleased(command) {
    return releaseCurrent(command) && flags() !== null && (flags() & 1) === 0 &&
      observation.serial > terminal.released
  }
  return {
    read,
    invalidate() { generation++; observation = terminal = null },
    releaseCurrent,
    used(command) { return serverReleased(command) && terminal.used ? true : null },
    async perform(command, bound, current, markDispatched, markAuthorityReleased) {
      const body = own(), hand = selected(), startGeneration = generation
      const f = flags()
      if (!body || !current() || bound.stage !== 'ready' || hand !== 1 ||
          bound.defense?.defense_available !== true || bound.defense?.defense_active === true ||
          (f !== null && (f & 1) !== 0) || bot.usingHeldItem !== false ||
          typeof bot.activateItem !== 'function' || typeof bot.deactivateItem !== 'function')
        throw new Error('defense_unavailable')
      bound.stage = BRACE_EFFECT
      const t = {body, hand, generation, id: command.action_id, started: serial, released: null, ended: false, used: false}
      terminal = t
      const valid = () => generation === startGeneration && same(body, own()) && current()
      markDispatched()
      try {
        bot.activateItem(true)
        // Hold for a bounded interval; this is only input duration.
        await wait(350)
      } finally {
        if (!valid()) throw new Error('defense_body_changed')
        t.released = serial
        bot.deactivateItem()
        t.ended = true
        // Both synchronous writes returned, no deferred writer remains.
        markAuthorityReleased()
      }
      for (let i = 0; i < 10 && !releaseCurrent(command); i++) {
        if (!valid()) throw new Error('defense_body_changed')
        await wait(50)
      }
      if (!releaseCurrent(command)) throw new Error('defense_release_unconfirmed')
    }
  }
}
