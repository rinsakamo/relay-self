// One explicitly selected menu operation, bound to an independently witnessed Paper menu.
// Never creates a second physical owner, and never treats a client click ACK as success.
import { menuReadback, menuCursor, menuPlacement, witnessedChestTransfer, witnessedWorkbenchCraft, witnessedFurnaceTransfer } from './v02_menu_receipt.mjs'
// Current observed stack/recipe identities, not a fixed stock vocabulary.
function currentStockIds(r,registry,prior=null) {
  const pairs=new Map()
  for(const s of [...(r?.slots??[]),...(prior?.slots??[])]) {
    const item=registry.items[s.id]
    if(s.count&&s.plain&&item&&validName(item.name))pairs.set(item.name,s.id)
  }
  for(const recipe of loadRecipes(r,registry))if(pairs.size<64)pairs.set(recipe.name,recipe.output_id)
  for(const role of [...(r?.furnace_roles??[]),...(prior?.furnace_roles??[])]) {
    const item=registry.items[role.output_id]
    if(role.input&&item&&validName(item.name)&&pairs.size<64)pairs.set(item.name,role.output_id)
  }
  return Object.fromEntries(pairs)
}
const validName=name=>typeof name==='string'&&/^[a-z][a-z0-9_]{0,63}$/.test(name)
const empty=Object.freeze({id:-1,count:0,plain:true})
const stack=(id,count)=>count===0?empty:{id,count,plain:true}
const sameItem=(a,b)=>a?.id===b?.id&&a?.count===b?.count&&a?.plain===b?.plain
export const menuEffects = new Set(['menu_open','menu_close','menu_withdraw','menu_deposit','menu_craft'])
const pause = ms => new Promise(resolve => setTimeout(resolve,ms))
const prefix = r => `${r.local_generation}:${r.generation}:${r.window}`
// Variant identity is the actual input multiset and output amount. Different
// geometric encodings of the same consumption are one choice.
const recipeVariant = r => [r.produced,...Object.entries(r.inputs.reduce((a,p)=>(a[p.id]=(a[p.id]??0)+p.count,a),{})).sort((a,b)=>Number(a[0])-Number(b[0])).flat()].join('-')
const craftOffer = (r,recipe) => `craft:${prefix(r)}:${r.state}:${recipe.name}${recipe.variant?'~'+recipe.variant:''}`
const physical = {'menu_open':'open','menu_close':'close','menu_withdraw':'withdraw','menu_deposit':'deposit','menu_craft':'craft'}
const openRx = /^open:(chest|table|furnace):([a-z0-9_.-]+:[a-z0-9_./-]+)@([1-9][0-9]*):(-?\d+):(-?\d+):(-?\d+)$/
export function admitMenuCommand(command,enabled) {
  return enabled===true && menuEffects.has(command.effect) && typeof command.witness==='string' &&
    command.witness.endsWith(':before') && command.action_id===command.witness.slice(0,-7)+':'+command.effect &&
    typeof command.target==='string' && command.target.length<=220 && command.target.startsWith(physical[command.effect]+':')
}
// Strict source identity, current registered slot id/count and inventory capacity.
function choices(r,registry,extended=false) {
  if(!r || !r.cursor_empty)return []
  const opts=[`close:${prefix(r)}`]
  if(r.shape.kind==='chest')for(let i=0;i<r.slots.length;i++) {
    const s=r.slots[i],item=registry.items[s.id]
    if(!s.plain||!s.count||s.count>64||s.id<=0||!item||extended&&currentStockIds(r,registry)[item.name]!==s.id||!Number.isSafeInteger(item.stackSize)||s.count>item.stackSize)continue
    const lo=i<27?27:0, hi=i<27?63:27
    const capacity=r.slots.slice(lo,hi).reduce((n,x)=>n+(x.count===0?item.stackSize:x.id===s.id&&x.plain?Math.max(0,item.stackSize-x.count):0),0)
    if(capacity>=s.count)opts.push(`${i<27?'withdraw':'deposit'}:${prefix(r)}:${r.state}:${i}:${s.id}:${s.count}:${item.name}`)
  }
  if(extended&&r.shape.kind==='furnace')for(let i=2;i<39;i++){
    const s=r.slots[i],item=registry.items[s.id]
    if(!s.plain||!s.count||!item||!validName(item.name)||currentStockIds(r,registry)[item.name]!==s.id
       ||!Number.isSafeInteger(item.stackSize)||s.count>item.stackSize||s.count>64)continue
    if(i===2){
      const capacity=r.slots.slice(3).reduce((n,x)=>n+(x.count===0?item.stackSize:x.id===s.id&&x.plain?item.stackSize-x.count:0),0)
      if(capacity>=s.count)opts.push(`withdraw:${prefix(r)}:${r.state}:${i}:${s.id}:${s.count}:${item.name}`)
    }else for(const [role,j] of [['input',0],['fuel',1]]){
      const dest=r.slots[j]
      if(r.furnace_roles?.some(row=>row.slot===i&&row[role]&&(role!=='input'||!r.slots[2].count||r.slots[2].id===row.output_id))&&(!dest.count||dest.id===s.id)&&
         dest.plain&&dest.count+s.count<=item.stackSize)
        opts.push(`deposit:${prefix(r)}:${r.state}:${i}:${s.id}:${s.count}:${item.name}:${role}`)
    }
  }
  // Current registry-backed recipe plus actual slot evidence, never a
  // prefilled-grid item-name special case.
  if(extended)for(const recipe of loadRecipes(r,registry).filter(x=>currentStockIds(r,registry)[x.name]===x.output_id))
    opts.push(craftOffer(r,recipe))
  return opts.slice(0,64)
}
// Exact registered vanilla 3x3 recipes with one-result input quantities.
// Only empty grids with an actual material count and output capacity qualify.
const recipeCache=new WeakMap()
function loadRecipes(r,registry){
  if(!r)return []
  if(recipeCache.has(r))return recipeCache.get(r)
  const recipes=deriveRecipes(r,registry)
  recipeCache.set(r,recipes)
  return recipes
}
function deriveRecipes(r,registry) {
  if(r?.shape.kind!=='table'||!r[menuCursor]||!r.cursor_empty||
      r.slots.slice(0,10).some(s=>s.count!==0))return []
  const slots=r.slots.slice(10)
  if(registry.recipes) {
    const known=Object.fromEntries(slots.filter(s=>s.plain&&s.count&&registry.items[s.id]).map(s=>[s.id,
      slots.reduce((n,x)=>n+(x.plain&&x.id===s.id?x.count:0),0)]))
    const out=[]
    if(!slots.some(x=>!x.count))return out
    const observedIds=new Set(slots.filter(x=>x.count).map(x=>x.id))
    for(const [id, variants] of Object.entries(registry.recipes)){
      const item=registry.items[id]
      if(!item||!validName(item.name)||!Array.isArray(variants))continue
      for(const v of variants){
        if(v.result?.id!==Number(id)||!Number.isSafeInteger(v.result?.count)||v.result.count<1
            ||v.result.count>item.stackSize||v.result.count>64||v.outShape||v.result.id===0)continue
        const fields=[]
        if(Array.isArray(v.inShape)&&v.inShape.length<=3&&v.inShape.every(row=>Array.isArray(row)&&row.length<=3)){
          for(const [y,row] of v.inShape.entries())for(const [x,part] of row.entries())
            if(part!==null)fields.push({slot:1+y*3+x,id:part,count:1})
        }else if(Array.isArray(v.ingredients)&&v.ingredients.length<=9){
          for(const [i,part] of v.ingredients.entries())fields.push({slot:i+1,id:part,count:1})
        }else continue
        if(!fields.length||fields.some(x=>!Number.isSafeInteger(x.id)||x.id<=0||!registry.items[x.id]))continue
        const cost=new Map()
        for(const x of fields)cost.set(x.id,(cost.get(x.id)??0)+1)
        if([...cost].some(([n,k])=>(known[n]??0)<k)||cost.has(Number(id)))continue
        // Bound offered products by held stack count and legacy stock facts.
        const knownIds=new Set([...observedIds,...out.map(x=>x.output_id)])
        if(!knownIds.has(Number(id))&&knownIds.size>=64)continue
        const candidate={name:item.name,inputs:fields,output_id:Number(id),produced:v.result.count,loaded:true}
        if(!out.some(old=>old.name===candidate.name&&recipeVariant(old)===recipeVariant(candidate)))out.push(candidate)
        if(out.length>=63)break
      }
      if(out.length>=63)break
    }
    return out.map(recipe=>out.filter(other=>other.name===recipe.name).length>1
      ? {...recipe,variant:recipeVariant(recipe)}:recipe)
  }
  return []
}
export function nativeMenu(bot,columns,owner,readback=undefined,extended=false, ownedHolder=()=>false) {
  readback??=menuReadback(bot,owner,()=>columns.level(),{extended})
  let lease=null,proof=null,active=false
  const owns=r=>extended&&r?.shape.kind==='chest'&&r.cursor_empty&&ownedHolder(r)===true
  const authorized=(target,r)=>r?.shape.kind!=='chest'||
    ! /^(deposit|withdraw):/.test(target)||owns(r)
  const valid=()=>owner()!=null&&bot.entity?.position&&bot.game?.gameMode==='survival'&&bot._client.state==='play'
  const canOpen=()=>valid()&&bot.currentWindow==null&&bot.heldItem==null&&bot.getControlState?.('sneak')===false
  const blockAt=target=>{
    const match=openRx.exec(target)
    if(!match||match[2]!==columns.level()||Number(match[3])!==columns.epoch()||!valid())return null
    const xyz=match.slice(4).map(Number)
    if(xyz.some(x=>!Number.isSafeInteger(x))||Math.abs(xyz[0])>29999984||Math.abs(xyz[2])>29999984||Math.abs(xyz[1])>2048)return null
    const p=bot.entity.position.scaled(0).offset(...xyz)
    if(bot.entity.position.distanceTo(p.offset(.5,.5,.5))>3||!columns.has(p))return null
    const b=bot.blockAt(p,false)
    if(!b?.position?.equals(p)||!(match[1]==='chest'?['chest','trapped_chest'].includes(b.name):match[1]==='furnace'?extended&&b.name==='furnace':b.name==='crafting_table'))return null
    return {b,source:{kind:match[1],level:match[2],cell:xyz}}
  }
  function opens(sight=[]) {
    if(!canOpen())return []
    const p=bot.entity.position.floored(),positions=new Map()
    // Existing detected chest cells, plus immediate neighbours for table/chest.
    for(const o of sight)if(['chest','trapped_chest','crafting_table','furnace'].includes(o.block))positions.set(`${o.x}:${o.y}:${o.z}`,[o.x,o.y,o.z])
    for(const [dx,dy,dz] of [[1,0,0],[-1,0,0],[0,0,1],[0,0,-1],[1,1,0],[-1,1,0],[0,1,1],[0,1,-1]]) {
      const x=p.x+dx,y=p.y+dy,z=p.z+dz;positions.set(`${x}:${y}:${z}`,[x,y,z])
    }
    const out=[]
    for(const xyz of positions.values())for(const kind of extended?['chest','table','furnace']:['chest','table']){
      const target=`open:${kind}:${columns.level()}@${columns.epoch()}:${xyz.join(':')}`
      if(blockAt(target))out.push(target)
    }
    return out.slice(0,8)
  }
  function read(sight=[],requestId=null) {
    const r=readback.read(),current=!active&&r?.cursor_empty&&lease&&r.local_generation===lease.local_generation&&r.generation===lease.generation?r:null
    // A last witnessed exact menu permits only attempting a fresh close check.
    // Never expose stale inventory slot transfer or craft authority.
    const closeOnly=!active&&!current&&lease&&lease.scope===owner()&&bot.currentWindow?.id===lease.window?lease:null
    const result={offers: active?[]:current?choices(current,bot.registry,extended).filter(target=>authorized(target,current)): closeOnly?[`close:${prefix(closeOnly)}`]:opens(sight), lease:current??closeOnly, window_open:bot.currentWindow!=null,
      dirt_id:current&&Number.isSafeInteger(bot.registry.itemsByName?.dirt?.id)?bot.registry.itemsByName.dirt.id:null,
      proof:proof&&requestId?.startsWith(proof.witness.slice(0,-7)+':after:')&&
        (proof.after===current||proof.closed&&current===null)?proof:null}
    // Current observed block state is neutral evidence, not inventory or
    // permission to open. A changed furnace lit state can warrant a new look.
    if(extended&&!result.window_open&&!active){
      result.open_states={}
      for(const target of result.offers){
        const b=blockAt(target)?.b
        if(Number.isSafeInteger(b?.stateId)&&b.stateId>=0&&b.stateId<2**31)result.open_states[target]=b.stateId
      }
    }
    if(extended){result.stock_ids=current||closeOnly?currentStockIds(current??closeOnly,bot.registry,result.proof?.before):null;if(bot.registry.recipes)result.recipe_offers=current?loadRecipes(current,bot.registry).filter(x=>result.offers.some(t=>t===craftOffer(current,x))):[];result.owned_container=!!current&&owns(current)}
    return result
  }
  async function fresh(source,current) {
    for(let i=0;i<3;i++){
      if(!current())return null
      await pause(75)
      if(!current())return null
      const r=await readback.probe(source)
      if(r&&current())return r
    }
    return null
  }
  function sameLease(a,b){return a&&b&&prefix(a)===prefix(b)&&a.scope===b.scope&&a.actor===b.actor&&a.identity===b.identity&&JSON.stringify(a.target)===JSON.stringify(b.target)&&JSON.stringify(a[menuPlacement])===JSON.stringify(b[menuPlacement])}
  function same(a,b){return sameLease(a,b)&&a.state===b.state&&JSON.stringify(a.slots)===JSON.stringify(b.slots)}
  // One journaled operation owns all intermediate writes. Any uncertain
  // click after the first markDispatched fails closed; never resume/replay.
  async function loadedCraft(before,recipe,current,markDispatched){
    let r=before,dispatched=false
    async function click(slot,button,expectedSlots,expectedCursor){
      if(!current()||readback.read()!==r||!r[menuCursor]||
          bot.currentWindow?.id!==r.window)throw new Error('menu_grid_stale')
      if(!dispatched){markDispatched();dispatched=true}
      const cursor=r[menuCursor]
      // Do not predict a success; report *previous* carried stack. Changed
      // cells/cursor are independently synchronized by the server and Paper.
      const cursorItem=cursor.count?{itemId:cursor.id,itemCount:cursor.count,components:[],removeComponents:[]}:null
      bot._client.write('window_click',{windowId:r.window,stateId:r.state,slot,
        mouseButton:button,mode:0,changedSlots:[],cursorItem})
      const next=await fresh(r.target,current)
      if(!sameLease(r,next)||next.ticket<=r.ticket||next.state===r.state||
          !sameItem(next[menuCursor],expectedCursor)||next.slots.length!==r.slots.length||
          !next.slots.every((s,i)=>i===0?s.plain:sameItem(s,expectedSlots[i])))
        throw new Error('menu_grid_unconfirmed')
      // Actual slot 0 may be a different vanilla intermediate recipe;
      // it is never taken until the complete selected recipe is witnessed.
      r=next
    }
    // Pick a real stack and distribute exactly one per chosen input cell.
    // Return any remainder to its same source slot before using another.
    const pending=[...recipe.inputs]
    while(pending.length){
      const id=pending[0].id,source=r.slots.findIndex((s,i)=>i>=10&&s.plain&&s.id===id&&s.count>0)
      if(source<10||!r.cursor_empty)throw new Error('menu_grid_missing_material')
      let count=r.slots[source].count
      let slots=[...r.slots];slots[source]=empty
      await click(source,0,slots,stack(id,count))
      for(let i=0;i<pending.length && count>0;){
        const part=pending[i]
        if(part.id!==id){i++;continue}
        slots=[...r.slots];slots[part.slot]=stack(id,1)
        if(r.slots[part.slot].count!==0)throw new Error('menu_grid_occupied')
        pending.splice(i,1);count--
        await click(part.slot,1,slots,stack(id,count))
      }
      if(count){
        slots=[...r.slots];slots[source]=stack(id,count)
        if(r.slots[source].count!==0)throw new Error('menu_grid_source_changed')
        await click(source,0,slots,empty)
      }
    }
    const completed=r
    if(!completed.cursor_empty||completed.slots[0].id!==recipe.output_id||
        completed.slots[0].count!==recipe.produced||!completed.slots[0].plain||
        !completed.slots.slice(1,10).every((s,i)=>{
          const wanted=recipe.inputs.find(x=>x.slot===i+1)
          return wanted?s.plain&&s.id===wanted.id&&s.count===wanted.count:s.count===0
        })||!current()||readback.read()!==completed)throw new Error('menu_recipe_output_unconfirmed')
    bot._client.write('window_click',{windowId:completed.window,stateId:completed.state,slot:0,
      mouseButton:0,mode:1,changedSlots:[],cursorItem:null})
    const after=await fresh(completed.target,current)
    if(!witnessedWorkbenchCraft(completed,after,recipe)||after.slots[0].count!==0||
        after.slots.slice(1,10).some(s=>s.count!==0))throw new Error('menu_effect_unconfirmed')
    return after
  }
  return {read, invalidate(){proof=lease=null;readback.invalidate()},
    async perform(command,witness,current,markDispatched){
      if(active||!admitMenuCommand(command,true)||witness?.menu?.offers?.includes(command.target)!==true||!current())throw new Error('menu_not_armed')
      active=true;proof=null
      try{
        const effect=command.effect,target=command.target
        if(effect==='menu_open'){
          const selected=blockAt(target)
          if(!selected||!canOpen()||!current())throw new Error('stale_open')
          // A bounded activation wait; never fabricate a receipt if opening is uncertain.
          markDispatched()
          let timer
          try {await Promise.race([bot.openBlock(selected.b),new Promise((_,reject)=>{timer=setTimeout(()=>reject(new Error('menu_open_timeout')),1200)})])}finally{clearTimeout(timer)}
          const after=await fresh(selected.source,current)
          if(!after)throw new Error('menu_holder_unconfirmed')
          lease=after;proof={witness:witness.id,effect,target,before:null,after,closed:null};return
        }
        const captured=witness.menu.lease
        if(!captured||!lease||!current())throw new Error('menu_scope_changed')
        const before=await fresh(captured.target,current)
        if(!(effect==='menu_close'?sameLease(captured,before):same(captured,before))||!choices(before,bot.registry,extended).includes(target)||readback.read()!==before||!current())throw new Error('menu_state_changed')
        if(!authorized(target,before))throw new Error('menu_owner_unconfirmed')
        if(effect==='menu_close'){
          const w=bot.currentWindow
          if(!w||w.id!==before.window)throw new Error('menu_scope_changed')
          markDispatched();await bot.closeWindow(w);await pause(75)
          const closed=await readback.probeClosed(before)
          if(!closed||!current())throw new Error('menu_close_unconfirmed')
          lease=null;proof={witness:witness.id,effect,target,before,after:null,closed};return
        }
        const slot=effect==='menu_craft'?0:Number(target.split(':')[5])
        const recipe=effect==='menu_craft'?(extended?loadRecipes(before,bot.registry).find(r=>target===craftOffer(before,r)):null):null
        if(recipe?.loaded){
          const after=await loadedCraft(before,recipe,current,markDispatched)
          lease=after;proof={witness:witness.id,effect,target,before,after,closed:null,recipe};return
        }
        if(!Number.isSafeInteger(slot)||slot<0||slot>=before.slots.length||effect==='menu_craft'&&!recipe)throw new Error('invalid_menu_slot')
        if(effect==='menu_deposit'&&before.shape.kind==='furnace'){
          // Explicit role; quick-move could select another slot (fuel vs input).
          const dest=target.endsWith(':input')?0:target.endsWith(':fuel')?1:null
          if(dest===null||!before.furnace_roles?.some(x=>x.slot===slot&&x[dest===0?'input':'fuel'])
            ||!before[menuCursor]||!before.cursor_empty)throw new Error('furnace_role_unconfirmed')
          markDispatched()
          bot._client.write('window_click',{windowId:before.window,stateId:before.state,slot,mouseButton:0,mode:0,changedSlots:[],cursorItem:null})
          const mid=await fresh(before.target,current),source=before.slots[slot]
          if(!sameLease(before,mid)||mid.ticket<=before.ticket||mid.state===before.state||
              !sameItem(mid[menuCursor],source)||mid.cursor_empty||mid.slots[slot].count||
              !mid.slots.every((x,i)=>i===slot||sameItem(x,before.slots[i]))||
              !current()||readback.read()!==mid||bot.currentWindow?.id!==mid.window)
            throw new Error('furnace_input_unconfirmed')
          bot._client.write('window_click',{windowId:mid.window,stateId:mid.state,slot:dest,mouseButton:0,mode:0,changedSlots:[],
              cursorItem:{itemId:source.id,itemCount:source.count,components:[],removeComponents:[]}})
          const after=await fresh(mid.target,current)
          if(!witnessedFurnaceTransfer(before,after,slot,dest))throw new Error('furnace_effect_unconfirmed')
          lease=after;proof={witness:witness.id,effect,target,before,after,closed:null};return
        }
        // Pinned 1.21.8 quick-move: exact current raw stateId and one window id.
        // No local prediction is sent; only the server's actual next slots qualify.
        markDispatched()
        bot._client.write('window_click',{windowId:before.window,stateId:before.state,slot,mouseButton:0,mode:1,changedSlots:[],cursorItem:{itemCount:0,components:[],removeComponents:[]}})
        const after=await fresh(before.target,current)
        if(!after||!(recipe?witnessedWorkbenchCraft(before,after,recipe):before.shape.kind==='furnace'?witnessedFurnaceTransfer(before,after,slot):witnessedChestTransfer(before,after,slot)))throw new Error('menu_effect_unconfirmed')
        lease=after;proof={witness:witness.id,effect,target,before,after,closed:null,...(recipe?{recipe}:{})}
      }finally{active=false}
    }
  }
}
