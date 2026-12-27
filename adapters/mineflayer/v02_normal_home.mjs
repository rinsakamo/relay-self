// A local usable bed-area anchor from a completed observed sleep only.
// This is not a roof/shelter assertion, saved HOME, or travel-time estimate.
import { terrain } from './v02_route.mjs'

const offsets = {north:[0,1], south:[0,-1], west:[1,0], east:[-1,0]}
const same = (a,b) => a && b && a.x===b.x && a.y===b.y && a.z===b.z

export function normalHome(bot, columns, currentActor) {
  let home = null
  function usable(witness) {
    try {
      if (!witness || witness.actor !== currentActor() || witness.world !== bot.world ||
          witness.level !== columns.level() || witness.epoch !== columns.epoch() ||
          bot.game?.dimension !== 'overworld') return false
      const { cell, bed, name, facing } = witness
      const offset = offsets[facing]
      if (!offset || !columns.has(bed)) return false
      const head = bot.blockAt(bed, false)
      const hp = head?.getProperties()
      const footAt = bed.offset(offset[0],0,offset[1])
      if (!columns.has(footAt)) return false
      const foot = bot.blockAt(footAt,false)
      const fp = foot?.getProperties()
      return same(head?.position,bed) && same(foot?.position,footAt) &&
        head.name === name && hp?.part === 'head' && hp.facing === facing && hp.occupied === false &&
        foot.name === name && fp?.part === 'foot' && fp.facing === facing && fp.occupied === false &&
        !!terrain(bot,p=>columns.has(p),true).standing(cell)
    } catch { return false }
  }
  function capture(hit) {
    const actor=currentActor(), p=bot.entity?.position
    if (!actor || !p || !Number.isSafeInteger(p.y) || bot.entity.onGround!==true ||
        !hit?.position || !/^[a-z_]+_bed$/.test(hit.name)) return null
    const witness = {
      actor, world:bot.world, level:columns.level(), epoch:columns.epoch(),
      cell:p.floored(), bed:hit.position.offset(0,0,0), name:hit.name,
      facing:hit.getProperties().facing
    }
    return usable(witness) ? witness : null
  }
  // Caller owns the matched sleep+wake observation; do not record mere sight.
  function completed(witness) {
    if (witness && witness.actor === currentActor() && witness.world === bot.world &&
        witness.level === columns.level() && witness.epoch === columns.epoch()) home = witness
  }
  return {
    capture, completed, clear:()=>{home=null},
    current:()=>usable(home) ? {x:home.cell.x,y:home.cell.y,z:home.cell.z} : null
  }
}
