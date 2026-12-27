// Temporary evidence of our own positively observed placement, not ownership,
// access control, a durable home, or authority to open or transfer a menu.
// One latest single chest only. The caller must certify the existing PLACE
// result and pass only a currently independently verified server menu receipt.
import { menuPlacement } from './v02_menu_receipt.mjs'
const integer = Number.isSafeInteger
const xyz = p => p && integer(p.x) && integer(p.y) && integer(p.z)
const same = (a,b) => xyz(a) && xyz(b) && a.x===b.x && a.y===b.y && a.z===b.z
const column = (a,x,z) => Math.floor(a.x/16)===x && Math.floor(a.z/16)===z

// This Symbol exists only on an independently decoded current server
// receipt, absent from host JSON. A historical coordinate is never proof.
export function serverPlacedChest(bot, columns, owner, receipt) {
  const proof=receipt?.[menuPlacement]
  try {
    return proof!=null&&owner()!=null&&receipt.scope===owner()&&
      bot._client.state==='play'&&bot.health>0&&bot.game?.gameMode==='survival'&&
      receipt.actor===bot.entity?.id&&receipt.window===bot.currentWindow?.id&&
      receipt.cursor_empty&&receipt.shape?.kind==='chest'&&receipt.shape.top===27&&receipt.shape.size===63&&
      receipt.target?.kind==='chest'&&receipt.target.level===columns.level()&&
      Array.isArray(receipt.target.cell)&&receipt.target.cell.length===3&&receipt.target.cell.every(integer)&&
      ['world','marker'].every(k=>typeof proof[k]==='string'&&/^[0-9a-f]{32}$/.test(proof[k])&&proof[k]!=='0'.repeat(32))
  } catch {return false}
}

export function nativePlacedChest(bot, columns, owner) {
  let lease=null, watchedClient=null
  const invalidate=()=>{lease=null}
  function blockAt(site) {
    try {
      if(!site||site.level!==columns.level()||site.epoch!==columns.epoch()||!xyz(site))return null
      const p=bot.entity?.position?.scaled(0).offset(site.x,site.y,site.z)
      if(!p||!columns.has(p))return null
      const block=bot.blockAt(p,false)
      return same(block?.position,site)&&block.name==='chest'&&integer(block.stateId)&&
        block.getProperties()?.type==='single'?block:null
    } catch { return null }
  }
  function current(boundOwner) {
    try {
      if(boundOwner===undefined)boundOwner=owner()
      return !!lease&&boundOwner!=null&&boundOwner===lease.owner&&owner()===lease.owner&&
        watchedClient===bot._client&&bot._client.state==='play'&&bot.world===lease.world&&
        bot.entity===lease.actor&&bot.health>0&&bot.game?.gameMode==='survival'&&
        blockAt(lease.site)?.stateId===lease.stateId
    } catch {return false}
  }
  function refresh() {if(lease&&!current())invalidate()}
  function update(p) {if(lease&&(!xyz(p)||same(p,lease.site)))invalidate()}
  function chunk(x,z) {if(lease&&(!integer(x)||!integer(z)||column(lease.site,x,z)))invalidate()}
  // Prepend raw packet observers: no bridge blockUpdate observation can expose
  // an old placement lease while the existing plugin applies a replacement.
  bot.once('inject_allowed',()=>{
    const c=bot._client
    if(!c||typeof c.prependListener!=='function')return
    watchedClient=c
    c.prependListener('block_change',packet=>update(packet?.location))
    c.prependListener('multi_block_change',packet=>{
      if(!lease)return
      const section=packet?.chunkCoordinates, records=packet?.records
      if(!xyz(section)||!Array.isArray(records)){invalidate();return}
      if(!column(lease.site,section.x,section.z)||Math.floor(lease.site.y/16)!==section.y)return
      const pos=((lease.site.x&15)<<8)|((lease.site.z&15)<<4)|(lease.site.y&15)
      if(records.some(r=>!integer(r)||(r&4095)===pos))invalidate()
    })
    c.prependListener('map_chunk',p=>chunk(p?.x,p?.z))
    c.prependListener('unload_chunk',p=>chunk(p?.chunkX,p?.chunkZ))
    for(const name of ['start_configuration','login','respawn','end','disconnect','explosion'])
      c.prependListener(name,invalidate)
  })
  bot.on('blockUpdate',(old,fresh)=>update(fresh?.position??old?.position))
  bot.on('chunkColumnUnload',p=>{if(!xyz(p))invalidate();else chunk(Math.floor(p.x/16),Math.floor(p.z/16))})
  bot.on('chunkColumnLoad',p=>{if(!xyz(p))invalidate();else chunk(Math.floor(p.x/16),Math.floor(p.z/16))})
  for(const event of ['death','respawn','end','forcedMove'])bot.on(event,invalidate)
  for(const event of ['physicsTick','health','game','move'])bot.on(event,refresh)

  function recordPlacement(site,boundOwner) {
    // Existing nativeCreation calls this synchronously only after the exact
    // linked block-change and inventory decrement have been confirmed.
    invalidate()
    try {
      if(!site||site.material!=='chest'||boundOwner==null||boundOwner!==owner()||
         watchedClient!==bot._client||!watchedClient||watchedClient.state!=='play'||
         !bot.world||!bot.entity||!(bot.health>0)||bot.game?.gameMode!=='survival')return false
      const block=blockAt(site)
      if(!block)return false
      lease={site:Object.freeze({level:site.level,epoch:site.epoch,x:site.x,y:site.y,z:site.z}),
             owner:boundOwner,world:bot.world,actor:bot.entity,stateId:block.stateId}
      return true
    } catch {return false}
  }
  function qualifies(target,boundOwner) {
    if(!current(boundOwner)){invalidate();return false}
    return target?.kind==='chest'&&target.level===lease.site.level&&
      Array.isArray(target.cell)&&target.cell.length===3&&
      target.cell.every((v,i)=>v===[lease.site.x,lease.site.y,lease.site.z][i])
  }
  function matchesHolder(receipt) {
    // No caller-provided target alone is a holder attestation. The existing
    // menuReadback independently matches slots, identity, ticket and holder.
    if(!current()){invalidate();return false}
    if(!receipt||receipt.scope==null||receipt.scope!==lease.owner||
       receipt.actor!==bot.entity?.id||receipt.window!==bot.currentWindow?.id||
       receipt.shape?.kind!=='chest'||receipt.shape?.top!==27||receipt.shape?.size!==63)return false
    return qualifies(receipt.target,receipt.scope)
  }
  return {recordPlacement,qualifies,matchesHolder,invalidate}
}
