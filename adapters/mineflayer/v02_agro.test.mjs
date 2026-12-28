import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'

import { queueBridgeCommands } from './bridge_hooks.mjs'
import { parseArgs, parseCommand } from './protocol.mjs'
import { nativeAgro } from './v02_agro.mjs'
import { checkedPlayerWindow } from './v02_player_window.mjs'

const require = createRequire(import.meta.url)
const dep = createRequire(require.resolve('mineflayer/package.json'))
const version = '1.21.8'
const registry = dep('prismarine-registry')(version)
const Item = dep('prismarine-item')(registry)
const Chunk = dep('prismarine-chunk')(registry)
const { Vec3 } = dep('vec3')
const { RaycastIterator } = dep('prismarine-world').iterators
const { createSerializer, createDeserializer } = dep('minecraft-protocol')
const codec = isServer => {
  const encoder = createSerializer({ isServer, version, state: 'play' })
  const decoder = createDeserializer({ isServer: !isServer, version, state: 'play' })
  return (name, params) => decoder.parsePacketBuffer(encoder.createPacketBuffer({ name, params })).data.params
}
const fromServer = codec(true), toServer = codec(false)
const wheat0 = registry.blocksByName.wheat.minStateId
const wheat7 = registry.blocksByName.wheat.maxStateId
const stone = registry.blocksByName.stone.defaultState
const farmland = registry.blocksByName.farmland.maxStateId
const at = new Vec3(1, 64, 0)
const support = at.offset(0, -1, 0)
const air = 0
const seed = (name='wheat_seeds') => new Item(registry.itemsByName[name].id, 3)

function field (effect, { holdWindow = false, cropKind='wheat' } = {}) {
  const profile={wheat:['wheat','wheat_seeds'],carrot:['carrots','carrot'],potato:['potatoes','potato'],beetroot:['beetroots','beetroot_seeds']}[cropKind]
  const chunk = new Chunk({ minY: -64, worldHeight: 384 })
  chunk.setBlockStateId(support, farmland)
  if (effect === 'harvest_wheat') chunk.setBlockStateId(at, registry.blocksByName[profile[0]].maxStateId)
  const snapshot = {
    readiness: { hand: true, nearby: true }, nearby_entities_coverage: { truncated: false }
  }
  const client = Object.assign(new EventEmitter(), { state: 'play' })
  const bot = Object.assign(new EventEmitter(), {
    _client: client, quickBarSlot: 0, registry, health: 20, game: { gameMode: 'survival' },
    entity: { position: new Vec3(0.5, 64, 0.5), eyeHeight: 1.62, onGround: true },
    inventory: { id: 0, selectedItem: null, slots: Array(46).fill(null) },
    blockAt (v) {
      const block = chunk.getBlock(v)
      block.position = v
      return block
    },
    lookAt: async () => {},
    supportFeature: key => key === 'blockPlaceHasInsideBlock',
    canDigBlock: block => block.diggable,
    digTime: block => block.digTime(null, false, false, false, [], {})
  })
  Object.defineProperty(bot, 'heldItem', { get: () => bot.inventory.slots[36] })
  if (effect === 'sow_wheat') bot.inventory.slots[36] = seed(profile[1])
  const changes = [], writes = []
  let epoch = 1, notify = 0
  const missing = new Set()
  const loaded = { has: v => v.x >= 0 && v.z >= 0 && !missing.has(v.toString()),
    level: () => 'minecraft:overworld', epoch: () => epoch }
  const apply = (location, type) => chunk.setBlockStateId(location, type)
  client.on('block_change', ({ location, type }) => apply(new Vec3(location.x, location.y, location.z), type))
  client.on('multi_block_change', ({ records, chunkCoordinates: s }) => {
    for (const value of records) {
      apply(new Vec3(s.x * 16 + ((value >> 8) & 15), s.y * 16 + (value & 15),
        s.z * 16 + ((value >> 4) & 15)), value >> 12)
    }
  })
  const serverCell = (location, type) => client.emit('block_change', fromServer('block_change', { location, type }))
  const serverSection = (p, type) => client.emit('multi_block_change', fromServer('multi_block_change', {
    chunkCoordinates: { x: p.x >> 4, y: p.y >> 4, z: p.z >> 4 },
    records: [type * 4096 + ((p.x & 15) << 8) + ((p.z & 15) << 4) + (p.y & 15)]
  }))
  const wireEmpty = { itemCount: 0 }
  // Incoming packet decoding is real. The normal inventory listener applies
  // its window before the checked readback runs, just as in Mineflayer.
  client.on('window_items', p => {
    if(typeof bot.inventory.updateSlot==='function')p.items.forEach((value,slot)=>bot.inventory.updateSlot(slot,Item.fromNotch(value)))
    else bot.inventory.slots = p.items.map(value => Item.fromNotch(value))
  })
  const windowReply = () => client.emit('window_items', fromServer('window_items', {
    windowId: 0, stateId: 0,
    items: bot.inventory.slots.map(i => i ? Item.toNotch(i) : wireEmpty),
    carriedItem: wireEmpty
  }))
  let windowQueries = 0
  client.write = (name, params) => {
    const value = toServer(name, params)
    if (name === 'window_click') {
      windowQueries++
      if (!(holdWindow && windowQueries === 1)) queueMicrotask(windowReply)
      return
    }
    writes.push([name, value])
    queueMicrotask(() => { for (const change of changes) change() })
  }
  dep('mineflayer/lib/plugins/generic_place.js')(bot)
  const windows = checkedPlayerWindow(bot, 80)
  const agro = nativeAgro(bot, loaded, RaycastIterator, windows, () => true, () => {
    notify++
    agro.read(snapshot)
  })
  bot.emit('inject_allowed')
  const witness = { id: 'r:before', stage: 'ready' }
  const command = { type: 'effect', witness: 'r:before', action_id: 'r:' + effect, effect }
  const cancel = { type: 'cancel_agro', action_id: command.action_id, witness: command.witness }
  const open = () => agro.read(snapshot, witness.id)
  const after = (id = 'r:after:0') => agro.read(snapshot, id)?.readback ?? null
  return { bot, client, changes, writes, apply, serverCell, serverSection, windowReply, witness, agro, open,
    command, cancel, after, missing, counters: () => [windowQueries, notify], renew: () => { epoch++ },
    run: () => agro.perform(command, witness, () => true) }
}

test('one held seed on the loaded farmland top is proven by real crop packet and inventory', async () => {
  const f = field('sow_wheat')
  assert.deepEqual(f.open().sow, [1, 64, 0])
  f.changes.push(() => { f.bot.heldItem.count-- }, () => f.serverSection(at, wheat0),
    () => f.serverCell(at, wheat0 + 1))
  await f.run()
  const [[name, payload]] = f.writes
  assert.equal(name, 'block_place')
  assert.deepEqual(payload.location, { x: 1, y: 63, z: 0 })
  assert.equal(payload.direction, 1)
  assert.equal(payload.cursorY, 0.9375)
  assert.equal(payload.hand, 0)
  assert.deepEqual(f.after(), { witness: 'r:before', effect: 'sow_wheat', cell: [1, 64, 0] })
  assert.equal(f.counters()[0], 2)
  assert.equal(f.after('r:after:5'), null)
  await assert.rejects(f.run(), /not_armed/)
})

test('only instant START is emitted for mature wheat, and only real AIR qualifies', async () => {
  const f = field('harvest_wheat')
  assert.deepEqual(f.open().harvest, [1, 64, 0])
  f.changes.push(() => f.serverCell(at, wheat7), () => f.serverCell(at, air))
  await f.run()
  assert.deepEqual(f.writes, [['block_dig', {
    status: 0, location: { x: 1, y: 64, z: 0 }, face: 1, sequence: 0
  }]])
  assert.equal(f.after()?.effect, 'harvest_wheat')
  assert.equal(f.counters()[0], 1)
  f.serverCell(at, stone)
  f.serverCell(at, air)
  assert.equal(f.after('r:after:1'), null)
})

test('intervening crop replacement or soil loss permanently retires the issued witness', async () => {
  for (const perturb of [
    f => f.serverCell(at, stone),
    f => { f.serverCell(support, stone); f.serverCell(support, farmland) }
  ]) {
    const f = field('harvest_wheat')
    f.open()
    f.changes.push(() => perturb(f), () => f.serverCell(at, air))
    await assert.rejects(f.run(), /unconfirmed_agro_cell/)
    assert.equal(f.writes.length, 1) // Never a late FINISH or retry.
    assert.equal(f.after(), null)
  }
})

test('impostor first age and unrelated seed decrements cannot settle planting', async () => {
  for (const mode of ['age', 'other-slot']) {
    const f = field('sow_wheat')
    f.bot.inventory.slots[9] = seed()
    f.open()
    f.changes.push(() => {
      f.bot.inventory.slots[mode === 'other-slot' ? 9 : 36].count--
      f.serverCell(at, mode === 'age' ? wheat7 : wheat0)
    })
    await assert.rejects(f.run(), /unconfirmed_agro_cell|unconfirmed_seed_spend/)
    assert.equal(f.writes.length, 1)
    assert.equal(f.after(), null)
  }
})

test('occlusion, no held seed, immature crop and forced relocation withdraw the exact choice', async () => {
  for (const [action, alter, sight] of [
    ['harvest_wheat', f => f.apply(new Vec3(0, 65, 0), stone), 'harvest'],
    ['sow_wheat', f => { f.bot.inventory.slots[9] = f.bot.heldItem; f.bot.inventory.slots[36] = null }, 'sow'],
    ['harvest_wheat', f => f.apply(at, wheat0 + 3), 'harvest']
  ]) {
    const f = field(action)
    alter(f)
    assert.equal(f.open()[sight], null)
    await assert.rejects(f.run(), /not_armed/)
    assert.equal(f.writes.length, 0)
  }
  const f = field('sow_wheat')
  f.open()
  f.bot.emit('forcedMove') // Same coordinates do not retain a forced pose.
  await assert.rejects(f.run(), /not_armed/)
  assert.deepEqual(f.counters(), [0, 0])
})

test('small movement into the plot cannot turn an otherwise valid result into an invalid native frame', async () => {
  for (const afterSettle of [false, true]) {
    const f = field('harvest_wheat')
    f.bot.entity.position.x = 0.99
    assert.deepEqual(f.open().harvest, [1, 64, 0])
    const stepAcross = () => { f.bot.entity.position.x = 1.01 }
    f.changes.push(() => f.serverCell(at, air))
    if (!afterSettle) {
      f.changes.push(stepAcross)
      await assert.rejects(f.run(), /unconfirmed_agro_cell/)
    } else {
      await f.run()
      assert.equal(f.after()?.effect, 'harvest_wheat')
      stepAcross()
    }
    assert.equal(f.after('r:after:1'), null)
    assert.equal(f.writes.length, 1)
  }
})

test('maturity observation and priority cancellation use the existing traffic path', async () => {
  const f = field('harvest_wheat', { holdWindow: true })
  f.apply(at, wheat0 + 6)
  assert.equal(f.open().harvest, null)
  f.serverCell(at, wheat7)
  f.serverCell(at, wheat7)
  assert.equal(f.counters()[1], 1)
  assert.deepEqual(f.open().harvest, [1, 64, 0])
  let rejected
  const queue = queueBridgeCommands(
    raw => parseCommand(raw, undefined, undefined, { agro: true }),
    async raw => { try { await f.agro.perform(raw, f.witness, () => true) } catch (err) { rejected = err } },
    () => true, () => {}, assert.fail, null, null, null,
    raw => f.agro.cancelRequest(raw, f.witness)
  )
  queue(f.command)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(f.counters()[0], 1)
  queue(f.cancel)
  await new Promise(resolve => setImmediate(resolve))
  f.windowReply()
  assert.match(rejected.message, /unconfirmed_player_window/)
  assert.deepEqual(f.writes, [])
  assert.throws(() => parseCommand(f.command), /unconfirmed agriculture/)
  assert.throws(() => parseCommand({ ...f.command, cell: [4, 64, 0] }, undefined, undefined,
    { agro: true }), /fields/)
  assert.throws(() => parseArgs(['--agro', 'on', '--version', version]), /dedicated/)
})

test('agriculture marks the orientation mutation even before crop packet dispatch',async()=>{
 const f=field('harvest_wheat');let marked=0,ended=0
 await assert.rejects(f.agro.perform(f.command,f.witness,()=>true,()=>marked++,()=>ended++),/not_armed/)
 assert.equal(ended,0)
 assert.equal(marked,0)
 f.open()
 f.bot.lookAt=async()=>{throw Error('orientation send unknown')}
 await assert.rejects(f.agro.perform(f.command,f.witness,()=>true,()=>marked++,()=>ended++),/orientation send unknown/)
 assert.equal(ended,1)
 assert.equal(marked,1)
 assert.equal(f.writes.length,0)
})

for(const [kind,block] of [['carrot','carrots'],['potato','potatoes'],['beetroot','beetroots']]) {
  test(`${kind}: actual mature registry state, exact same crop harvest and independent planting spend`,async()=>{
    const h=field('harvest_wheat',{cropKind:kind})
    const ripe=h.open()
    assert.equal(ripe.crop,kind);assert.deepEqual(ripe.harvest,[1,64,0])
    h.changes.push(()=>h.serverCell(at,air))
    await h.agro.perform(h.command,h.witness,()=>true)
    assert.deepEqual(h.after(),{witness:'r:before',effect:'harvest_wheat',cell:[1,64,0],crop:kind})
    assert.equal(h.bot.heldItem,null)
    const s=field('sow_wheat',{cropKind:kind})
    const pre=s.open();assert.equal(pre.crop,kind);assert.deepEqual(pre.sow,[1,64,0])
    s.changes.push(()=>{s.bot.heldItem.count--},()=>s.serverCell(at,registry.blocksByName[block].minStateId))
    await s.agro.perform(s.command,s.witness,()=>true)
    assert.equal(s.after()?.crop,kind)
    assert.equal(s.bot.heldItem.count,2)
    const wrong=field('harvest_wheat',{cropKind:kind})
    wrong.open();wrong.apply(at,wheat7)
    await assert.rejects(wrong.agro.perform(wrong.command,wrong.witness,()=>true));assert.equal(wrong.writes.length,0)
  })
}

test('farm hand preparation transfers exact main-storage item to existing selected slot', async()=>{
  const f=field('sow_wheat',{cropKind:'carrot'})
  const seed=f.bot.inventory.slots[36]
  const module=dep('prismarine-windows')(version)
  f.bot.inventory=module.createWindow(0,'minecraft:inventory','farm-test',36)
  f.bot.inventory.updateSlot(9,seed)
  const before=f.open()
  assert.equal(before.crop,'carrot');assert.equal(before.sow,null)
  assert.deepEqual(before.prepare,{cell:[1,64,0],source:9,hand:36,item:'carrot',count:3,carried:null,carried_count:0})
  let clicks=0
  f.bot.clickWindow=async(source,button,mode)=>{
    assert.deepEqual([source,button,mode],[9,0,2]);clicks++
    const window=f.bot.inventory;window.acceptClick({slot:source,mouseButton:button,mode,item:window.slots[source]})
  }
  const cmd={...f.command,effect:'prepare_farm_hand',action_id:'r:prepare_farm_hand'}
  await f.agro.perform(cmd,f.witness,()=>true)
  assert.equal(clicks,1);assert.equal(f.bot.heldItem.name,'carrot')
  assert.deepEqual(f.after()?.transfer,before.prepare)
  const g=field('sow_wheat',{cropKind:'carrot'})
  g.bot.inventory.slots[9]=g.bot.inventory.slots[36];g.bot.inventory.slots[36]=null
  g.open();g.bot.inventory.slots[9]=new Item(registry.itemsByName.potato.id,3)
  g.bot.clickWindow=async()=>{throw Error('unexpected click')}
  let marked=0
  await assert.rejects(g.agro.perform(cmd,g.witness,()=>true,()=>marked++),/stale_farm_hand/)
  assert.equal(marked,0)
})

test('observed dirt with a held ordinary hoe becomes farmland only on independent real block packet',async()=>{
  const f=field('sow_wheat',{cropKind:'carrot'})
  f.bot.inventory.slots[9]=f.bot.inventory.slots[36];f.bot.inventory.slots[36]=new Item(registry.itemsByName.iron_hoe.id,1)
  f.apply(support,registry.blocksByName.dirt.defaultState)
  const before=f.open();assert.equal(before.crop,undefined);assert.deepEqual(before.till,[1,64,0]);assert.equal(before.prepare,undefined)
  f.changes.push(()=>f.serverCell(support,farmland))
  const cmd={...f.command,effect:'till_soil',action_id:'r:till_soil'}
  await f.agro.perform(cmd,f.witness,()=>true)
  assert.equal(f.writes.length,1);assert.equal(f.after()?.effect,'till_soil')
  const g=field('sow_wheat',{cropKind:'carrot'})
  g.bot.inventory.slots[9]=g.bot.inventory.slots[36];g.bot.inventory.slots[36]=new Item(registry.itemsByName.iron_hoe.id,1)
  g.apply(support,registry.blocksByName.dirt.defaultState);g.open()
  g.apply(support,stone)
  let marked=0
  await assert.rejects(g.agro.perform(cmd,g.witness,()=>true,()=>marked++),/unconfirmed_agro_preflight|agro_not_armed/)
  assert.equal(marked,0);assert.equal(g.writes.length,0)
})

test('multiple observed crops remain independent of stock and selected target is exact',async()=>{
  const f=field('harvest_wheat')
  const carrotCell=new Vec3(0,64,1)
  f.apply(carrotCell.offset(0,-1,0),farmland)
  f.apply(carrotCell,registry.blocksByName.carrots.maxStateId)
  f.bot.inventory.slots[9]=new Item(registry.itemsByName.wheat.id,2)
  const before=f.open()
  assert.deepEqual(before.harvest,[1,64,0])
  assert.deepEqual(before.alternatives.find(v=>v.crop==='carrot').harvest,[0,64,1])
  let marked=0
  await assert.rejects(f.agro.perform(f.command,f.witness,()=>true,()=>marked++),/agro_not_armed/)
  assert.equal(marked,0)
  f.changes.push(()=>f.serverCell(carrotCell,air))
  await f.agro.perform({...f.command,target:'minecraft:overworld@1:0:64:1#carrot'},f.witness,()=>true)
  assert.equal(f.after().crop,'carrot')
  assert.deepEqual(f.after().cell,[0,64,1])
  assert.equal(f.writes.length,1)
})

test('ordinary durable hand tools are independent of a plot and exact selected source swaps with held food', async()=>{
  const f=field('prepare_farm_hand')
  f.apply(support,stone)
  const module=dep('prismarine-windows')(version)
  f.bot.inventory=module.createWindow(0,'minecraft:inventory','tool-test',36)
  for(const [slot,name,count] of [[9,'wooden_pickaxe',1],[10,'wooden_axe',1],[11,'wooden_hoe',1],[36,'apple',3]])
    f.bot.inventory.updateSlot(slot,new Item(registry.itemsByName[name].id,count))
  const v=f.open()
  const plans=[v,...(v.alternatives??[])].map(row=>row.prepare).filter(Boolean)
  assert.deepEqual(plans.map(p=>p.item),['wooden_pickaxe','wooden_axe','wooden_hoe'])
  let clicks=0
  f.bot.clickWindow=async(source,button,mode)=>{
    assert.deepEqual([source,button,mode],[10,0,2]);clicks++
    const w=f.bot.inventory;w.acceptClick({slot:source,mouseButton:button,mode,item:w.slots[source]})
  }
  await f.agro.perform({...f.command,target:'minecraft:overworld@1:0:64:0:hand:wooden_axe:10:36'},f.witness,()=>true)
  assert.equal(clicks,1)
  assert.equal(f.bot.heldItem.name,'wooden_axe')
  assert.equal(f.bot.inventory.slots[10].name,'apple')
  assert.deepEqual(f.after()?.transfer,plans[1])
})
