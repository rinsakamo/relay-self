// Local observed geometry only: no ownership, threat, route, or PLACE/DIG grant.
// The exact current body scope is supplied by the observation envelope.
import { terrain } from './v02_route.mjs'

const radius = 2
const directions = [['north',0,-1], ['south',0,1], ['west',-1,0], ['east',1,0]]
const key = p => `${p.x}:${p.y}:${p.z}`
const cell = p => [p.x,p.y,p.z]
const full = b => b?.shapes?.some(box => box.length===6 && box.every((v,i)=>v===[0,0,0,1,1,1][i]))===true
const and = (a,b) => a===false || b===false ? false : a===null || b===null ? null : true
const kindOf = name => name.endsWith('_bed') ? 'bed' :
  ['chest','trapped_chest','barrel'].includes(name) ? 'container' :
    ['crafting_table','stonecutter','smithing_table','cartography_table','loom','grindstone'].includes(name) ? 'workstation' :
      ['furnace','blast_furnace','smoker'].includes(name) ? 'furnace' : null

export function shelterGeometry(bot, columns) {
  try {
    const entity=bot.entity, level=columns.level(), epoch=columns.epoch()
    const p=entity?.position
    if (!level || !Number.isSafeInteger(epoch) || epoch<=0 || entity?.onGround!==true ||
        !Number.isFinite(p?.x) || !Number.isSafeInteger(p?.y) || !Number.isFinite(p?.z)) return null
    const anchor=p.floored(), cache=new Map()
    // Up to 25 columns × 6 levels and no remote or stale block access.
    const inside=q=>Math.abs(q.x-anchor.x)<=radius && Math.abs(q.z-anchor.z)<=radius
    function at(q) {
      const k=key(q)
      if(cache.has(k)) return cache.get(k)
      if(!inside(q) || q.y<anchor.y-1 || q.y>anchor.y+4) return null
      const b=columns.has(q) ? bot.blockAt(q,false) : null
      const valid=b?.position?.x===q.x && b.position.y===q.y && b.position.z===q.z
      const block=valid ? b : null
      cache.set(k,block)
      return block
    }
    const geometry=terrain({registry:bot.registry,blockAt:at}, q=>inside(q), true)
    const air=q=>{const s=geometry.cell(q);return s===null?null:s==='air'}
    const support=q=>{const s=geometry.cell(q);return s===null?null:s!=='air'&&s!=='blocked'}
    const solid=q=>{const s=geometry.cell(q);return s===null?null:full(at(q))}
    const floor=q=>support(q.offset(0,-1,0))
    const headroom=q=>and(air(q),air(q.offset(0,1,0)))
    const standing=q=>and(floor(q),headroom(q))
    // Cover is overhead full-block collision geometry, not weather/hostile safety.
    const coverCells=[2,3,4].map(y=>solid(anchor.offset(0,y,0)))
    const cover=coverCells.includes(true)?true:coverCells.includes(null)?null:false
    const queue=standing(anchor)===true?[anchor]:[], seen=new Set(queue.map(key)), boundary=[]
    for(let i=0;i<queue.length;i++){
      const q=queue[i]
      for(const [direction,dx,dz] of directions){
        const next=q.offset(dx,0,dz)
        let state='EDGE'
        if(inside(next)){
          if(standing(next)===true){if(!seen.has(key(next))){seen.add(key(next));queue.push(next)};continue}
          // OPEN is a confirmed open two-high face, including floor gaps. A
          // partial/one-high obstruction is neither a solid wall nor open.
          const wall=and(solid(next),solid(next.offset(0,1,0)))
          state=wall===true?'SOLID':headroom(next)===true?'OPEN':'UNKNOWN'
        }
        boundary.push({cell:cell(q),direction,state})
      }
    }
    const fixtures=[]
    for(let dx=-radius;dx<=radius;dx++)for(let dz=-radius;dz<=radius;dz++)for(let dy=-1;dy<=2;dy++){
      const q=anchor.offset(dx,dy,dz), b=at(q)
      if(typeof b?.name!=='string'||geometry.cell(q)===null)continue
      const kind=kindOf(b.name)
      if(kind)fixtures.push({cell:cell(q),kind,block:b.name})
    }
    // Check scope again. No cross-epoch geometry facts.
    if(bot.entity!==entity || columns.level()!==level || columns.epoch()!==epoch)return null
    return {level,epoch,anchor:cell(anchor),floor:floor(anchor),headroom:headroom(anchor),cover,
      connected:queue.map(cell), boundary, fixtures}
  }catch{return null}
}
