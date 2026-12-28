import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'

import { queueBridgeCommands } from './bridge_hooks.mjs'
import { parseArgs, parseCommand } from './protocol.mjs'
import { checkedPlayerWindow } from './v02_player_window.mjs'
import { nativeRelease } from './v02_release.mjs'

class Point {
  constructor (x, y, z) { Object.assign(this, { x, y, z }) }
  clone () { return new Point(this.x, this.y, this.z) }
  distanceTo (b) { return Math.hypot(this.x - b.x, this.y - b.y, this.z - b.z) }
}

function fixture ({ proof = true, gated = false, afterTransition = null } = {}) {
  const item = (name, type, count) => ({
    name, type, count, metadata: 0, nbt: null, components: [], removedComponents: []
  })
  const bot = new EventEmitter()
  const slots = Array(46).fill(null)
  for (let n = 9; n < 45; n++) slots[n] = item('cobblestone', 4, 64)
  slots[11] = item('dirt', 2, 1)
  const clicks = []
  let calls = 0, closed = 0, actualEpoch = 1, seenSeq = 5
  const drop = { id: 19, position: new Point(1, 64, 0), getDroppedItem: () => item('dirt', 2, 1) }
  const actor = { id: 4, position: new Point(0, 64, 0), onGround: true }
  const snapshot = { readiness: { nearby: true }, nearby_entities: [],
    nearby_entities_coverage: { truncated: false }, observed_objects: null }
  let permit
  const sync = () => {
    bot._client.emit('window_items', {
      windowId: 0,
      carriedItem: { itemCount: 0 },
      items: slots.map(s => s ? { itemId: s.type, itemCount: s.count } : { itemCount: 0 })
    })
  }
  Object.assign(bot, {
    _client: Object.assign(new EventEmitter(), {
      state: 'play',
      write (name, packet) {
        assert.equal(name, 'window_click')
        assert.equal(packet.slot, -999)
        assert.equal(packet.mode, 5)
        calls++
        if (gated && calls === 1) permit = sync
        else if (proof || calls === 1) {
          const restore = calls === 2 ? afterTransition?.(bot) : null
          sync()
          restore?.()
        }
      }
    }),
    inventory: { id: 0, slots, selectedItem: null },
    currentWindow: null, entity: actor, health: 20, game: { gameMode: 'survival' },
    registry: { itemsByName: { dirt: { id: 2 }, cobblestone: { id: 4 } },
      items: { 2: { stackSize: 64 }, 4: { stackSize: 64 } } },
    entities: { [actor.id]: actor },
    end: () => { closed++ },
    clickWindow: async (slot, button, mode) => {
      clicks.push([slot, button, mode])
      slots[slot] = null // Can be only local prediction.
      bot.entities[19] = drop
      snapshot.nearby_entities = [{ id: 19, name: 'item', distance: 1 }]
      snapshot.observed_objects = { drops: [{ entity_id: 19, born_seq: seenSeq, item: 'dirt' }] }
    }
  })
  const release = nativeRelease(bot, { level: () => 'minecraft:overworld', epoch: () => actualEpoch },
    () => snapshot, () => 5, e => e === drop ? { bornAt: seenSeq } : null, checkedPlayerWindow(bot, 25))
  bot.emit('inject_allowed')
  const witness = { id: 'r:before', stage: 'ready', release: release.read(snapshot, 'r:before', 4),
    inventory: slots.flatMap((s, slot) => s ? [{ name: s.name, slot, count: s.count }] : []) }
  const command = { type: 'effect', action_id: 'r:drop_dirt', effect: 'drop_dirt', witness: 'r:before' }
  return { bot, slots, release, snapshot, clicks, command, witness, drop,
    counters: () => [calls, closed], permit: () => permit(),
    renew: () => { actualEpoch++ }, staleBorn: () => { seenSeq = 4 } }
}

test('single DROP matches both a full authoritative slot delta and a newly observed item', async () => {
  const s = fixture()
  await s.release.perform(s.command, s.witness, () => true)
  assert.deepEqual(s.clicks, [[11, 0, 4]])
  assert.deepEqual(s.counters(), [2, 0])
  assert.equal(s.release.read(s.snapshot, 'wrong:after:0', 9).readback, null)
  assert.equal(s.release.read(s.snapshot, 'r:after:5', 9).readback, null)
  assert.equal(s.release.read(s.snapshot, 'r:after:x:after:0', 9).readback, null)
  assert.ok(s.release.read(s.snapshot, 'r:after:4', 9).readback)
  assert.deepEqual(s.release.read(s.snapshot, 'r:after:0', 9).readback, {
    witness: 'r:before', slot: 11, entity_id: 19, born_seq: 5
  })
  await assert.rejects(s.release.perform(s.command, s.witness, () => true), /not_armed/)
  assert.deepEqual(s.clicks, [[11, 0, 4]])
  s.snapshot.observed_objects.drops[0].item = 'oak_log'
  assert.equal(s.release.read(s.snapshot, 'r:after:1', 9).readback, null)
  s.snapshot.observed_objects.drops[0].item = 'dirt'
  s.staleBorn()
  assert.equal(s.release.read(s.snapshot, 'r:after:1', 9).readback, null)
  s.renew()
  assert.equal(s.release.read(s.snapshot, 'r:after:2', 9).readback, null)
})

test('local inventory change and a nearby new item do not replace authoritative inventory readback', async () => {
  const s = fixture({ proof: false })
  await assert.rejects(s.release.perform(s.command, s.witness, () => true), /inventory_unconfirmed/)
  assert.deepEqual(s.clicks, [[11, 0, 4]])
  assert.equal(s.release.read(s.snapshot, 'r:after:0', 9).readback, null)
  assert.equal(s.bot._client.listenerCount('window_items'), 1)
})

test('late full window needs the same surviving grounded player even if stance returns', async () => {
  for (const invalidate of [
    bot => { bot.game.gameMode = 'creative'; return () => { bot.game.gameMode = 'survival' } },
    bot => { bot.entity.onGround = false; return () => { bot.entity.onGround = true } },
    bot => { bot.isSleeping = true; return () => { bot.isSleeping = false } },
    bot => { bot._client.state = 'configuration'; return () => { bot._client.state = 'play' } }
  ]) {
    const s = fixture({ afterTransition: invalidate })
    await assert.rejects(s.release.perform(s.command, s.witness, () => true), /inventory_unconfirmed/)
    assert.deepEqual(s.clicks, [[11, 0, 4]])
    assert.equal(s.release.read(s.snapshot, 'r:after:0', 9).readback, null)
  }
})

test('empty space, custom dirt, another window, other entities or changed inventory prevent DROP', async () => {
  for (const change of [
    s => { s.slots[42] = null },
    s => { s.slots[11].components.push({ type: 'custom_name' }) },
    s => { s.slots[11].removedComponents.push({ type: 'max_stack_size' }) },
    s => { s.slots[11].count = 2 },
    s => { s.slots[25].count -= 1 },
    s => { s.bot.currentWindow = { id: 2 } },
    s => { s.snapshot.nearby_entities.push({ id: 31, name: 'player' }) }
  ]) {
    const s = fixture()
    change(s)
    await assert.rejects(s.release.perform(s.command, s.witness, () => true),
      /stale_drop_slot|drop_window_unavailable/)
    assert.deepEqual(s.clicks, [])
  }
})

test('DROP cannot rebase a ready preflight after actor displacement or world renewal', async () => {
  for (const relocate of [
    s => { s.bot.entity.position.x += 4 },
    s => {
      s.bot.entity.position.x += 0.01
      s.bot.emit('forcedMove')
      s.bot.entity.position.x -= 0.01
    },
    s => { s.renew() }
  ]) {
    const s = fixture()
    relocate(s)
    s.release.read(s.snapshot, 'generic-current', 5)
    await assert.rejects(s.release.perform(s.command, s.witness, () => true), /not_armed/)
    assert.deepEqual(s.clicks, [])
    assert.deepEqual(s.counters(), [0, 0])
  }
})

test('DROP rechecks the original preflight if readiness revokes it synchronously', async () => {
  const s = fixture()
  await assert.rejects(s.release.perform(s.command, s.witness, () => {
    s.bot.emit('forcedMove')
    return true
  }), /not_armed/)
  assert.deepEqual(s.clicks, [])
  assert.deepEqual(s.counters(), [0, 0])
})

test('only exact priority cancellation overtakes preflight and cannot throw after it', async () => {
  const s = fixture({ gated: true })
  const cancel = { type: 'cancel_drop', witness: s.command.witness, action_id: s.command.action_id }
  const errors = []
  let rejected, inbox
  const started = new Promise(resolve => {
    inbox = queueBridgeCommands(
      raw => parseCommand(raw, undefined, undefined, { release: true }),
      command => {
        resolve()
        return s.release.perform(command, s.witness, () => true).catch(error => { rejected = error })
      }, () => true, () => {}, errors.push.bind(errors), null,
      command => s.release.cancelRequest(command, s.witness)
    )
    inbox(s.command)
  })
  await started
  inbox({ ...cancel, witness: 'foreign:before', action_id: 'foreign:drop_dirt' })
  assert.deepEqual(s.counters(), [1, 0])
  inbox(cancel)
  await new Promise(resolve => setImmediate(resolve))
  assert.match(rejected.message, /scope_retired/)
  assert.deepEqual(s.counters(), [1, 0])
  s.permit()
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(s.clicks, [])
  assert.equal(s.bot._client.listenerCount('window_items'), 1)
  assert.deepEqual(errors, [])
})

test('locked prismarine window removes exactly one item; effect protocol cannot choose an item', () => {
  const req = createRequire(import.meta.url)
  const mr = createRequire(req.resolve('mineflayer/package.json'))
  const windows = mr('prismarine-windows')('1.21.8')
  const registry = mr('prismarine-registry')('1.21.8')
  const Item = mr('prismarine-item')(registry)
  const window = windows.createWindow(0, 'minecraft:inventory', 'Inventory')
  window.updateSlot(11, new Item(registry.itemsByName.dirt.id, 2))
  const changed = window.acceptClick({
    slot: 11, mouseButton: 0, mode: 4, item: window.slots[11], windowId: 0, id: 0
  })
  assert.deepEqual(changed, [11])
  assert.equal(window.slots[11].count, 1)
  assert.equal(window.selectedItem, null)
  const { command } = fixture()
  assert.throws(() => parseCommand(command), /unconfirmed DROP/)
  assert.throws(() => parseCommand({ ...command, count: 2 }, undefined, undefined, { release: true }), /fields/)
  assert.throws(() => parseArgs(['--release', 'on', '--version', '1.21.8']), /dedicated/)
  assert.equal(parseArgs(['--release', 'on', '--version', '1.21.8', '--port', '25579']).release, true)
})

test('drop stale origin before click is unissued, independent readback failure after click is not',async()=>{
 const a=fixture(), b=fixture({proof:false})
 a.renew()
 let before=0, after=0, endedBefore=0, endedAfter=0
 await assert.rejects(a.release.perform(a.command,a.witness,()=>true,()=>before++,()=>endedBefore++))
 await assert.rejects(b.release.perform(b.command,b.witness,()=>true,()=>after++,()=>endedAfter++))
 assert.equal(endedBefore,0);assert.equal(endedAfter,1)
 assert.equal(before,0)
 assert.equal(after,1)
 assert.equal(a.clicks.length,0)
 assert.equal(b.clicks.length,1)
})

test('explicit ordinary stack choice binds count and slot without a material preference',async()=>{
  const s=fixture()
  assert.ok(s.witness.release.offers.includes('cobblestone:9:64'))
  assert.ok(s.witness.release.offers.includes('dirt:11:1'))
  const selected={...s.command,target:'cobblestone:9:64'}
  await s.release.perform(selected,s.witness,()=>true)
  assert.deepEqual(s.clicks,[[9,1,4]])
  assert.equal(s.release.read(s.snapshot,'r:after:0',9).readback,null)
  s.snapshot.observed_objects.drops[0].item='cobblestone'
  s.drop.getDroppedItem=()=>({name:'cobblestone',type:4,count:64,metadata:0,nbt:null,components:[],removedComponents:[]})
  assert.deepEqual(s.release.read(s.snapshot,'r:after:0',9).readback,{
    witness:'r:before',slot:9,entity_id:19,born_seq:5,item:'cobblestone',count:64
  })
})
