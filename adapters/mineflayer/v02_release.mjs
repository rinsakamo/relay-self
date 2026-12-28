// One ordinary dirt from player storage, only under observed storage pressure.
import { checkedPlayerWindow } from './v02_player_window.mjs'

export const DROP_EFFECT = 'drop_dirt'
const slotRange = slot => Number.isInteger(slot) && slot >= 9 && slot <= 35
const equal = (a, b) => a?.length === b?.length && a?.every((n, i) => n === b[i])

export function isDropBinding ({ action_id: action, witness, target }) {
  return (target === undefined || typeof target === 'string' && /^[a-z0-9_]+:[0-9]{1,2}:[0-9]{1,2}$/.test(target)) && typeof witness === 'string' && witness.endsWith(':before') &&
    action === witness.slice(0, -7) + ':' + DROP_EFFECT
}

export function nativeRelease (bot, columns, snapshotNow, nextSequence, serverIncarnation,
  playerWindow = checkedPlayerWindow(bot)) {
  let active = null, settled = null, origin = null
  const scope = () => {
    const level = columns.level(), epoch = columns.epoch()
    return level && Number.isSafeInteger(epoch) && epoch > 0 ? { level, epoch } : null
  }
  const sameScope = witness => {
    const here = scope()
    return here && here.level === witness.level && here.epoch === witness.epoch &&
      witness.actor === bot.entity && bot.health > 0
  }
  const plainItem = item =>
    typeof item?.name === "string" && /^[a-z0-9_]+$/.test(item.name) && Number.isInteger(item.count) && item.count > 0 && item.count <= bot.registry?.items?.[item.type]?.stackSize && item.metadata === 0 &&
    item.type === bot.registry?.itemsByName?.[item.name]?.id && item.nbt == null &&
    Array.isArray(item.components) && item.components.length === 0 &&
    Array.isArray(item.removedComponents) && item.removedComponents.length === 0
  const windowReady = () =>
    bot._client.state === 'play' && bot.game?.gameMode === 'survival' &&
    bot.entity?.onGround === true && bot.isSleeping !== true &&
    playerWindow.ready()
  const clearNearby = snapshot => snapshot?.readiness?.nearby === true &&
    snapshot.nearby_entities_coverage?.truncated === false && snapshot.nearby_entities?.length === 0
  const signature = () => bot.inventory?.slots?.slice(9, 45).map(slot =>
    slot === null ? '-' : `${slot?.type}:${slot?.count}`
  )

  function candidates (snapshot) {
    if (!scope() || !clearNearby(snapshot) || !windowReady() ||
        !bot.inventory.slots.slice(9, 45).every(item =>
          Number.isSafeInteger(item?.count) && item.count > 0 &&
          item.count <= bot.registry?.items?.[item.type]?.stackSize)) return []
    return bot.inventory.slots.flatMap((item,slot)=>slotRange(slot)&&plainItem(item)?[`${item.name}:${slot}:${item.count}`]:[])
  }

  function invalidate () {
    origin = settled = null
    if (active !== null) {
      active.revoked = true
      active.cancelSync?.()
    }
  }

  bot.once('inject_allowed', () => bot._client.prependListener('start_configuration', invalidate))
  bot.on('forcedMove', invalidate)

  async function syncInventory (ticket, current) {
    if (!current() || !windowReady()) throw new Error('drop_window_unavailable')
    const abort = new AbortController()
    ticket.cancelSync = () => abort.abort()
    try {
      return await playerWindow.sync(() => current() && windowReady(), signature, abort.signal)
    } catch (error) {
      throw new Error(abort.signal.aborted ? 'drop_scope_retired' : 'drop_inventory_unconfirmed', { cause: error })
    } finally {
      ticket.cancelSync = null
    }
  }

  return {
    invalidate,
    cancelRequest (command, witness) {
      if (witness?.id !== command.witness || !isDropBinding(command)) return
      if (witness.stage === 'ready') witness.stage = 'drop_cancelled'
      if (origin?.request === witness.id) origin = null
      if (active?.witness === witness) invalidate()
      if (settled?.witness === witness) settled = null
    },
    read (snapshot, request, sequence) {
      const before = typeof request === 'string' && request.endsWith(':before')
      if (before) origin = null
      const here = scope()
      if (!here) return null
      const offers = candidates(snapshot)
      const legacy = offers.find(t=>t.startsWith("dirt:")&&t.endsWith(":1"))
      const slot = legacy ? Number(legacy.split(":")[1]) : null
      if (before && offers.length) {
        origin = { ...here, request, offers, actor: bot.entity,
          position: bot.entity.position.clone(), health: bot.health }
      }
      const done = settled
      const suffix = typeof request === 'string' && /:after:[0-4]$/.test(request)
      let readback = null
      if (done && suffix && sameScope(done) && windowReady() &&
          request.slice(0, -8) === done.witness.id.slice(0, -7) &&
          snapshot.readiness?.nearby === true && !snapshot.nearby_entities_coverage.truncated &&
          snapshot.nearby_entities.length === 1 && equal(done.after, signature())) {
        const d = snapshot.observed_objects?.drops?.find(d =>
          d.item === done.item && d.born_seq >= done.from && d.born_seq <= sequence
        )
        const row = snapshot.nearby_entities[0], entity = d && bot.entities?.[d.entity_id]
        if (d && row.id === d.entity_id && row.name === 'item' && row.distance <= 3 &&
            entity && entity.position.distanceTo(done.position) <= 3 &&
            serverIncarnation(entity)?.bornAt === d.born_seq) {
          try {
            const item = entity.getDroppedItem()
            if (plainItem(item) && item.name === done.item && item.count === done.count) {
              readback = { witness: done.witness.id, slot: done.slot, entity_id: d.entity_id, born_seq: d.born_seq, ...(done.generic ? {item:done.item,count:done.count} : {}) }
            }
          } catch {
            // Bad metadata does not certify a dropped material.
          }
        }
      }
      return { ...here, slot, offers, readback }
    },
    async perform (command, witness, allowed, markDispatched = () => {}, markAuthorityReleased = () => {}) {
      const initial = origin
      const selected = command.target ?? (slotRange(witness?.release?.slot) ? `dirt:${witness.release.slot}:1` : null)
      const parts = selected?.split(":") ?? []
      const item = parts[0], slot = Number(parts[1]), count = Number(parts[2])
      const stillAt = anchor => sameScope(anchor) && bot.health >= anchor.health &&
        bot.entity.position.distanceTo(anchor.position) <= 0.05
      if (active || !initial || !slotRange(slot) ||
          witness.id !== command.witness || witness.stage !== 'ready' ||
          initial.request !== witness.id || !initial.offers.includes(selected) ||
          (command.target !== undefined && !witness.release?.offers?.includes(selected)) ||
          initial.level !== witness.release.level || initial.epoch !== witness.release.epoch ||
          !isDropBinding(command) || !allowed() || origin !== initial || !stillAt(initial)) {
        throw new Error('drop_not_armed')
      }
      // Consume the original :before origin. A late decision may not rebase a
      // physical write onto the actor's new home, even in the same world.
      origin = null
      const mark = { ...initial, witness, slot, item, count, generic: command.target !== undefined }
      const current = () => allowed() && active === mark && !mark.revoked && stillAt(mark)
      witness.stage = DROP_EFFECT
      active = mark
      settled = null
      try {
        const before = await syncInventory(mark, current)
        const published = new Map(witness.inventory.filter(row => row.slot >= 9 && row.slot <= 44)
          .map(row => [row.slot, `${bot.registry.itemsByName[row.name]?.id}:${row.count}`]))
        if (!current() || !candidates(snapshotNow()).includes(selected) || published.size !== 36 ||
            !before.every((value, i) => value === published.get(i + 9))) {
          throw new Error('stale_drop_slot')
        }
        mark.from = nextSequence()
        // The stock adapter's pre-send wait is only for hotbar slots >=36.
        // This one main-inventory Q click has no cursor/equip/next-click step.
        markDispatched()
        await bot.clickWindow(slot, count === 1 ? 0 : 1, 4)
        const after = await syncInventory(mark, current)
        const expected = before.slice()
        expected[slot - 9] = '-'
        if (!equal(after, expected)) throw new Error('drop_delta_unconfirmed')
        settled = { ...mark, after }
      } finally {
        active = null
        // All pinned player-slot writes/readback calls have returned.
        markAuthorityReleased()
      }
    }
  }
}
