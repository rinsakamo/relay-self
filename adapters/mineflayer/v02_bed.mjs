// One loaded cursor ray. Finding a bed is neither a registered site nor sleep/route permission.
const axes = ['x', 'y', 'z']

export function loadedLifeColumns (bot) {
  let level, loading
  let epoch = 0
  let qualified = new WeakSet()
  bot.once('inject_allowed', () => {
    const client = bot._client
    const enter = packet => {
      const name = packet?.worldState?.name
      const next = typeof name === 'string' && name ? name : null
      if (next === null || next !== level) qualified = new WeakSet()
      level = next
      epoch += 1
      loading = null
    }
    // Mineflayer 4.39 may reuse column objects on same-dimension level changes.
    // Only a full map applied by the existing plugin can qualify a column again.
    client.prependListener('login', enter)
    client.prependListener('respawn', enter)
    client.prependListener('map_chunk', ({ x, z }) => {
      loading = null
      if (!level || !bot.world || !Number.isSafeInteger(x) || !Number.isSafeInteger(z)) return
      qualified.delete(bot.world.getColumn(x, z))
      loading = { x, z }
    })
    bot.on('chunkColumnLoad', corner => {
      if (loading && corner.x === loading.x * 16 && corner.z === loading.z * 16) {
        loading.applied = true
      }
    })
    client.on('map_chunk', () => {
      if (loading?.applied) {
        const column = bot.world.getColumn(loading.x, loading.z)
        if (column) qualified.add(column)
      }
      loading = null
    })
  })

  return { level: () => level, epoch: () => epoch, has: at => qualified.has(bot.world?.getColumnAt(at)) }
}

export function visibleBed (bot, columns) {
  return () => {
    if (!columns.level()) return null
    try {
      const { position, height, pitch, yaw } = bot.entity
      if (![position.x, position.y, position.z, height, pitch, yaw].every(Number.isFinite)) {
        return null
      }
      let previous, selected
      const hit = bot.blockAtCursor(3, (block, ray) => {
        const at = block.position
        const from = previous ?? ray.pos.floored()
        if (!axes.every(k => Number.isSafeInteger(at[k]) && at[k] === ray.block[k]) ||
            !columns.has(at)) return true
        // WorldSync.raycast skips missing cells. A gap cannot prove line-of-sight.
        const steps = axes.reduce((n, k) => n + Math.abs(at[k] - from[k]), 0)
        if (steps !== (previous ? 1 : 0)) return true
        previous = at
        if (['air', 'cave_air'].includes(block.name) && block.shapes.length === 0) return false
        const point = ray.intersect(block.shapes, at)?.pos
        if (point && point.distanceTo(ray.pos) <= 3 && point.minus(ray.pos).dot(ray.dir) >= 0) {
          selected = block
        }
        return true
      })
      if (!hit || hit !== selected || !/^[a-z_]+_bed$/.test(hit.name) ||
          bot.isABed(hit) !== true) return null
      const { part, occupied } = hit.getProperties()
      const here = position.floored()
      if (part !== 'head' || occupied !== false ||
          axes.some(k => Math.abs(here[k] - hit.position[k]) > 2)) return null
      return hit
    } catch {
      return null
    }
  }
}


export function observeBed (bot, columns = loadedLifeColumns(bot)) {
  const find = visibleBed(bot, columns)
  return () => {
    try {
      const block = find()
      if (!block) return null
      const reachable = bot.canDigBlock(block)
      return typeof reachable === 'boolean' ? reachable : null
    } catch {
      return null
    }
  }
}
