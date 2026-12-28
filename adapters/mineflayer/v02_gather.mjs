import { terrainDig, terrainWall } from './v02_terrain_wall.mjs'
// Single observation/effect owner in the existing bridge. Vanilla collects at
// collision; the only outgoing gameplay operation is one bounded observed-cell dig.
const sameCell = (a, b) => a && b && a.x === b.x && a.y === b.y && a.z === b.z
const sameColumn = (a, b) =>
  Math.floor(a.x / 16) === Math.floor(b.x / 16) && Math.floor(a.z / 16) === Math.floor(b.z / 16)
const maxDigMs = 6500
function exactDroppedItem(bot, entity, item) {
  try { return typeof item === 'string' && !!bot.registry?.itemsByName?.[item] && entity?.getDroppedItem?.()?.name === item } catch { return false }
}
function safeDigCell(bot, columns, at, wall) {
  const p = bot.entity.position
  // Do not remove support or any cell in the actor's own column.
  if (at.y < Math.floor(p.y) || at.x === Math.floor(p.x) && at.z === Math.floor(p.z)) return false
  if (wall && !terrainWall(bot, columns, at)) return false
  const above = at.offset(0, 1, 0)
  if (!columns.has(above)) return false
  const upper = bot.blockAt(above, false)
  // Unknown / fluids / gravity blocks above are not a safe removal.
  if (!upper || !bot.registry?.blocksByName?.[upper.name] || /(?:^|_)(?:sand|gravel|concrete_powder|anvil)$/.test(upper.name) || ['water','lava','powder_snow','suspicious_sand','suspicious_gravel','dragon_egg'].includes(upper.name) || [true, 'true'].includes(upper.getProperties?.()?.waterlogged)) return false
  return true
}
const underReach = (bot, at) =>
  at.offset(0.5, 0.5, 0.5).distanceTo(bot.entity.position.offset(0, 1.6, 0)) <= 4

export function gatherObserver (bot, columns, environment, inventory, ready, mode) {
  let current = null, active = null
  const live = mark => ready() && mark !== null && bot.entity === mark.actor &&
    bot.game?.gameMode === 'survival' && bot.entity.onGround === true &&
    mark.level === columns.level() && mark.epoch === columns.epoch()
  const clean = (mark) => {
    if (active !== mark) return
    active = null  // A failed STOP is not authority to write it again.
    for (const [source, event, check] of checks) source.removeListener(event, check)
    if (bot.targetDigBlock?.position.equals(mark.block.position)) bot.stopDigging()
  }
  function cancel () {
    current = null
    if (active !== null) active.abort('dig_body_unavailable')
  }
  function watchDig () {
    const dig = active
    if (dig !== null && (!live(dig) ||
        bot.entity.position.distanceTo(dig.position) > 0.05 ||
        bot.health < dig.health || !columns.has(dig.block.position) ||
        !underReach(bot, dig.block.position) ||
        !safeDigCell(bot, columns, dig.block.position, dig.wall))) {
      // ready() can synchronously retire this same actor and cancel its dig.
      if (active === dig) dig.abort('dig_scope_changed')
    }
  }
  function watchUnload (corner) {
    // A missing column can suspend physicsTick before the stock DIG timer.
    if (active && (!Number.isFinite(corner?.x) || !Number.isFinite(corner?.z) ||
        sameColumn(corner, active.block.position) || sameColumn(corner, active.position))) {
      active.abort('dig_column_unloaded')
    }
  }
  const interruptDig = () => active?.abort('dig_scope_changed')
  const checks = [
    [bot, 'physicsTick', watchDig], [bot, 'health', watchDig], [bot, 'game', watchDig],
    [bot, 'chunkColumnUnload', watchUnload], [bot, 'forcedMove', interruptDig],
    [bot._client, 'start_configuration', interruptDig]
  ]

  function confirmServerCell (location, state) {
    const dig = current?.dig
    if (!dig || !live(current) || !sameCell(location, dig.block.position)) return
    const block = columns.has(dig.block.position) ? bot.blockAt(dig.block.position, false) : null
    const confirmed = Number.isSafeInteger(state) && block?.stateId === state
    dig.air = confirmed && block.name === 'air' &&
      state === bot.registry?.blocksByName?.air?.defaultState
    // Mineflayer only settles its local timer on AIR. An authoritative
    // replacement (even a different state of the same kind) otherwise leaves
    // its FINISH queued against whatever now occupies this cell.
    if (active === dig && !dig.air &&
        (!confirmed || block.name !== dig.block.name || state !== dig.initialState)) {
      dig.abort('dig_target_changed')
    }
  }

  bot.once('inject_allowed', () => {
    // Runs after the stock blocks plugin has applied this server packet.
    // Never source a verdict from diggingCompleted / local _updateBlockState.
    bot._client.on('block_change', packet => confirmServerCell(packet?.location, packet?.type))
    bot._client.on('multi_block_change', packet => {
      const at = current?.dig?.block.position
      const section = packet?.chunkCoordinates
      const records = packet?.records
      if (!at || !section || !Array.isArray(records) || records.length > 4096 ||
          !['x', 'y', 'z'].every(axis => Math.floor(at[axis] / 16) === section[axis])) return
      const offset = ((at.x & 15) << 8) | ((at.z & 15) << 4) | (at.y & 15)
      const matches = records.filter(record => Number.isSafeInteger(record) && (record & 4095) === offset)
      if (matches.length) confirmServerCell(at, matches.length === 1 ? Math.floor(matches[0] / 4096) : null)
    })
    bot._client.on('collect', packet => {
      const mark = current
      if (!live(mark) || packet?.collectorEntityId !== mark.actor.id ||
          !Number.isSafeInteger(packet.pickupItemCount) || packet.pickupItemCount <= 0 ||
          packet.pickupItemCount > 64) return
      const d = mark.drops.get(packet.collectedEntityId)
      if (!d || inventory.serverIncarnation(d.entity) !== d.birth ||
          bot.entities?.[d.entity.id] !== d.entity) return
      try {
        if (d.entity.getDroppedItem()?.name !== d.item) return
      } catch {
        return  // Metadata became unknown; no item identity is inferred.
      }
      // Refuse duplicate/partial ambiguity for the same witnessed incarnation.
      const id = d.entity.id
      mark.collected.set(id, mark.collected.has(id) ? null : {
        entity_id: id, born_seq: d.birth.bornAt, count: packet.pickupItemCount
      })
    })
  })

  return {
    cancel,
    cancelRequest ({ action_id: action, witness }) {
      if (current?.id !== witness || action !== witness.slice(0, -7) + ':dig_block') return
      // Can arrive before queued DIG is dispatched or during its awaited timer.
      // In both cases retiring the exact witness prevents any new send.
      if (active !== null) active.abort('dig_canceled')
      else current = null
    },
    before (id, snapshot) {
      if (!id?.endsWith(':before')) return
      current = null
      const objects = snapshot.observed_objects
      if (!objects || snapshot.readiness?.hand !== true || snapshot.readiness?.nearby !== true ||
          snapshot.nearby_entities_coverage.truncated) return
      const mark = { id, actor: bot.entity, level: objects.level, epoch: objects.epoch,
        blocks: objects.blocks, adjacentWalls: objects.adjacent_walls ?? [],
        drops: new Map(), collected: new Map(), dig: null }
      if (!live(mark)) return
      if (mode !== 'dig') {
        for (const d of objects.drops) {
          const entity = bot.entities?.[d.entity_id]
          const birth = inventory.serverIncarnation(entity)
          if (entity && exactDroppedItem(bot, entity, d.item) && birth?.bornAt === d.born_seq &&
              entity.position.distanceTo(bot.entity.position) <= 0.8) {
            mark.drops.set(d.entity_id, { entity, birth, item: d.item })
          }
        }
      }
      current = mark
    },
    proof (id) {
      const mark = current
      if (!live(mark) || typeof id !== 'string' ||
          !id.startsWith(mark.id.slice(0, -7) + ':after:')) return null
      const dig = mark.dig, collected = [...mark.collected.values()].filter(Boolean)
      const at = dig?.block.position
      const removed = dig?.completed && dig.air && columns.has(at) &&
        bot.blockAt(at, false)?.name === 'air' ? [at.x, at.y, at.z] : null
      if (removed === null && !collected.length) return null
      return { witness: mark.id, level: mark.level, epoch: mark.epoch, removed, collected }
    },
    async dig (command, witness, moving, markDispatched = () => {}, markAuthorityReleased = () => {}) {
      const mark = current
      if (mode === 'acquire' || !live(mark) || mark.id !== command.witness ||
          command.action_id !== mark.id.slice(0, -7) + ':dig_block' ||
          witness?.id !== mark.id || witness?.stage !== 'ready' || mark.dig || active || moving ||
          !inventory.handKnown() || bot.targetDigBlock) throw new Error('dig_unavailable')
      const at = bot.entity.position.scaled(0).offset(...command.cell)
      const wall = mark.adjacentWalls.find(b => sameCell(b, at) && terrainDig.has(b.block))
      const observed = wall ?? mark.blocks.find(b => sameCell(b, at))
      if (!observed || !safeDigCell(bot, columns, at, !!wall)) throw new Error('dig_visibility_lost')
      const material = observed?.block
      const seen = b => b.block === material && sameCell(b, at)
      const sight = environment.read()
      if (!(wall ? (sight.adjacentWalls ?? []) : sight.blocks).some(seen) || !columns.has(at)) {
        throw new Error('dig_visibility_lost')
      }
      const block = bot.blockAt(at, false)
      if (block?.name !== material || !bot.registry?.blocksByName?.[material] || !Number.isSafeInteger(block.stateId) ||
          !underReach(bot, at) || !bot.canDigBlock(block) ||
          !Number.isFinite(bot.digTime(block)) || bot.digTime(block) > maxDigMs - 500) {
        throw new Error('dig_block_unavailable')
      }
      witness.stage = 'dig_block'
      const dig = mark.dig = {
        actor: mark.actor, level: mark.level, epoch: mark.epoch, block, initialState: block.stateId, wall: !!wall,
        position: bot.entity.position.clone(), health: bot.health, air: false, completed: false
      }
      active = dig
      let timer
      const canceled = new Promise((_resolve, reject) => {
        dig.abort = reason => {
          if (current === mark) current = null
          try {
            clean(dig)
          } catch {
            bot.quit('gather stop failed')
          } finally {
            reject(new Error(reason))
          }
        }
        timer = setTimeout(() => dig.abort('dig_deadline'), maxDigMs)
      })
      try {
        for (const [source, event, check] of checks) source.prependListener(event, check)
        // Ignore internal re-aim so there is no await before the plugin sends
        // its native START; the existing loaded rays just rechecked the cell.
        markDispatched()
        await Promise.race([bot.dig(block, 'ignore'), canceled])
        if (mark !== current || !live(mark) || bot.targetDigBlock !== null) {
          throw new Error('dig_completion_unconfirmed')
        }
        dig.completed = true
      } finally {
        clearTimeout(timer)
        clean(dig)
      }
      // Pinned Mineflayer's fulfilled dig promise clears its FINISH timer,
      // swing interval and exact block listener. Cancellation/rejection must
      // not take this path: the race above may not have joined that writer.
      // Completion of the local writer is NOT independent removal evidence.
      if (active === null && dig.completed && current === mark &&
          bot.targetDigBlock === null && live(mark)) markAuthorityReleased()
    }
  }
}
