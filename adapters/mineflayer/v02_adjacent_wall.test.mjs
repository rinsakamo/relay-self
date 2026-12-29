import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'
import { environmentObserver } from './v02_environment.mjs'
import { gatherObserver } from './v02_gather.mjs'
import { observedSteps } from './v02_walk.mjs'
import { snapshotFromBot } from './protocol.mjs'

const fromAdapter = createRequire(import.meta.url)
const require = createRequire(fromAdapter.resolve('mineflayer/package.json'))
const { RaycastIterator } = require('prismarine-world').iterators
const { Vec3 } = require('vec3')
const cube = [[0, 0, 0, 1, 1, 1]]
const key = p => `${p.x}:${p.y}:${p.z}`
const dirt = { name: 'dirt', stateId: 10, shapes: cube }
const grass = { name: 'grass_block', stateId: 11, shapes: cube }
const air = { name: 'air', stateId: 0, shapes: [] }

function pit () {
  const blocks = new Map(), unloaded = new Set(), touches = new Set()
  for (const [x,z] of [[-1,0],[0,-1]]) for (const y of [64,65,66]) {
    blocks.set(`${x}:${y}:${z}`, y === 66 ? grass : dirt)
  }
  blocks.set('0:63:0', dirt)
  const actor = { id: 2, position: new Vec3(.5,64,.5), yaw: -Math.PI/2,
    pitch: 0, eyeHeight: 1.62, onGround: true }
  const bot = new EventEmitter(), columns = { level: () => 'fixture', epoch: () => 1,
    has: p => !unloaded.has(key(p)) }
  let writes = 0, resolve, reject
  Object.assign(bot, {
    _client: new EventEmitter(), entity: actor, game: { gameMode: 'survival' }, health: 20,
    targetDigBlock: null, registry: { blocksByName: { air: { defaultState: 0 }, dirt: { defaultState: 10 }, grass_block: { defaultState: 11 } } },
    blockAt (p, extra) {
      assert.equal(extra, false)
      assert.equal(columns.has(p), true)
      touches.add(key(p))
      return { ...(blocks.get(key(p)) ?? (p.y <= 59 ? dirt : air)), position: p }
    },
    canDigBlock: () => true, digTime: () => 1000,
    dig (block, gaze) {
      assert.equal(gaze, 'ignore')
      writes++
      bot.targetDigBlock = block
      return new Promise((yes,no) => { resolve = yes; reject = no })
    },
    stopDigging () { bot.targetDigBlock = null; reject(new Error('stopped')) }
  })
  bot._client.on('block_change', packet => {
    if (packet.type === 0) blocks.set(key(packet.location), air)
  })
  const environment = environmentObserver(bot, columns, RaycastIterator, false, true)
  const ordinary = environmentObserver(bot, columns, RaycastIterator)
  const read = () => { touches.clear(); return environment.read() }
  const settle = at => { bot.targetDigBlock = null; resolve(); bot._client.emit('block_change', { location: at, type: 0 }) }
  return { bot, actor, blocks, unloaded, touches, columns, environment, ordinary, read, settle, writes: () => writes }
}

test('two walls and two drops: current side and back faces survive unchanged front observation', () => {
  const s = pit()
  const before = s.ordinary.read(), after = s.read()
  assert.deepEqual(before.blocks, []) // East-facing, neither west nor north wall in front cone.
  for (const field of ['blocks','features','cells']) assert.deepEqual(after[field], before[field])
  assert.deepEqual(after.adjacentWalls, [
    { x:-1,y:64,z:0,block:'dirt' }, { x:-1,y:65,z:0,block:'dirt' },
    { x:0,y:64,z:-1,block:'dirt' }, { x:0,y:65,z:-1,block:'dirt' }
  ])
  assert.equal(s.actor.yaw, -Math.PI/2)
  assert.ok(s.touches.size <= 6*13 + 8*13 + 16)
  assert.equal(s.writes(), 0)
  // LOOK and scan are separate. No actual heading change is required; a
  // changed physical yaw leaves these same four precise wall faces readable.
  s.actor.yaw = Math.PI
  assert.deepEqual(s.read().adjacentWalls, after.adjacentWalls)
})

test('unknown upper/target, occluded ray, unsupported shape and ungrounded do not grant wall facts', () => {
  const s = pit()
  s.unloaded.add('-1:66:0')
  s.unloaded.add('0:64:-1')
  s.blocks.set('-1:64:0', { ...dirt, shapes: [[0,0,0,.3,1,1]] })
  const seen = s.read().adjacentWalls
  assert.deepEqual(seen, [{x:0,y:65,z:-1,block:'dirt'}])
  assert.equal(s.touches.has('0:64:-1'), false)
  // A positive non-target cell hit is not a ray through to the wall.
  s.blocks.set('0:65:0', dirt)
  assert.deepEqual(s.read().adjacentWalls, [])
  s.blocks.delete('0:65:0')
  s.actor.onGround = false
  assert.deepEqual(s.read().adjacentWalls, [])
  s.actor.onGround = true; s.actor.position.y = 64.1
  assert.deepEqual(s.read().adjacentWalls, [])
})

test('side-only current observation binds actual gather recheck; lost face refuses before DIG', async () => {
  for (const lost of [false,true]) {
    const s = pit()
    const gather = gatherObserver(s.bot, s.columns, s.environment,
      { handKnown: () => true, serverIncarnation: () => null }, () => true, 'both')
    s.bot.emit('inject_allowed')
    const view = s.read()
    assert.equal(view.blocks.length, 0)
    const row = { readiness: { hand: true, nearby: true }, nearby_entities_coverage: { truncated:false },
      observed_objects: { level: 'fixture', epoch: 1, blocks: [], drops: [], adjacent_walls: view.adjacentWalls } }
    gather.before('native:before', row)
    const at = new Vec3(-1,65,0), command = {witness:'native:before',action_id:'native:dig_block',cell:[-1,65,0]}
    if (lost) s.unloaded.add('-1:65:0')
    const attempt = gather.dig(command, { id: 'native:before', stage: 'ready' }, false)
    if (lost) {
      await assert.rejects(attempt, /visibility/)
      assert.equal(s.writes(), 0)
      assert.equal(gather.proof('native:after:0'), null)
    } else {
      assert.equal(s.writes(), 1)
      s.settle(at)
      await attempt
      assert.deepEqual(gather.proof('native:after:0').removed, [-1,65,0])
      assert.equal(s.actor.yaw, -Math.PI/2)
      assert.ok(!s.read().adjacentWalls.some(b => b.x === -1 && b.y === 65 && b.z === 0))
    }
  }
})


test('two independently settled wall edits reopen a supported direction, not the other cliff sides', async () => {
  const s = pit()
  // This is explicit synthetic terrain, not a conclusion about the saved World.
  // The west neighbor has a known floor, while east/south still drop 4+.
  s.blocks.set('-1:63:0', dirt)
  const registry = require('prismarine-registry')('1.21.8')
  const Block = require('prismarine-block')(registry)
  const { Physics } = require('prismarine-physics')
  Object.assign(s.actor,{ uuid:'fixture-self',type:'player',effects:{},attributes:{},velocity:new Vec3(0,-.0784,0) })
  Object.assign(s.bot, { version:'1.21.8', registry, physics:Physics(registry,{}), physicsEnabled:true,
    world:{}, entities:{2:s.actor}, food:20, foodSaturation:0, inventory:{ slots:[],items:()=>[] },
    time:{timeOfDay:100,day:0,isDay:true}, look:assert.fail, getControlState:()=>false,
    blockAt (point) {
      const p=point.floored()
      assert.equal(s.columns.has(p),true)
      const name=s.blocks.get(key(p))?.name ?? (p.y<=59?'dirt':'air')
      const block=Block.fromStateId(registry.blocksByName[name].defaultState,0)
      block.position=p
      return block
    }
  })
  s.bot._client.state='play'
  s.bot.game.dimension='overworld'
  const steps=observedSteps(s.bot,{active:()=>false,steer:assert.fail,stop:assert.fail},s.columns,
    ()=>null,true,true,()=>0)
  const gather=gatherObserver(s.bot,s.columns,s.environment,
    {handKnown:()=>true,serverIncarnation:()=>null},()=>true,'both')
  s.bot.emit('inject_allowed')
  const sample=()=>{
    const view=s.read()
    return {...snapshotFromBot(s.bot,undefined,{handKnown:()=>true,currentEntity:()=>true}),
      actor:{entity_id:2,spawn_seq:1}, observed_objects:{level:'fixture',epoch:1,
        blocks:view.blocks, drops:[], adjacent_walls:view.adjacentWalls}}
  }
  const frontiers=seq=>steps.project(sample(),seq)?.walk?.frontiers ?? []
  assert.deepEqual(frontiers(1),[])
  for (const [i,y] of [65,64].entries()) {
    const witness=`edit${i}:before`, at=new Vec3(-1,y,0)
    gather.before(witness,sample())
    const task=gather.dig({witness,action_id:`edit${i}:dig_block`,cell:[-1,y,0]},
      {id:witness,stage:'ready'},false)
    s.settle(at)
    await task
    assert.deepEqual(gather.proof(`edit${i}:after:0`).removed,[-1,y,0])
    if(i===0)assert.deepEqual(frontiers(2),[])
  }
  const opened=frontiers(3)
  assert.deepEqual(opened.map(r=>r.control),['back']) // yaw east → west is back.
  assert.ok(opened[0].dx<-.999 && Math.abs(opened[0].dz)<1e-8)
  assert.equal(s.writes(),2)
  assert.deepEqual([s.actor.position.x,s.actor.position.y,s.actor.position.z],[.5,64,.5])
})

test('observed non-legacy solid wall qualifies DIG while unsafe upper remains excluded', async () => {
  const s=pit()
  s.bot.registry.blocksByName.oak_log={defaultState:12}
  s.bot.registry.blocksByName.sand={defaultState:13}
  const timber={name:'oak_log',stateId:12,shapes:cube}
  s.blocks.set('-1:65:0',timber)
  s.blocks.set('0:65:-1',timber)
  s.blocks.set('0:66:-1',{name:'sand',stateId:13,shapes:cube})
  const seen=s.read()
  assert.ok(seen.adjacentWalls.some(b=>b.x===-1&&b.y===65&&b.block==='oak_log'))
  assert.ok(!seen.adjacentWalls.some(b=>b.x===0&&b.y===65&&b.z===-1))
  const gather=gatherObserver(s.bot,s.columns,s.environment,{ handKnown:()=>true,serverIncarnation:()=>null },()=>true,'both')
  s.bot.emit('inject_allowed')
  const row={readiness:{hand:true,nearby:true},nearby_entities_coverage:{truncated:false},
    observed_objects:{level:'fixture',epoch:1,blocks:seen.blocks,drops:[],adjacent_walls:seen.adjacentWalls}}
  gather.before('edge:before',row)
  const pending=gather.dig({witness:'edge:before',action_id:'edge:dig_block',cell:[-1,65,0]},
    {id:'edge:before',stage:'ready'},false)
  s.settle(new Vec3(-1,65,0));await pending
  assert.deepEqual(gather.proof('edge:after:0').removed,[-1,65,0])
})

test('long route broad occupancy does not veto independently swept adjacent step', () => {
  const s=pit()
  const registry=require('prismarine-registry')('1.21.8')
  const Block=require('prismarine-block')(registry)
  const {Physics}=require('prismarine-physics')
  for(const x of [1,2])s.blocks.set(`${x}:63:0`,dirt)
  Object.assign(s.actor,{uuid:'fixture-self',type:'player',effects:{},attributes:{},velocity:new Vec3(0,-.0784,0)})
  const obstacle={id:3,position:new Vec3(1.5,64,.99),width:.02,height:.2}
  Object.assign(s.bot,{version:'1.21.8',registry,physics:Physics(registry,{}),physicsEnabled:true,
    world:{},entities:{2:s.actor,3:obstacle},food:20,foodSaturation:0,inventory:{slots:[],items:()=>[]},
    time:{timeOfDay:100,day:0,isDay:true},look:assert.fail,getControlState:()=>false,
    blockAt(point){const p=point.floored();const name=s.blocks.get(key(p))?.name??(p.y<=59?'dirt':'air')
      const block=Block.fromStateId(registry.blocksByName[name].defaultState,0);block.position=p;return block}})
  s.bot._client.state='play';s.bot.game.dimension='overworld'
  const steps=observedSteps(s.bot,{active:()=>false,steer:assert.fail,stop:assert.fail},s.columns,()=>null,true,true,()=>0)
  s.bot.emit('inject_allowed')
  const sample=()=>({...snapshotFromBot(s.bot,undefined,{handKnown:()=>true,currentEntity:()=>true}),actor:{entity_id:2,spawn_seq:1}})
  const before=steps.project(sample(),1)
  assert.ok(before?.walk)
  assert.deepEqual(before.walk.frontiers??[],[])
  const step=before.walk.fixed_destinations?.find(row=>row.kind==='step')
  assert.deepEqual(step&&[step.x,step.y,step.z],[1,64,0])
  // Move the same actual obstacle onto the swept player path, invalidating
  // the current short grant. No motion is authorized from its old witness.
  obstacle.position.z=.5
  const command={witness:'local:before',action_id:'local:start',step_seq:before.source_seq,
    pulse_ms:200,state:true,control:before.walk.control,remaining:1,
    destination:`place:${step.seq}:${step.x}:${step.y}:${step.z}`}
  assert.equal(steps.admit(sample(),{id:command.witness,footing:before},command),false)
  const after=steps.project(sample(),2)
  assert.ok(!after?.walk.fixed_destinations?.some(row=>row.kind==='step'))
  obstacle.position.z=.99
  const recovered=steps.project(sample(),3)
  const fresh=recovered?.walk.fixed_destinations?.find(row=>row.kind==='step')
  assert.ok(fresh)
  Object.assign(command,{step_seq:recovered.source_seq,control:recovered.walk.control,
    destination:`place:${fresh.seq}:${fresh.x}:${fresh.y}:${fresh.z}`})
  assert.equal(steps.admit(sample(),{id:command.witness,footing:recovered},command),true)
  assert.deepEqual([s.actor.position.x,s.actor.position.y,s.actor.position.z],[.5,64,.5])
})
