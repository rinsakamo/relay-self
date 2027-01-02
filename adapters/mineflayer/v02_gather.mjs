import { terrainWall } from './v02_terrain_wall.mjs'
// Single observation/effect owner in the existing bridge. Vanilla collects at
// collision; the only outgoing gameplay operation is one bounded observed-cell dig.
const sameCell = (a, b) => a && b && a.x === b.x && a.y === b.y && a.z === b.z
const sameColumn = (a, b) =>
  Math.floor(a.x / 16) === Math.floor(b.x / 16) && Math.floor(a.z / 16) === Math.floor(b.z / 16)
const maxDigMs = 6500
// Pinned 4.39.0 stopDigging synchronously clears its FINISH/swing timers
// and cancels the exact diggingTask.promise. Bound the join of its original
// outer async dig call; timeout is lack of proof, never a release.
const maxDigStopJoinMs = 100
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

// Same loaded, safe, reachable physical predicate is used for observation
// and the final before-effect read, including ordinary non-solid plants.
export function digQualification(bot, columns, at, material, wall=false, report=()=>{}) {
  const unavailable = reason => { report(reason); return null }
  try {
    if (!columns.has(at)) return unavailable('column')
    if (!safeDigCell(bot, columns, at, wall)) return unavailable('cell_safety')
    if (!underReach(bot, at)) return unavailable('reach')
    const block = bot.blockAt(at, false)
    if (block?.name !== material || !bot.registry?.blocksByName?.[material] ||
        !Number.isSafeInteger(block.stateId)) return unavailable('block_identity')
    if (bot.canDigBlock(block) !== true) return unavailable('can_dig_block')
    const ms = bot.digTime(block)
    if (!Number.isFinite(ms) || ms < 0) return unavailable('unreadable_duration')
    if (ms > maxDigMs - 500) return unavailable('duration')
    const tool = bot.heldItem?.type ?? -1
    if (!Number.isSafeInteger(tool)) return unavailable('tool_identity')
    return { block, signature: [block.stateId, tool, ms] }
  } catch { return unavailable('unreadable') }
}

export function gatherObserver (bot, columns, environment, inventory, ready, mode) {
  let current = null, active = null, generation = 0
  const live = mark => ready() && mark !== null && bot.entity === mark.actor &&
    bot.game?.gameMode === 'survival' && bot.entity.onGround === true &&
    mark.level === columns.level() && mark.epoch === columns.epoch()
  const sameWriterTransport = dig => bot._client === dig.client &&
    bot._client?.socket === dig.socket && bot._client?.serializer === dig.serializer
  const sameWriterScope = dig => {
    try {
      return bot.entity === dig.actor && bot.world === dig.world &&
        columns.level() === dig.level && columns.epoch() === dig.epoch &&
        sameWriterTransport(dig) && bot._client?.state === dig.clientState
    } catch { return false }
  }
  const quitUnconfirmed = reason => {
    try { bot.quit?.(reason) } catch {} // network failure is not release
  }
  const detachChecks = dig => {
    if (active !== dig || dig.detached) return
    dig.detached = true
    for (const [source, event, check] of checks) source.removeListener(event, check)
  }
  const stopOwned = dig => {
    if (active !== dig || !dig.started || dig.stopAttempted || bot.targetDigBlock === null) return
    dig.stopAttempted = true
    // The pinned plugin installs a closure per dig, capturing its block,
    // timer and task. Never STOP another closure or a replacement object
    // at the same coordinates, nor send against another transport. Even
    // an old-scope exact writer must be stopped on its original client to
    // prevent a delayed FINISH; that does not release the new scope.
    if (bot.targetDigBlock !== dig.block || bot.stopDigging !== dig.stop ||
        typeof dig.stop !== 'function') return
    if (!sameWriterTransport(dig)) {
      quitUnconfirmed('gather transport changed before stop')
      return
    }
    try {
      const retainedScope = sameWriterScope(dig)
      dig.stop.call(bot)
      // Successful return alone is insufficient. Verify the closure is
      // retired and the exact pre-dispatch method was replaced. A generic
      // rejection, an unjoined task, or a foreign writer is still HOLD.
      if (retainedScope && sameWriterScope(dig) && dig.stop !== dig.previousStop &&
          bot.stopDigging !== dig.stop && bot.targetDigBlock === null && bot.targetDigFace === null) {
        dig.stoppedHandle = bot.stopDigging
        dig.stopConfirmed = true
      }
    } catch {
      quitUnconfirmed('gather stop failed')
    }
  }
  const clean = dig => {
    if (active !== dig) return
    detachChecks(dig)
    try { stopOwned(dig) }
    finally { active = null } // never repeat a failed STOP
  }
  async function joinStopped(writer) {
    let timer
    try {
      return await Promise.race([writer, new Promise(resolve => {
        timer = setTimeout(() => resolve(null), maxDigStopJoinMs)
      })])
    } finally { clearTimeout(timer) }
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

  })

  return {
    noteCollection(fact,duplicate=false) {
      const mark=current, proof=fact?.collection
      if (!live(mark) || !proof || fact.collector_id!==mark.actor.id ||
          fact.level!==mark.level || fact.epoch!==mark.epoch) return
      const d=mark.drops.get(proof.entity_id)
      if (!d || d.item!==proof.item || d.birth.bornAt!==proof.born_seq ||
          bot.entities?.[proof.entity_id]!==d.entity || inventory.serverIncarnation(d.entity)!==d.birth) return
      mark.collected.set(proof.entity_id, duplicate || mark.collected.has(proof.entity_id) ? null :
        {entity_id:proof.entity_id,born_seq:proof.born_seq,count:proof.count})
    },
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
      generation++
      current = null
      const objects = snapshot.observed_objects
      if (!objects || snapshot.readiness?.hand !== true || snapshot.readiness?.nearby !== true ||
          snapshot.nearby_entities_coverage.truncated) return
      const mark = { id, generation, actor: bot.entity, level: objects.level, epoch: objects.epoch,
        blocks: objects.blocks, grants: objects.dig_grants, adjacentWalls: objects.adjacent_walls ?? [],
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
      const wall = mark.adjacentWalls.find(b => sameCell(b, at))
      const observed = wall ?? mark.blocks.find(b => sameCell(b, at))
      if (!observed || !safeDigCell(bot, columns, at, !!wall)) throw new Error('dig_visibility_lost')
      const material = observed?.block
      const seen = b => b.block === material && sameCell(b, at)
      const sight = environment.read()
      if (!(wall ? (sight.adjacentWalls ?? []) : sight.blocks).some(seen) || !columns.has(at)) {
        throw new Error('dig_visibility_lost')
      }
      let reason
      const qualified = digQualification(bot, columns, at, material, !!wall, code => { reason = code })
      const grant = mark.grants?.find(row => sameCell(row, at) && row.block === material)
      if (!qualified || (mark.grants !== undefined &&
          (!grant || grant.signature.some((value, i) => value !== qualified.signature[i])))) {
        throw new Error('dig_block_unavailable:' + (reason ?? 'grant_changed'))
      }
      const { block } = qualified
      witness.stage = 'dig_block'
      const dig = mark.dig = {
        actor: mark.actor, level: mark.level, epoch: mark.epoch, block, initialState: block.stateId, wall: !!wall,
        position: bot.entity.position.clone(), health: bot.health, air: false, completed: false,
        world: bot.world, client: bot._client, socket: bot._client?.socket,
        serializer: bot._client?.serializer, clientState: bot._client?.state,
        previousStop: bot.stopDigging, started: false, stop: null, stopAttempted: false,
        stopConfirmed: false, stoppedHandle: null, abortReason: null, detached: false
      }
      active = dig
      let timer
      const canceled = new Promise(resolve => {
        dig.abort = reason => {
          if (active !== dig || dig.abortReason !== null) return
          dig.abortReason = reason
          if (current === mark) current = null
          detachChecks(dig)
          // STOP synchronously *requests* termination; only the original
          // writer's joined terminal below certifies it. Remain active so
          // a second DIG cannot cross this pending join.
          try { stopOwned(dig) }
          finally { resolve({kind:'canceled'}) }
        }
        timer = setTimeout(() => dig.abort('dig_deadline'), maxDigMs)
      })
      const bindingCurrent = () => sameWriterScope(dig) && mark.generation === generation &&
        witness.id === mark.id && witness.stage === 'dig_block' && bot.targetDigBlock === null &&
        (current === mark || current === null && dig.abortReason !== null)
      const joinedNormal = result => result?.kind === 'fulfilled' && !dig.stopAttempted &&
        bot.stopDigging === dig.stop
      const joinedStop = result => dig.stopConfirmed && result?.kind === 'rejected' &&
        result.error instanceof Error && result.error.message === 'Digging aborted' &&
        bot.stopDigging === dig.stoppedHandle && bot.targetDigFace === null
      let joined
      try {
        for (const [source, event, check] of checks) source.prependListener(event, check)
        if (dig.abortReason !== null) throw new Error(dig.abortReason)
        // Ignore internal re-aim so there is no await before the plugin sends
        // its native START. Capture this invocation's STOP closure BEFORE
        // joining or accepting any cancellation result.
        markDispatched()
        let task
        try { task = bot.dig(block, 'ignore') }
        finally { dig.started = true; dig.stop = bot.stopDigging }
        const writer = Promise.resolve(task).then(
          () => ({kind:'fulfilled'}), error => ({kind:'rejected',error}))
        if (dig.abortReason !== null) stopOwned(dig)
        joined = await Promise.race([writer, canceled])
        if (dig.abortReason !== null) {
          // Never allow Promise.race's canceled branch to hide a live
          // writer. The original rejection/fulfillment must actually settle.
          if (joined.kind === 'canceled') joined = await joinStopped(writer)
          throw new Error(dig.abortReason)
        }
        if (joined.kind !== 'fulfilled') throw joined.error
        const stillLive = live(mark) // readiness may synchronously cancel
        if (mark !== current || !stillLive || dig.abortReason !== null || bot.targetDigBlock !== null) {
          throw new Error(dig.abortReason ?? 'dig_completion_unconfirmed')
        }
        dig.completed = true
      } finally {
        clearTimeout(timer)
        clean(dig)
        // A fulfilled original call or the pinned exact STOP-and-joined
        // rejection establishes writer termination only. A cancellation
        // still rejects, never marks removal; bridge correlates the actor,
        // request, current transport and fresh independent release read.
        if (active === null && bindingCurrent() && (joinedNormal(joined) || joinedStop(joined)))
          markAuthorityReleased()
      }

    }
  }
}
