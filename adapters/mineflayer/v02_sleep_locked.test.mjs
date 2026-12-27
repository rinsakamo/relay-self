// Locked packet encoder, player metadata, actual ray/loaded columns, no socket.
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'
import { entityBinding } from './bridge_hooks.mjs'
import { parseArgs, parseCommand } from './protocol.mjs'
import { loadedLifeColumns } from './v02_bed.mjs'
import { observedSleep } from './v02_sleep.mjs'

const require = createRequire(import.meta.url)
const registry = require('prismarine-registry')('1.21.8')
const { Vec3 } = require('vec3')
const Chunk = require('prismarine-chunk')(registry)
const { createSerializer, createDeserializer } = require('minecraft-protocol')
const bed = registry.blocksByName.red_bed.minStateId
const cell = [16, 65, 0]

function makeScene () {
  const bot = new EventEmitter()
  const client = bot._client = new EventEmitter()
  const packets = []
  const options = { isServer: false, version: '1.21.8', state: 'play' }
  const encoder = createSerializer(options)
  const decoder = createDeserializer({ ...options, isServer: true, noErrorLogging: true })
  client.write = (name, data) => {
    const serialized = encoder.createPacketBuffer({ name, params: data })
    const decoded = decoder.parsePacketBuffer(serialized).data
    assert.equal(decoded.name, name)
    packets.push(decoded)
  }
  bot.registry = registry
  bot.version = '1.21.8'
  bot.supportFeature = registry.supportFeature
  bot.game = { dimension: 'overworld', gameMode: 'survival', minY: -64, height: 384 }
  bot.health = 12
  bot.food = 15
  bot.foodSaturation = 0
  bot.inventory = { items: () => [] }
  bot.heldItem = null
  bot.controlState = { sneak: false }
  bot.time = { timeOfDay: 13043, day: 2, isDay: false }
  for (const plugin of ['blocks', 'ray_trace', 'bed', 'digging', 'entities']) {
    require('mineflayer/lib/plugins/' + plugin)(bot, { version: '1.21.8', respawn: true })
  }
  const columns = loadedLifeColumns(bot)
  const inventory = { currentEntity: () => true, handKnown: () => true }
  let actor
  let reports = 0
  const sleep = observedSleep(bot, columns, () => actor, inventory, () => { reports += 1 })
  const wave = name => ({ entityId: 4, worldState: { name, dimension: 0 } })
  bot.emit('inject_allowed')
  client.emit('login', wave('minecraft:overworld'))
  Object.assign(bot.entity, {
    position: new Vec3(15.5, 63.625, 0.5), height: 1.62, yaw: -Math.PI / 2, pitch: -0.1,
    onGround: true, name: 'player'
  })
  actor = entityBinding(bot.entity, 1)
  const load = (x, head, foot, support = false) => {
    const column = new Chunk({ minY: -64, worldHeight: 384 })
    if (head != null) column.setBlockStateId(new Vec3(0, 65, 0), head)
    if (foot != null) column.setBlockStateId(new Vec3(0, 65, 1), foot)
    if (support) column.setBlockStateId(new Vec3(15,63,0),registry.blocksByName.stone.defaultState)
    client.emit('map_chunk', { x, z: 0, chunkData: column.dump() })
  }
  load(0)
  load(1, bed + 2, bed + 3)
  const rule = value => client.emit('registry_data', {
    id: 'minecraft:dimension_type',
    entries: [{
      key: 'minecraft:overworld',
      value: { type: 'compound', value: { bed_works: { type: 'byte', value } } }
    }]
  })
  const view = () => sleep.view(sleep.snapshot())
  const witness = id => {
    const snapshot = sleep.snapshot()
    return { id, actor, stage: 'ready', sleep: sleep.view(snapshot),
      sleepPosition: snapshot.position, sleepHealth: snapshot.health }
  }
  const request = () => parseCommand({
    type: 'effect', action_id: 'q:sleep_at_bed', effect: 'sleep_at_bed', witness: 'q:before', bed: cell
  })
  const pose = value => ({ key: 6, type: 'pose', value })
  const location = value => ({ key: 14, type: 'optional_block_pos', value })
  const metadata = (entityId, ...rows) => client.emit('entity_metadata', { entityId, metadata: rows })
  const spawn = (entityId, entity) => client.emit('spawn_entity', {
    entityId, type: registry.entitiesByName[entity]?.internalId ?? 1000,
    objectUUID: '00000000-0000-0000-0000-00000000000' + entityId,
    x: 17, y: 65, z: 0, yaw: 0, pitch: 0
  })
  const remove = (...entityIds) => client.emit('entity_destroy', { entityIds })
  return { bot, client, sleep, request, witness, view, rule, load, wave, packets,
    pose, location, metadata, spawn, remove, reports: () => reports }
}

test('normal sleep is proven by one actor’s applied position plus pose, not world time or an ACK', () => {
  const scene = makeScene()
  const { sleep, packets, view, request, witness, rule, pose, location, metadata } = scene
  assert.equal(view().bed, null, 'registry permission required')
  rule(1)
  assert.deepEqual(view(), { bed: cell, at: null, safe: true, sleeping: null })
  sleep.apply(request(), witness('q:before'), sleep.snapshot(), false)
  assert.equal(packets.length, 1)
  assert.deepEqual(packets[0].params.location, { x: 16, y: 65, z: 0 })
  assert.equal(view().sleeping, null)
  assert.equal(sleep.blocksEffects(), true)
  metadata(99, pose(2), location({ x: 16, y: 65, z: 0 }))
  assert.equal(view().sleeping, null, 'a different player is not our witness')
  metadata(4, pose(2))
  assert.equal(view().sleeping, null, 'a pose alone is not a position')
  metadata(4, location({ x: 16, y: 65, z: 0 }))
  assert.deepEqual(view().at, cell)
  assert.equal(view().sleeping, true)
  const wake = parseCommand({
    type: 'effect', action_id: 'q:wake_self', effect: 'wake_self', witness: 'q:sleep_end:0'
  })
  sleep.apply(wake, witness(wake.witness), sleep.snapshot(), false)
  assert.deepEqual(packets[1].params, { entityId: 4, actionId: 'leave_bed', jumpBoost: 0 })
  assert.equal(view().sleeping, true, 'a wake write is not a wake witness')
  assert.throws(() => sleep.apply(wake, witness(wake.witness), sleep.snapshot(), false))
  metadata(4, pose(0), location(undefined))
  assert.equal(view().sleeping, false)
  assert.equal(sleep.blocksEffects(), false)
})

test('sleep refuses missing, occupied, foreign realm, nonstationary and changed witness', () => {
  const { bot, client, sleep, packets, view, request, witness, rule, load, wave } = makeScene()
  rule(1)
  const before = witness('q:before')
  bot.time.timeOfDay = 100
  assert.throws(() => sleep.apply(request(), before, sleep.snapshot(), false))
  bot.time.timeOfDay = 13043
  bot.entity.onGround = false
  assert.equal(view().bed, null)
  bot.entity.onGround = true
  bot.entity.velocity.x = 0.2
  assert.equal(view().bed, null, 'still moving despite being on ground')
  bot.entity.velocity.x = 0
  bot.entity.velocity.y = -0.08
  assert.deepEqual(view().bed, cell, 'grounded resting gravity is incidental')
  bot.controlState.forward = true
  assert.equal(view().bed, null, 'forward input is not stationary')
  bot.controlState.forward = false
  bot.vehicle = {}
  assert.equal(view().bed, null, 'mounted actor is not stationary on the bed ground')
  bot.vehicle = null
  bot.entity.position.x += 0.04
  assert.deepEqual(view().bed, cell, 'the ray still sees the same bed from its new origin')
  assert.throws(() => sleep.apply(request(), before, sleep.snapshot(), false))
  bot.entity.position.x -= 0.04
  bot.health -= 1
  assert.throws(() => sleep.apply(request(), before, sleep.snapshot(), false))
  bot.health += 1
  bot.heldItem = { name: 'stone' }
  assert.equal(view().bed, null)
  bot.heldItem = null
  load(1, bed + 2)
  assert.throws(() => sleep.apply(request(), before, sleep.snapshot(), false))
  load(1, bed, bed + 3)
  assert.equal(view().bed, null)
  load(1, bed + 2, bed + 3)
  assert.throws(() => sleep.apply(request(), before, sleep.snapshot(), true))
  bot.game.dimension = 'the_nether'
  assert.equal(view().bed, null)
  bot.game.dimension = 'overworld'
  client.emit('respawn', wave('minecraft:the_end'))
  assert.equal(view().bed, null)
  assert.equal(packets.length, 0)
})

test('positive calm witness excludes unknown, projectiles and explosive objects in the locked registry', () => {
  const { bot, client, sleep, packets, view, request, witness, rule, pose, location, metadata,
    spawn, remove } = makeScene()
  rule(1)
  spawn(5, 'item')
  assert.equal(bot.entities[5].type, 'other')
  assert.equal(view().safe, true, 'ordinary item drop is explicitly admissible')
  const before = witness('q:before')
  for (const name of ['tnt', 'unrecognized', 'arrow', 'wolf']) {
    spawn(6, name)
    assert.equal(view().safe, false, name)
    assert.equal(view().bed, null, name)
    assert.throws(() => sleep.apply(request(), before, sleep.snapshot(), false))
    remove(6)
  }
  const effectId = registry.effectsByName.Poison.id
  client.emit('entity_effect', { entityId: 4, effectId, duration: 25, amplifier: 0 })
  assert.equal(view().bed, null, 'current poison is not calm even at unchanged HP')
  assert.throws(() => sleep.apply(request(), before, sleep.snapshot(), false))
  client.emit('remove_entity_effect', { entityId: 4, effectId })
  assert.equal(view().safe, true)
  assert.equal(packets.length, 0)
  sleep.apply(request(), before, sleep.snapshot(), false)
  metadata(4, pose(2), location({ x: 16, y: 65, z: 0 }))
  spawn(6, 'tnt')
  assert.equal(view().safe, false, 'same witness flags newly arrived danger while asleep')
  assert.equal(view().sleeping, true, 'danger does not claim an unobserved wake')
  const wake = parseCommand({
    type: 'effect', action_id: 'q:wake_self', effect: 'wake_self', witness: 'q:sleep_end:1'
  })
  sleep.apply(wake, witness(wake.witness), sleep.snapshot(), false)
  assert.equal(packets[1].params.actionId, 'leave_bed', 'danger never blocks a same-body release')
})

test('native protocol cannot express an unbound sleep, non-isolated scope, or arbitrary command', () => {
  const args = '--host 127.0.0.1 --port 25579 --version 1.21.8 --life-view v1 --sleep observed'.split(' ')
  assert.equal(parseArgs(args).sleep, true)
  assert.throws(() => parseArgs(args.slice(0, -4).concat(args.slice(-2))))
  assert.throws(() => parseCommand({ type: 'effect', effect: 'sleep_at_bed', action_id: 'r', bed: cell }))
  assert.throws(() => parseCommand({
    type: 'effect', effect: 'wake_self', action_id: 'r', witness: 'b', bed: cell
  }))
})

test('sleep marks the bed packet before write, while unavailable bed has no mutation',()=>{
 const f=makeScene();let marked=0
 assert.throws(()=>f.sleep.apply(f.request(),f.witness('q:before'),f.sleep.snapshot(),false,()=>marked++))
 assert.equal(marked,0)
 f.rule(1)
 f.sleep.apply(f.request(),f.witness('q:before'),f.sleep.snapshot(),false,()=>marked++)
 assert.equal(marked,1)
 assert.equal(f.packets.length,1)
})


test('normal home needs observed sleep and wake at a standable local bed area, and rechecks current bed',()=>{
  const f=makeScene()
  f.load(0,null,null,true)
  f.bot.entity.position.set(15.5,64,.5)
  f.bot.entity.pitch=-.4
  f.rule(1)
  assert.deepEqual(f.view().bed,cell)
  assert.equal(f.sleep.home(),null)
  f.sleep.apply(f.request(),f.witness('q:before'),f.sleep.snapshot(),false)
  assert.equal(f.sleep.home(),null)
  f.metadata(4,f.pose(2),f.location({x:16,y:65,z:0}))
  assert.equal(f.sleep.home(),null)
  const wake=parseCommand({type:'effect',action_id:'q:wake_self',effect:'wake_self',witness:'q:sleep_end:0'})
  f.sleep.apply(wake,f.witness(wake.witness),f.sleep.snapshot(),false)
  assert.equal(f.sleep.home(),null)
  f.metadata(4,f.pose(0),f.location(undefined))
  assert.deepEqual(f.sleep.home(),{x:15,y:64,z:0})
  f.client.emit('unload_chunk',{chunkX:1,chunkZ:0})
  assert.equal(f.sleep.home(),null,'unloaded bed is not usable but its witness is retained')
  f.load(1,bed+2,bed+3)
  assert.deepEqual(f.sleep.home(),{x:15,y:64,z:0})
  f.load(1,null,null)
  assert.equal(f.sleep.home(),null,'bed is no longer usable')
  f.load(1,bed+2,bed+3)
  assert.deepEqual(f.sleep.home(),{x:15,y:64,z:0})
  f.load(0)
  assert.equal(f.sleep.home(),null,'missing full support')
  f.load(0,null,null,true)
  f.sleep.clear()
  assert.equal(f.sleep.home(),null,'new body cannot inherit the site')
})
