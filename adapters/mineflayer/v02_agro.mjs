// Bounded vanilla crop profiles. No scheduler, synthetic growth or automatic collection.
import { crops, hoes } from './materials_profile.mjs'
const SOW = 'sow_wheat', HARVEST = 'harvest_wheat', PREPARE='prepare_farm_hand', TILL='till_soil'
export const agroEffects = new Set([SOW, HARVEST, PREPARE,TILL])
const same = (a, b) => a != null && b != null && a.length === b.length && a.every((value, i) => value === b[i])
const point = p => [p.x, p.y, p.z]
const soil = v => [v[0], v[1] - 1, v[2]]
const age = (block,kind='wheat') => {
  const rule=crops[kind]
  const value = block?.name === rule.block ? block.getProperties?.().age : null
  return typeof value === 'string' && /^[0-7]$/.test(value) && Number(value)<=rule.maturity ? Number(value) : null
}
const empty = block => block?.name === 'air' && block.shapes?.length === 0
const neighbors = [[-1, 0], [0, -1], [0, 1], [1, 0]]
const cropWaitMs = 1500

export function admitsAgro ({ action_id: action, witness, effect, type }) {
  if (typeof witness !== 'string' || !witness.endsWith(':before')) return false
  const prefix = witness.slice(0, -7) + ':'
  return type === 'cancel_agro'
    ? [...agroEffects].some(key => action === prefix + key)
    : agroEffects.has(effect) && action === prefix + effect
}

export function nativeAgro (bot, columns, RaycastIterator, playerWindow, ready, notify) {
  let origin = null, active = null, settled = null, last = null
  const currentScope = () => {
    const level = columns.level(), epoch = columns.epoch(), pos = bot.entity?.position
    if (!ready() || !level || !Number.isSafeInteger(epoch) || epoch <= 0 ||
        bot._client.state !== 'play' || bot.game?.gameMode !== 'survival' ||
        !bot.entity?.onGround || bot.isSleeping === true || !playerWindow.ready() ||
        !Number.isSafeInteger(pos?.y) || ![pos?.x, pos?.z].every(Number.isFinite) ||
        !Number.isFinite(bot.entity.eyeHeight) || bot.entity.eyeHeight <= 0 || bot.entity.eyeHeight > 2) {
      return null
    }
    return { level, epoch }
  }
  const vector = cells => bot.entity.position.scaled(0).offset(...cells)
  const at = cells => {
    const v = vector(cells)
    const block = columns.has(v) ? bot.blockAt(v, false) : null
    return block?.position.equals(v) ? block : null
  }
  const isFarmland = block => block?.name === 'farmland' && block.shapes?.length === 1 &&
    same(block.shapes[0], [0, 0, 0, 1, 0.9375, 1])
  const farmSeeds=new Set(Object.values(crops).map(c=>c.seed))
  const ordinaryTool = item=>{
    const nbt=item?.nbt
    const registered=bot.registry.itemsByName[item?.name]
    const durable=hoes.has(item?.name)||Number.isSafeInteger(registered?.maxDurability)&&registered.maxDurability>0
    const damageOnly=nbt?.type==='compound'&&Object.keys(nbt.value??{}).length===1&&nbt.value.Damage?.type==='int'
    return item&&bot.registry.itemsByName[item.name]?.id===item.type&&item.metadata===0&&
      (nbt==null||durable&&damageOnly)&&(item.components?.length===0||durable&&item.components?.length===1&&item.components[0]?.type==='damage'&&Number.isSafeInteger(item.components[0].data)&&item.components[0].data>=0)&&item.removedComponents?.length===0&&
      Number.isSafeInteger(item.count)&&item.count>0&&item.count<=Math.min(64,registered.stackSize??64)&&(!durable||item.count===1)
  }
  const selected=()=>36+bot.quickBarSlot
  const plainSlot=slot=>{
    const i=bot.inventory.slots[slot]
    return i===null?[null,0]:ordinaryTool(i)?[i.name,i.count]:null
  }
  function handPlan(names,cell){
    const hand=selected(),carried=plainSlot(hand)
    if(!Number.isInteger(hand)||hand<36||hand>44||!carried||names.has(carried[0]))return null
    for(let source=9;source<=35;source++){
      const row=plainSlot(source)
      if(row&&names.has(row[0]))return {cell,source,hand,item:row[0],count:row[1],carried:carried[0],carried_count:carried[1]}
    }
    return null
  }
  const handSignature=()=>[selected(),...bot.inventory.slots.map(item=>item===null?null:[item.type,item.count,ordinaryTool(item)?item.durabilityUsed??null:null])]
  const equalSignature=(a,b)=>JSON.stringify(a)===JSON.stringify(b)
  const seed = (item,kind) => item?.name === crops[kind].seed &&
    bot.registry.itemsByName[crops[kind].seed]?.id === item.type && item.metadata === 0 && item.nbt == null &&
    item.components?.length === 0 && item.removedComponents?.length === 0 &&
    Number.isSafeInteger(item.count) && item.count > 0 && item.count <= 64
  function inventory (kind='wheat') {
    const slots = bot.inventory.slots
    const slot = 36 + bot.quickBarSlot
    const item = slots[slot]
    const [seeds, wheat] = [crops[kind].seed,crops[kind].product].map(name => slots.slice(9, 45).reduce(
      (sum, candidate) => sum + (candidate?.name === name ? candidate.count : 0), 0
    ))
    return [seeds, wheat, Number.isInteger(bot.quickBarSlot) && slot >= 36 && slot <= 44 ? slot : -1,
      item === null ? 0 : seed(item,kind) && item === bot.heldItem ? item.count : -1]
  }
  function plot (cell, effect,kind='wheat') {
    const pos = bot.entity.position
    if (!cell || cell[1] !== pos.y ||
        Math.abs(cell[0] - Math.floor(pos.x)) + Math.abs(cell[2] - Math.floor(pos.z)) !== 1) return null
    const supportCell = soil(cell), support = at(supportCell), top = at(cell)
    const till=effect===TILL
    const tillable=support&&['dirt','grass_block'].includes(support.name)&&support.shapes?.length===1&&same(support.shapes[0],[0,0,0,1,1,1])
    if(till ? !tillable||!empty(top) : !isFarmland(support) || !(effect === SOW ? empty(top) : age(top,kind) === crops[kind].maturity)) return null
    const endpoint = (effect === SOW||till) ? supportCell : cell
    const aim = vector(endpoint).offset(0.5, effect === SOW ? 0.9374 : till ? .999 : .75, 0.5)
    const eye = pos.offset(0, bot.entity.eyeHeight, 0)
    const length = aim.distanceTo(eye)
    if (!(length > 0 && length <= 3)) return null
    // Crop shapes are empty in the collision registry. Check the loaded ray
    // to the exact crop cell, not a collision hit at ground behind the plant.
    const ray = new RaycastIterator(eye, aim.minus(eye).normalize(), length + 1e-6)
    for (let i = 0, step = ray.block; step && i < 9; i++, step = ray.next()) {
      const p = point(step)
      if (same(p, endpoint)) return { support, top, aim }
      if (!empty(at(p))) return null
    }
    return null
  }
  function view (forced=null) {
    const here = currentScope()
    if (!here) return null
    const [x, y, z] = point(bot.entity.position.floored())
    if (Math.abs(x) >= 29999980 || Math.abs(z) >= 29999980 || Math.abs(y) > 2048) return null
    const cells = neighbors.map(([dx, dz]) => [x + dx, y, z + dz])
    const choices=Object.keys(crops).map(kind=>{
      const [seeds,wheat,slot,held]=inventory(kind)
      const seedCell=seeds>0?cells.find(cell=>plot(cell,SOW,kind))??null:null
      const soilCell=kind===Object.keys(crops)[0]?cells.find(cell=>plot(cell,TILL,kind))??null:null
      const holding=plainSlot(selected())
      const holdingHoe=holding&&hoes.has(holding[0])
      const sow=slot>=36&&held>0?seedCell:null
      const till=soilCell&&holdingHoe?soilCell:null
      const seedPlan=(!sow&&seedCell)?handPlan(new Set([crops[kind].seed]),seedCell):null
      const hoePlan=soilCell&&!holdingHoe?handPlan(hoes,soilCell):null
      const prepare=seedPlan??hoePlan
      const row={...here,seeds,wheat,...(kind==='wheat'?{}:{crop:kind}),sow,
        harvest:cells.find(cell=>plot(cell,HARVEST,kind))??null,
        ...(till?{till,tool:[holding[0],selected()]}:{}),...(prepare?{prepare}:{})}
      return seedPlan&&hoePlan?[row,{...here,seeds,wheat,...(kind==='wheat'?{}:{crop:kind}),
        sow:null,harvest:null,prepare:hoePlan}]:[row]
    }).flat()
    // Stable profile order, not a preference for stock/harvest. Each row
    // supplies a current physical offer for each independent operation.
    // Hand swaps are ordinary equipment operations, independent of a farm.
    // Only a real, distinct registered durable item in main storage is offered;
    // the selected slot and the exact source are rechecked before the write.
    const carried=plainSlot(selected())
    if(carried)for(let source=9;source<=35;source++){
      const i=bot.inventory.slots[source],row=plainSlot(source)
      if(!row?.[0]||row[0]===carried[0]||choices.some(v=>v.prepare?.source===source)||
         !Number.isSafeInteger(bot.registry.itemsByName[row[0]]?.maxDurability)||
         bot.registry.itemsByName[row[0]].maxDurability<=0)continue
      const base=choices[0]
      choices.push({...base,sow:null,harvest:null,till:undefined,tool:undefined,
        prepare:{generic:true,cell:[x,y,z],source,hand:selected(),item:row[0],count:row[1],carried:carried[0],carried_count:carried[1],damage:i.durabilityUsed??null,carried_damage:bot.inventory.slots[selected()]?.durabilityUsed??null}})
    }
    const available=choices.filter(v=>v.sow||v.harvest||v.till||v.prepare)
    const primary=forced?choices.find(v=>(v.crop??'wheat')===forced):available[0]??choices[0]
    const alternatives=available.filter(v=>v!==primary)
    return alternatives.length?{...primary,alternatives:alternatives.map(v=>({...v,readback:null}))}:primary
  }

  function live (mark) {
    const here = currentScope()
    return here && here.level === mark.level && here.epoch === mark.epoch &&
      mark.actor === bot.entity && bot.health >= mark.health &&
      bot.entity.position.floored().equals(mark.position.floored()) &&
      bot.entity.position.distanceTo(mark.position) <= 0.05
  }
  function invalidate () {
    origin = settled = last = null
    active?.abort.abort()
  }
  bot.on('forcedMove', invalidate)
  bot.on('end', invalidate)
  const checkSite = () => {
    const mark = active ?? origin ?? settled
    if (mark && !live(mark)) invalidate()
  }
  bot.on('move', checkSite)
  bot.on('game', checkSite)
  bot.on('health', checkSite)
  bot.on('chunkColumnUnload', corner => {
    const mark = active ?? origin ?? settled
    const near = v => Math.abs(v.x - corner?.x - 8) <= 11 && Math.abs(v.z - corner?.z - 8) <= 11
    if (mark && (!Number.isFinite(corner?.x) || !Number.isFinite(corner?.z) || near(mark.position))) invalidate()
  })

  function observeCell (position, state) {
    if (!position || !Number.isSafeInteger(state)) return
    const cell = point(position)
    if (origin) {
      // An exact plot replaced in the gap before the durable write is retired.
      for(const row of [origin,...(origin.alternatives??[])]) {
        for (const [field, kind] of [['sow', SOW], ['harvest', HARVEST],['till',TILL]]) {
          const reserved = row[field]
          if (reserved && (same(reserved, cell) || same(soil(reserved), cell)) && !plot(reserved, kind,row.crop??'wheat')) {
            row[field] = null
          }
        }
      }
    }
    const mark = active ?? settled
    if (mark) {
      if(mark.effect===TILL){
        if(same(cell,soil(mark.cell))&&live(mark)){
          const ground=at(cell)
          if(mark.sent&&ground?.stateId===state&&isFarmland(ground)&&empty(at(mark.cell))){
            mark.confirmed=true;mark.finish(true)
          }else if(mark.confirmed||mark.state!==state||ground?.stateId!==state)invalidate()
        }else if(same(cell,mark.cell)&&!empty(at(cell)))invalidate()
      } else if(mark.effect!==PREPARE){
      if (same(cell, soil(mark.cell)) && !isFarmland(at(cell))) invalidate()
      if (same(cell, mark.cell) && live(mark)) {
        const block = at(cell), stage = age(block,mark.crop??'wheat')
        if (mark.sent && block?.stateId === state && isFarmland(at(soil(cell))) &&
            (mark.effect === SOW ? stage !== null && stage >= (mark.age ?? 0) &&
              (mark.age !== null || stage === 0) : empty(block))) {
          mark.confirmed = true
          mark.age = stage
          mark.finish(true)
        } else if (mark.confirmed || mark.state !== state || block?.stateId !== state) {
          // An intervening contradictory state cannot be washed away by a
          // later matching packet. Unchanged server echoes are harmless.
          invalidate()
        }
      }
      }
    }
    // Growth is a real new observation even while Self stays still. Only scan
    // an adjacent field change, and publish only when a bounded offer changes.
    const pos = bot.entity?.position
    if (!pos || cell[1] < pos.y - 1 || cell[1] > pos.y ||
        Math.abs(cell[0] - Math.floor(pos.x)) + Math.abs(cell[2] - Math.floor(pos.z)) !== 1) return
    const v = view()
    if (JSON.stringify(v) !== last) notify()
  }
  bot.once('inject_allowed', () => {
    bot._client.prependListener('start_configuration', invalidate)
    // Called after the pinned stock plugin applies the incoming cell.
    bot._client.on('block_change', p => observeCell(p?.location, p?.type))
    bot._client.on('multi_block_change', packet => {
      const section = packet?.chunkCoordinates, records = packet?.records
      if (!section || !Array.isArray(records) || records.length > 4096 ||
          !point(section).every(Number.isSafeInteger)) return
      const seen = new Set()
      for (const value of records) {
        if (!Number.isSafeInteger(value) || value < 0 || seen.has(value & 4095)) return
        seen.add(value & 4095)
      }
      for (const value of records) {
        observeCell({
          x: section.x * 16 + ((value >> 8) & 15), y: section.y * 16 + (value & 15),
          z: section.z * 16 + ((value >> 4) & 15)
        }, Math.floor(value / 4096))
      }
    })
  })

  const cellFor=(row,effect)=>effect===PREPARE?row?.prepare?.cell:effect===TILL?row?.till:effect===SOW?row?.sow:row?.harvest
  const targetFor=(row,effect)=>{
    const cell=cellFor(row,effect)
    if(!cell)return null
    const crop=row.crop??'wheat'
    const base=`${row.level}@${row.epoch}:${cell.join(':')}${crop==='wheat'?'':'#'+crop}`
    return effect===PREPARE?`${base}:hand:${row.prepare.item}:${row.prepare.source}:${row.prepare.hand}`:
      effect===TILL?`${base}:till:${row.tool.join(':')}`:base
  }
  async function perform (command, witness, allowed, markDispatched = () => {}, markAuthorityReleased = () => {}) {
    const captured=origin, effect=command.effect
    const options=captured?[captured,...(captured.alternatives??[])].filter(row=>targetFor(row,effect)!==null &&
      (command.target===undefined||command.target===targetFor(row,effect))):[]
    const mark=options.length===1?options[0]:null
    const cell=cellFor(mark,effect)
    if (active || !cell || witness?.stage !== 'ready' || witness.id !== mark.id ||
        command.witness !== mark.id || !admitsAgro(command) || !allowed() || origin !== captured ||
        !live(mark)) throw new Error('agro_not_armed')
    origin = settled = null
    witness.stage = effect
    const abort = new AbortController()
    const ticket = { ...mark, cell, effect, abort, sent: false,
      state: at(effect===TILL?soil(cell):cell)?.stateId, age: null, confirmed: false, finish: null }
    const current = () => allowed() && active === ticket && !abort.signal.aborted && live(ticket)
    const kind=mark.crop??'wheat'
    const stocks=()=>inventory(kind)
    const sameTool=()=>mark.tool&&selected()===mark.tool[1]&&plainSlot(selected())?.[0]===mark.tool[0]&&bot.heldItem===bot.inventory.slots[selected()]
    const eligible = () => current() && plot(cell, effect,kind)
    active = ticket
    let timer, cancel
    try {
      if(effect===PREPARE){
        const plan=mark.prepare
        const now=()=>{
          const observation=view(kind)
          return observation?[observation,...(observation.alternatives??[])]
            .find(row=>targetFor(row,PREPARE)===targetFor(mark,PREPARE))?.prepare:null
        }
        const start=await playerWindow.sync(current,handSignature,abort.signal)
        if(!current()||!equalSignature(plan,now())||!equalSignature(start,handSignature())||
           !equalSignature(plainSlot(plan.source),[plan.item,plan.count])||
           !equalSignature(plainSlot(plan.hand),[plan.carried,plan.carried_count])||selected()!==plan.hand)
          throw new Error('stale_farm_hand')
        // Mode2 swaps a main inventory source with the currently selected hotbar
        // button in one synchronous write; no quickbar-slot click sleep path.
        const expected=start.slice();[expected[1+plan.source],expected[1+plan.hand]]=[expected[1+plan.hand],expected[1+plan.source]]
        markDispatched();await bot.clickWindow(plan.source,plan.hand-36,2)
        const after=await playerWindow.sync(current,handSignature,abort.signal)
        if(!current()||!equalSignature(after,expected)||!equalSignature(handSignature(),expected)||
           !equalSignature(plainSlot(plan.hand),[plan.item,plan.count])||
           !equalSignature(plainSlot(plan.source),[plan.carried,plan.carried_count])||bot.heldItem!==bot.inventory.slots[plan.hand])
          throw new Error('unconfirmed_farm_hand')
        settled=ticket
        return
      }
      const initial = await playerWindow.sync(current, stocks, abort.signal)
      const initialSite = eligible()
      if (!same(initial, mark.slots) || (effect === SOW ? initial[3] <= 0 : effect===TILL ? !sameTool() : false) ||
          !initialSite) throw new Error('unconfirmed_agro_preflight')
      markDispatched() // orientation itself may already have changed
      await bot.lookAt(initialSite.aim, true)
      const observed = new Promise(resolve => { ticket.finish = resolve })
      cancel = () => ticket.finish(false)
      abort.signal.addEventListener('abort', cancel, { once: true })
      timer = setTimeout(cancel, cropWaitMs)
      const target = eligible()
      if (!target || !same(initial, stocks()) || (effect===TILL&&!sameTool()) ||
          (effect === HARVEST && (target.top.hardness !== 0 ||
            !bot.canDigBlock(target.top) || bot.digTime(target.top) !== 0))) {
        throw new Error('agro_site_changed')
      }
      ticket.sent = true
      if (effect === SOW||effect===TILL) {
        // Uses the normal pinned vanilla interaction packet. No async re-aim
        // or local block prediction after the final scope check.
        const up = target.support.position.scaled(0).offset(0, 1, 0)
        await bot._genericPlace(target.support, up, {
          forceLook: 'ignore', delta: up.scaled(effect===TILL?1:.9375).offset(0.5, 0, 0.5)
        })
      } else {
        // The pinned mature wheat is instant. Vanilla START handles it; a
        // scheduled FINISH on that position could hit a later replacement.
        bot._client.write('block_dig', {
          status: 0, location: target.top.position, face: 1, sequence: 0
        })
      }
      if (!await observed || !current()) throw new Error('unconfirmed_agro_cell')
      if(effect===TILL){
        const after=await playerWindow.sync(current,stocks,abort.signal)
        if(!same(initial,after)||!sameTool())throw new Error('unconfirmed_till_hand')
      }
      if (effect === SOW) {
        const after = await playerWindow.sync(current, stocks, abort.signal)
        if (!same(after, [initial[0] - 1, initial[1] - Number(crops[kind].seed===crops[kind].product), initial[2], initial[3] - 1])) {
          throw new Error('unconfirmed_seed_spend')
        }
      }
      if (!current()) throw new Error('agro_scope_retired')
      settled = ticket
    } finally {
      clearTimeout(timer)
      if (cancel) abort.signal.removeEventListener('abort', cancel)
      active = null
      // Native crop timer only resolves observation; it and abort listener
      // were removed above. No scheduled dig FINISH or later gameplay write.
      markAuthorityReleased()
    }
  }

  return {
    invalidate,
    cancelRequest (command, witness) {
      if (!admitsAgro(command) || witness?.id !== command.witness) return
      if (active && command.action_id !== active.id.slice(0, -7) + ':' + active.effect) return
      if (witness.stage === 'ready') witness.stage = 'agro_canceled'
      invalidate()
    },
    read (snapshot, request) {
      const before = typeof request === 'string' && request.endsWith(':before')
      if (before) origin = null
      const available = snapshot.readiness?.nearby && snapshot.readiness.hand &&
        snapshot.nearby_entities_coverage?.truncated === false
      const mark = settled
      const correlated = mark && [0, 1, 2, 3, 4].some(i =>
        request === mark.id.slice(0, -7) + ':after:' + i)
      const v = available ? view(correlated ? mark.crop??'wheat' : null) : null
      last = JSON.stringify(v)
      if (!v) return null
      if (before) {
        const capture=row=>({...row,id:request,actor:bot.entity,health:bot.health,
          position:bot.entity.position.clone(),slots:inventory(row.crop??'wheat')})
        origin=capture(v)
        origin.alternatives=(v.alternatives??[]).map(capture)
      }
      const kind=mark?.crop??'wheat'
      const check=()=>{
        if(mark.effect===PREPARE){
          const plan=mark.prepare
          return selected()===plan.hand&&equalSignature(plainSlot(plan.hand),[plan.item,plan.count])&&
            equalSignature(plainSlot(plan.source),[plan.carried,plan.carried_count])&&
            (!plan.generic||(bot.inventory.slots[plan.hand]?.durabilityUsed??null)===plan.damage&&
              (bot.inventory.slots[plan.source]?.durabilityUsed??null)===plan.carried_damage)
        }
        if(!isFarmland(at(soil(mark.cell))))return false
        if(mark.effect===TILL)return empty(at(mark.cell))&&selected()===mark.tool[1]&&plainSlot(selected())?.[0]===mark.tool[0]&&bot.heldItem===bot.inventory.slots[selected()]
        if(mark.effect===SOW)return age(at(mark.cell),kind)!==null&&v.seeds===mark.slots[0]-1&&
          v.wheat===mark.slots[1]-Number(crops[kind].seed===crops[kind].product)
        return empty(at(mark.cell))
      }
      const readback = correlated && live(mark) && check() ?
        { witness: mark.id, effect: mark.effect, cell: mark.cell, ...(kind==='wheat'?{}:{crop:kind}),
          ...(mark.effect===PREPARE?{transfer:mark.prepare}:mark.effect===TILL?{tool:mark.tool}:{}) } : null
      return { ...v, readback }
    },
    perform
  }
}
