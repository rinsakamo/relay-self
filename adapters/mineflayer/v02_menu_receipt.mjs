// Optional read-only companion for the pinned isolated Paper adapter. Does not
// open or mutate a menu, construct a physical grant, or authorize a transfer.
import { createRequire } from 'node:module'
const require=createRequire(import.meta.url)
export const menuChannel = 'relay:menu_v1'
export const extendedMenuChannel='relay:menu_v2'
// Cursor proof stays internal to Native. Wire JSON emitted to Host continues
// to contain only empty-cursor receipts (old exact shape).
export const menuCursor=Symbol('server cursor item')
export const menuPlacement=Symbol('server observed chest placement')
const layout = Object.freeze({
  1: Object.freeze({ kind: 'chest', type: 'minecraft:generic_9x3', top: 27, size: 63 }),
  2: Object.freeze({ kind: 'table', type: 'minecraft:crafting', top: 10, size: 46 }),
  3: Object.freeze({ kind: 'merchant', type: 'minecraft:merchant', top: 3, size: 39 }),
  4: Object.freeze({ kind: 'furnace', type: 'minecraft:furnace', top: 3, size: 39 })
})
const worldKey = value => typeof value === 'string' && /^[a-z0-9_.-]+:[a-z0-9_./-]+$/.test(value) && value.length <= 128
const uuidKey = value => typeof value === 'string' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
  ? value.replaceAll('-', '').toLowerCase() : null
const uint = (value, max) => Number.isSafeInteger(value) && value >= 0 && value <= max
const int = (value, bound) => Number.isSafeInteger(value) && Math.abs(value) <= bound
function decodeRaw (data) {
  if (!Buffer.isBuffer(data) || data.length < 52 || data.length > 4096 || ![1,3,4].includes(data[0])) return null
  const marked=data[0]===4, extended=data[0]===3||marked
  let i = 1
  const u32 = () => { const n = data.readUInt32BE(i); i += 4; return n }
  const i32 = () => { const n = data.readInt32BE(i); i += 4; return n }
  const uuid = () => { if (i + 16 > data.length) throw new RangeError(); const s=data.toString('hex', i, i+16); i+=16; return s }
  const u16 = () => { const n=data.readUInt16BE(i); i+=2; return n }
  const ticket = u32(), actor = i32(), identity = uuid(), window = i32()
  const generation = Number(data.readBigUInt64BE(i)); i += 8
  const state = i32(), mode = data[i++], shape = layout[mode], length = u16()
  if (!ticket || actor <= 0 || typeof shape === 'undefined' || !uint(window,255) || !window ||
      !uint(generation,Number.MAX_SAFE_INTEGER) || !generation || !uint(state,32767) ||
      !length || length > 128 || length > data.length - i) return null
  const level=data.toString('ascii',i,i+length)
  // Reject high-bit bytes rather than silently masking them as ASCII.
  if (!worldKey(level) || data.subarray(i,i+length).some(x=>x>127)) return null
  i+=length
  let target
  if (mode===3) {
    const id=i32(), identity=uuid()
    if(id<=0) return null
    target={kind:shape.kind,level,entity_id:id,uuid:identity}
  } else {
    const cell=[i32(),i32(),i32()]
    if(!int(cell[0],29999984)||!int(cell[1],2048)||!int(cell[2],29999984)) return null
    target={kind:shape.kind,level,cell:Object.freeze(cell)}
  }
  if(marked&&mode!==1)return null
  const cursor=data[i++]
  const item=()=>{
    const id=i32(), count=i32(), flag=data[i++]
    if(![0,1].includes(flag)||!uint(count,99)|| (count===0 ? id!==-1 || !flag : id<0)) throw new RangeError()
    return Object.freeze({id,count,plain:flag===1})
  }
  const cursorItem=extended?item():null
  const count=u16()
  if (![0,1].includes(cursor) || extended&&(cursorItem.count===0)!==(cursor===1) ||
      count!==shape.size || i+count*9+2>data.length) return null
  const slots=[]
  for(let n=0;n<count;n++)slots.push(item())
  const totalQuotes=data[i++], quoteCount=data[i++]
  if(quoteCount!==Math.min(totalQuotes,16)||mode!==3&&quoteCount||mode===4&&!extended||i+quoteCount*33+(mode===4?36*9:0)+(marked?32:0)!==data.length)return null
  const quotes=[]
  for(let n=0;n<quoteCount;n++){
    const index=data[i++],uses=i32(),stopped=data[i++]
    const costA=item(),costB=item(),result=item()
    if(index!==n||uses<0||![0,1].includes(stopped)||!costA.count||!result.count)return null
    quotes.push(Object.freeze({index,uses,out_of_stock:stopped===1,costA,costB,result}))
  }
  const furnace_roles=mode===4?Array.from({length:36},(_,offset)=>{
    const bits=data[i++],slot=offset+3,output_id=i32(),output_count=i32()
    if(bits>3||!slots[slot].count&&bits||(bits&1?output_id<0||output_count<1||output_count>64:output_id!==-1||output_count!==0))
      throw new RangeError()
    return Object.freeze({slot,input:!!(bits&1),fuel:!!(bits&2),...(bits&1?{output_id,output_count}:{})})
  }):null
  const placement=marked?Object.freeze({world:uuid(),marker:uuid()}):null
  if(placement&&(!/^[0-9a-f]{32}$/.test(placement.world)||!/^([0-9a-f]{32})$/.test(placement.marker)||placement.world==='0'.repeat(32)||placement.marker==='0'.repeat(32)))return null
  return Object.freeze({ticket,actor,identity,window,generation,state,shape,...(placement?{[menuPlacement]:placement}:{}),...(furnace_roles?{furnace_roles:Object.freeze(furnace_roles)}:{}),target:Object.freeze(target),
    cursor_empty:cursor===1,...(extended?{[menuCursor]:cursorItem}:{}),slots:Object.freeze(slots),total_quotes:totalQuotes,quotes:Object.freeze(quotes)})
}
export function decodeMenuClosed(data){
  if(!Buffer.isBuffer(data)||data.length!==37||data[0]!==2)return null
  const ticket=data.readUInt32BE(1),actor=data.readInt32BE(5),identity=data.toString('hex',9,25),
    window=data.readInt32BE(25),generation=Number(data.readBigUInt64BE(29))
  return ticket&&actor>0&&uint(window,255)&&window&&uint(generation,Number.MAX_SAFE_INTEGER)&&generation
    ? {ticket,actor,identity,window,generation} : null
}
export function decodeMenuReceipt (data) {
  try { return decodeRaw(data) } catch (e) {
    if(e instanceof RangeError) return null
    throw e
  }
}
function sourceMatches (actual, expected) {
  if (!expected || actual.kind!==expected.kind || actual.level!==expected.level) return false
  return actual.kind==='merchant'
    ? actual.entity_id===expected.entity_id && actual.uuid===uuidKey(expected.uuid)
    : Array.isArray(expected.cell) && expected.cell.length===3 &&
      actual.cell.every((value,i)=>value===expected.cell[i])
}
function plain (item) {
  return item && item.metadata===0 && item.nbt==null && Array.isArray(item.components) &&
    !item.components.length && Array.isArray(item.removedComponents) && !item.removedComponents.length
}
function slotsMatch (bot, window, receipt) {
  const carried=window.selectedItem
  if(receipt.cursor_empty ? carried!=null :
      !receipt[menuCursor]?.plain || !plain(carried) || carried.type!==receipt[menuCursor].id ||
      carried.count!==receipt[menuCursor].count || carried.count>carried.stackSize) return false
  return receipt.slots.every((slot,i)=>{
    const item=window.slots[i]
    return slot.count===0 ? item===null
      : slot.plain && bot.registry?.items?.[slot.id] && plain(item) &&
        slot.id===item.type && slot.count===item.count && slot.count<=item.stackSize
  })
}
function sameSource (a,b) {
  if (!a || !b || a.kind!==b.kind || a.level!==b.level) return false
  return a.kind==='merchant' ? a.entity_id===b.entity_id && a.uuid===b.uuid
    : Array.isArray(a.cell) && Array.isArray(b.cell) && a.cell.length===b.cell.length && a.cell.every((n,i)=>n===b.cell[i])
}
function currentWindow (bot, opening, scope) {
  return opening && opening.scope != null && opening.scope===scope() &&
    bot.currentWindow===opening.window && bot._client.state==='play' &&
    opening.window.id===opening.id && bot.entity?.id===opening.actor &&
    uuidKey(bot._client.uuid)===opening.identity
}
// scope() is the current actor/epoch token; level() is the current adapter level.
// Only the normal physical action/witness owner would call probe for an exact
// selected currently observed source. No polling, no automatic opening.
export function menuReadback (bot, scope, level, {timeout=1000,extended=false}={}) {
  const channel=extended?extendedMenuChannel:menuChannel
  const Item=extended?require('prismarine-item')(bot.registry):null
  let opening=null, pending=null, latest=null, early=null, serial=0, ticket=0, advertised=false
  let generationFloor=null
  const finish = value => { if(!pending)return;const p=pending;pending=null;clearTimeout(p.timer);p.resolve(value) }
  const clear = () => { finish(null);opening=null;latest=null;early=null }
  const reset = () => { clear();advertised=false;generationFloor=null }
  bot.once('inject_allowed',()=>{
    const client=bot._client
    client.on('open_window', packet=>{
      const buffered=early;clear()
      const window=bot.currentWindow, actor=bot.entity?.id, identity=uuidKey(client.uuid)
      if(!window || !uint(packet.windowId,255) || !packet.windowId || packet.windowId!==window.id || !actor||!identity)return
      opening={window,id:packet.windowId,scope:scope(),actor,identity,serial:++serial,state:null}
      // Mineflayer's pinned merchant path can apply buffered window_items
      // before the actual open_window event. One pre-open packet may be
      // correlated once, only in the same connection/actor/layout; later
      // server receipt still independently attests current slots and state.
      if(buffered&&buffered.id===opening.id&&buffered.scope===opening.scope&&
        buffered.actor===actor&&buffered.identity===identity&&buffered.size===window.slots?.length)
        opening.state=buffered.state
    })
    client.on('window_items', packet=>{
      if(!opening||packet.windowId!==opening.id){
        early=uint(packet.windowId,255)&&packet.windowId>0&&uint(packet.stateId,32767)&&
          [39,46,63].includes(packet.items?.length)
          ? {id:packet.windowId,state:packet.stateId,size:packet.items.length,scope:scope(),
            actor:bot.entity?.id,identity:uuidKey(client.uuid)}:null
        return
      }
      early=null;latest=null
      opening.state=uint(packet.stateId,32767)?packet.stateId:null
    })
    client.on('set_slot', packet=>{
      early=null
      if(!opening)return
      // Cursor/foreign inventory updates cannot preserve a bound snapshot.
      latest=null
      opening.state=packet.windowId===opening.id&&uint(packet.stateId,32767)?packet.stateId:null
    })
    // Mineflayer 4.39.0 appends recent cursor contents only on window_items;
    // 1.21.8 also emits an independent set_cursor_item packet. Update only
    // the currently identified live window and invalidate old receipts.
    if(extended)client.on('set_cursor_item',packet=>{
      latest=null
      if(currentWindow(bot,opening,scope)) opening.window.selectedItem=Item.fromNotch(packet.contents)
    })
    for(const name of ['close_window','open_horse_window','position'])client.on(name,clear)
    for(const name of ['start_configuration','login','respawn'])client.on(name,reset)
    client.on('custom_payload',({channel:received,data})=>{
      if(received!==channel || !pending)return
      const p=pending
      if(p.closed){
        const reply=decodeMenuClosed(data)
        if(!reply||reply.ticket!==p.ticket)return
        const before=p.closed
        if(scope()!==before.scope||bot._client.state!=='play'||bot.currentWindow!=null||
          bot.entity?.id!==before.actor||uuidKey(bot._client.uuid)!==before.identity||
          serial!==before.local_generation||reply.actor!==before.actor||reply.identity!==before.identity||
          reply.window!==before.window||reply.generation!==before.generation)return finish(null)
        return finish(Object.freeze({...reply,local_generation:serial,scope:before.scope}))
      }
      const receipt=decodeMenuReceipt(data)
      if(!receipt||receipt.ticket!==pending.ticket || extended!==!!receipt[menuCursor])return
      const w=opening?.window, shape=receipt.shape
      if(!currentWindow(bot,opening,scope)||opening!==p.opening||
        receipt.actor!==opening.actor||receipt.identity!==opening.identity||
        receipt.window!==opening.id||receipt.state!==opening.state||
        w.type!==shape.type||w.inventoryStart!==shape.top||w.inventoryEnd!==shape.size||w.slots?.length!==shape.size||
        level()!==receipt.target.level||!sourceMatches(receipt.target,p.target)||
        !slotsMatch(bot,w,receipt)||
        generationFloor && generationFloor.scope===opening.scope &&
        (generationFloor.serial===opening.serial ? receipt.generation!==generationFloor.generation
          : receipt.generation<=generationFloor.generation)) return finish(null)
      generationFloor={scope:opening.scope,serial:opening.serial,generation:receipt.generation}
      latest=Object.freeze({...receipt,local_generation:opening.serial,scope:opening.scope})
      finish(latest)
    })
  })
  bot.on('death',reset);bot.on('end',reset)
  return {
    probe(target){
      if(pending||!currentWindow(bot,opening,scope)||opening.state==null||!worldKey(level())||
        ticket===0xFFFFFFFF||!target||target.level!==level())return Promise.resolve(null)
      latest=null
      if(!advertised){bot._client.write('custom_payload',{channel:'minecraft:register',data:Buffer.from(channel)});advertised=true}
      const body=Buffer.alloc(8);body.writeUInt32BE(++ticket);body.writeInt32BE(opening.id,4)
      return new Promise(resolve=>{
        const stable=Object.freeze({...target,...(Array.isArray(target.cell)?{cell:Object.freeze([...target.cell])}:{})})
        pending={opening,target:stable,ticket,resolve,timer:setTimeout(()=>finish(null),timeout)}
        try {bot._client.write('custom_payload',{channel,data:body})} catch {finish(null)}
      })
    },
    probeClosed(before) {
      if(pending||!before||before.scope!==scope()||!generationFloor||
        generationFloor.serial!==before.local_generation||generationFloor.generation!==before.generation||
        serial!==before.local_generation||bot.currentWindow!=null||bot._client.state!=='play'||
        bot.entity?.id!==before.actor||uuidKey(bot._client.uuid)!==before.identity||
        ticket===0xFFFFFFFF)return Promise.resolve(null)
      const body=Buffer.alloc(8);body.writeUInt32BE(++ticket)
      return new Promise(resolve=>{
        pending={closed:before,ticket,resolve,timer:setTimeout(()=>finish(null),timeout)}
        try {bot._client.write('custom_payload',{channel,data:body})} catch {finish(null)}
      })
    },
    read(){
      if(!latest||!currentWindow(bot,opening,scope)||latest.state!==opening.state||!slotsMatch(bot,opening.window,latest))return null
      return latest
    },
    invalidate:clear
  }
}

// Typed effect comparison only. Intended for existing Action/WAL's own future
// checked single-stack transfer; receipt is not a send permission. Reject
// unchanged/partial/foreign effects, unknown cursor and same-generation replay.
export function witnessedChestTransfer (before, after, sourceSlot) {
  if (!before || !after || before.shape?.kind!=='chest'||after.shape?.kind!=='chest' ||
    before.scope!==after.scope||before.actor!==after.actor||before.identity!==after.identity||
    before.window!==after.window||before.generation!==after.generation||before.local_generation!==after.local_generation||
    before.ticket>=after.ticket||!sameSource(before.target,after.target)||before.state===after.state||
    !before.cursor_empty||!after.cursor_empty||!uint(sourceSlot,62)||before.slots.length!==63||after.slots.length!==63||
    [...before.slots,...after.slots].some(x=>!x.plain)) return null
  const source=before.slots[sourceSlot], removed=source.count-after.slots[sourceSlot].count
  if(source.count<=0||removed!==source.count||after.slots[sourceSlot].count!==0)return null
  let received=0
  const other=sourceSlot<27
  for(let i=0;i<63;i++){
    if(i===sourceSlot)continue
    const a=before.slots[i],b=after.slots[i]
    if(a.id===b.id&&a.count===b.count)continue
    if((i>=27)!==other||b.id!==source.id||a.count>0&&a.id!==source.id||b.count<=a.count)return null
    received+=b.count-a.count
  }
  return received===removed ? { item_id:source.id,count:removed,direction:other?'withdraw':'deposit'}:null
}

// One result extraction from an observed 3x3 workbench, given a registered
// recipe's exact input slots and output. A predicted result or raw ACK is not enough.
export function witnessedWorkbenchCraft(before,after,recipe){
  if(!before||!after||before.shape?.kind!=='table'||after.shape?.kind!=='table'||
     before.scope!==after.scope||before.actor!==after.actor||before.identity!==after.identity||
     before.window!==after.window||before.generation!==after.generation||before.local_generation!==after.local_generation||
     before.ticket>=after.ticket||before.state===after.state||!sameSource(before.target,after.target)||
     !before.cursor_empty||!after.cursor_empty||before.slots?.length!==46||after.slots?.length!==46||
     [...before.slots,...after.slots].some(x=>!x.plain)||!recipe||
     !uint(recipe.output_id,0x7fffffff)||!uint(recipe.produced,64)||!recipe.produced||
     !Array.isArray(recipe.inputs)||!recipe.inputs.length||recipe.inputs.length>9)return null
  const wanted=new Map()
  for(const x of recipe.inputs){
    if(!uint(x.slot,9)||!x.slot||wanted.has(x.slot)||!uint(x.id,0x7fffffff)||
      !uint(x.count,64)||!x.count)return null
    wanted.set(x.slot,x)
  }
  const result=before.slots[0],next=after.slots[0]
  if(result.id!==recipe.output_id||result.count!==recipe.produced||
    next.count>0&&(next.id!==result.id||next.count!==result.count))return null
  for(let i=1;i<10;i++){
    const a=before.slots[i],b=after.slots[i],x=wanted.get(i)
    if(!x){if(a.count!==0||b.count!==0)return null;continue}
    if(a.id!==x.id||a.count<x.count||b.count!==a.count-x.count||
      (b.count>0&&b.id!==x.id))return null
  }
  let gained=0
  for(let i=10;i<46;i++){
    const a=before.slots[i],b=after.slots[i]
    if(a.id===b.id&&a.count===b.count)continue
    if(b.id!==recipe.output_id||a.count>0&&a.id!==b.id||b.count<=a.count)return null
    gained+=b.count-a.count
  }
  return gained===recipe.produced ? {item_id:recipe.output_id,count:gained}:null
}

// Exact full-stack furnace effect; all other slots must remain unchanged
// except independent changes made by the furnace (which remain uncertain).
export function witnessedFurnaceTransfer(before,after,source,destination=null){
  if(!before||!after||before.shape?.kind!=='furnace'||after.shape?.kind!=='furnace'
    || before.scope!==after.scope||before.actor!==after.actor||before.identity!==after.identity
    || before.window!==after.window||before.generation!==after.generation||before.local_generation!==after.local_generation
    || before.ticket>=after.ticket||!sameSource(before.target,after.target)||before.state===after.state
    || !before.cursor_empty||!after.cursor_empty||before.slots.length!==39||after.slots.length!==39
    || !uint(source,38)||[...before.slots,...after.slots].some(x=>!x.plain))return null
  const a=before.slots[source], b=after.slots[source]
  if(!a.count||b.count)return null
  if(destination!==null){
    if(source<3||![0,1].includes(destination)||!before.furnace_roles?.some(x=>x.slot===source&&x[destination===0?'input':'fuel']))return null
    const old=before.slots[destination],n=after.slots[destination]
    if(old.count&&old.id!==a.id||n.id!==a.id||n.count!==a.count+old.count)return null
  }else if(source!==2)return null
  let received=0
  for(let i=0;i<39;i++){
    if(i===source)continue
    const x=before.slots[i],y=after.slots[i]
    if(x.id===y.id&&x.count===y.count)continue
    if(destination!==null?i!==destination:i<3||y.id!==a.id||x.count>0&&x.id!==a.id||y.count<=x.count)return null
    received+=y.count-x.count
  }
  return received===a.count?{item_id:a.id,count:a.count,direction:destination===null?'withdraw':'deposit'}:null
}
