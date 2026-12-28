// One vanilla, inventory-only recipe and one local block placement. Physical
// authority remains with the existing one command queue and probe witness.
import { recipes as historicalRecipes, placementProducts, buildingBlocks } from './materials_profile.mjs'
import { readFileSync } from 'node:fs'
import { checkedPlayerWindow } from './v02_player_window.mjs'

const mixed=JSON.parse(readFileSync(new URL('../../src/relay_v02/world_profiles/minecraft_inventory_recipes.json',import.meta.url),'utf8'))
const recipes={...historicalRecipes,...mixed}
const ingredients=target=>recipes[target]?.ingredients??[[recipes[target]?.material??null,recipes[target]?.consumed??0]]
const stock=items=>Object.fromEntries([...new Set(items.filter(i=>i.slot>=9&&i.slot<=44).map(i=>i.name))].sort().map(name=>[name,items.filter(i=>i.slot>=9&&i.slot<=44&&i.name===name).reduce((n,i)=>n+i.count,0)]))
const deltaMatches=(before,after,target)=>{
 const names=new Set([...Object.keys(before),...Object.keys(after)])
 const expected=new Map(ingredients(target).map(([name,count])=>[name,-count]))
 expected.set(recipeProduct(target),recipes[target].produced)
 return [...names,...expected.keys()].every(name=>(after[name]??0)-(before[name]??0)===(expected.get(name)??0))
}
const CRAFT = 'craft_oak_planks'
const PLACE = 'place_oak_plank'
const kinds = { craft: [CRAFT], place: [PLACE], both: [CRAFT, PLACE] }
const product = 'oak_planks'
const supportNames = new Set(['grass_block', 'dirt', 'stone', 'cobblestone'])
const structural = name => buildingBlocks.has(name)
// A directly observed full support face matters, not a prescribed wall or material.
const safeFloor = b => (supportNames.has(b?.name)||structural(b?.name)) && full(b)
const full = b => b?.shapes?.length === 1 && equal(b.shapes[0], [0, 0, 0, 1, 1, 1])
const isAir = b => ['air', 'cave_air'].includes(b?.name) && b.shapes?.length === 0
const equal = (a, b) => a?.length === b?.length && a?.every((n, i) => n === b[i])
const targetOfCell = c => c && `${c.level}@${c.epoch}:${c.x}:${c.y}:${c.z}${c.material ? "#"+c.material : ""}`
const sameCell = (a, b) => !!a && !!b && ['level', 'epoch', 'x', 'y', 'z','material'].every(k => a[k] === b[k])
const recipeProduct=target=>recipes[target]?.product??target
const slots = (row,target=product) => [...ingredients(target).map(([name])=>name), recipeProduct(target)].map(name => row
  .filter(item => item.slot >= 9 && item.slot <= 44 && item.name === name)
  .reduce((n, item) => n + item.count, 0))
export const creationEffects = new Set([CRAFT, PLACE])

export function admitCreationCommand (command, mode) {
  return (kinds[mode] ?? []).includes(command.effect) &&
    typeof command.witness === 'string' && command.witness.endsWith(':before') &&
    command.action_id === command.witness.slice(0, -7) + ':' + command.effect &&
    (command.target === undefined || typeof command.target === 'string' &&
      (command.effect === CRAFT ? Object.hasOwn(recipes,command.target) :
        /^[a-z0-9_.:/-]{1,128}@[1-9][0-9]{0,15}:-?[0-9]{1,9}:-?[0-9]{1,5}:-?[0-9]{1,9}(#[a-z0-9_]+)?$/.test(command.target) &&
        (!command.target.includes('#') || placementProducts.includes(command.target.split('#')[1]))))
}

export function nativeCreation (bot, columns, mode, playerWindow = checkedPlayerWindow(bot), stash = null) {
  const enabled = kinds[mode] ?? []
  let readback = null
  let active = false

  const windowReady = playerWindow.ready
  const validCarry = items => {
    const rows=items.filter(i=>i.slot>=9&&i.slot<=44)
    return new Set(rows.map(i=>i.slot)).size===rows.length&&rows.every(i=>
      Number.isSafeInteger(i.count)&&i.count>0&&i.count<=Math.min(64,bot.registry.itemsByName[i.name]?.stackSize??64))
  }
  async function sync (current,target=product,crafting=false) {
    try {
      const readback = await playerWindow.sync(current, () => {
        if(!validCarry(bot.inventory.items()))throw new Error("invalid_carry_slot");
        return crafting
        ? {quantities:slots(bot.inventory.items(),target), stock:stock(bot.inventory.items())}
        : slots(bot.inventory.items(),target)})
      const quantities=readback.quantities??readback
      if (quantities.every(n => Number.isSafeInteger(n) && n >= 0 && n <= 36 * 64)) return readback
    } catch {}
    throw new Error('unconfirmed_creation_inventory')
  }

  function canCraft (inventory,target=product) {
    const recipe=recipes[target]
    if(!recipe) return false
    const counts=slots(inventory,target), outputs=counts.at(-1)
    if (!validCarry(inventory) || !enabled.includes(CRAFT) || !windowReady() || bot.game?.gameMode !== 'survival' ||
        !ingredients(target).every(([,need],i)=>counts[i]>=need&&counts[i]<=36*64) || outputs + recipe.produced > 36*64) return false
    try { if(!exactRecipe(target)) return false } catch { return false }
    // This slice has bounded same-item inventory evidence. A free normal
    // slot, a fully consumed input slot, or verified result-stack space can
    // receive the result; existing result stock is not a motive or a veto.
    const stackSize=bot.registry.itemsByName[recipeProduct(target)]?.stackSize ?? 64
    return bot.inventory.slots.slice(9,45).some(item=>item===null) ||
      inventory.some(item=>item.slot>=9 && item.slot<=44 &&
        (ingredients(target).some(([name,n])=>item.name===name&&item.count<=n) ||
         item.name===recipeProduct(target) && item.count+recipe.produced<=stackSize))
  }

  function siteRefs (inventory=bot.inventory.items()) {
    const { position, onGround, eyeHeight } = bot.entity ?? {}
    const level = columns.level()
    if (!validCarry(inventory) || !enabled.includes(PLACE) || !level || !windowReady() || !onGround ||
        bot.game?.gameMode !== 'survival' || !Number.isFinite(eyeHeight) ||
        ![position?.x, position?.y, position?.z].every(Number.isFinite) ||
        !Number.isSafeInteger(position.y)) return []
    const dirs = [[1, 0], [0, -1], [-1, 0], [0, 1]]
    const base = position.floored()
    const eye = position.offset(0,eyeHeight,0)
    const result = []
    for (const item of [...new Set(inventory.filter(i=>i.slot>=9&&i.slot<=44&&placementProducts.includes(i.name)).map(i=>i.name))].sort()) {
      const counts=slots(inventory,item)
      if (!counts.every(n=>Number.isSafeInteger(n) && n>=0 && n<=36*64) || !counts[1]) continue
      const side=dirs.map(([x,z])=>base.offset(x,0,z))
      const upper=structural(item)?dirs.map(([x,z])=>base.offset(x,1,z)):[]
      const roof=structural(item)?[base.offset(0,2,0)]:[]
      const lower=structural(item)?dirs.map(([x,z])=>base.offset(x,-1,z)):[]
      for (const at of [...side,...upper,...roof,...lower]) {
        const cell = { level, epoch: columns.epoch(), x:at.x, y:at.y, z:at.z,
          ...(item!==product ? {material:item} : {}) }
        const binding=placementBinding(cell)
        if(binding) { try { if(visibleSupport(binding,eye)) result.push(cell) } catch {} }
      }
    }
    // The finite local geometry/registered material set supplies a bound;
    // sorting is only canonical serialization, never construction priority.
    return result.sort((a,b)=>targetOfCell(a).localeCompare(targetOfCell(b),'en'))
  }

  function blockAt (cell, offsetY = 0) {
    if (!cell || cell.level !== columns.level() || cell.epoch !== columns.epoch()) return null
    const at = bot.entity.position.scaled(0).offset(cell.x, cell.y + offsetY, cell.z)
    const block = columns.has(at) ? bot.blockAt(at, false) : null
    return block?.position.equals(at) ? block : null
  }

  function placeSupport (cell) {
    const { position: pos, onGround, width } = bot.entity
    if (!cell || ![-1,0,1].includes(cell.y-pos.y) || !onGround || bot.game?.gameMode !== 'survival' ||
        Math.abs(Math.floor(pos.x) - cell.x) + Math.abs(Math.floor(pos.z) - cell.z) !== 1 ||
        !Number.isFinite(width) || width <= 0) return null
    const half = width / 2
    // The player is already at this cell's height. Do not place through its
    // footprint even when its center is outside the destination block.
    if (pos.x + half > cell.x && pos.x - half < cell.x + 1 &&
        pos.z + half > cell.z && pos.z - half < cell.z + 1) return null
    if (!isAir(blockAt(cell)) || !isAir(blockAt(cell, 1))) return null
    if (cell.y === pos.y-1 && (!structural(cell.material??product) || !isAir(blockAt(cell,2)))) return null
    const below = blockAt(cell, -1)
    const vertical = cell.y === pos.y+1
    if (!safeFloor(below) || vertical && (!structural(cell.material??product) || bot.entity.eyeHeight<=1)) return null
    // Retain a positively observed adjacent standing exit if this placement
    // would otherwise occupy one. Additional/unread cells cannot prove escape.
    if (cell.y>=pos.y && [0,1].includes(cell.y-pos.y)) {
      const base=pos.floored(), dirs=[[1,0],[-1,0],[0,1],[0,-1]]
      const exit=q=>isAir(blockAt(q))&&isAir(blockAt(q,1))&&safeFloor(blockAt(q,-1))
      const occupied={...cell,y:base.y}
      if (exit(occupied)&&!dirs.some(([x,z])=>{
        const q={...cell,x:base.x+x,y:base.y,z:base.z+z}
        return (q.x!==cell.x||q.z!==cell.z)&&exit(q)
      }))return null
    }
    const present = Object.values(bot.entities ?? {}).some(entity => {
      if (entity === bot.entity || !entity?.position) return false
      const p = entity.position
      return Math.abs(p.x - (cell.x + 0.5)) < 1 && Math.abs(p.z - (cell.z + 0.5)) < 1 &&
        Math.abs(p.y - cell.y) < 2
    })
    return present ? null : below
  }

  function roofBinding (cell) {
    const {position:pos, width, height, eyeHeight, velocity, onGround} = bot.entity ?? {}
    if (!pos || !cell || cell.y !== pos.y+2 || Math.floor(pos.x)!==cell.x || Math.floor(pos.z)!==cell.z ||
        !onGround || bot.game?.gameMode !== 'survival' || !structural(cell.material??product) ||
        !Number.isFinite(height) || height<=0 || height>1.8 || !Number.isFinite(eyeHeight) ||
        eyeHeight<=0 || eyeHeight>=height || !Number.isFinite(width) || width<=0 || width>.6 ||
        ![velocity?.x,velocity?.y,velocity?.z].every(Number.isFinite) ||
        Math.hypot(velocity.x,velocity.z)>.01 || velocity.y>0 || velocity.y<-.09) return null
    const half=width/2
    if (pos.x-half<cell.x || pos.x+half>cell.x+1 || pos.z-half<cell.z || pos.z+half>cell.z+1 ||
        ![0,-1,-2,1].every(d=>isAir(blockAt(cell,d))) || !safeFloor(blockAt(cell,-3))) return null
    // Preserve one loaded standing escape cell; no closed enclosure or
    // occupied head volume is inferred from an unknown neighbour.
    const dirs=[[1,0],[0,-1],[-1,0],[0,1]]
    const adjacent=([dx,dz])=>({...cell,x:cell.x+dx,z:cell.z+dz})
    if (!dirs.some(d=>{
      const q=adjacent(d)
      return isAir(blockAt(q,-2)) && isAir(blockAt(q,-1)) && safeFloor(blockAt(q,-3))
    })) return null
    // A verified adjacent full support face is sufficient for a single roof
    // placement. Lower wall shape or material is not a construction sequence.
    for(const dir of dirs) {
      const q=adjacent(dir)
      const support=blockAt(q)
      if (!safeFloor(support)) continue
      const face=pos.scaled(0).offset(-dir[0],0,-dir[1])
      const aim=support.position.offset(.5+face.x*.499,.5,.5+face.z*.499)
      if (Object.values(bot.entities ?? {}).some(entity=>{
        if (entity===bot.entity || !entity?.position) return false
        const p=entity.position
        return Math.abs(p.x-(cell.x+.5))<1 && Math.abs(p.z-(cell.z+.5))<1 && Math.abs(p.y-cell.y)<2
      })) return null
      return {support,face,aim,roof:true}
    }
    return null
  }

  function placementBinding(cell) {
    if (cell?.y === bot.entity.position.y+2) return roofBinding(cell)
    const support=placeSupport(cell)
    return support ? {support,face:support.position.scaled(0).offset(0,1,0),
      aim:support.position.offset(.5,.999,.5),roof:false} : null
  }

  function visibleSupport(binding, eye) {
    const {support,aim}=binding
    if (Math.hypot(aim.x-eye.x,aim.y-eye.y,aim.z-eye.z)>3) return false
    let previous, blocked=false
    const seen = bot.world.raycast(eye, aim.minus(eye).normalize(), 3, (block, ray) => {
      const at=block.position, prior=previous??ray.pos.floored()
      if (!columns.has(at) || !at.equals(ray.block) ||
          Math.abs(prior.x-at.x)+Math.abs(prior.y-at.y)+Math.abs(prior.z-at.z)!==(previous?1:0)) {
        blocked=true
        return true
      }
      previous=at
      return !isAir(block)
    })
    return !blocked && !!seen?.position.equals(support.position)
  }

  function exactRecipe (target=product) {
    const recipe=recipes[target]
    const costs=new Map(ingredients(target).map(([name,count])=>[bot.registry.itemsByName[name]?.id,count]))
    const to=bot.registry.itemsByName[recipeProduct(target)]?.id
    if(!Number.isInteger(to)||[...costs.keys()].some(id=>!Number.isInteger(id)))return null
    const count=rows=>Object.fromEntries([...new Set(rows)].map(id=>[id,rows.filter(x=>x===id).length]))
    return bot.recipesFor(to,null,recipe.produced,null).find(rule=>{
      const input=rule.ingredients??rule.inShape?.flat().filter(part=>part.id!==-1)
      if(rule.requiresTable||rule.outShape||rule.result?.id!==to||rule.result.count!==recipe.produced||!input)return false
      const actual=count(input.map(i=>i.id))
      return Object.keys(actual).length===costs.size&&[...costs].every(([id,n])=>actual[id]===n)&&
        rule.delta?.length===costs.size+1&&[...costs].every(([id,n])=>rule.delta.some(i=>i.id===id&&i.count===-n))&&
        rule.delta.some(i=>i.id===to&&i.count===recipe.produced)
    })??null
  }

  async function place (cell, current, expected, markDispatched) {
    const material=cell?.material??product
    if(!placementProducts.includes(material)) throw new Error('unsupported_placement')
    const initial = placementBinding(cell)
    const item = bot.inventory.items().find(i => i.name === material && i.slot >= 9 && i.slot <= 44)
    if (!initial || !item || bot.game?.gameMode !== 'survival' ||
        (initial.roof && !visibleSupport(initial,bot.entity.position.offset(0,bot.entity.eyeHeight,0)))) throw new Error('stale_placement')
    markDispatched()
    await bot.equip(item, 'hand')
    if (!current() || !equal(await sync(current,material), expected) || bot.heldItem?.name !== material) {
      throw new Error('unconfirmed_placement_hand')
    }
    const {aim}=initial
    const eye=bot.entity.position.offset(0,bot.entity.eyeHeight,0)
    await bot.lookAt(aim,true)
    const binding=placementBinding(cell)
    if (!current() || !binding || !initial.support.position.equals(binding.support.position) ||
        !initial.face.equals(binding.face) || initial.support.name!==binding.support.name ||
        !eye.equals(bot.entity.position.offset(0,bot.entity.eyeHeight,0)) ||
        bot.heldItem?.name!==material || !visibleSupport(binding,eye))
      throw new Error('unconfirmed_placement_support')
    const {support,face}=binding
    let observed = false
    const observeState = type => {
      observed = current() && bot.registry.blocksByStateId[type]?.name === material
    }
    const confirmBlock = ({ location, type }) => {
      if (location?.x === cell.x && location.y === cell.y && location.z === cell.z) observeState(type)
    }
    const localCell = ((cell.x & 15) << 8) | ((cell.z & 15) << 4) | (cell.y & 15)
    const confirmSection = ({ chunkCoordinates: section, records }) => {
      if (section?.x !== (cell.x >> 4) || section.y !== (cell.y >> 4) || section.z !== (cell.z >> 4)) return
      for (const record of records) {
        if ((record & 4095) === localCell) observeState(record >> 12)
      }
    }
    bot._client.on('block_change', confirmBlock)
    bot._client.on('multi_block_change', confirmSection)
    try {
      // This pinned plugin path issues inline with no second look/await before
      // send; it still waits for the native server's placement response.
      await bot._placeBlockWithOptions(support, face, { forceLook: 'ignore' })
      const after = await sync(current,material)
      if (!observed || blockAt(cell)?.name !== material || !equal(after, [expected[0], expected[1] - 1])) {
        throw new Error('unconfirmed_placed_block')
      }
      return after
    } finally {
      bot._client.removeListener('block_change', confirmBlock)
      bot._client.removeListener('multi_block_change', confirmSection)
    }
  }

  return {
    invalidate () { readback = null; return active },
    read (inventory) {
      const usable = readback && equal(readback.quantities??[readback.logs, readback.planks], slots(inventory,readback.recipe??readback.cell?.material??product)) &&
        (readback.cell == null || blockAt(readback.cell)?.name === (readback.cell.material??product))
      const available=Object.keys(recipes).filter(target=>canCraft(inventory,target)).sort()
      const sites=siteRefs(inventory)
      const singleton=available.length===1?available[0]:null
      return { craft_ready: available.length>0, ...(singleton&&singleton!==product?{recipe:singleton}:{}),
        site: sites.length===1?sites[0]:null, recipes: available, sites, readback: usable ? readback : null }
    },
    async perform (command, witness, current, markDispatched = () => {}, markAuthorityReleased = () => {}) {
      const view = witness?.creation
      if (active || !view || !admitCreationCommand(command, mode)) throw new Error('creation_not_armed')
      const offeredRecipes=view.recipes??(view.craft_ready?[view.recipe??product]:[])
      const offeredSites=view.sites??(view.site?[view.site]:[])
      const selected=command.target??(command.effect===CRAFT&&offeredRecipes.length===1?offeredRecipes[0]:
        command.effect===PLACE&&offeredSites.length===1?targetOfCell(offeredSites[0]):null)
      const site=command.effect===PLACE?offeredSites.find(c=>targetOfCell(c)===selected):null
      if(command.effect===CRAFT?!offeredRecipes.includes(selected):!site) throw new Error('creation_target_unoffered')
      const target=command.effect===CRAFT?selected:(site.material??product)
      if(command.effect===CRAFT?!recipes[target]:!placementProducts.includes(target)) throw new Error('unsupported_recipe')
      readback = null
      active = true
      const expected = slots(witness.inventory,target)
      // Provenance is a read-only consequence of a positively observed PLACE,
      // not an entitlement and never part of dispatch authorization.
      const stashOwner = site?.material === 'chest' ? stash?.owner() : null
      try {
        const confirmed = await sync(current,target,command.effect===CRAFT)
        const verified = confirmed.quantities??confirmed
        if (!equal(verified, expected)) throw new Error('creation_inventory_changed')
        let after
        if (command.effect === CRAFT) {
          const recipe = view.craft_ready && canCraft(bot.inventory.items(),target) && exactRecipe(target)
          if (!recipe || !current() || bot.game?.gameMode !== 'survival') throw new Error('unsupported_recipe')
          const beforeStock=confirmed.stock
          if(JSON.stringify(beforeStock)!==JSON.stringify(stock(witness.inventory)))throw new Error('creation_inventory_changed')
          markDispatched()
          await bot.craft(recipe, 1, null)
          const confirmedAfter = await sync(current,target,true)
          after = confirmedAfter.quantities??confirmedAfter
          const expectedAfter=([...ingredients(target).map(([,n],i)=>expected[i]-n),expected.at(-1)+recipes[target].produced])
          if(!equal(after,expectedAfter)||!deltaMatches(beforeStock,confirmedAfter.stock,target))throw new Error('unconfirmed_craft')
        } else {
          if (!expected[1] || !siteRefs().some(c=>sameCell(site,c))) throw new Error('stale_placement')
          after = await place(site, current, expected, markDispatched)
        }
        readback = { witness: witness.id, effect: command.effect, logs: after[0], planks: after[1], cell: site, ...(command.effect===CRAFT&&target!==product?{recipe:target}:{}), ...(command.effect===CRAFT?{quantities:after}:{}) }
        if (stashOwner != null && current()) {
          // A failure to retain optional provenance cannot erase the already
          // corroborated physical placement or turn it into an unknown result.
          try { stash?.placed(site, stashOwner) } catch {}
        }
      } finally {
        active = false
        // Inventory-only craft / PLACE fully await their pinned equip,
        // click, look and placement calls. No fire-and-forget write path.
        markAuthorityReleased()
      }
    }
  }
}
