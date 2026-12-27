// Observe the pinned 1.21.8 complete player-window packet after Mineflayer
// applies it. A client updateSlot or resolved click does not prove a result.
export function checkedPlayerWindow (bot, timeoutMs = 1500) {
  let pending = null
  let ended = false
  function ready () {
    const w = bot.inventory
    return !ended && bot.currentWindow == null && w?.id === 0 && w.slots?.length === 46 &&
      w.selectedItem == null && w.slots.slice(0, 5).every(item => item === null)
  }
  bot.once('inject_allowed', () => bot._client.on('window_items', packet => {
    const query = pending
    if (!query || bot.inventory !== query.window || !query.current() || packet.windowId !== 0 ||
        !ready() || packet.carriedItem?.itemCount !== 0 || packet.items?.length !== 46) return
    if (packet.items.every((wire, i) => {
      const item = bot.inventory.slots[i]
      return wire?.itemCount === 0 ? item === null
        : Number.isSafeInteger(wire?.itemCount) && wire.itemCount > 0 &&
          item?.type === wire.itemId && item?.count === wire.itemCount
    })) query.finish(query.project())
  }))
  bot.on('end', () => {
    ended = true
    pending?.finish(null)
  })
  return {
    ready,
    async sync (current, project, signal = null) {
      if (pending || signal?.aborted || !current() || !ready()) throw new Error('player_window_unavailable')
      const query = { window: bot.inventory, current, project, finish: null }
      const reply = new Promise(resolve => { query.finish = resolve })
      pending = query
      const abort = () => query.finish(null)
      signal?.addEventListener('abort', abort, { once: true })
      const timer = setTimeout(() => query.finish(null), timeoutMs)
      try {
        // Identical to pinned inventory.js's _syncWindow for this empty-cursor
        // player window. End a drag that never started with an impossible state
        // ID: no inventory edit, only an authoritative full-window readback.
        // Own and clear the timer; the pinned once() lingers for 20 seconds.
        bot._client.write('window_click', {
          windowId: 0, stateId: -1, slot: -999, mouseButton: 2, mode: 5,
          changedSlots: [], cursorItem: { itemCount: 0, components: [], removeComponents: [] }
        })
        const view = await reply
        if (view == null || signal?.aborted || bot.inventory !== query.window || !current() || !ready() ||
            JSON.stringify(view) !== JSON.stringify(project())) {
          throw new Error('unconfirmed_player_window')
        }
        return view
      } finally {
        clearTimeout(timer)
        signal?.removeEventListener('abort', abort)
        pending = null
      }
    }
  }
}
