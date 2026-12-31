import assert from 'node:assert/strict'
import { EventEmitter, once } from 'node:events'
import { createRequire } from 'node:module'
import { test } from 'node:test'

import { admitWitnessedEffect, captureProbeWitness, queueBridgeCommands, entityBinding, sameEntity } from './bridge_hooks.mjs'
import { parseArgs, parseCommand } from './protocol.mjs'
import { nativeCreation, creationEffects } from './v02_creation.mjs'
import { nativePlacedChest } from './v02_placed_chest.mjs'
import { readFileSync } from 'node:fs'
import { bodyFence, controlsReleased, terminalAuthorityEffects } from './v02_body_fence.mjs'
import { checkedPlayerWindow } from './v02_player_window.mjs'

const W = 'r:before'
const craft = { type: 'effect', action_id: 'r:craft_oak_planks', effect: 'craft_oak_planks', witness: W }
const place = { type: 'effect', action_id: 'r:place_oak_plank', effect: 'place_oak_plank', witness: W }

class Vector {
  constructor (x, y, z) { Object.assign(this, { x, y, z }) }
  offset (x, y, z) { return new Vector(this.x + x, this.y + y, this.z + z) }
  scaled (n) { return new Vector(this.x * n, this.y * n, this.z * n) }
  minus (p) { return this.offset(-p.x, -p.y, -p.z) }
  normalize () { return this.scaled(1 / Math.hypot(this.x, this.y, this.z)) }
  floored () { return new Vector(Math.floor(this.x), Math.floor(this.y), Math.floor(this.z)) }
  equals (p) { return !!p && p.x === this.x && p.y === this.y && p.z === this.z }
}

function fixture (mode, failure = 'none', placedMaterial = 'oak_planks', stashFactory = null) {
  const bot = new EventEmitter()
  const log = { type: 134, name: 'oak_log', count: 1, slot: 9 }
  const planks = { type: 36, name: placedMaterial, count: 4, slot: 10 }
  const slots = Array(46).fill(null)
  slots[mode === 'craft' ? 9 : 10] = mode === 'craft' ? log : planks
  let alive = true
  let issued = 0
  let syncs = 0
  let placed = false
  Object.assign(bot, {
    entity: { id: 7, position: new Vector(0.5, 64, 0.5), yaw: 0, eyeHeight: 1.62, width: 0.6, onGround: true },
    currentWindow: null,
    health: 20,
    _client: new EventEmitter(),
    game: { gameMode: 'survival' },
    inventory: { id: 0, slots, items: () => slots.filter(Boolean) },
    registry: {
      itemsByName: { oak_log: { id: 134 }, [placedMaterial]: { id: 36 } },
      blocksByStateId: { 20: { name: placedMaterial } }
    },
    blockAt: position => {
      if (position.y === 63) return { name: 'grass_block', position, shapes: [[0, 0, 0, 1, 1, 1]] }
      if (position.equals(new Vector(1, 64, 0)) && placed) {
        return { name: placedMaterial, position, shapes: [[0, 0, 0, 1, 1, 1]] }
      }
      return { name: 'air', position, shapes: [] }
    },
    async _syncWindow () {
      syncs++
      if (failure === 'no-window' || (failure === 'no-post-window' && issued)) return
      if (failure === 'actor-replaced') alive = false
      const items = slots.map(item => item ? { itemId: item.type, itemCount: item.count } : { itemCount: 0 })
      if (failure === 'contradictory-window') items[9] = { itemId: 134, itemCount: 2 }
      bot._client.emit('window_items', { windowId: 0, items, carriedItem: { itemCount: 0 } })
    },
    recipesFor: () => [{
      requiresTable: false,
      result: { id: 36, count: 4 },
      ingredients: [{ id: failure === 'wrong-recipe' ? 110 : 134 }],
      delta: [{ id: 134, count: -1 }, { id: 36, count: 4 }]
    }],
    async craft (recipe, count, table) {
      assert.ok(recipe)
      assert.equal(count, 1)
      assert.equal(table, null)
      issued++
      slots[9] = null
      slots[10] = planks
    },
    async equip (item, hand) { assert.equal(hand, 'hand'); bot.heldItem = item },
    async lookAt () {},
    world: {
      raycast (eye, direction, distance, matcher) {
        assert.ok(eye.equals(bot.entity.position.offset(0,bot.entity.eyeHeight,0)))
        assert.equal(distance,3)
        if (!(direction.x>0 && direction.y<0) || Math.abs(direction.z)>1e-9) return null
        const path = placed ? [new Vector(0,65,0),new Vector(1,65,0),new Vector(1,64,0)]
          : [new Vector(0, 65, 0), new Vector(0, 64, 0),new Vector(1, 64, 0),new Vector(1, 63, 0)]
        if (failure === 'missing-sight' && bot.heldItem) path.splice(1, 1)
        for (const at of path) {
          const block = bot.blockAt(at)
          if (matcher(block, { pos: eye, block: at })) return block
        }
        return null
      }
    },
    async _placeBlockWithOptions (support, face, options) {
      assert.ok(support.position.equals(new Vector(1, 63, 0)))
      assert.ok(face.equals(new Vector(0, 1, 0)))
      assert.equal(options.forceLook, 'ignore')
      issued++
      placed = true
      if (failure !== 'no-inventory-delta') planks.count--
      if (['section', 'foreign-section'].includes(failure)) {
        bot._client.emit('multi_block_change', {
          chunkCoordinates: { x: 0, y: failure === 'foreign-section' ? 5 : 4, z: 0 },
          records: [(20 << 12) | (1 << 8)]
        })
      } else if (failure !== 'no-wire-block') {
        bot._client.emit('block_change', {
          location: new Vector(failure === 'foreign-block' ? 2 : 1, 64, 0), type: 20
        })
      }
    }
  })
  const columns = { level: () => 'minecraft:overworld', epoch: () => 1, has: () => true }
  bot._client.write = (name, fields) => {
    assert.equal(name, 'window_click')
    assert.deepEqual(fields, {
      windowId: 0, stateId: -1, slot: -999, mouseButton: 2, mode: 5,
      changedSlots: [], cursorItem: { itemCount: 0, components: [], removeComponents: [] }
    })
    // The private CPU fixture controls when the authoritative packet arrives.
    void bot._syncWindow()
  }
  const provider = nativeCreation(bot, columns, mode, checkedPlayerWindow(bot, 40), stashFactory?.(bot, columns))
  bot.emit('inject_allowed')
  const inventory = bot.inventory.items()
  const witness = captureProbeWitness(bot, W, { inventory, food: 20 })
  witness.creation = provider.read(inventory)
  return {
    bot, provider, witness, current: () => alive, issued: () => issued, syncs: () => syncs
  }
}

test('creation command is exact, mode-negotiated, current-witness only', () => {
  assert.equal(parseArgs([
    '--port', '25579', '--version', '1.21.8', '--creation', 'both'
  ]).creation, 'both')
  assert.throws(() => parseArgs(['--version', '1.21.8', '--creation', 'both']))
  assert.deepEqual(parseCommand(craft, undefined, 'craft'), craft)
  assert.throws(() => parseCommand(place, undefined, 'craft'))
  assert.throws(() => parseCommand({ ...place, x: 2 }, undefined, 'place'))
  assert.throws(() => parseCommand({ ...craft, witness: null }, undefined, 'craft'))
  assert.throws(() => parseCommand({ ...craft, action_id: 'other:craft_oak_planks' }, undefined, 'craft'))
  const { bot, witness } = fixture('craft')
  admitWitnessedEffect(bot, witness, craft)
  assert.throws(() => admitWitnessedEffect(bot, witness, craft), /used_body_witness/)
})

test('craft only once with exact recipe and independent same-window inventory readback', async () => {
  const { bot, provider, witness, current, issued, syncs } = fixture('craft')
  assert.equal(witness.creation.craft_ready, true)
  await provider.perform(craft, witness, current)
  assert.equal(issued(), 1)
  assert.equal(syncs(), 2)
  assert.deepEqual(provider.read(bot.inventory.items()).readback, {
    witness: W, effect: craft.effect, logs: 0, planks: 4, cell: null, quantities:[0,4]
  })
  for (const failure of ['no-window', 'contradictory-window', 'actor-replaced', 'wrong-recipe', 'no-post-window']) {
    const f = fixture('craft', failure)
    await assert.rejects(f.provider.perform(craft, f.witness, f.current))
    assert.equal(f.issued(), failure === 'no-post-window' ? 1 : 0)
    assert.equal(f.provider.read(f.bot.inventory.items()).readback, null)
  }
})

test('placement checks loaded attached cell, server update and item loss independently', async () => {
  const { bot, provider, witness, current, issued, syncs } = fixture('place')
  assert.deepEqual(witness.creation.site, { level: 'minecraft:overworld', epoch: 1, x: 1, y: 64, z: 0 })
  await provider.perform(place, witness, current)
  assert.equal(issued(), 1)
  assert.equal(syncs(), 3)
  assert.deepEqual(provider.read(bot.inventory.items()).readback, {
    witness: W, effect: place.effect, logs: 0, planks: 3, cell: witness.creation.site
  })
  for (const failure of ['foreign-block', 'foreign-section', 'no-wire-block', 'no-inventory-delta']) {
    const f = fixture('place', failure)
    await assert.rejects(f.provider.perform(place, f.witness, f.current), /unconfirmed_placed_block/)
    assert.equal(f.issued(), 1)
    assert.equal(f.provider.read(f.bot.inventory.items()).readback, null)
  }
  const section = fixture('place', 'section')
  await section.provider.perform(place, section.witness, section.current)
  assert.equal(section.provider.read(section.bot.inventory.items()).readback.planks, 3)
  const gap = fixture('place', 'missing-sight')
  await assert.rejects(gap.provider.perform(place, gap.witness, gap.current), /unconfirmed_placement_support/)
  assert.equal(gap.issued(), 0)
  const overlap = fixture('place')
  overlap.bot.entity.position.x = 0.69
  assert.ok(overlap.provider.read(overlap.bot.inventory.items()).site)
  overlap.bot.entity.position.x = 0.95
  assert.equal(overlap.provider.read(overlap.bot.inventory.items()).site, null)
  await assert.rejects(overlap.provider.perform(place, overlap.witness, overlap.current), /stale_placement/)
  assert.equal(overlap.issued(), 0)
  const stale = fixture('place')
  stale.bot.entity.position.x = 2.5
  await assert.rejects(stale.provider.perform(place, stale.witness, stale.current), /stale_placement/)
  assert.equal(stale.issued(), 0)
})

test('validated shutdown wins while craft/equip/aim is awaiting packets', async () => {
  for (const [mode, operation, waiting, issued] of [
    ['craft', craft, '_syncWindow', 0],
    ['place', place, 'equip', 0],
    ['place', place, 'lookAt', 0],
    ['craft', craft, 'craft', 1],
    ['place', place, '_placeBlockWithOptions', 1]
  ]) {
    const { bot, provider, witness, current, issued: writes, syncs } = fixture(mode)
    const reached = Promise.withResolvers()
    const release = Promise.withResolvers()
    const finished = Promise.withResolvers()
    const original = bot[waiting]
    bot[waiting] = async (...args) => {
      if (issued) await original(...args)
      reached.resolve()
      await release.promise
      if (!issued) return original(...args)
    }
    let stopped = 0
    let started = 0
    const input = queueBridgeCommands(
      line => {
        try { return parseCommand(JSON.parse(line), undefined, mode) } catch { return { type: 'bad' } }
      },
      async cmd => {
        if (cmd.type !== 'effect') return
        started++
        try {
          await provider.perform(cmd, witness, () => stopped === 0 && current())
          finished.resolve('incorrect_success')
        } catch (error) {
          finished.resolve(error.message)
        }
      },
      () => stopped === 0,
      () => { stopped++; provider.invalidate() },
      finished.reject
    )
    input(JSON.stringify(operation))
    await reached.promise
    // Keep ordinary protocol validation even for the highest-priority command.
    input('{"type":"shutdown","extra":1}')
    assert.equal(stopped, 0)
    input(JSON.stringify(operation))
    input('{"type":"shutdown"}')
    input('{"type":"shutdown"}')
    assert.equal(stopped, 1, waiting)
    assert.equal(writes(), issued, waiting)
    const beforeRelease = syncs()
    release.resolve()
    assert.match(await finished.promise, /unconfirmed_creation_inventory|creation_body_unavailable|unconfirmed_placement_/)
    await new Promise(queueMicrotask)
    assert.equal(started, 1, waiting)
    assert.equal(writes(), issued, waiting)
    assert.equal(syncs(), beforeRelease + Number(waiting === '_syncWindow'), waiting)
    assert.equal(provider.read(bot.inventory.items()).readback, null, waiting)
  }
})

test('pinned protocol closes outgoing serializer before a late plugin click can write', async () => {
  const requireHere = createRequire(import.meta.url)
  const require = createRequire(requireHere.resolve('mineflayer/package.json'))
  const { Client, states } = require('minecraft-protocol')
  const client = new Client(false, '1.21.8')
  client.state = states.PLAY
  const out = []
  client.serializer.on('data', row => out.push(row))
  const end = once(client.serializer, 'end')
  client.write('held_item_slot', { slotId: 1 })
  client.end('test shutdown')
  assert.equal(client.serializer.writable, false)
  client.write('held_item_slot', { slotId: 2 })
  client.write('window_click', {})
  await end
  assert.equal(out.length, 1)
})

test('creation marks only actual mutation boundary; placement equip is already partial dispatch', async () => {
  for(const failure of ['wrong-recipe','no-post-window']){
    const f=fixture('craft',failure);let marked=0
    await assert.rejects(f.provider.perform(craft,f.witness,f.current,()=>marked++))
    assert.equal(marked, failure==='wrong-recipe'?0:1)
  }
  const f=fixture('place','missing-sight'); let marked=0
  await assert.rejects(f.provider.perform(place,f.witness,f.current,()=>marked++),/unconfirmed_placement_support/)
  assert.equal(f.issued(),0) // no placement yet, but prior equip/aim has already executed
  assert.equal(marked,1)
})

test('registry birch wood recipe uses concrete recipe offer and actual independent deltas', async () => {
  const f=fixture('craft')
  const log=f.bot.inventory.slots[9]
  Object.assign(log,{name:'birch_log',type:136})
  Object.assign(f.bot.registry.itemsByName,{birch_log:{id:136},birch_planks:{id:38}})
  let sent=0
  f.bot.recipesFor=()=>[{requiresTable:false,result:{id:38,count:4},ingredients:[{id:136}],delta:[{id:136,count:-1},{id:38,count:4}]}]
  f.bot.craft=async(rule,count,table)=>{assert.equal(rule.result.id,38);assert.equal(count,1);assert.equal(table,null);sent++;f.bot.inventory.slots[9]=null;f.bot.inventory.slots[10]={name:'birch_planks',type:38,count:4,slot:10}}
  f.witness.creation=f.provider.read(f.bot.inventory.items())
  assert.equal(f.witness.creation.recipe,'birch_planks')
  await f.provider.perform(craft,f.witness,f.current)
  assert.equal(sent,1)
  assert.deepEqual(f.provider.read(f.bot.inventory.items()).readback,{witness:W,effect:craft.effect,logs:0,planks:4,cell:null,recipe:'birch_planks',quantities:[0,4]})
})

test('all bounded profile wood recipes exist in pinned Minecraft 1.21.8 registry', async ()=>{
  const {recipes}=await import('./materials_profile.mjs')
  const require=createRequire(import.meta.url)
  const db=require('minecraft-data')('1.21.8')
  const {Recipe}=require('prismarine-recipe')('1.21.8')
  for(const [product,rule] of Object.entries(recipes)) {
    const from=db.itemsByName[rule.material].id,to=db.itemsByName[rule.product??product].id
    assert.ok(Recipe.find(to,null).some(r=>!r.requiresTable&&r.result.id===to&&r.result.count===rule.produced&&r.delta.length===2&&r.delta.some(i=>i.id===from&&i.count===-rule.consumed)&&r.delta.some(i=>i.id===to&&i.count===rule.produced)),product)
  }
  assert.ok(Recipe.find(db.itemsByName.bread.id,null).every(r=>r.requiresTable))
})

test('PLACE binds exact alternative wood board, native block kind and stock decrement',async()=>{
  const f=fixture('place')
  Object.assign(f.bot.inventory.slots[10],{name:'birch_planks',type:38})
  f.bot.registry.blocksByStateId[20]={name:'birch_planks'}
  const original=f.bot.blockAt
  f.bot.blockAt=p=>{const b=original(p);return b.name==='oak_planks'?{...b,name:'birch_planks'}:b}
  f.witness.creation=f.provider.read(f.bot.inventory.items())
  assert.equal(f.witness.creation.site.material,'birch_planks')
  await f.provider.perform(place,f.witness,f.current)
  assert.equal(f.issued(),1)
  assert.equal(f.provider.read(f.bot.inventory.items()).readback.cell.material,'birch_planks')
  assert.equal(f.provider.read(f.bot.inventory.items()).readback.planks,3)
  const g=fixture('place')
  Object.assign(g.bot.inventory.slots[10],{name:'birch_planks',type:38})
  // Native server reports oak on the selected birch target: never a success.
  g.witness.creation=g.provider.read(g.bot.inventory.items())
  await assert.rejects(g.provider.perform(place,g.witness,g.current),/unconfirmed_placed_block/)
  assert.equal(g.issued(),1)
  assert.equal(g.provider.read(g.bot.inventory.items()).readback,null)
})


test('PLACE preserves qualified materials across multiple valid stacks',()=>{
  const f=fixture('place')
  f.bot.inventory.slots[10].count=64
  f.bot.inventory.slots[11]={name:'oak_planks',count:1,type:15,slot:11}
  f.bot.inventory.slots[12]={name:'birch_planks',count:4,type:38,slot:12}
  assert.deepEqual(new Set(f.provider.read(f.bot.inventory.items()).sites.map(s=>s.material??'oak_planks')),new Set(['oak_planks','birch_planks']))
  // Aggregate count may exceed one stack while both placements remain valid.
  f.bot.inventory.slots[13]={name:'birch_planks',count:64,type:38,slot:13}
  assert.deepEqual(new Set(f.provider.read(f.bot.inventory.items()).sites.map(s=>s.material??'oak_planks')),new Set(['oak_planks','birch_planks']))
  assert.equal(f.issued(),0)
})

for(const [board,count,target,n] of [['oak_planks',4,'crafting_table',1],['birch_planks',2,'stick',4]]){
  test(`2x2 ${target} is bound to the actually selected ${board} variant`,async()=>{
    const f=fixture('craft')
    const require=createRequire(import.meta.url),db=require('minecraft-data')('1.21.8')
    const {Recipe}=require('prismarine-recipe')('1.21.8')
    f.bot.registry.itemsByName=db.itemsByName
    f.bot.inventory.slots[9]={name:board,type:db.itemsByName[board].id,count,slot:9}
    f.bot.recipesFor=id=>Recipe.find(id,null)
    let sent=0
    f.bot.craft=async(rule,amount,table)=>{
      assert.equal(table,null);assert.equal(amount,1);assert.equal(rule.requiresTable,false)
      assert.equal(rule.result.id,db.itemsByName[target].id)
      assert.ok(rule.delta.some(i=>i.id===db.itemsByName[board].id&&i.count===-count));sent++
      f.bot.inventory.slots[9]=null;f.bot.inventory.slots[10]={name:target,type:db.itemsByName[target].id,count:n,slot:10}
    }
    f.witness.inventory=f.bot.inventory.items()
    f.witness.creation=f.provider.read(f.bot.inventory.items())
    assert.ok(f.witness.creation.recipes.includes(`${target}#${board}`))
    await f.provider.perform({...craft,target:`${target}#${board}`},f.witness,f.current)
    assert.equal(sent,1)
    assert.deepEqual(f.provider.read(f.bot.inventory.items()).readback,{witness:W,effect:craft.effect,logs:0,planks:n,cell:null,recipe:`${target}#${board}`,quantities:[0,n]})
  })
}

test('actual crafting table item can be placed with same cell/block and count proof',async()=>{
  const f=fixture('place')
  Object.assign(f.bot.inventory.slots[10],{name:'crafting_table',type:320,count:1})
  f.bot.registry.blocksByStateId[20]={name:'crafting_table'}
  const original=f.bot.blockAt;f.bot.blockAt=p=>{const b=original(p);return b.name==='oak_planks'?{...b,name:'crafting_table'}:b}
  const put=f.bot._placeBlockWithOptions;f.bot._placeBlockWithOptions=async(...args)=>{await put(...args);f.bot.inventory.slots[10]=null}
  f.witness.inventory=f.bot.inventory.items()
  f.witness.creation=f.provider.read(f.bot.inventory.items());assert.equal(f.witness.creation.site.material,'crafting_table')
  await f.provider.perform(place,f.witness,f.current)
  assert.equal(f.provider.read(f.bot.inventory.items()).readback.cell.material,'crafting_table')
})

// The second independent PLACE uses exactly the confirmed first block as
// physical support. No roof, base registration, or multi-cell operation.
test('ordinary second PLACE extends an observed adjacent plank one level up', async ()=>{
  const f=fixture('place')
  await f.provider.perform(place,f.witness,f.current)
  const upperSite={level:'minecraft:overworld',epoch:1,x:1,y:65,z:0}
  assert.deepEqual(f.provider.read(f.bot.inventory.items()).site,upperSite)
  const witness=captureProbeWitness(f.bot,'upper:before',{inventory:f.bot.inventory.items(),food:20})
  witness.creation=f.provider.read(f.bot.inventory.items())
  const supportAt=new Vector(1,64,0), targetAt=new Vector(1,65,0)
  let upperPlaced=false, writes=0
  const natural=f.bot.blockAt
  f.bot.blockAt=p=>upperPlaced && p.equals(targetAt)
    ? {name:'oak_planks',position:p,shapes:[[0,0,0,1,1,1]]} : natural(p)
  f.bot.world.raycast=(eye,direction,reach,matcher)=>{
    assert.equal(reach,3)
    if (!(direction.x>0 && direction.y<0) || Math.abs(direction.z)>1e-9) return null
    for (const p of [new Vector(0,65,0),targetAt,supportAt]) {
      const block=f.bot.blockAt(p)
      if(matcher(block,{pos:eye,block:p})) return block
    }
    return null
  }
  f.bot._placeBlockWithOptions=async(support,face)=>{
    assert.ok(support.position.equals(supportAt))
    assert.ok(face.equals(new Vector(0,1,0)))
    writes++
    upperPlaced=true
    f.bot.inventory.slots[10].count--
    f.bot._client.emit('block_change',{location:targetAt,type:20})
  }
  await f.provider.perform({...place,witness:witness.id,action_id:'upper:place_oak_plank'},witness,f.current)
  const final=f.provider.read(f.bot.inventory.items())
  assert.equal(writes,1)
  assert.equal(final.readback.planks,2)
  assert.deepEqual(final.readback.cell,upperSite)
  assert.equal(final.site,null,'two-block wall is the maximum bounded local extension')
})

test('lost, partial or obstructed upper support cannot issue the chosen next block',async()=>{
  for(const change of ['lost','partial','occupied']) {
    const f=fixture('place')
    await f.provider.perform(place,f.witness,f.current)
    assert.equal(f.provider.read(f.bot.inventory.items()).site.y,65)
    const witness=captureProbeWitness(f.bot,'upper:before',{inventory:f.bot.inventory.items(),food:20})
    witness.creation=f.provider.read(f.bot.inventory.items())
    const old=f.bot.blockAt
    if(change==='occupied') f.bot.entities={12:{position:new Vector(1.5,65,.5)}}
    else f.bot.blockAt=p=>p.equals(new Vector(1,64,0))
      ? change==='lost' ? {name:'air',position:p,shapes:[]} :
        {name:'oak_planks',position:p,shapes:[[0,0,0,1,.5,1]]} : old(p)
    let marked=0
    await assert.rejects(f.provider.perform({...place,witness:witness.id,action_id:'upper:place_oak_plank'},
      witness,f.current,()=>marked++),/stale_placement/)
    assert.equal(marked,0)
    assert.equal(f.issued(),1)
    assert.equal(f.provider.read(f.bot.inventory.items()).readback,null)
  }
})

function canopyFixture(mode='normal') {
  const f=fixture('place')
  let covered=false, sent=0, denied=false
  const own=new Vector(0,66,0), support=new Vector(1,66,0)
  Object.assign(f.bot.entity,{height:1.8,velocity:new Vector(0,-.0784,0)})
  const old=f.bot.blockAt
  f.bot.blockAt=p=>{
    const wall = (p.x===1 && p.z===0 && p.y>=64 && p.y<=66 && !(denied&&p.y===66))
      || (mode==='sealed' && p.y>=64 && p.y<=65 && Math.abs(p.x)+Math.abs(p.z)===1)
    if(wall || (covered&&p.equals(own))) return {name:'oak_planks',position:p,shapes:[[0,0,0,1,1,1]]}
    return old(p)
  }
  f.bot.world.raycast=(eye,direction,distance,matcher)=>{
    assert.equal(distance,3)
    if (!(direction.x>0 && direction.y>0) || Math.abs(direction.z)>1e-9) return null
    const positions=[new Vector(0,65,0),own,support]
    if(mode==='unknown') positions.splice(1,1)
    for(const p of positions) {
      const b=f.bot.blockAt(p)
      if(matcher(b,{pos:eye,block:p})) return b
    }
    return null
  }
  f.bot._placeBlockWithOptions=async(block,face)=>{
    assert.ok(block.position.equals(support))
    assert.ok(face.equals(new Vector(-1,0,0)))
    sent++
    covered=true
    f.bot.inventory.slots[10].count--
    f.bot._client.emit('block_change',{location:own,type:20})
  }
  const read=()=>f.provider.read(f.bot.inventory.items())
  return {...f,sent:()=>sent,read,withdraw:()=>{denied=true}}
}

test('current three-block wall supports one independently selected canopy cell with exact side-face proof',async()=>{
  const f=canopyFixture()
  const site=f.read().site
  assert.deepEqual(site,{level:'minecraft:overworld',epoch:1,x:0,y:66,z:0})
  const witness=captureProbeWitness(f.bot,W,{inventory:f.bot.inventory.items(),food:20})
  witness.creation=f.read()
  await f.provider.perform(place,witness,f.current)
  assert.equal(f.sent(),1)
  assert.deepEqual(f.read().readback.cell,site)
  assert.equal(f.read().readback.planks,3)
})

test('roof placement is unavailable with missing readback, no escape, or body too tall',async()=>{
  for(const mode of ['unknown','sealed','tall','support-lost']) {
    const f=canopyFixture(mode)
    if(mode==='tall') f.bot.entity.height=2.1
    const site=f.read().site
    if(mode==='support-lost') {
      assert.equal(site.y,66)
      const witness=captureProbeWitness(f.bot,W,{inventory:f.bot.inventory.items(),food:20})
      witness.creation=f.read()
      f.withdraw()
      let marked=0
      await assert.rejects(f.provider.perform(place,witness,f.current,()=>marked++),/stale_placement/)
      assert.equal(marked,0)
    } else assert.ok(!site || site.y<66)
    assert.equal(f.sent(),0)
  }
})


// Exercise the actual bridge dispatch entry and actual nativeCreation
// provider together. The synthetic game controls packet timing only.
const bridgeSource=readFileSync(new URL('./bridge.mjs',import.meta.url),'utf8')
const bridgeEntry=bridgeSource.slice(bridgeSource.indexOf('function emitEffectResult (command'),bridgeSource.indexOf('\nfunction handleShutdown ()'))
function bridgeCreation(f,command=place,provider=f.provider){
  const bot=f.bot;bot.entity.uuid='self';bot.entities={[bot.entity.id]:bot.entity}
  bot.inventory.selectedItem=null;bot.targetDigBlock=null;bot.usingHeldItem=false
  bot.jumpQueued=false;bot.getControlState=()=>false
  Object.assign(bot._client,{state:'play',ended:false,serializer:{writable:true},socket:{writable:true,destroyed:false}})
  const actor=entityBinding(bot.entity,1);f.witness.actor=actor
  const movePulse={active:()=>false}
  let epoch=1
  const fence=bodyFence(bot,movePulse,()=>epoch);fence.admit(actor,false)
  const receipts=[]
  const env={bot,actor,fence,witness:f.witness,creation:provider,creationEffects,controlsReleased,terminalAuthorityEffects,
    nativeErrorVersion:0,spawned:true,pulseReady:true,closing:false,ended:false,parentGone:false,bodyAborted:false,
    freshInventory:{currentSelf:()=>true,handKnown:()=>true},step:null,corridor:null,sleep:null,homeProbe:null,
    config:{menu:false},menuEffects:new Set(),equipmentEffects:new Set(),agroEffects:new Set(),DROP_EFFECT:'drop_dirt',
    BRACE_EFFECT:'brace_item',defense:null,SWIM_EFFECT:'swim_escape',LOOK_EFFECT:'look_at_observed',seenActionIds:new Set(),movePulse,
    columns:{level:()=> 'minecraft:overworld',epoch:()=>epoch},sameEntity,admitWitnessedEffect,currentMobs:new Map(),
    emit:(type,row)=>{assert.equal(type,'effect_result');receipts.push(row)}}
  const run=new Function(...Object.keys(env),bridgeEntry+'\nreturn handleEffect;')(...Object.values(env))
  async function perform(){
    fence.capture(command);fence.begin()
    try {await run(command)} finally {fence.end()}
    return receipts.at(-1)
  }
  return {perform,bumpEpoch:()=>epoch++,receipts,proof:(request)=>fence.effectProof(request,actor),fence}
}
test('actual PLACE rejected after equip changed hand; terminal writer proof is not no-effect or success',async()=>{
  const f=fixture('place'),bridge=bridgeCreation(f)
  const prior=f.bot.equip;let equipWrites=0
  f.bot.equip=async(...args)=>{equipWrites++;await prior(...args);f.bot.heldItem={name:'other'}}
  const receipt=await bridge.perform()
  assert.equal(equipWrites,1);assert.equal(f.issued(),0)
  assert.equal(receipt.error,'unconfirmed_placement_hand')
  assert.equal(receipt.result,'rejected');assert.equal(receipt.dispatch,undefined)
  assert.equal(receipt.authority_released,true)
})
test('applied terminal PLACE and rejected ambiguous post-placement both prove retired native writer, not result alone',async()=>{
 for(const failure of ['none','no-inventory-delta']){
  const f=fixture('place',failure),bridge=bridgeCreation(f)
  const row=await bridge.perform()
  assert.equal(f.issued(),1)
  assert.equal(row.result,failure==='none'?'applied':'rejected')
  assert.equal(row.authority_released,true)
  assert.equal(row.dispatch,undefined)
 }
})
test('authority release is withheld for stale epoch, unknown transport, active controls, cursor, foreign body, and unproven provider',async()=>{
 for(const kind of ['epoch','transport','controls','cursor','body','provider']){
  const f=fixture('place')
  const custom={perform:async(command,witness,current,mark)=>{mark();throw Error('unconfirmed_placement_hand')}}
  const bridge=bridgeCreation(f,place,kind==='provider'?custom:f.provider)
  const original=f.bot.equip
  f.bot.equip=async(...args)=>{
    await original(...args)
    if(kind==='epoch')bridge.bumpEpoch()
    if(kind==='transport')f.bot._client.serializer={writable:true} // changed serializer: no same transport proof
    if(kind==='controls')f.bot.getControlState=()=>true
    if(kind==='cursor')f.bot.inventory.selectedItem={name:'oak_planks'}
    if(kind==='body')f.bot.entity={...f.bot.entity}
    f.bot.heldItem={name:'other'}
  }
  const row=await bridge.perform()
  assert.equal(row.result,'rejected',kind)
  assert.equal(row.authority_released,undefined,kind)
  assert.equal(row.dispatch,undefined,kind)
 }
})
test('actual post-dispatch PLACE refusal later proves independent terminal authority only',async()=>{
 const f=fixture('place'),bridge=bridgeCreation(f)
 f.bot._placeBlockWithOptions=async()=>{f.bot.inventory.selectedItem={name:'oak_planks'};throw Error('Server refused to place; the block is still air')}
 const row=await bridge.perform()
 assert.equal(row.result,'rejected');assert.equal(row.dispatch,undefined);assert.equal(row.authority_released,undefined)
 const request=W.slice(0,-7)+':effect_release:'+place.effect
 assert.equal(bridge.proof(request),null)
 f.bot.inventory.selectedItem=null
 const expected={action_id:place.action_id,actor:{entity_id:f.bot.entity.id,spawn_seq:1}}
 assert.deepEqual(bridge.proof(request),expected)
 assert.equal(bridge.proof('other:effect_release:'+place.effect),null)
 assert.equal(bridge.proof(W),null)
 f.bot._client.socket.writable=false
 assert.equal(bridge.proof(request),null)
 f.bot._client.socket.writable=true
 assert.deepEqual(bridge.proof(request),expected)
 bridge.bumpEpoch()
 assert.equal(bridge.proof(request),null)
})
test('a subsequent queued write or replay invalidates the exact prior terminal effect witness',async()=>{
 const f=fixture('place'),bridge=bridgeCreation(f)
 await bridge.perform()
 const request=W.slice(0,-7)+':effect_release:'+place.effect
 assert.ok(bridge.proof(request))
 bridge.fence.capture({type:'effect',effect:'dig_block'})
 assert.equal(bridge.proof(request),null)
 await bridge.perform() // duplicate same request cannot restore terminal
 assert.equal(bridge.receipts.at(-1).error,'duplicate_action_id')
 assert.equal(bridge.proof(request),null)
})
test('terminal marker from an unaudited or unfinished provider is no recovery proof',async()=>{
 const f=fixture('place'),bridge=bridgeCreation(f,place,{perform:async(_cmd,_w,_current,mark)=>{mark();throw Error('pending writer')}})
 const row=await bridge.perform()
 assert.equal(row.authority_released,undefined)
 assert.equal(bridge.proof(W.slice(0,-7)+':effect_release:'+place.effect),null)
})

test('creation explicit pre-effect refusal remains NOT_APPLIED without authority_released',async()=>{
 const f=fixture('place'),bridge=bridgeCreation(f)
 f.bot.entity.position.x=3
 const row=await bridge.perform()
 assert.equal(f.issued(),0);assert.equal(row.result,'rejected')
 assert.equal(row.dispatch,'NOT_APPLIED');assert.equal(row.authority_released,undefined)
})

test('plural CRAFT offers preserve nonzero output capacity; exact requested recipe only',async()=>{
  const f=fixture('craft')
  const db=createRequire(import.meta.url)('minecraft-data')('1.21.8')
  const {Recipe}=createRequire(import.meta.url)('prismarine-recipe')('1.21.8')
  f.bot.registry.itemsByName=db.itemsByName
  f.bot.inventory.slots[9]={name:'oak_log',type:db.itemsByName.oak_log.id,count:1,slot:9}
  f.bot.inventory.slots[10]={name:'oak_planks',type:db.itemsByName.oak_planks.id,count:4,slot:10}
  f.bot.recipesFor=id=>Recipe.find(id,null)
  f.witness.inventory=f.bot.inventory.items()
  f.witness.creation=f.provider.read(f.witness.inventory)
  assert.deepEqual(f.witness.creation.recipes,['crafting_table#oak_planks','oak_button#mix1','oak_planks','oak_pressure_plate#mix1','stick#oak_planks'])
  assert.equal(f.witness.creation.recipe,undefined)
  await assert.rejects(f.provider.perform(craft,f.witness,f.current),/creation_target_unoffered/)
  await assert.rejects(f.provider.perform({...craft,target:'birch_planks'},f.witness,f.current),/creation_target_unoffered/)
  let writes=0
  f.bot.craft=async(rule,count,table)=>{
    assert.equal(rule.result.id,db.itemsByName.oak_planks.id)
    assert.equal(count,1);assert.equal(table,null);writes++
    f.bot.inventory.slots[9]=null
    f.bot.inventory.slots[10].count+=4
  }
  const explicit={...craft,target:'oak_planks'}
  assert.deepEqual(parseCommand(explicit,undefined,'craft'),explicit)
  await f.provider.perform(explicit,f.witness,f.current)
  assert.equal(writes,1)
  assert.equal(f.provider.read(f.bot.inventory.items()).readback.planks,8)
})

test('plural placement sites allow the explicit nonprimary cell; no implicit first or fabricated site',async()=>{
  const f=fixture('place')
  const original=f.bot.world.raycast
  f.bot.world.raycast=(eye,direction,reach,matcher)=>{
    if (direction.x>0) return original(eye,direction,reach,matcher)
    if (!(direction.x<0&&direction.y<0)||Math.abs(direction.z)>1e-9) return null
    for(const at of [new Vector(0,65,0),new Vector(0,64,0),new Vector(-1,64,0),new Vector(-1,63,0)]){
      const b=f.bot.blockAt(at);if(matcher(b,{pos:eye,block:at}))return b
    }
    return null
  }
  f.witness.creation=f.provider.read(f.bot.inventory.items())
  assert.deepEqual(f.witness.creation.sites.map(c=>c.x),[-1,1])
  assert.equal(f.witness.creation.site,null)
  await assert.rejects(f.provider.perform(place,f.witness,f.current),/creation_target_unoffered/)
  await assert.rejects(f.provider.perform({...place,target:'minecraft:overworld@1:0:64:8'},f.witness,f.current),/creation_target_unoffered/)
  const at=new Vector(-1,64,0),old=f.bot.blockAt
  let placed=false,writes=0
  f.bot.blockAt=p=>placed&&p.equals(at)?{name:'oak_planks',position:p,shapes:[[0,0,0,1,1,1]]}:old(p)
  f.bot._placeBlockWithOptions=async(support,face)=>{
    assert.ok(support.position.equals(at.offset(0,-1,0)));assert.ok(face.equals(new Vector(0,1,0)))
    placed=true;writes++;f.bot.inventory.slots[10].count--
    f.bot._client.emit('block_change',{location:at,type:20})
  }
  const selected={...place,target:'minecraft:overworld@1:-1:64:0'}
  assert.deepEqual(parseCommand(selected,undefined,'place'),selected)
  await f.provider.perform(selected,f.witness,f.current)
  assert.equal(writes,1);assert.equal(f.provider.read(f.bot.inventory.items()).readback.cell.x,-1)
})

test('ordinary chest placement uses the exact observed cell and same item decrement', async()=>{
  const f=fixture('place','none','chest')
  const target='minecraft:overworld@1:1:64:0#chest'
  const command={...place,target}
  assert.deepEqual(parseCommand(command,undefined,'place'),command)
  assert.ok(f.witness.creation.sites.some(s=>s.material==='chest'))
  await f.provider.perform(command,f.witness,f.current)
  assert.equal(f.issued(),1)
  assert.equal(f.bot.inventory.slots[10].count,3)
  assert.equal(f.provider.read(f.bot.inventory.items()).readback.cell.material,'chest')
})

// Compose production placement with the actual provenance tracker (a typed
// Paper-like receipt is a test fixture, not a live server readback).
for (const failure of ['none','no-wire-block','no-inventory-delta']) {
  test('stash derives only from positively witnessed PLACE: '+failure,async()=>{
    const scope='7:1:minecraft:overworld:1'
    let tracker
    const f=fixture('place',failure,'chest',(bot,columns)=>{
      bot._client.state='play'
      const read=bot.blockAt
      bot.blockAt=p=>{
        const b=read(p)
        return b.name==='chest'?{...b,stateId:20,getProperties:()=>({type:'single'})}:b
      }
      tracker=nativePlacedChest(bot,columns,()=>scope)
      return {owner:()=>scope,placed:tracker.recordPlacement}
    })
    const command={...place,target:'minecraft:overworld@1:1:64:0#chest'}
    if(failure==='none')await f.provider.perform(command,f.witness,f.current)
    else await assert.rejects(f.provider.perform(command,f.witness,f.current),/unconfirmed_placed_block/)
    f.bot.currentWindow={id:7}
    const receipt={scope,actor:7,window:7,shape:{kind:'chest',top:27,size:63},
      target:{kind:'chest',level:'minecraft:overworld',cell:[1,64,0]}}
    assert.equal(tracker.matchesHolder(receipt),failure==='none')
    f.bot._client.emit('block_change',{location:new Vector(1,64,0),type:20})
    assert.equal(tracker.matchesHolder(receipt),false)
  })
}


test('supported lower neighboring plank is an exact ordinary PLACE, no unsupported cliff bridge',async()=>{
  for(const support of ['ground','unknown']){
    const f=fixture('place'),target=new Vector(1,63,0),base=new Vector(1,62,0),full=[[0,0,0,1,1,1]]
    const old=f.bot.blockAt;let placed=false,writes=0
    f.bot.blockAt=p=>p.equals(target)?{name:placed?'oak_planks':'air',position:p,shapes:placed?full:[]}:
      p.equals(base)?(support==='ground'?{name:'grass_block',position:p,shapes:full}:null):old(p)
    f.bot.world.raycast=(eye,direction,reach,matcher)=>{
      if(!(direction.x>0&&direction.y<0)||Math.abs(direction.z)>1e-9)return null
      for(const p of [new Vector(0,65,0),new Vector(0,64,0),new Vector(1,64,0),target,base]){
        const b=f.bot.blockAt(p);if(!b)return null;if(matcher(b,{pos:eye,block:p}))return b
      }return null
    }
    f.witness.creation=f.provider.read(f.bot.inventory.items())
    const ref=f.witness.creation.sites.find(site=>site.x===1&&site.y===63&&site.z===0)
    if(support==='unknown'){assert.equal(ref,undefined);continue}
    assert.ok(ref)
    f.bot._placeBlockWithOptions=async(support,face)=>{
      assert.ok(support.position.equals(base));assert.ok(face.equals(new Vector(0,1,0)));writes++
      placed=true;f.bot.inventory.slots[10].count--;f.bot._client.emit('block_change',{location:target,type:20})
    }
    await f.provider.perform({...place,target:'minecraft:overworld@1:1:63:0'},f.witness,f.current)
    assert.equal(writes,1);assert.equal(f.provider.read(f.bot.inventory.items()).readback.planks,3)
    assert.equal(f.provider.read(f.bot.inventory.items()).readback.cell.y,63)
  }
})

test('registry-derived furnace and ordinary cobblestone placement use the same evidence boundary', async()=>{
  const require=createRequire(import.meta.url)
  const db=require('prismarine-registry')('1.21.8')
  for(const material of ['furnace','cobblestone']) {
    assert.ok(db.blocksByName[material]&&db.itemsByName[material])
    const f=fixture('place','none',material)
    assert.equal(f.witness.creation.site.material,material)
    await f.provider.perform({...place,target:'minecraft:overworld@1:1:64:0#'+material},f.witness,f.current)
    assert.equal(f.provider.read(f.bot.inventory.items()).readback.cell.material,material)
  }
})

test('unsupported hazardous and falling materials never gain ordinary placement', ()=>{
  for(const material of ['tnt','magma_block','sand','gravel','oak_stairs']) {
    const f=fixture('place','none',material)
    assert.deepEqual(f.witness.creation.sites,[])
  }
})

test('mixed 2x2 torch from coal and stick uses full current inventory witness and complete delta',async()=>{
  for(const wrong of [false,true]){
    const f=fixture('craft')
    const slots=f.bot.inventory.slots
    slots[9]={name:'coal',type:200,count:2,slot:9}
    slots[10]={name:'stick',type:201,count:3,slot:10}
    slots[11]={name:'torch',type:202,count:4,slot:11}
    slots[12]={name:'dirt',type:203,count:1,slot:12}
    Object.assign(f.bot.registry.itemsByName,{coal:{id:200},stick:{id:201},torch:{id:202,stackSize:64},dirt:{id:203}})
    f.bot.recipesFor=()=>[{requiresTable:false,result:{id:202,count:4},ingredients:[{id:200},{id:201}],
      delta:[{id:200,count:-1},{id:201,count:-1},{id:202,count:4}]}]
    f.bot.craft=async(rule,count,table)=>{
      assert.equal(table,null); assert.equal(count,1); assert.equal(rule.result.id,202)
      slots[9].count--;slots[10].count--; slots[11].count+=4
      if(wrong)slots[12].count++
    }
    f.witness.inventory=f.bot.inventory.items().map(item=>({...item}))
    f.witness.creation=f.provider.read(f.bot.inventory.items())
    assert.ok(f.witness.creation.recipes.includes('torch#mix2'))
    const command={...craft,target:'torch#mix2'}
    if(wrong)await assert.rejects(f.provider.perform(command,f.witness,f.current),/unconfirmed_craft/)
    else{
      await f.provider.perform(command,f.witness,f.current)
      assert.deepEqual(f.provider.read(f.bot.inventory.items()).readback.quantities,[1,2,8])
    }
  }
})

test('old oak recipe uses the same complete authoritative inventory check',async()=>{
  const f=fixture('craft')
  f.bot.inventory.slots[13]={name:'dirt',type:204,count:1,slot:13}
  f.witness.inventory=f.bot.inventory.items().map(item=>({...item}))
  f.witness.creation=f.provider.read(f.witness.inventory)
  const perform=f.bot.craft
  f.bot.craft=async(...args)=>{await perform(...args);f.bot.inventory.slots[13].count++}
  await assert.rejects(f.provider.perform(craft,f.witness,f.current),/unconfirmed_craft/)
  assert.equal(f.provider.read(f.bot.inventory.items()).readback,null)
})
