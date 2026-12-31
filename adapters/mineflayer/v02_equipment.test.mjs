import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'

import { queueBridgeCommands } from './bridge_hooks.mjs'
import { parseArgs, parseCommand } from './protocol.mjs'
import { nativeEquipment } from './v02_equipment.mjs'
import { checkedPlayerWindow } from './v02_player_window.mjs'

const root = createRequire(import.meta.url)
const require = createRequire(root.resolve('mineflayer/package.json'))
const effect = (request, op) => ({ type: 'effect', action_id: request + ':' + op, effect: op, witness: request + ':before' })
const cancel = ({ action_id, witness }) => ({ type: 'cancel_equipment', action_id, witness })

function fixture ({ head = null, worn = {}, carried = {}, fault, generic = false } = {}) {
  const bot = new EventEmitter()
  bot._client = new EventEmitter()
  bot.version = '1.21.8'
  bot.registry = require('prismarine-registry')('1.21.8')
  bot.supportFeature = bot.registry.supportFeature
  Object.assign(bot, { entity: { onGround: true }, game: { gameMode: 'survival' }, health: 20 })
  const wireItem = name => name == null ? { itemCount: 0 } : {
    itemCount: 1, itemId: bot.registry.itemsByName[name].id, components: [], removeComponents: []
  }
  const inventory = Array.from({ length: 46 }, () => wireItem(null))
  inventory[5] = wireItem(head)
  for (const [slot,name] of Object.entries(worn)) inventory[slot] = wireItem(name)
  for (const [slot, name] of Object.entries(carried)) inventory[slot] = wireItem(name)
  let cursor = wireItem(null)
  const writes = []
  const firstQuery = Promise.withResolvers()
  let serial = 1
  function apply () {
    bot._client.emit('window_items', { windowId: 0, stateId: serial++, items: inventory, carriedItem: cursor })
  }
  bot._client.write = (packet, fields) => {
    assert.equal(packet, 'window_click')
    if (fields.mode === 5) {
      assert.equal(fields.slot, -999)
      firstQuery.resolve()
      if (fault === 'hold-window') return
      // A fake local completion must not be accepted as the server packet.
      queueMicrotask(() => fault === 'no-post-window' && writes.length > 0
        ? bot.emit('setWindowItems:0') : apply())
      return
    }
    assert.equal(fields.mode, 0)
    assert.equal(fields.mouseButton, 0)
    assert.ok((generic ? (fields.slot >= 5 && fields.slot <= 8 || fields.slot === 45) : fields.slot === 5) || fields.slot >= 9 && fields.slot <= 35)
    writes.push(fields.slot)
    if (fault === 'ignore-dest' && writes.length === 2) return
    ;[cursor, inventory[fields.slot]] = [inventory[fields.slot], cursor]
  }
  require('mineflayer/lib/plugins/inventory')(bot, { hideErrors: true })
  require('mineflayer/lib/plugins/simple_inventory')(bot)
  bot.quickBarSlot = 0
  const window = checkedPlayerWindow(bot, 40)
  const provider = nativeEquipment(bot, window, generic)
  bot.emit('inject_allowed')
  apply()
  return { bot, writes, provider, window, inventory, apply, waiting: firstQuery.promise }
}

const witness = (command, provider) => ({ id: command.witness, equipment: provider.read() })

test('own-equipment protocol is opt-in and carries no proposed slot or inventory mutation', () => {
  const a = effect('r', 'equip_head')
  assert.equal(parseArgs(['--port', '25579', '--version', '1.21.8', '--equipment', 'head']).equipment, true)
  assert.throws(() => parseArgs(['--version', '1.21.8', '--equipment', 'head']))
  assert.throws(() => parseCommand(a))
  assert.throws(() => parseCommand({ ...a, slot: 5 }, undefined, undefined, { equipment: true }))
  assert.throws(() => parseCommand({ ...a, witness: 'foreign:before' }, undefined, undefined, { equipment: true }))
  assert.deepEqual(parseCommand(a, undefined, undefined, { equipment: true }), a)
  const stop = cancel(a)
  assert.deepEqual(parseCommand(stop, undefined, undefined, { equipment: true }), stop)
  assert.throws(() => parseCommand(stop))
  for (const forged of [{ ...stop, slot: 5 }, { ...stop, action_id: 'other:equip_head' },
    { ...stop, action_id: 'r:dig_block' }, { ...stop, witness: 'r:after:0' }]) {
    assert.throws(() => parseCommand(forged, undefined, undefined, { equipment: true }))
  }
})

test('pinned player inventory applies exact remove-leather then equip-iron with no flip-flop', async () => {
  const { provider, writes } = fixture({ head: 'leather_helmet', carried: { 9: 'iron_helmet' } })
  const off = effect('remove', 'unequip_head')
  const on = effect('put', 'equip_head')
  await provider.perform(off, witness(off, provider), () => true)
  assert.deepEqual(provider.read().slots.slice(0, 3), [0, 2, 1])
  assert.equal(provider.read().proof, off.action_id)
  await provider.perform(on, witness(on, provider), () => true)
  assert.deepEqual(provider.read().slots.slice(0, 3), [2, 0, 1])
  assert.equal(provider.read().proof, on.action_id)
  await assert.rejects(provider.perform(off, witness(off, provider), () => true), /unavailable_equipment/)
  await assert.rejects(provider.perform(on, witness(on, provider), () => true), /unavailable_equipment/)
  assert.deepEqual(writes, [5, 10, 9, 5])
})

test('local prediction and wrong authoritative slot changes cannot prove success', async () => {
  for (const fault of ['no-post-window', 'ignore-dest']) {
    const { provider, writes } = fixture({ carried: { 9: 'leather_helmet' }, fault })
    const command = effect('r', 'equip_head')
    await assert.rejects(provider.perform(command, witness(command, provider), () => true))
    assert.deepEqual(writes, [9, 5])
    assert.equal(provider.read()?.proof ?? null, null)
  }
})

test('occupied storage, nonplain armor, stale slot and stop during a click are fenced', async () => {
  const off = effect('r', 'unequip_head')
  const full = fixture({
    head: 'leather_helmet',
    carried: Object.fromEntries(Array.from({ length: 36 }, (_, i) => [i + 9, i === 0 ? 'iron_helmet' : 'bread']))
  })
  const special = fixture({ head: 'leather_helmet', carried: { 9: 'iron_helmet' } })
  special.inventory[5].components = [{ type: 'damage', data: 1 }]
  special.apply()
  const hotbar = fixture({ head: 'leather_helmet', carried: { 36: 'iron_helmet' } })
  for (const f of [full, special, hotbar]) {
    await assert.rejects(f.provider.perform(off, witness(off, f.provider), () => true), /unavailable_equipment/)
    assert.deepEqual(f.writes, [])
  }
  const stale = fixture({ head: 'leather_helmet', carried: { 9: 'iron_helmet' } })
  const staleWitness = witness(off, stale.provider)
  stale.inventory[9] = { itemCount: 0 }
  stale.apply()
  await assert.rejects(stale.provider.perform(off, staleWitness, () => true), /stale_equipment/)
  assert.deepEqual(stale.writes, [])

  const f = fixture({ carried: { 9: 'leather_helmet' } })
  const on = effect('r', 'equip_head')
  const reached = Promise.withResolvers()
  const release = Promise.withResolvers()
  const done = Promise.withResolvers()
  const click = f.bot.clickWindow
  f.bot.clickWindow = async (...args) => {
    await click(...args)
    reached.resolve()
    await release.promise
  }
  let open = true
  const input = queueBridgeCommands(
    line => parseCommand(JSON.parse(line), undefined, undefined, { equipment: true }),
    async cmd => {
      try {
        await f.provider.perform(cmd, witness(cmd, f.provider), () => open)
        done.reject(new Error('unconfirmed action was accepted'))
      } catch (err) {
        done.resolve(err)
      }
    },
    () => open, () => { open = false; f.provider.invalidate() }, done.reject
  )
  input(JSON.stringify(on))
  await reached.promise
  input('{"type":"shutdown"}')
  release.resolve()
  assert.match((await done.promise).message, /stale_equipment_before_deposit/)
  assert.deepEqual(f.writes, [9])
})

test('priority gear cancellation fences queued, preflight, and first-click-only transfers', async () => {
  for (const stage of ['queued', 'preflight', 'deposit']) {
    for (const op of ['equip_head', 'unequip_head']) {
      const first = op === 'equip_head' ? 9 : 5
      const f = fixture({
        head: op === 'equip_head' ? null : 'leather_helmet',
        carried: { 9: 'iron_helmet' },
        fault: stage === 'preflight' ? 'hold-window' : undefined
      })
      const command = effect('stop', op)
      const grant = witness(command, f.provider)
      const firstClick = Promise.withResolvers()
      const allowDeposit = Promise.withResolvers()
      const click = f.bot.clickWindow
      if (stage === 'deposit') {
        f.bot.clickWindow = async (...args) => {
          await click(...args)
          firstClick.resolve()
          await allowDeposit.promise
        }
      }
      const result = Promise.withResolvers()
      const input = queueBridgeCommands(
        line => parseCommand(JSON.parse(line), undefined, undefined, { equipment: true }),
        async cmd => {
          try {
            await f.provider.perform(cmd, grant, () => true)
            result.reject(new Error('cancelled gear was accepted'))
          } catch (err) {
            result.resolve(err)
          }
        },
        () => true, assert.fail, result.reject, null, null,
        cmd => f.provider.cancelRequest(cmd, grant)
      )
      input(JSON.stringify(command))
      if (stage === 'preflight') await f.waiting
      if (stage === 'deposit') await firstClick.promise
      input(JSON.stringify(cancel(command)))
      if (stage === 'preflight') f.apply() // A valid but late server packet on the stopped window.
      if (stage === 'deposit') allowDeposit.resolve()
      assert.match((await result.promise).message, /equipment_unavailable|unconfirmed_player_window|stale_equipment_before_deposit/)
      assert.deepEqual(f.writes, stage === 'deposit' ? [first] : [])
      assert.equal(f.provider.read()?.proof ?? null, null)
    }
  }
})

test('a foreign witness or different gear action cannot abort the active transfer', async () => {
  const f = fixture({ carried: { 9: 'iron_helmet' } })
  const command = effect('r', 'equip_head')
  const grant = witness(command, f.provider)
  const active = f.provider.perform(command, grant, () => true)
  f.provider.cancelRequest(cancel(effect('other', 'equip_head')), grant)
  f.provider.cancelRequest(cancel(effect('r', 'unequip_head')), grant)
  await active
  assert.deepEqual(f.writes, [9, 5])
  assert.equal(f.provider.read()?.proof, command.action_id)
})

test('full read is one bounded waiter; unrelated packets and native end cannot confirm', async () => {
  const { bot, window, inventory } = fixture()
  const requested = []
  bot._client.write = (name, data) => requested.push({ name, data })
  const read = window.sync(() => true, () => [0])
  await assert.rejects(window.sync(() => true, () => [0]), /player_window_unavailable/)
  const empty = { itemCount: 0 }
  bot._client.emit('window_items', { windowId: 1, items: inventory, carriedItem: empty })
  bot._client.emit('window_items', { windowId: 0, items: inventory.slice(1), carriedItem: empty })
  bot.emit('end')
  await assert.rejects(read, /unconfirmed_player_window/)
  await assert.rejects(window.sync(() => true, () => [0]), /player_window_unavailable/)
  assert.deepEqual(requested, [{
    name: 'window_click', data: {
      windowId: 0, stateId: -1, slot: -999, mouseButton: 2, mode: 5, changedSlots: [],
      cursorItem: { itemCount: 0, components: [], removeComponents: [] }
    }
  }])
})

test('equipment preflight remains unissued but a failed later readback is dispatched',async()=>{
 const command=effect('r','equip_head')
 for(const [fault,expected] of [['hold-window',0],['ignore-dest',1]]){
  const f=fixture({carried:{9:'leather_helmet'},fault});let marked=0,ended=0
  await assert.rejects(f.provider.perform(command,witness(command,f.provider),()=>true,()=>marked++,()=>ended++))
  assert.equal(marked,expected)
  if(expected)assert.equal(ended,1)
  assert.equal(f.writes.length,expected?2:0)
 }
})

test('common armor effects honor explicitly selected gear item and slot across all four roles', async () => {
  const f=fixture({generic:true,head:'leather_helmet',worn:{6:'iron_chestplate'},
    carried:{9:'diamond_boots',10:'golden_helmet',11:'netherite_chestplate',12:'chainmail_leggings'}})
  assert.equal(parseArgs(['--port','25579','--version','1.21.8','--equipment','armor']).equipment,true)
  const perform=async (req,op,target)=>{
    const c={...effect(req,op),target}
    await f.provider.perform(c,witness(c,f.provider),()=>true)
    assert.equal(f.provider.read().proof,c.action_id)
  }
  assert.equal(f.provider.read().slots.length,41)
  const old=effect('old','equip_head')
  await assert.rejects(f.provider.perform(old,witness(old,f.provider),()=>true),/unavailable_equipment_transfer/)
  assert.deepEqual(f.writes,[])
  await perform('offChest','unequip_armor','armor:chest:iron_chestplate:13')
  await perform('chest','equip_armor','armor:chest:netherite_chestplate:11')
  await perform('boots','equip_armor','armor:feet:diamond_boots:9')
  await perform('legs','equip_armor','armor:legs:chainmail_leggings:12')
  await perform('offHead','unequip_armor','armor:head:leather_helmet:9')
  await perform('helmet','equip_armor','armor:head:golden_helmet:10')
  assert.deepEqual(f.bot.inventory.slots.slice(5,9).map(i=>i?.name),
    ['golden_helmet','netherite_chestplate','chainmail_leggings','diamond_boots'])
  assert.deepEqual(f.writes,[6,13,11,6,9,8,12,7,5,9,10,5])
  const no={...effect('no','unequip_armor'),target:'armor:head:diamond_helmet:10'}
  await assert.rejects(f.provider.perform(no,witness(no,f.provider),()=>true),/unavailable_equipment/)
  assert.equal(f.writes.length,12)
})

test('generic armor cannot settle from prediction/ACK or hotbar-only equipment', async () => {
  for (const fault of ['no-post-window','ignore-dest']) {
    const f=fixture({generic:true,carried:{9:'diamond_chestplate'},fault})
    const c=effect('r','equip_armor')
    await assert.rejects(f.provider.perform(c,witness(c,f.provider),()=>true))
    assert.deepEqual(f.writes,[9,6])
    assert.equal(f.provider.read()?.proof??null,null)
  }
  const hot=fixture({generic:true,carried:{36:'netherite_leggings'}})
  const c=effect('r','equip_armor')
  await assert.rejects(hot.provider.perform(c,witness(c,hot.provider),()=>true),/unavailable_equipment/)
  assert.deepEqual(hot.writes,[])
})


test('observed plain shield uses and releases offhand without swapping occupied slots', async () => {
  const f=fixture({generic:true,carried:{9:'shield'}})
  const on={...effect('shield-on','equip_armor'),target:'armor:offhand:shield:9'}
  const off={...effect('shield-off','unequip_armor'),target:'armor:offhand:shield:9'}
  assert.equal(f.provider.read().slots[4],26)
  assert.equal(f.provider.read().slots[40],0)
  await f.provider.perform(on,witness(on,f.provider),()=>true)
  assert.equal(f.provider.read().slots[40],26)
  assert.equal(f.provider.read().proof,on.action_id)
  await f.provider.perform(off,witness(off,f.provider),()=>true)
  assert.equal(f.provider.read().slots[4],26)
  assert.deepEqual(f.writes,[9,45,45,9])
  for (const g of [fixture({generic:true,carried:{36:'shield'}}),fixture({generic:true,worn:{45:'bread'},carried:{9:'shield'}})]) {
    await assert.rejects(g.provider.perform(on,witness(on,g.provider),()=>true),/unavailable_equipment/)
    assert.deepEqual(g.writes,[])
  }
})


test('offhand clicks refuse pinned asynchronous post-dig delay before any write',async()=>{
  for (const f of [fixture({generic:true,carried:{9:'shield'}}),fixture({generic:true,worn:{45:'shield'}})]) {
    f.bot.lastDigTime = new Date()
    const op=f.provider.read().slots[40] ? 'unequip_armor' : 'equip_armor'
    const c={...effect('recent-dig',op),target:'armor:offhand:shield:9'}
    await assert.rejects(f.provider.perform(c,witness(c,f.provider),()=>true),/stale_equipment_transfer/)
    assert.deepEqual(f.writes,[])
    f.bot.lastDigTime = new Date(Date.now()-1000)
    await f.provider.perform(c,witness(c,f.provider),()=>true)
    assert.equal(f.writes.length,2)
  }
})
