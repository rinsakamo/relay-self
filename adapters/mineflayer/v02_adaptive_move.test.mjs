import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import test from 'node:test'
import { createControlPulse } from './bridge_hooks.mjs'
import { snapshotFromBot } from './protocol.mjs'
import { droppedObjects, enrichObservedObjects } from './v02_objects.mjs'
import { DESTINATION_WALK_MS, observedSteps } from './v02_walk.mjs'
import { observeCollections } from './v02_collection.mjs'

const require = createRequire(import.meta.url)
const pinned = createRequire(require.resolve('mineflayer/package.json'))
const { Vec3 } = pinned('vec3')
const { Physics, PlayerState } = pinned('prismarine-physics')
const registry = pinned('prismarine-registry')('1.21.8')
const Block = pinned('prismarine-block')(registry)
const physics = Physics(registry, {})
const xyz = p => [p.x,p.y,p.z]
const cell = p => xyz(p).join(':')
const key = d => ['place',d.seq,...xyz(d)].join(':')

function fixture ({ chest, pig, food, foodItem='porkchop', columns, blockMap, home=()=>null, yaw=0, initial = new Vec3(.5,0,.5) } = {}) {
  const self = { id: 1, uuid: 'Self', type: 'player', yaw, pitch: 0, onGround: true,
    effects: {}, attributes: {}, velocity: new Vec3(0,-.0784,0), position: initial }
  const foreign = pig ? { id: 7, uuid: 'pig original', type: registry.entitiesByName.pig.type, entityType:registry.entitiesByName.pig.id,
    name: 'pig', position: pig, birth: { bornAt: 1 }, width: .9, height: .9 } : food && {
    id:7, uuid:'food drop', type:'other', name:'item', entityType:registry.entitiesByName.item.id,
    position:food, birth:{bornAt:1}, width:.25, height:.25, getDroppedItem:()=>({name:foodItem})
  }
  const control = Object.fromEntries(['forward', 'back', 'left', 'right', 'jump', 'sneak', 'sprint'].map(k => [k, false]))
  const writes = []
  let clock = 0
  const bot = Object.assign(new EventEmitter(), {
    version: '1.21.8', entity: self, entities: { 1: self, ...(foreign ? { 7: foreign } : {}) },
    registry, physicsEnabled: true, physics,
    game: { gameMode: 'survival', dimension: 'overworld' },
    time: { timeOfDay: 100, day: 0, isDay: true }, health: 20, food: 20, foodSaturation: 0,
    inventory: { slots: [], items: () => [] }, world: {}, jumpQueued: false, jumpTicks: 0,
    fireworkRocketDuration: 0, _client: Object.assign(new EventEmitter(), { state: 'play' }),
    async look (yaw, pitch, force) {
      assert.equal(force,true)
      const sensitivity = .15 * Math.PI / 180
      self.yaw += Math.round((yaw - self.yaw) / sensitivity) * sensitivity
      self.pitch = pitch
    },
    setControlState (k,v) {
      control[k]=v
      if (k==='jump' && v) this.jumpQueued=true
      writes.push({ t: clock, k, v })
    },
    getControlState (key) { return !!control[key] },
    blockAt (point) {
      const p = point.floored()
      const name = chest && cell(p)===cell(chest) ? 'chest' :
        blockMap?.(p) ?? (p.y===-1 ? 'grass_block' : 'air')
      const b=Block.fromStateId(registry.blocksByName[name].defaultState,0)
      b.position=p
      return b
    }
  })
  let foodId = 7
  function spawnFood(position) {
    food = position; foodId = 8
    bot.entities[foodId] = {
      id:foodId, uuid:'new food drop', type:'other', name:'item', entityType:registry.entitiesByName.item.id,
      position, birth:{bornAt:n}, width:.25, height:.25, getDroppedItem:()=>({name:foodItem})
    }
  }
  let n=1, actorSince=1, armCount=0, until=null
  const pulse = createControlPulse(bot,assert.fail,
    (_cb,ms) => { until = clock + ms; ++armCount; return armCount },
    () => { until = null })
  columns={ level: ()=>'overworld',epoch:()=>1,has:columns ?? (()=>true) }
  const steps=observedSteps(bot,pulse,columns,e=>e?.birth,true,true,()=>clock,home)
  const collectionFacts=[]
  observeCollections(bot,e=>e?.birth,()=>self.uuid==='Self'?({actor:self,body_spawn:actorSince,level:columns.level(),
    epoch:columns.epoch(),sequence:n}):null, (fact,duplicate)=>{
    if(!duplicate)collectionFacts.push(fact)
    steps.noteCollection(fact,duplicate)
  }, entity=>entity.getDroppedItem()?.name)
  bot.emit('inject_allowed')
  const sample=()=>({
    ...snapshotFromBot(bot,undefined,{ handKnown:()=>true,currentEntity:()=>true }),
    actor: { entity_id: 1,spawn_seq: actorSince },
    ...(chest || food ? { observed_objects: { level:'overworld',epoch:1,blocks:chest?[{ ...chest,block:'chest' }]:[],drops:food&&bot.entities[foodId]?.birth?[{entity_id:foodId,born_seq:bot.entities[foodId].birth.bornAt,item:foodItem}]:[] }} : {})
  })
  const project=(id,settled,destination,released=false)=>steps.project(sample(),++n,id,settled,destination,released)
  function begin (id='move', frontier=false, subject=null) {
    const row=project()
    assert.ok(row,'no initial walking grant')
    assert.ok(row.walk.destination || frontier || subject,'no initial destination')
    const target=subject==='home' ? key(row.walk.fixed_destinations.find(d=>d.kind==='home')) : subject ?? (frontier ? ['frontier',row.source_seq,16].join(':') : key(row.walk.destination))
    const before={ id:id+':before',footing:project(id+':before') }
    const command={ witness:before.id, action_id:id+':start',step_seq:row.source_seq,
      pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:target }
    assert.equal(steps.admit(sample(),before,command),true)
    assert.equal(steps.admit(sample(),before,command),false)
    assert.equal(pulse.start(command.control,DESTINATION_WALK_MS,1,true),true)
    assert.equal(pulse.steer(null),true)
    return { row,target,id }
  }
  const trajectory = []
  function tick () {
    if (until !== null && clock >= until) pulse.stop()
    physics.simulatePlayer(new PlayerState(bot,control),{ getBlock:bot.blockAt }).apply(bot)
    clock += 50
    bot.time.timeOfDay++
    bot.emit('physicsTick')
    trajectory.push(xyz(self.position))
  }
  function follow (run, before=null) {
    for(let i=0;i<280 && pulse.active();i++) {
      before?.(i)
      tick()
    }
    const status = steps.driveStatus(run.id+':watch:0')
    assert.ok(status,JSON.stringify({p:xyz(self.position), clock, recent:trajectory.slice(-5)}))
    assert.equal(status.target,run.target)
    assert.equal(pulse.active(),false)
    return status
  }
  function finish (run, settle=true, released=false) {
    pulse.stop()
    steps.noteStop({ action_id:run.id+':stop',witness:run.id+':before' })
    if (settle) for(let i=0;i<30;i++) tick()
    assert.equal(project(run.id+':next',run.row.source_seq,run.target,released),null)
    assert.equal(armCount,1)
    assert.ok(!Object.values(control).some(Boolean),'controls remained active')
    return steps.destinationStatus()
  }
  return { bot,self,foreign,begin,tick,follow,finish,trajectory,writes,pulse,steps,project,sample,spawnFood,collectionFacts,
    advanceClock:ms=>{clock+=ms},
    freshActor:()=>{actorSince=n+1;return {entity:self,id:self.id,uuid:self.uuid,since:actorSince}} }
}

test('diagonal fixed point: steering reaches with one START/STOP and pinned CPU physics', () => {
  const f=fixture({chest:new Vec3(8,0,-8)})
  const r=f.begin()
  assert.equal(f.follow(r).status,'ARRIVED',JSON.stringify(f.trajectory.slice(-12)))
  assert.deepEqual(f.finish(r),{target:r.target,status:'ARRIVED',next_walk:'CANDIDATE'})
  assert.ok(f.self.position.x>5 && f.self.position.z<-5)
})

test('fixed point: bounded detour around a two-block-high wall', () => {
  const f=fixture({chest:new Vec3(0,0,-9),blockMap:p=>
    p.z===-3 && Math.abs(p.x)<=1 && (p.y===0 || p.y===1) ? 'stone' : undefined})
  const r=f.begin()
  assert.equal(f.follow(r).status,'ARRIVED',JSON.stringify(f.trajectory.slice(-12)))
  assert.deepEqual(f.finish(r),{target:r.target,status:'ARRIVED',next_walk:'CANDIDATE'})
  assert.ok(f.trajectory.some(([x,,z])=>Math.abs(x)>1.5 && z<-3.3))
  assert.ok(f.writes.every(({k,v})=>k!=='jump' || !v))
})

test('fixed point: one full safe step jumps, lands, and confirms the destination height', () => {
  const f=fixture({chest:new Vec3(0,1,-8),blockMap:p=>
    p.z<=-3 && p.z>=-12 && Math.abs(p.x)<=3 && p.y===0 ? 'stone' : undefined})
  const r=f.begin()
  assert.equal(r.row.walk.destination.y,1)
  assert.equal(f.follow(r).status,'ARRIVED',JSON.stringify(f.trajectory.slice(-12)))
  assert.deepEqual(f.finish(r),{target:r.target,status:'ARRIVED',next_walk:'CANDIDATE'})
  assert.equal(f.self.position.y,1)
  assert.equal(f.writes.filter(({k,v})=>k==='jump' && v).length,1)
  assert.ok(f.trajectory.some(([,y])=>y>1))
})

test('tracker follows the latest received same pig, not its original cell', () => {
  const f=fixture({pig:new Vec3(.5,0,-9.5)})
  const r=f.begin()
  assert.deepEqual(r.row.walk.destination.subject,{entity_id:7,born_seq:1})
  const stopped=f.follow(r,i=>{
    if(i<62) f.foreign.position=f.foreign.position.offset(.115,0,-.032)
  })
  assert.deepEqual(stopped,{target:r.target,status:'ARRIVED'})
  const outcome=f.finish(r)
  assert.deepEqual(outcome,{target:r.target,status:'ARRIVED',
    subject:{entity_id:7,born_seq:1,x:Math.floor(f.foreign.position.x),y:0,z:Math.floor(f.foreign.position.z)},next_walk:'CANDIDATE'})
  assert.ok(Math.abs(outcome.subject.x-r.row.walk.destination.x)>2)
})

for (const mutation of ['lost','reused','changed-world','unsafe']) {
  test('tracking cancels on '+mutation, () => {
    const f=fixture({pig:new Vec3(.5,0,-10.5)})
    const r=f.begin()
    const status=f.follow(r,i=>{
      if(i!==5) return
      if(mutation==='lost') delete f.bot.entities[7]
      if(mutation==='reused') f.bot.entities[7]={...f.foreign,uuid:'different pig',birth:{bornAt:2}}
      if(mutation==='changed-world') f.bot.emit('forcedMove')
      if(mutation==='unsafe') f.bot.health-=1
    })
    const expected = ['lost','reused'].includes(mutation) ? 'TARGET_LOST' : 'INTERRUPTED'
    assert.equal(status.status,expected)
    const final=f.finish(r)
    if(mutation==='changed-world') {
      assert.equal(final,null)  // cannot qualify the old-body authoritative read
      assert.equal(f.project(),null)
    } else {
      assert.deepEqual(final,{target:r.target,status:expected,cause:mutation==='unsafe'?'STANCE':expected,next_walk:'CANDIDATE'})
    }
  })
}

test('directional exploration uses one adaptive pulse and remains bounded', () => {
  const f=fixture()
  const r=f.begin('frontier',true)
  assert.equal(f.follow(r).status,'ARRIVED')
  assert.deepEqual(f.finish(r),{target:r.target,status:'ARRIVED',next_walk:'CANDIDATE'})
  const dist=.5-f.self.position.z
  assert.ok(dist>=15.35 && dist<=16,dist)
  assert.ok(f.writes.every(({k,v})=>k==='forward' || !v))
})

test('unloading the newly entered column immediately releases the one active drive', () => {
  const f=fixture({chest:new Vec3(0,0,26),yaw:Math.PI,initial:new Vec3(.5,0,13.5)})
  const r=f.begin()
  while(f.self.position.z < 16.4 && f.pulse.active()) f.tick()
  assert.ok(f.self.position.z >=16.4)
  assert.equal(f.pulse.active(),true)
  f.bot.emit('chunkColumnUnload',new Vec3(0,0,16))
  assert.equal(f.pulse.active(),false)
  assert.equal(f.steps.driveStatus(r.id+':watch:0').status,'INTERRUPTED')
  assert.deepEqual(f.finish(r),{target:r.target,status:'INTERRUPTED',cause:'INTERRUPTED',next_walk:'CANDIDATE'})
})

test('airborne body has no new grant after an upper-entity intrusion', () => {
  const f=fixture({chest:new Vec3(0,1,-8),blockMap:p=>
    p.z<=-3 && p.z>=-12 && Math.abs(p.x)<=3 && p.y===0 ? 'stone' : undefined})
  const r=f.begin()
  for(let n=0;n<100 && f.self.onGround && f.pulse.active();n++) f.tick()
  assert.equal(f.self.onGround,false)
  const entity={id:8,uuid:'upper',name:'bat',type:'ambient',position:new Vec3(.5,2.23,-2.5),width:.6,height:.6}
  f.bot.entities[8]=entity
  f.bot.emit('entityMoved',entity)
  assert.equal(f.pulse.active(),false)
  assert.equal(f.steps.driveStatus(r.id+':watch:0').status,'INTERRUPTED')
  assert.equal(f.finish(r,false),null)
  assert.equal(f.project(),null)
})

test('unknown registry clearance is never reported as a known physical obstacle', () => {
  const f=fixture({chest:new Vec3(0,0,-9)})
  const r=f.begin()
  f.bot.entities[8]={id:99,name:'unusable',position:new Vec3(5,0,5)}
  assert.equal(f.follow(r).status,'UNKNOWN')
  delete f.bot.entities[8]
  assert.deepEqual(f.finish(r), {target:r.target,status:'UNKNOWN',cause:'ENTITY_UNKNOWN',next_walk:'CANDIDATE'})
})

test('losing a target after near arrival but before linked settled read is not success', () => {
  const f=fixture({pig:new Vec3(.5,0,-7.5)})
  const r=f.begin()
  assert.equal(f.follow(r).status,'ARRIVED')
  delete f.bot.entities[7]
  assert.deepEqual(f.finish(r), {target:r.target,status:'TARGET_LOST',cause:'TARGET_LOST',next_walk:'CANDIDATE'})
})


// Same physics and fixed origin; different slope distances used to fail
// although the earliest slope happened to succeed.
const riser = z=>p=> p.z<=z && Math.abs(p.x)<32 && p.y===0 ? 'stone' : undefined
for (let z=-3;z>=-9;z--) {
  for (const frontier of [false,true]) test((frontier?'frontier':'fixed')+' safe +1 starting at '+z, () => {
    const f=fixture({...(frontier ? {} : {chest:new Vec3(0,1,-12)}),blockMap:riser(z)})
    const r=f.begin('jump',frontier)
    assert.equal(f.follow(r).status,'ARRIVED')
    assert.equal(f.finish(r).status,'ARRIVED')
    assert.equal(f.self.position.y,1)
    assert.equal(f.writes.filter(({k,v})=>k==='jump' && v).length,1)
    if (frontier) assert.ok(f.trajectory.every(([x,,z])=>Math.hypot(x-.5,z-.5)<=16))
  })
}

test('frontier can detour a verified wall, then continue its original direction', () => {
  const f=fixture({blockMap:p=>p.z===-6 && Math.abs(p.x)<=1 && (p.y===0 || p.y===1)?'stone':undefined})
  const r=f.begin('detour',true)
  assert.equal(f.follow(r).status,'ARRIVED')
  assert.equal(f.finish(r).status,'ARRIVED')
  assert.ok(f.trajectory.some(([x,,z])=>Math.abs(x)>1.5 && z<-6.3))
  assert.ok(f.trajectory.every(([x,,z])=>Math.hypot(x-.5,z-.5)<=16))
  assert.ok(.5-f.self.position.z>=15.35)
})

for (const [name,options,status,cause] of [
  ['wall',{blockMap:p=>p.z===-6 && Math.abs(p.x)<=18 && (p.y===0 || p.y===1)?'stone':undefined},'BLOCKED','FOOT_CLEARANCE'],
  ['unloaded',{columns:p=>p.z>=-6},'UNKNOWN','TERRAIN_UNKNOWN'],
  ['missing floor',{blockMap:p=>p.z<=-8 && p.y===-1?'air':undefined},'BLOCKED','SUPPORT'],
]) test('frontier stops before '+name+'; later independent safe direction opens', () => {
  const f=fixture(options)
  const r=f.begin('blocked',true)
  const watch=f.follow(r)
  assert.equal(watch.status,status)
  assert.equal(watch.cause,cause)
  assert.deepEqual(f.finish(r), {target:r.target,status,cause,next_walk:'CANDIDATE'})
  const next=f.project('fresh')
  assert.ok(next)
  assert.ok(next.source_seq>r.row.source_seq)
  assert.notEqual(next.walk.control,'forward')
  assert.equal(f.steps.driveStatus(r.id+':watch:1'),null)
})

test('a new obstacle can make the post-stop preview and subsequent observation unavailable', () => {
  let cage=false
  const f=fixture({blockMap:p=>{
    if(cage && (p.y===0 || p.y===1 || p.y===2 || p.y===3) && (Math.abs(p.x)>0 || p.z!==Math.floor(f.self.position.z))) return 'stone'
    return p.z===-6 && Math.abs(p.x)<=18 && (p.y===0 || p.y===1)?'stone':undefined
  }})
  const r=f.begin('cage',true)
  assert.equal(f.follow(r).status,'BLOCKED')
  // The fixture supplies a changed observed world only after the body stops.
  cage=true
  const final=f.finish(r)
  assert.equal(final.status,'BLOCKED')
  assert.equal(final.next_walk,'NO_LANE')
  assert.equal(f.project('fresh'),null)
})

for (const [name,yaw,initial,z] of [
  ['last allowed axial jump',0,new Vec3(.5,0,.5),-14],
  ['excluded axial jump too close to cap',0,new Vec3(.5,0,.5),-15],
  ['excluded axial jump at cap',0,new Vec3(.5,0,.5),-16],
  ['oblique within-bound approach',.47,new Vec3(.82,0,.13),-13],
  ['oblique diagonal and noncentre',Math.PI/4,new Vec3(.12,0,.89),-11],
]) test('bounded directional landing: '+name, () => {
  const f=fixture({yaw,initial,blockMap:riser(z)})
  const start=f.self.position.offset(0,0,0)
  const r=f.begin('bounded',true)
  const watch=f.follow(r)
  const terminal=f.finish(r)
  assert.ok(terminal)
  assert.equal(terminal.status,watch.status)
  if (name==='last allowed axial jump') {
    assert.equal(terminal.status,'ARRIVED')
    assert.equal(f.writes.filter(({k,v})=>k==='jump' && v).length,1)
  }
  if (name.startsWith('excluded')) assert.equal(f.writes.filter(({k,v})=>k==='jump' && v).length,0)
  assert.ok(f.trajectory.every(([x,,z])=>Math.hypot(x-start.x,z-start.z)<=16+1e-9))
})

test('a frontier whose last linked position overshoots is never arrival', () => {
  const f=fixture()
  const r=f.begin('overshoot',true)
  assert.equal(f.follow(r).status,'ARRIVED')
  for(let n=0;n<24;n++) f.tick()
  f.self.position = new Vec3(.5,0,-15.8)
  const result=f.finish(r)
  assert.equal(result.status,'UNKNOWN')
  assert.equal(result.cause,'STANCE')
})


for(const release of [false,true])test('uncertain registry at settlement: '+(release?'proven release UNKNOWN; no closure':'unproven release retains HOLD'), () => {
  const f=fixture({chest:new Vec3(0,0,-9)})
  const r=f.begin('unknown-registry')
  f.bot.entities[8]={id:99,name:'unusable',position:new Vec3(5,0,5)}
  assert.equal(f.sample().readiness.nearby,false)
  assert.equal(f.follow(r).status,'UNKNOWN')
  const terminal=f.finish(r,true,release)
  // Fresh readiness failure does not fabricate a release. The fixture's
  // explicit proof flag stands for the independently matched Native STOP proof.
  if(release)assert.deepEqual(terminal,{target:r.target,status:'UNKNOWN',cause:'ENTITY_UNKNOWN',next_walk:'UNKNOWN'})
  else assert.equal(terminal,null)
  assert.equal(f.project('fresh'),null)
  delete f.bot.entities[8]
  const fresh=f.project('now-known')
  if(release)assert.ok(fresh?.source_seq>r.row.source_seq)
  else assert.equal(fresh,null)
})


test('directional score keeps 48 flat heading/start pairs inside the real cap without axis stalls', () => {
  for (let i=0;i<12;i++) {
    for (const [x,z] of [[.08,.06],[.52,.52],[.94,.12],[.16,.93]]) {
      const f=fixture({yaw:i*Math.PI/6+.073,initial:new Vec3(x,0,z)})
      const r=f.begin('heading',true)
      const label=JSON.stringify({i,x,z})
      assert.equal(f.follow(r).status,'ARRIVED',label)
      assert.equal(f.finish(r).status,'ARRIVED',label)
      const dx=f.self.position.x-x,dz=f.self.position.z-z
      assert.ok(dx*r.row.dx+dz*r.row.dz>=15.35,label)
      assert.ok(f.trajectory.every(([px,,pz])=>Math.hypot(px-x,pz-z)<=16+1e-9),label)
    }
  }
})


// Width-one passage; the ordinary direct lane at x=.40/.60 uses a
// wider off-axis envelope and cannot issue even a one-block stripe.
const corridor = p=>p.x!==0 && p.y>=0 && p.y<=3 ? 'stone' : undefined
const soleRise = p=>(p.x!==0 || p.z>0) && p.y>=0 && p.y<=3 ? 'stone' :
  p.x===0 && p.z<0 && p.y===0 ? 'stone' : undefined

function routeCommand(f,id='route') {
  const row=f.project()
  assert.ok(row)
  assert.equal(row.walk.route_only,true)
  const target=row.walk.destination ? key(row.walk.destination) : ['frontier',row.source_seq,16].join(':')
  const before={id:id+':before',footing:f.project(id+':before')}
  const command={witness:before.id,action_id:id+':start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:target}
  return {row,target,id,before,command}
}

for (const x of [.40,.60]) test('a width-one corridor at x='+x+' is an adaptive-only route, not a direct pulse', () => {
  const f=fixture({initial:new Vec3(x,0,.5),blockMap:corridor})
  const run=routeCommand(f)
  const {destination,...plain}=run.command
  assert.equal(f.steps.admit(f.sample(),run.before,plain),false)
  // Omit/alter the new marker in a replayed before witness: not the same grant.
  const altered={...run.before,footing:{...run.before.footing,walk:{...run.before.footing.walk}}}
  delete altered.footing.walk.route_only
  assert.equal(f.steps.admit(f.sample(),altered,run.command),false)
  assert.equal(f.steps.admit(f.sample(),run.before,run.command),true)
  assert.equal(f.steps.admit(f.sample(),run.before,run.command),false)
  assert.equal(f.pulse.start(run.command.control,DESTINATION_WALK_MS,1,true),true)
  assert.equal(f.pulse.steer(null),true)
  assert.equal(f.follow(run).status,'ARRIVED')
  const final=f.finish(run)
  assert.equal(final.status,'ARRIVED')
  assert.equal(final.next_walk,'CANDIDATE')
  assert.ok(f.trajectory.every(([px,,pz])=>px-.3>=0&&px+.3<=1&& Math.hypot(px-x,pz-.5)<=16))
  const next=f.project('fresh')
  assert.ok(next && next.source_seq>run.row.source_seq)
})

for (const x of [.5,.4]) test('the sole safe +1 exit at x='+x+' admits and executes without requiring flat travel', () => {
  const f=fixture({initial:new Vec3(x,0,.5),blockMap:soleRise})
  const r=f.begin('rise',true)
  assert.equal(r.row.walk.route_only,true)
  assert.equal(f.follow(r).status,'ARRIVED')
  assert.equal(f.finish(r).status,'ARRIVED')
  assert.equal(f.self.position.y,1)
  assert.equal(f.writes.filter(({k,v})=>k==='jump' && v).length,1)
  assert.ok(f.trajectory.every(([px,,pz])=>Math.hypot(px-x,pz-.5)<=16))
})

for (const [label,blockMap,columns] of [
  ['ceiling',p=>p.x===0&&p.z<0&&(p.y===2||p.y===3)?'stone':soleRise(p),undefined],
  ['unread next column',soleRise,p=>p.z>=0],
  ['water in sole lane',p=>p.x===0&&p.z<0&&p.y===0?'water':soleRise(p),undefined],
  ['floor beneath present pose missing',p=>p.x===0&&p.z===0&&p.y===-1?'air':soleRise(p),undefined]
]) test('no route-only grant for '+label, () => {
  const f=fixture({blockMap,columns})
  assert.equal(f.project(),null)
  assert.ok(f.writes.every(w=>!w.v))
})

test('a malformed entity registry cannot be bypassed by route-only admission', () => {
  const f=fixture({blockMap:soleRise})
  f.bot.entities[8]={id:99,name:'unusable',position:new Vec3(9,0,9)}
  assert.equal(f.project(),null)
  assert.ok(f.writes.every(w=>!w.v))
})

test('an old route-only first edge is superseded, never silently started after geometry changes', () => {
  let closed=false
  const f=fixture({blockMap:p=>closed&&p.x===0&&p.z<0&&p.y===2?'stone':soleRise(p)})
  const r=routeCommand(f)
  closed=true
  assert.equal(f.steps.admit(f.sample(),r.before,r.command),false)
  assert.equal(f.project(),null)
  closed=false
  assert.equal(f.steps.admit(f.sample(),r.before,r.command),false)
  const next=f.project('fresh')
  assert.ok(next?.walk.route_only && next.source_seq>r.row.source_seq)
  assert.ok(f.writes.every(w=>!w.v))
})

test('an admitted jump whose ceiling changes before the first owned physics tick never launches', () => {
  let closed=false
  const f=fixture({blockMap:p=>closed&&p.x===0&&p.z<0&&p.y===2?'stone':soleRise(p)})
  const r=f.begin('change',true)
  closed=true
  assert.equal(f.follow(r).status,'BLOCKED')
  assert.equal(f.finish(r).status,'BLOCKED')
  assert.equal(f.writes.filter(({k,v})=>k==='jump' && v).length,0)
  assert.equal(f.self.position.z,.5)
  assert.equal(f.project(),null)
})

test('one direct lane labelled with a pig can independently admit a bounded frontier route', () => {
  const f=fixture({pig:new Vec3(2.5,0,-9.5)})
  const origin=f.self.position.clone()
  const r=f.begin('free-direction',true)
  assert.deepEqual(r.row.walk.destination.subject,{entity_id:7,born_seq:1})
  assert.ok(!r.row.walk.route_only)
  const result=f.follow(r,i=>{
    // The ordinary direction is not a tracking commitment.
    if(i===5) f.foreign.position=f.foreign.position.offset(10,0,-3)
  })
  assert.equal(result.status,'ARRIVED')
  const final=f.finish(r)
  assert.equal(final.status,'ARRIVED')
  assert.ok(!('subject' in final))
  assert.ok(f.trajectory.every(([x,,z])=>Math.hypot(x-origin.x,z-origin.z)<=16+1e-9))
  const dx=f.self.position.x-origin.x,dz=f.self.position.z-origin.z
  assert.ok(dx*r.row.dx+dz*r.row.dz>=15.35)
})

test('a pig-specific route-only first leg cannot be borrowed for a frontier route', () => {
  const f=fixture({initial:new Vec3(.4,0,.5),pig:new Vec3(.5,0,-9.5),blockMap:corridor})
  const r=routeCommand(f,'only-target')
  assert.deepEqual(r.row.walk.destination.subject,{entity_id:7,born_seq:1})
  const other={...r.command,destination:['frontier',r.row.source_seq,16].join(':')}
  assert.equal(f.steps.admit(f.sample(),r.before,other),false)
  assert.ok(f.writes.every(w=>!w.v))
  // Rejecting a different use does not consume the original valid route.
  assert.equal(f.steps.admit(f.sample(),r.before,r.command),true)
})


test('a raised observed pig is a qualified tracked route, and arrives via the sole safe jump', () => {
  const f=fixture({pig:new Vec3(.5,1,-9.5),blockMap:soleRise})
  const r=f.begin('raised-pig')
  assert.equal(r.row.walk.route_only,true)
  assert.equal(r.row.walk.destination.y,1)
  assert.deepEqual(r.row.walk.destination.subject,{entity_id:7,born_seq:1})
  assert.equal(f.follow(r).status,'ARRIVED')
  const final=f.finish(r)
  assert.equal(final.status,'ARRIVED')
  assert.deepEqual(final.subject,{entity_id:7,born_seq:1,x:0,y:1,z:-10})
  assert.equal(f.self.position.y,1)
  assert.equal(f.writes.filter(({k,v})=>k==='jump' && v).length,1)
})

test('an observed pig one level below is reached by a checked descent without jumping', () => {
  const f=fixture({pig:new Vec3(.5,-1,-9.5),blockMap:p=>
    p.z<=-3 && p.y===-1 ? 'air' : p.z<=-3 && p.y===-2 ? 'grass_block' : corridor(p)})
  const r=f.begin('lower-pig')
  assert.equal(r.row.walk.destination.y,-1)
  assert.deepEqual(r.row.walk.destination.subject,{entity_id:7,born_seq:1})
  assert.equal(f.follow(r).status,'ARRIVED')
  assert.equal(f.finish(r).status,'ARRIVED')
  assert.equal(f.self.position.y,-1)
  assert.ok(f.trajectory.every(([,y])=>y>=-1))
  assert.ok(!f.writes.some(w=>w.k==='jump'&&w.v))
})

for (const dy of [2]) test('Native refuses an invented subject route for observed height '+dy, () => {
  const f=fixture({pig:new Vec3(.5,dy,-9.5)})
  const row=f.project()
  assert.ok(row)
  assert.equal(row.walk.destination,undefined)
  const id='unsupported-height'
  const before={id:id+':before',footing:f.project(id+':before')}
  const command={witness:before.id,action_id:id+':start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:row.walk.control,
    destination:key({seq:row.source_seq,x:0,y:dy,z:-10})}
  assert.equal(f.steps.admit(f.sample(),before,command),false)
  assert.ok(f.writes.every(w=>!w.v))
})

test('Native food approach arrives within passive pickup distance of actual item', () => {
  const f=fixture({food:new Vec3(.5,0,-8.5)})
  const r=f.begin('food-drop')
  assert.equal(r.row.walk.destination.kind,'item')
  assert.deepEqual(r.row.walk.destination.subject,{entity_id:7,born_seq:1})
  assert.equal(f.follow(r).status,'ARRIVED',JSON.stringify(f.trajectory.slice(-10)))
  assert.equal(f.finish(r).status,'ARRIVED')
  assert.ok(f.self.position.distanceTo(f.foreign.position)<=.8)
})

test('newly observed food drop is independent of unstarted pig route', () => {
  const f = fixture({pig:new Vec3(.5,0,-8.5)})
  const pig = f.project()
  assert.equal(pig.walk.destination.kind,'pig')
  f.spawnFood(new Vec3(8.5,0,.5))
  const drop = f.project()
  assert.equal(drop.walk.destination.kind,'pig')
  assert.ok(drop.walk.approaches.some(d=>d.kind==='item' && d.subject.entity_id===8))
  assert.ok(f.project().walk.approaches.some(d=>d.kind==='item' && d.subject.entity_id===8))
  assert.equal(f.writes.length,0)
})

test('a still-observed same pig may change cell before MOVE admission and safe Body route is recomputed', () => {
  const f=fixture({pig:new Vec3(.5,0,-9.5)})
  const row=f.project()
  assert.equal(row.walk.destination.subject.entity_id,7)
  f.foreign.position=new Vec3(4.5,0,-8.5)
  const before={id:'moved:before',footing:f.project('moved:before')}
  assert.ok(before.footing.source_seq>row.source_seq)
  assert.equal(before.footing.walk.destination.subject.entity_id,7)
  assert.notEqual(before.footing.walk.destination.route_key,row.walk.destination.route_key)
  assert.ok(before.footing.walk.frontiers.length)
  const target=key(before.footing.walk.destination)
  const cmd={witness:before.id,action_id:'moved:start',step_seq:before.footing.source_seq,
    pulse_ms:200,state:true,remaining:1,control:before.footing.walk.control,destination:target}
  assert.equal(f.steps.admit(f.sample(),before,{...cmd,step_seq:row.source_seq}),false)
  assert.equal(f.steps.admit(f.sample(),before,cmd),true)
  assert.equal(f.pulse.start(cmd.control,DESTINATION_WALK_MS,1,true),true)
  assert.equal(f.pulse.steer(null),true)
  const run={row:before.footing,target,id:'moved'}
  assert.equal(f.follow(run).status,'ARRIVED')
  assert.equal(f.finish(run).status,'ARRIVED')
  assert.ok(f.self.position.x>1)
})
test('a protected or recycled subject invalidates even a fresh observation before admission', () => {
  for(const mode of ['protected','reused']) {
    const f=fixture({pig:new Vec3(.5,0,-9.5)})
    const row=f.project()
    if(mode==='protected') f.foreign.tamed=true
    else f.bot.entities[7]={...f.foreign,uuid:'different',birth:{bornAt:2}}
    const before={id:'invalid:before',footing:f.project('invalid:before')}
    assert.ok(before.footing.source_seq>row.source_seq)
    assert.ok(before.footing.walk.frontiers.length)
    assert.ok(!before.footing.walk.approaches?.some(d=>d.subject.entity_id===7 && d.subject.born_seq===1))
    const cmd={witness:before.id,action_id:'invalid:start',step_seq:row.source_seq,
      pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:'subject:7:1'}
    assert.equal(f.steps.admit(f.sample(),before,cmd),false)
    assert.equal(f.steps.admit(f.sample(),before,{...cmd,step_seq:before.footing.source_seq}),false)
    assert.equal(f.writes.length,0)
  }
})

test('an adaptive subject grant never authorizes a stale direct lane when no destination is selected', () => {
  let wet=false
  const f=fixture({pig:new Vec3(.5,0,-9.5),blockMap:p=>
    wet && p.x===0 && p.y===0 && p.z===-1 ? 'water' : undefined})
  const row=f.project()
  assert.ok(row.walk.destination.subject)
  assert.notEqual(row.walk.route_only,true)
  wet=true
  const before={id:'direct:before',footing:f.project('direct:before')}
  assert.equal(f.steps.admit(f.sample(),before,{
    witness:before.id,action_id:'direct:start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:row.walk.control
  }),false)
  assert.equal(f.writes.length,0)
})

for(const height of [1,2,3]) test('bounded frontier safely descends '+height+' and settles within sixteen blocks', () => {
  const initial=new Vec3(.5,0,.5)
  const f=fixture({initial:initial.clone(),yaw:Math.PI,blockMap:p=>
    p.z<5 ? (p.y===-1?'grass_block':'air') : (p.y===-height-1?'dirt':'air')})
  const r=f.begin('down',true)
  assert.equal(f.follow(r).status,'ARRIVED')
  const final=f.finish(r)
  assert.equal(final.status,'ARRIVED')
  assert.equal(f.self.position.y,-height)
  assert.equal(final.next_walk,'CANDIDATE')
  assert.ok(f.trajectory.every(([x,y,z])=>y>=-height && Math.hypot(x-.5,z-.5)<=16+1e-9))
  assert.ok(!f.writes.some(w=>w.k==='jump'&&w.v))
})

test('bounded frontier leaves old d005 five-cell canopy instead of circling its rim', () => {
  const f=fixture({yaw:Math.PI,blockMap:p=>
    p.x>=0&&p.x<5&&p.z>=0&&p.z<5 ? (p.y===-1?'grass_block':'air') : (p.y===-2?'dirt':'air')})
  const r=f.begin('canopy',true)
  assert.equal(f.follow(r).status,'ARRIVED')
  assert.equal(f.finish(r).status,'ARRIVED')
  assert.equal(f.self.position.y,-1)
  assert.ok(f.self.position.z>15)
})

for(const bad of ['deep','water','unknown']) test('no descent into '+bad+' landing', () => {
  const f=fixture({yaw:Math.PI,columns:p=>bad!=='unknown'||p.z<5,
    blockMap:p=>p.z<5 ? (p.y===-1?'grass_block':'air') :
      bad==='deep' ? (p.y===-5?'dirt':'air') : bad==='water' ? (p.y===-1?'water':p.y===-2?'dirt':'air') : 'air'})
  const r=f.begin('refused',true)
  assert.notEqual(f.follow(r).status,'ARRIVED')
  assert.notEqual(f.finish(r).status,'ARRIVED')
  assert.equal(f.self.position.y,0)
  assert.ok(f.trajectory.every(([,y])=>y>=0))
})

for(const height of [2,3]) test('observed same pig safely descends '+height+' to actual lower body position', () => {
  const f=fixture({pig:new Vec3(.5,-height,-9.5),blockMap:p=>
    p.z>-3 ? (p.y===-1?'grass_block':'air') : (p.y===-height-1?'dirt':'air')})
  const r=f.begin('tracked-down')
  assert.equal(r.row.walk.destination.subject.entity_id,7)
  assert.equal(f.follow(r).status,'ARRIVED')
  const final=f.finish(r)
  assert.equal(final.status,'ARRIVED')
  assert.equal(final.subject.y,-height)
  assert.equal(f.self.position.y,-height)
})

test('observed pig floating two blocks under current flat floor receives no impossible arrival offer', () => {
  const f=fixture({pig:new Vec3(.5,-2,-9.5)})
  const r=f.project()
  assert.ok(r?.walk.frontiers.length)
  assert.ok(!r.walk.destination?.subject)
  assert.ok(!r.walk.approaches?.some(d=>d.subject.entity_id===7))
  assert.ok(f.sample().nearby_entities.some(e=>e.id===7))
  assert.equal(f.writes.length,0)
})

test('fixed chest location with safe descent remains a fixed destination not frontier', () => {
  const f=fixture({chest:new Vec3(0,-1,-10),blockMap:p=>
    p.z>-3 ? (p.y===-1?'grass_block':'air') : (p.y===-2?'dirt':'air')})
  const r=f.begin('fixed-down')
  assert.equal(f.follow(r).status,'ARRIVED')
  assert.equal(f.finish(r).status,'ARRIVED')
  assert.equal(f.self.position.y,-1)
})

for(const height of [1,2,3]) test('one-cell landing before deep cliff brakes and never overshoots: '+height, () => {
  const airTicks={1:4,2:6,3:8}[height]
  for(const stopAt of [null,...Array.from({length:airTicks},(_,i)=>i)]) {
    const f=fixture({yaw:Math.PI,blockMap:p=>
      p.z<5 ? (p.y===-1?'grass_block':'air') :
        p.z===5 ? (p.y===-height-1?'dirt':'air') : (p.y===-8?'dirt':'air')})
    const r=f.begin('narrow-drop',true)
    if(stopAt!==null) {
      for(let i=0;i<150 && f.self.position.y===0&&f.pulse.active();i++) f.tick()
      for(let i=0;i<stopAt;i++) f.tick()
      assert.ok(f.self.position.y<0 && f.self.position.y>-height)
      f.pulse.stop()  // STOP while genuinely airborne: no more input is sent.
    } else {
      assert.notEqual(f.follow(r).status,'ARRIVED')
    }
    assert.notEqual(f.finish(r).status,'ARRIVED')
    assert.equal(f.self.position.y,-height)
    assert.ok(f.trajectory.every(([,,z])=>z<5.7),JSON.stringify(f.trajectory.slice(-20)))
  }
})

for (const kind of ['pig','chest']) test('cumulative lower fixed or tracked destination is reached through three bounded edges: '+kind, () => {
  const f=fixture({[kind]:new Vec3(kind==='pig'?.5:0,-6,kind==='pig'?-13.5:-14),
    blockMap:p=>{
      const height=p.z>-3?0:p.z>-6?-2:p.z>-9?-4:-6
      return p.y===height-1?'grass_block':'air'
    }})
  const r=f.begin('multi-down')
  assert.equal(r.row.walk.destination.y,-6)
  assert.equal(f.follow(r).status,'ARRIVED')
  const final=f.finish(r)
  assert.equal(final.status,'ARRIVED')
  assert.equal(f.self.position.y,-6)
  if(kind==='pig') assert.equal(final.subject.entity_id,7)
})

test('deep lower observed target is not proof of a safe route into its cliff', () => {
  const f=fixture({pig:new Vec3(.5,-6,-9.5),
    blockMap:p=>p.z>-3 ? (p.y===-1?'grass_block':'air') : (p.y===-7?'dirt':'air')})
  const r=f.begin('no-deep-drop')
  assert.equal(r.row.walk.destination.y,-6)
  assert.notEqual(f.follow(r).status,'ARRIVED')
  assert.notEqual(f.finish(r).status,'ARRIVED')
  assert.equal(f.self.position.y,0)
})

test('all observed valid subjects are offered separately from the pinned ordinary route', () => {
  const f=fixture({pig:new Vec3(.5,0,-9.5)})
  f.bot.entities[8]={id:8,uuid:'horse',name:'horse',type:registry.entitiesByName.horse.type,entityType:registry.entitiesByName.horse.id,position:new Vec3(.5,0,-4.5),birth:{bornAt:2},width:1.3965,height:1.6}
  const row=f.project()
  assert.equal(row.walk.destination.subject.entity_id,8)
  assert.deepEqual(row.walk.approaches.map(d=>d.subject.entity_id),[8,7])
  const r=f.begin('select-pig',false,'subject:7:1')
  assert.equal(f.follow(r).status,'ARRIVED')
  const final=f.finish(r)
  assert.equal(final.status,'ARRIVED')
  assert.equal(final.target,'subject:7:1')
  assert.equal(final.subject.entity_id,7)
  assert.ok(f.self.position.distanceTo(f.foreign.position)<=3)
  const next=f.project('next-independent')
  assert.ok(next)
  assert.ok(!next.walk.approaches?.some(d=>d.subject.entity_id===7))
  if(next.walk.destination?.subject) assert.notEqual(next.walk.destination.subject.entity_id,7)
})
test('a close unrelated horse does not hide a distant observed pig',()=>{
  const f=fixture({pig:new Vec3(.5,0,-9.5)})
  f.bot.entities[8]={id:8,uuid:'horse',name:'horse',type:registry.entitiesByName.horse.type,entityType:registry.entitiesByName.horse.id,position:new Vec3(.5,0,-1.8),birth:{bornAt:2},width:1.3965,height:1.6}
  const row=f.project()
  assert.equal(row.walk.destination,undefined)
  assert.deepEqual(row.walk.approaches.map(d=>d.subject.entity_id),[7])
})
test('same-cell valid offers have distinct subject keys and rebind one moving subject',()=>{
  const f=fixture({pig:new Vec3(.5,0,-9.5)})
  f.bot.entities[8]={id:8,uuid:'cow',name:'cow',type:registry.entitiesByName.cow.type,entityType:registry.entitiesByName.cow.id,position:new Vec3(.7,0,-9.4),birth:{bornAt:1},width:.9,height:1.4}
  const row=f.project()
  assert.deepEqual(row.walk.approaches.map(d=>d.subject.entity_id).sort(),[7,8])
  f.bot.entities[8].position=new Vec3(4.5,0,-8.5)
  const r=f.begin('select-cow',false,'subject:8:1')
  assert.equal(f.follow(r).status,'ARRIVED')
  const final=f.finish(r)
  assert.equal(final.subject.entity_id,8)
  assert.ok(f.self.position.distanceTo(f.bot.entities[8].position)<=3)
})
test('new entity birth is independently offered without changing current lane anchor; old identity and unwitnessed token rejected',()=>{
  const f=fixture({pig:new Vec3(.5,0,-9.5)})
  const row=f.project()
  f.bot.entities[8]={id:8,uuid:'cow',name:'cow',type:registry.entitiesByName.cow.type,entityType:registry.entitiesByName.cow.id,position:new Vec3(.7,0,-8.4),birth:{bornAt:3},width:.9,height:1.4}
  const current=f.project('new')
  assert.equal(current.source_seq,row.source_seq)
  assert.ok(current.walk.approaches.some(d=>d.subject.entity_id===8&&d.seq>=3))
  const before={id:'select:before',footing:f.project('select:before')}
  const cmd={witness:before.id,action_id:'select:start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:'subject:9:1'}
  assert.equal(f.steps.admit(f.sample(),before,cmd),false)
  f.bot.entities[8]={...f.bot.entities[8],uuid:'reused',birth:{bornAt:5}}
  assert.equal(f.steps.admit(f.sample(),before,{...cmd,destination:'subject:8:3'}),false)
  assert.ok(f.writes.every(w=>!w.v))
})
test('classified entity geometry orders only the legacy lane; independent directional offers remain',()=>{
  for(const name of ['creeper','skeleton','slime']) {
    const f=fixture()
    f.bot.entities[9]={id:9,uuid:'enemy',name,type:name==='slime'?'mob':'hostile',
      position:new Vec3(.5,0,-2.2),width:.6,height:1.6}
    f.bot.entities[10]={id:10,uuid:'far',name:'creeper',type:'hostile',position:new Vec3(.5,0,12.5),width:.6,height:1.6}
    const r=f.project()
    assert.equal(r.walk.control,'back')
    assert.ok(r.walk.frontiers.some(d=>d.control==='back'))
    assert.equal(r.dz,1)
    const before={id:'retreat:before',footing:f.project('retreat:before')}
    const cmd={witness:before.id,action_id:'retreat:start',step_seq:r.source_seq,pulse_ms:200,state:true,remaining:1,control:r.walk.control}
    assert.ok(r.walk.frontiers.some(d=>d.control==='left' || d.control==='right'))
    assert.equal(f.steps.admit(f.sample(),before,cmd),true)
    assert.equal(f.pulse.start(cmd.control,200,1,false),true)
    for(let i=0;i<8;i++)f.tick()
    f.pulse.stop()
    assert.ok(f.self.position.z>.8)
  }
})
test('unknown species does not suppress objectively clear directions',()=>{
  const f=fixture()
  f.bot.entities[9]={id:9,uuid:'unknown',name:'unknown',type:'mob',position:new Vec3(.5,0,-2.2),width:.6,height:1.6}
  const row=f.project()
  assert.ok(row?.walk.frontiers.some(d=>d.control==='back'))
  assert.ok(row.walk.frontiers.some(d=>d.control==='left'||d.control==='right'))
})
test('diagonal tracking arrival is in the same actual three-block reach: 24 cases',()=>{
 for(const [x,z] of [[5,-5],[6,-7],[-5,-5],[3,-5],[5,-3],[8,-8]]) for(const [fx,fz] of [[.01,.01],[.99,.99],[.05,.95],[.95,.05]]) {
  const f=fixture({pig:new Vec3(x+fx,0,z+fz),yaw:Math.atan2(-x,-z)})
  const r=f.begin('diagonal',false)
  assert.equal(f.follow(r).status,'ARRIVED')
  const final=f.finish(r)
  assert.equal(final.status,'ARRIVED')
  assert.ok(f.self.position.distanceTo(f.foreign.position)<=3)
 }
})
test('launch centering and landing control agree on four boundary starts',()=>{
 for(const [x,z] of [[.4,.1],[.6,.1],[.1,.9],[.9,.9]]) {
  const f=fixture({initial:new Vec3(x,0,z),blockMap:p=>p.y===0&&p.z<=-5?'stone':undefined})
  const r=f.begin('aligned',true)
  assert.equal(f.follow(r).status,'ARRIVED')
  assert.equal(f.finish(r).status,'ARRIVED')
 }
})
test('exact relative narrow valley reproduction stops on genuine unknown terrain, not landing overrun',()=>{
 const rows=['S...... S...... SSS.... SCCSSSS SCCSSSS','SSC.... SS..... SS..... SCS..SS SSCSSSS','SSS.... S...... S...... SSS..SS SSSSSSS','SSS..SS S...... S...... SSS.... SSSSSSS','SSSSSSS SSS.... SS..... S...... SSS..SS','SSSSSSS SSSSSSS S...... S...... S......','SSSSSSS SSSSSSS SSS..SS S...... SS.....','SSSSSSS SSSSSSS SSSSSSS SS..... SS.....'].map(r=>r.split(' '))
 const known=p=>p.x>=-2&&p.x<=2&&p.z>=-1&&p.z<=6&&p.y>=-2&&p.y<=4
 const blockMap=p=>({'.':'air',S:'stone',C:'coal_ore'}[rows[p.z+1]?.[p.x+2]?.[p.y+2]]??'air')
 const f=fixture({yaw:Math.PI,columns:known,blockMap})
 const r=f.begin('narrow',true)
 assert.deepEqual(f.follow(r),{target:r.target,status:'UNKNOWN',cause:'TERRAIN_UNKNOWN'})
 assert.deepEqual(f.finish(r),{target:r.target,status:'UNKNOWN',cause:'TERRAIN_UNKNOWN',next_walk:'CANDIDATE'})
 assert.ok(f.trajectory.some(([,y])=>y===-1))
 assert.ok(f.self.position.z>6)
})

test('hostile observation does not erase pinned food or mob candidate or independent directions',()=>{
 for(const food of [false,true]){
  const f=fixture(food?{food:new Vec3(.5,0,-8.5)}:{pig:new Vec3(.5,0,-9.5)})
  const first=f.project()
  assert.equal(first.walk.control,'forward')
  assert.equal(first.walk.destination.kind,food?'item':'pig')
  f.bot.entities[9]={id:9,uuid:'enemy',name:'creeper',type:'hostile',position:new Vec3(.5,0,-2.2),width:.6,height:1.6}
  const changed=f.project('threat')
  assert.equal(changed.walk.control,first.walk.control)
  assert.equal(changed.walk.destination.kind,first.walk.destination.kind)
  assert.ok(changed.walk.frontiers.some(d=>d.control==='back'))
  delete f.bot.entities[9]
  // Ordinary grant is reevaluated after the danger leaves; no teleport, old
  // movement is not reissued. All still-observed subjects remain offered.
  const fresh=f.project('clear')
  assert.ok(fresh.walk.approaches?.some(d=>d.kind===(food?'item':'pig')))
 }
})
test('opposite classified entities do not veto physically clear independent directions',()=>{
 const f=fixture()
 f.bot.entities[9]={id:9,uuid:'near',name:'creeper',type:'hostile',position:new Vec3(.5,0,-1.5),width:.6,height:1.6}
 f.bot.entities[10]={id:10,uuid:'other',name:'skeleton',type:'hostile',position:new Vec3(.5,0,4.5),width:.6,height:1.6}
 const r=f.project()
 assert.ok(r.walk.frontiers.some(d=>d.control==='left'))
 assert.ok(r.walk.frontiers.some(d=>d.control==='right'))
})


test('a consumed direct step retains the physical witness but never stale unrelated approach offers',()=>{
 const f=fixture({pig:new Vec3(.5,0,-8.5)})
 const first=f.project()
 const before={id:'short:before',footing:f.project('short:before')}
 assert.equal(before.footing.walk.approaches[0].z,-9)
 const command={witness:before.id,action_id:'short:start',step_seq:first.source_seq,
  pulse_ms:200,state:true,remaining:1,control:first.walk.control}
 assert.equal(f.steps.admit(f.sample(),before,command),true)
 assert.equal(f.pulse.start(command.control,200,1,false),true)
 f.tick()
 f.foreign.position=f.foreign.position.offset(0,0,-1.25)
 const active=f.project()
 assert.ok(active)
 assert.equal(active.issued,true)
 assert.equal(active.source_seq,before.footing.source_seq)
 assert.equal(active.walk.control,before.footing.walk.control)
 assert.equal(active.walk.approaches,undefined)
 assert.equal(Math.floor(f.sample().nearby_entities.find(e=>e.id===7).position.z),-10)
 f.pulse.stop()
 f.steps.noteStop({action_id:'short:stop',witness:'short:before'})
 for(let i=0;i<30;i++) f.tick()
 f.project('short:next',first.source_seq)
 const fresh=f.project('fresh')
 assert.ok(fresh?.walk.approaches?.some(d=>d.subject.entity_id===7&&d.z===-10))
})

test('proven unissued rejected subject retires only its exact ordinary source without control writes',()=>{
 const f=fixture({pig:new Vec3(.5,0,-9.5)})
 f.bot.entities[8]={id:8,uuid:'horse',name:'horse',type:registry.entitiesByName.horse.type,entityType:registry.entitiesByName.horse.id,position:new Vec3(.5,0,-4.5),birth:{bornAt:2},width:1.3965,height:1.6}
 const row=f.project()
 const before={id:'retire:before',footing:f.project('retire:before')}
 const cmd={witness:before.id,action_id:'retire:start',step_seq:row.source_seq,pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:'subject:7:1'}
 delete f.bot.entities[7] // old principal horse is still valid/pinned
 assert.equal(f.steps.admit(f.sample(),before,cmd),false)
 assert.equal(f.steps.retireUnissued(before,{...cmd,step_seq:row.source_seq+1}),false)
 assert.equal(f.steps.retireUnissued(before,cmd),true)
 const fresh=f.project('fresh')
 assert.ok(fresh.source_seq>row.source_seq)
 assert.ok(fresh.walk.approaches?.some(d=>d.subject.entity_id===8))
 assert.ok(!fresh.walk.approaches?.some(d=>d.subject.entity_id===7))
 assert.ok(f.writes.every(w=>!w.v))
})
test('already-admitted active destination cannot be retired as definitely unissued',()=>{
 const f=fixture()
 const r=f.begin('active-retire',true)
 assert.equal(f.steps.retireUnissued({id:r.id+':before',footing:r.row},{witness:r.id+':before',action_id:r.id+':start',step_seq:r.row.source_seq}),false)
 assert.equal(f.follow(r).status,'ARRIVED')
 assert.equal(f.finish(r).status,'ARRIVED')
})


test('bounded remembered home is an ordinary independently selectable route by day and night',()=>{
  let anchor={x:0,y:0,z:-6}
  const f=fixture({home:()=>anchor})
  assert.ok(f.project().walk.fixed_destinations.some(d=>d.kind==='home'))
  f.bot.time.timeOfDay=11500
  const r=f.begin('home',false,'home')
  assert.ok(r.row.walk.fixed_destinations.some(d=>d.kind==='home'))
  assert.equal(f.follow(r).status,'ARRIVED')
  assert.equal(f.finish(r).status,'ARRIVED')
  assert.deepEqual(xyz(f.self.position.floored()),[0,0,-6])
  assert.ok(!f.project()?.walk.fixed_destinations?.some(d=>d.kind==='home'))
  anchor=null
})
test('revoked remembered home cannot admit a stale movement witness',()=>{
  let anchor={x:0,y:0,z:-6}
  const f=fixture({home:()=>anchor})
  f.bot.time.timeOfDay=11500
  const before={id:'home:before',footing:f.project('home:before')}
  const d=before.footing.walk.fixed_destinations.find(d=>d.kind==='home')
  assert.equal(d.kind,'home')
  anchor=null
  const command={witness:before.id,action_id:'home:start',step_seq:before.footing.source_seq,
    pulse_ms:200,state:true,remaining:1,control:before.footing.walk.control,destination:key(d)}
  assert.equal(f.steps.admit(f.sample(),before,command),false)
  assert.equal(f.pulse.active(),false)
  assert.equal(f.steps.admissionFailure(),'FIXED_NO_CURRENT_MATCH')
})

test('food and material approach remain independent of the qualified evening home',()=>{
  const home=()=>({x:0,y:0,z:-6})
  for (const foodItem of ['birch_log','porkchop']) {
    const f=fixture({food:new Vec3(.5,0,5.5),foodItem,home})
    f.bot.time.timeOfDay=11500
    const row=f.project()
    assert.ok(row.walk.fixed_destinations.some(d=>d.kind==='home'))
    assert.ok(row.walk.approaches.some(d=>d.kind==='item' && d.subject.entity_id===7))
    const again=f.project()
    assert.ok(again.walk.fixed_destinations.some(d=>d.kind==='home'))
    assert.ok(again.walk.approaches.some(d=>d.kind==='item'))
  }
})


test('a tracked edible drop can still be selected while home is a fixed alternative',()=>{
  const f=fixture({food:new Vec3(.5,0,5.5),home:()=>({x:0,y:0,z:-6})})
  f.bot.time.timeOfDay=11500
  const run=f.begin('food-at-dusk',false,'subject:7:1')
  assert.ok(run.row.walk.fixed_destinations.some(d=>d.kind==='home'))
  assert.equal(f.follow(run).status,'ARRIVED')
  f.finish(run)
})


test('home loss during movement stops and settles the same admitted drive',()=>{
  let anchor={x:0,y:0,z:-6}
  const f=fixture({home:()=>anchor})
  f.bot.time.timeOfDay=11500
  const run=f.begin('lost-home',false,'home')
  const stopped=f.follow(run,i=>{if(i===3) anchor=null})
  assert.equal(stopped.status,'TARGET_LOST')
  assert.equal(f.finish(run).status,'TARGET_LOST')
})

test('home loss between physical arrival and linked read does not certify home',()=>{
  let anchor={x:0,y:0,z:-6}
  const f=fixture({home:()=>anchor})
  f.bot.time.timeOfDay=11500
  const run=f.begin('late-home-loss',false,'home')
  assert.equal(f.follow(run).status,'ARRIVED')
  anchor=null
  const terminal=f.finish(run)
  assert.equal(terminal.status,'UNKNOWN')
  assert.equal(terminal.cause,'TARGET_LOST')
})


test('a newly obstructed local home route does not certify arrival',()=>{
  let blocked=false
  const f=fixture({home:()=>({x:0,y:0,z:-6}),blockMap:p=>
    blocked && p.z===-2 && (p.y===0 || p.y===1) && Math.abs(p.x)<=16 ? 'stone':undefined})
  f.bot.time.timeOfDay=11500
  const run=f.begin('blocked-home',false,'home')
  const stop=f.follow(run,i=>{if(i===1) blocked=true})
  assert.notEqual(stop.status,'ARRIVED')
  assert.notEqual(f.finish(run).status,'ARRIVED')
  assert.ok(f.self.position.z>-2)
})

test('independent directional frontier admits chosen nonprimary and reports same target through STOP', () => {
  const f=fixture()
  const row=f.project()
  assert.equal(row.walk.frontiers.length,4)
  assert.equal(new Set(row.walk.frontiers.map(d=>d.control)).size,4)
  const direction=row.walk.frontiers.find(d=>d.control==='right')
  assert.notEqual(direction.control,row.walk.control)
  assert.equal(Math.hypot(direction.dx,direction.dz),1)
  const id='directional',target=`frontier:${row.source_seq}:${direction.control}:16`
  const before={id:id+':before',footing:f.project(id+':before')}
  const command={witness:before.id,action_id:id+':start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:direction.control,destination:target}
  assert.equal(f.steps.admit(f.sample(),before,{...command,control:'left'}),false)
  assert.equal(f.steps.admit(f.sample(),{...before,footing:{...before.footing,walk:{...before.footing.walk,frontiers:[]}}},command),false)
  assert.equal(f.steps.admit(f.sample(),before,command),true)
  assert.equal(f.steps.admit(f.sample(),before,command),false)
  assert.equal(f.pulse.start(command.control,DESTINATION_WALK_MS,1,true),true)
  assert.equal(f.pulse.steer(null),true)
  assert.equal(f.follow({id,target,row}).status,'ARRIVED')
  assert.equal(f.finish({id,target,row}).target,target)
  assert.ok(f.self.position.x>15)
  assert.ok(f.project()?.walk.frontiers?.length)
})

for (const [name,type,distance] of [
  ['skeleton','hostile',15],['creeper','hostile',10],['zombie','hostile',2.7],
  ['unknown','mob',2.7]
]) test(`selected clear independent frontier remains executable beside ${name} at ${distance}`,()=>{
  const f=fixture()
  f.bot.entities[9]={id:9,uuid:'observed',name,type,
    position:f.self.position.offset(0,0,-distance),width:.6,height:1.6}
  const row=f.project()
  assert.ok(row?.walk.frontiers.some(d=>d.control==='right'))
  const id='observed-independent',target=`frontier:${row.source_seq}:right:16`
  const before={id:id+':before',footing:f.project(id+':before')}
  const command={witness:before.id,action_id:id+':start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:'right',destination:target}
  assert.equal(f.steps.admit(f.sample(),before,command),true)
  assert.equal(f.pulse.start(command.control,DESTINATION_WALK_MS,1,true),true)
  assert.equal(f.pulse.steer(null),true)
  assert.equal(f.follow({id,target,row}).status,'ARRIVED')
  assert.equal(f.finish({id,target,row}).status,'ARRIVED')
  assert.ok(f.self.position.x>15)
})

test('no independent directional offer without any qualified local route', () => {
  const f=fixture({blockMap:p=>p.y===0&&(p.x!==0||p.z!==0)?'stone':
    p.y===1&&(p.x!==0||p.z!==0)?'stone':undefined})
  assert.equal(f.project(),null)
})

test('independent alternate cannot start if its freshly checked direction disappears', () => {
  let sealed=false
  const f=fixture({blockMap:p=>sealed && p.x>0 && (p.y===0||p.y===1||p.y===2)?'stone':undefined})
  const row=f.project()
  assert.ok(row.walk.frontiers.some(d=>d.control==='right'))
  const before={id:'fresh:before',footing:f.project('fresh:before')}
  sealed=true
  const command={witness:before.id,action_id:'fresh:start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:'right',destination:`frontier:${row.source_seq}:right:16`}
  assert.equal(f.steps.admit(f.sample(),before,command),false)
  assert.ok(f.writes.every(w=>!w.v))
})

test('independent frontier before witness cannot survive an unannounced yaw change', () => {
  const f=fixture(),row=f.project()
  const before={id:'yaw-changed:before',footing:f.project('yaw-changed:before')}
  const command={witness:before.id,action_id:'yaw-changed:start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:'right',destination:`frontier:${row.source_seq}:right:16`}
  f.self.yaw+=Math.PI/2 // No simulated packet invalidation: independent stance must reject.
  assert.equal(f.steps.admit(f.sample(),before,command),false)
  assert.ok(f.writes.every(w=>!w.v))
})

test('admitted nonprimary frontier protects selected initial envelope before its first physics tick', () => {
  const f=fixture(),row=f.project()
  const id='alt-envelope',target=`frontier:${row.source_seq}:right:16`
  const before={id:id+':before',footing:f.project(id+':before')}
  const command={witness:before.id,action_id:id+':start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:'right',destination:target}
  assert.equal(f.steps.admit(f.sample(),before,command),true)
  assert.equal(f.pulse.start(command.control,DESTINATION_WALK_MS,1,true),true)
  assert.equal(f.pulse.steer(null),true)
  f.bot.emit('blockUpdate',null,{position:new Vec3(1,0,0)})
  assert.equal(f.pulse.active(),false)
  assert.equal(f.follow({id,target,row}).status,'INTERRUPTED')
  const final=f.finish({id,target,row})
  assert.equal(final.status,'INTERRUPTED')
  assert.equal(final.target,target)
})


test('eight exact fresh body admissions reset only controller state without adding listeners',()=>{
  const f=fixture(),count=f.bot.eventNames().map(k=>[k,f.bot.listenerCount(k)])
  for(let i=0;i<8;i++){
    const row=f.project();assert.equal(row.walk.frontiers.length,4)
    f.bot.emit('death');f.steps.close();f.bot.emit('respawn');f.steps.close()
    assert.equal(f.project(),null) // no automatic reopen on lifecycle marker
    const fresh=f.freshActor();assert.equal(f.steps.rearm(fresh),true)
    assert.equal(f.steps.rearm(fresh),false) // already live
    assert.deepEqual(f.bot.eventNames().map(k=>[k,f.bot.listenerCount(k)]),count)
  }
  assert.equal(f.project().walk.frontiers.length,4)
})

for(const release of [false,true])test('adaptive STOP drift terminal '+(release?'UNKNOWN with fresh independent grant':'unproven retains HOLD'),()=>{
 const f=fixture(),run=f.begin('drift',true)
 f.pulse.stop()
 f.steps.noteStop({action_id:run.id+':stop',witness:run.id+':before'})
 f.self.velocity=new Vec3(.1,-.0784,0)
 assert.equal(f.project(run.id+':next',run.row.source_seq,run.target,release),null)
 const status=f.steps.destinationStatus()
 if(release){assert.equal(status.status,'UNKNOWN');assert.equal(status.target,run.target)}
 else assert.equal(status,null)
 f.self.velocity=new Vec3(0,-.0784,0)
 const next=f.project()
 if(release)assert.ok(next?.walk.frontiers.length)
 else assert.equal(next,null)
})

test('revoked short observed MOVE retires exact stopped grant only with independent release',()=>{
 const f=fixture(),row=f.project(),id='short-revoke'
 const before={id:id+':before',footing:f.project(id+':before')}
 const command={witness:before.id,action_id:id+':start',step_seq:row.source_seq,
  pulse_ms:200,state:true,remaining:1,control:row.walk.control}
 assert.equal(f.steps.admit(f.sample(),before,command),true)
 assert.equal(f.pulse.start(command.control,200,1,false),true)
 f.bot.emit('forcedMove');assert.equal(f.pulse.active(),false)
 f.steps.noteStop({action_id:id+':stop',witness:id+':before'})
 assert.equal(f.project('other:next',row.source_seq,undefined,true),null)
 assert.equal(f.project(id+':next',row.source_seq,undefined,false),null)
 assert.equal(f.project(id+':next',row.source_seq,undefined,true),null)
 assert.ok(f.project()?.walk.frontiers.length)
})

test('independent fixed home admits after unrelated primary pig disappears, without substituting target', () => {
  const f=fixture({pig:new Vec3(.5,0,-8.5),home:()=>({x:0,y:0,z:6})})
  const row=f.project()
  assert.equal(row.walk.destination.kind,'pig')
  const target=key(row.walk.fixed_destinations.find(d=>d.kind==='home'))
  const id='fixed-independent',before={id:id+':before',footing:f.project(id+':before')}
  delete f.bot.entities[7]
  const command={witness:before.id,action_id:id+':start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:target}
  assert.equal(f.steps.admit(f.sample(),before,command),true)
  assert.equal(f.steps.admit(f.sample(),before,command),false)
  assert.equal(f.pulse.start(command.control,DESTINATION_WALK_MS,1,true),true)
  assert.equal(f.pulse.steer(null),true)
  const run={row,target,id}
  assert.equal(f.follow(run).status,'ARRIVED')
  assert.equal(f.finish(run).status,'ARRIVED')
  assert.deepEqual(xyz(f.self.position.floored()),[0,0,6])
})

test('independent fixed admission still refuses lost target, changed pose, actor, or unoffered coordinate', () => {
  for(const change of ['home','pose','actor','coordinate','witness']) {
    let anchor={x:0,y:0,z:6}
    const f=fixture({pig:new Vec3(.5,0,-8.5),home:()=>anchor})
    const row=f.project(),target=key(row.walk.fixed_destinations.find(d=>d.kind==='home'))
    const id='fixed-negative',before={id:id+':before',footing:f.project(id+':before')}
    delete f.bot.entities[7]
    const command={witness:before.id,action_id:id+':start',step_seq:row.source_seq,
      pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:target}
    if(change==='home') anchor={...anchor,x:1}
    if(change==='pose') f.self.position=f.self.position.offset(.1,0,0)
    if(change==='actor') f.freshActor()
    if(change==='coordinate') command.destination=key({seq:row.source_seq,x:1,y:0,z:6})
    if(change==='witness') before.footing={...before.footing,walk:{...before.footing.walk,fixed_destinations:[]}}
    assert.equal(f.steps.admit(f.sample(),before,command),false,change)
    assert.equal(f.pulse.active(),false)
    assert.equal(f.writes.length,0)
  }
})

test('generic registry-backed mooshroom tracking without food motive, rejecting mismatched registry identity',()=>{
  const f=fixture({pig:new Vec3(.5,0,-8)})
  const e=f.bot.entities[7]
  e.name='mooshroom'; e.entityType=registry.entitiesByName.mooshroom.id
  e.type=registry.entitiesByName.mooshroom.type
  const row=f.project()
  assert.ok(row.walk.approaches.some(d=>d.kind==='mooshroom'&&d.subject.entity_id===7))
  e.entityType=registry.entitiesByName.pig.id
  const changed=f.project()
  assert.ok(!changed?.walk.approaches?.some(d=>d.kind==='mooshroom'))
})

test('grounded narrow-lip body has a fresh inward-safe route without granting the cliff', () => {
  for (const x of [.7,.75,.8,.85,.9]) {
    const f=fixture({initial:new Vec3(x,0,.5),blockMap:p=>
      p.y===-1?(p.x===0?'grass_block':'air'):'air'})
    const row=f.project()
    assert.ok(row)
    assert.deepEqual(row.walk.frontiers.map(d=>d.control),['forward','back'])
    const run=f.begin('narrow-lip'+x,true)
    assert.equal(f.follow(run).status,'ARRIVED')
    assert.deepEqual(f.finish(run),{target:run.target,status:'ARRIVED',next_walk:'CANDIDATE'})
    assert.ok(f.trajectory.every(([x,y])=>x>=0&&x<=1&&y===0))
    assert.ok(Math.abs(f.self.position.x-.5)<.07)
  }
})

test('initial lip is not a grant when neighboring cells are unobserved or dangerous', () => {
  for (const kind of ['unloaded','water','lava','cactus']) {
    const f=fixture({initial:new Vec3(.85,0,.5),columns:p=>kind!=='unloaded'||p.x===0,
      blockMap:p=>p.x===0&&p.y===-1?'grass_block':
        p.x!==0&&p.y===-1&&kind!=='unloaded'?kind:'air'})
    assert.equal(f.project(),null,kind)
    assert.ok(f.writes.every(({v})=>!v))
  }
})

test('unsupported center never qualifies a route merely because the footprint overlaps solid ground', () => {
  const f=fixture({initial:new Vec3(1.10,0,.5),blockMap:p=>
    p.y===-1?(p.x===0?'grass_block':'air'):'air'})
  assert.equal(f.project(),null)
  assert.ok(f.writes.every(({v})=>!v))
})

// Matched local geometry based on anonymous aggregate coordinates from a
// real trace. The spatial sample below y=-2 was absent there; the three
// completions here are explicitly synthetic and mutually independent.
test('two tall walls and two open edges: three-step verified landing versus deep or unread floor', () => {
  const options=(floor, unread=false)=>({
    initial:new Vec3(.50385185768,0,.47394321122),
    columns:p=>!unread||p.x>=0&&p.z<=0||p.y>=-2,
    blockMap:p=>{
      if(p.x>0||p.z<0) return p.y<=2&&p.y>=-6?'stone':'air'
      if(p.x===0&&p.z===0) return p.y<=-1&&p.y>=-6?'grass_block':'air'
      return p.y===floor?'dirt':'air'
    }
  })
  for(const direction of ['left','back']) {
    const f=fixture(options(-4)),row=f.project()
    assert.ok(row)
    assert.deepEqual(row.walk.frontiers.map(r=>r.control),['left','back'])
    const id='matched-landing-'+direction,target='frontier:'+row.source_seq+':'+direction+':16'
    const before={id:id+':before',footing:f.project(id+':before')}
    const command={witness:before.id,action_id:id+':start',step_seq:row.source_seq,
      pulse_ms:200,state:true,remaining:1,control:direction,destination:target}
    assert.equal(f.steps.admit(f.sample(),before,command),true)
    assert.equal(f.pulse.start(direction,DESTINATION_WALK_MS,1,true),true)
    assert.equal(f.pulse.steer(null),true)
    const run={id,target,row}
    assert.equal(f.follow(run).status,'ARRIVED')
    assert.deepEqual(f.finish(run),{target,status:'ARRIVED',next_walk:'CANDIDATE'})
    assert.equal(f.self.position.y,-3)
    assert.ok(f.trajectory.every(([,y])=>y>=-3))
  }
  for(const [floor,unread] of [[-6,false],[-4,true]]) {
    const f=fixture(options(floor,unread))
    for(let i=0;i<20;i++) {
      const row=f.project()
      if(unread) assert.equal(row,null)
      else {
        assert.deepEqual(row.walk.frontiers,[])
        assert.equal(row.walk.route_only,true)
        assert.equal(row.walk.destination.drop_height,5)
        assert.ok(row.walk.fixed_destinations.every(d=>d.kind==='descent'))
      }
    }
    assert.ok(f.writes.every(({v})=>!v))
  }
})

function aquaticFixture(options={}) {
  const f=fixture(options)
  f.self.height=1.8
  f.self.isInWater=true
  f.self.onGround=false
  f.self.velocity=new Vec3(0,0,0)
  return f
}

for(const [name,shore,yaw] of [['2m',-1,0],['9m',-8,0],['wide',-100,0],['diagonal',-8,.47]])
  test('ordinary aquatic frontier reaches verified shore or horizontal horizon: '+name,()=>{
    const f=aquaticFixture({yaw,blockMap:p=>p.y<0?'grass_block':p.y===0&&p.z>=shore?'water':'air'})
    const row=f.project()
    assert.ok(row?.walk.route_only&&row.walk.frontiers.length===4)
    const id='aquatic'+name,target='frontier:'+row.source_seq+':forward:16'
    const before={id:id+':before',footing:f.project(id+':before')}
    const command={witness:before.id,action_id:id+':start',step_seq:row.source_seq,pulse_ms:200,
      state:true,remaining:1,control:'forward',destination:target}
    assert.equal(f.steps.admit(f.sample(),before,command),true)
    assert.equal(f.pulse.start(command.control,DESTINATION_WALK_MS,1,true),true)
    assert.equal(f.pulse.steer(null),true)
    const run={id,target,row}
    assert.equal(f.follow(run).status,'ARRIVED')
    assert.deepEqual(f.finish(run),{target,status:'ARRIVED',next_walk:'CANDIDATE'})
    assert.equal(f.self.isInWater,name==='wide')
    assert.ok(f.trajectory.every(([x,y,z])=>Math.hypot(x-.5,z-.5)<=16&&y>=0))
  })

test('a surface bob inside the same qualified cell renews the exact unissued frontier, not a land step',()=>{
  const f=aquaticFixture({initial:new Vec3(.5,.1,.5),blockMap:p=>p.y<0?'grass_block':p.y===0?'water':'air'})
  const row=f.project()
  assert.ok(row?.walk.route_only)
  f.self.position=f.self.position.offset(0,.12,0)
  const target='frontier:'+row.source_seq+':forward:16',id='bob'
  const before={id:id+':before',footing:f.project(id+':before')}
  assert.equal(before.footing.source_seq,row.source_seq)
  f.self.position=f.self.position.offset(0,.08,0)
  const command={witness:before.id,action_id:id+':start',step_seq:row.source_seq,pulse_ms:200,
    state:true,remaining:1,control:'forward',destination:target}
  assert.equal(f.steps.admit(f.sample(),before,command),true)
  assert.ok(f.writes.every(({v})=>!v))  // admission alone is not control writing
})

test('aquatic frontier never treats unloaded, liquid hazard or flowing water as an ordinary corridor',()=>{
  for(const kind of ['unread','lava','flow']) {
    const f=aquaticFixture({columns:p=>kind!=='unread'||p.x===0&&p.z===0,
      blockMap:p=>p.y<0?'grass_block':p.y===0?(p.x===0&&p.z===0?'water':kind==='lava'?'lava':'water'):'air'})
    if(kind==='flow'){
      const old=f.bot.blockAt.bind(f.bot)
      f.bot.blockAt=p=>{
        const b=old(p)
        if(p.y===0&&(p.x!==0||p.z!==0)){
          const q=Block.fromStateId(registry.blocksByName.water.minStateId+1,0);q.position=p.floored();return q
        }
        return b
      }
    }
    assert.equal(f.project(),null,kind)
    assert.ok(f.writes.every(({v})=>!v))
  }
})

test('water bob does not extend the original vertical grant indefinitely',()=>{
  const f=aquaticFixture({initial:new Vec3(.5,.1,.5),blockMap:p=>p.y<0?'grass_block':p.y===0?'water':'air'})
  const row=f.project()
  f.self.position=f.self.position.offset(0,.2,0)
  assert.equal(f.project().source_seq,row.source_seq)
  f.self.position=f.self.position.offset(0,.2,0)
  const newRow=f.project()
  assert.ok(newRow && newRow.source_seq>row.source_seq)
  assert.ok(f.writes.every(({v})=>!v))
})

test('mid-swim unloaded corridor stops the same owned MOVE and clears input',()=>{
  let unread=false
  const f=aquaticFixture({columns:p=>!unread||p.z>=-3,
    blockMap:p=>p.y<0?'grass_block':p.y===0?'water':'air'})
  const r=f.begin('swim-unloaded',true)
  const watch=f.follow(r,i=>{if(i===10)unread=true})
  assert.equal(watch.status,'UNKNOWN')
  assert.equal(watch.cause,'TERRAIN_UNKNOWN')
  const final=f.finish(r)
  assert.equal(final.status,'UNKNOWN')
  assert.ok(f.trajectory.every(([,,z])=>z>=-3))
})

test('deep-water post-STOP sinking is not arrival; released proof retires old route UNKNOWN',()=>{
  const f=aquaticFixture({initial:new Vec3(.5,2,.5),
    blockMap:p=>p.y<0?'grass_block':p.y<3?'water':'air'})
  const r=f.begin('deep-water-stop',true)
  assert.equal(f.follow(r).status,'ARRIVED') // motion horizon, not final pose
  f.pulse.stop()
  f.steps.noteStop({action_id:r.id+':stop',witness:r.id+':before'})
  for(let i=0;i<30;i++)f.tick()
  assert.ok(f.self.position.y<1)
  assert.equal(f.project(r.id+':next',r.row.source_seq,r.target,true),null)
  assert.equal(f.steps.destinationStatus().status,'UNKNOWN')
  assert.equal(f.project('fresh'),null) // submerged; ordinary surface grant not created
})

test('raised dry bank is not silently admitted as flat water or land',()=>{
  const f=aquaticFixture({blockMap:p=>p.y<0?'grass_block':p.y===0?p.z>=-1?'water':'grass_block':'air'})
  const r=f.begin('raised-bank',true)
  assert.notEqual(f.follow(r).status,'ARRIVED')
  assert.notEqual(f.finish(r).status,'ARRIVED')
  assert.ok(f.self.position.y<1)
})

test('explicit six-block descent, known adjacent solid landing, actual pinned CPU physics',()=>{
 const f=fixture({blockMap:p=>p.z>=0?(p.y===-1?'grass_block':'air'):(p.y===-7?'dirt':'air')})
 const row=f.project(),d=row.walk.fixed_destinations.find(d=>d.kind==='descent')
 assert.equal(d.drop_height,6)
 const r=f.begin('intentional-drop',false,key(d))
 assert.equal(f.follow(r).status,'ARRIVED',JSON.stringify(f.trajectory.slice(-16)))
 assert.equal(f.finish(r).status,'ARRIVED')
 assert.equal(f.self.position.y,-6)
})
test('unread landing never offers intentional descent or permits speculative write',()=>{
 const f=fixture({columns:p=>!(p.z<0&&p.y<=-7),blockMap:p=>p.z>=0?(p.y===-1?'grass_block':'air'):(p.y===-7?'dirt':'air')})
 const row=f.project()
 assert.ok(!row.walk.fixed_destinations?.some(d=>d.kind==='descent'))
})
test('a known cliff without alternative walking route offers only explicit descent; bare ordinary frontier is rejected',()=>{
 const f=fixture({blockMap:p=>p.x===0&&p.z===0?(p.y===-1?'grass_block':'air'):(p.y===-7?'dirt':'air')})
 const row=f.project()
 assert.equal(row.walk.route_only,true)
 assert.equal(row.walk.destination.kind,'descent')
 assert.deepEqual(row.walk.frontiers,[])
 const before={id:'bare:before',footing:f.project('bare:before')}
 const command={witness:before.id,action_id:'bare:start',step_seq:row.source_seq,pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:['frontier',row.source_seq,16].join(':')}
 assert.equal(f.steps.admit(f.sample(),before,command),false)
 assert.ok(!f.writes.some(x=>x.v))
})

test('selected descent is refused if witnessed landing becomes unread or obstructed',()=>{
 for(const change of ['unread','obstructed','scope']) {
   let changed=false
   const f=fixture({
     columns:p=>!(changed && change==='unread' && p.z<0 && p.y===-7),
     blockMap:p=>p.z>=0?(p.y===-1?'grass_block':'air'):
       (p.y===-7||changed&&change==='obstructed'&&p.y===-6?'dirt':'air')
   })
   const row=f.project(),d=row.walk.fixed_destinations.find(d=>d.kind==='descent')
   const before={id:'stale:before',footing:f.project('stale:before')}
   const command={witness:before.id,action_id:'stale:start',step_seq:row.source_seq,pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:key(d)}
   changed=true
   if(change==='scope')f.freshActor()
   assert.equal(f.steps.admit(f.sample(),before,command),false,change)
   assert.ok(!f.writes.some(x=>x.v))
 }
})

test('intentional landing records observed health loss without weakening ordinary stance checks',()=>{
 const f=fixture({blockMap:p=>p.z>=0?(p.y===-1?'grass_block':'air'):(p.y===-7?'dirt':'air')})
 const d=f.project().walk.fixed_destinations.find(d=>d.kind==='descent')
 let landed=false
 f.bot.prependListener('physicsTick',()=>{
   if(!landed&&f.self.onGround&&f.self.position.y===-6) {
     landed=true
     // Fixture-only server health observation. The pinned physics helper
     // has no Minecraft server damage ledger, so do not infer damage amount.
     f.bot.health=16
   }
 })
 const r=f.begin('descent-damage',false,key(d))
 assert.equal(f.follow(r).status,'ARRIVED')
 assert.equal(f.finish(r).status,'ARRIVED')
 assert.ok(landed)
 assert.equal(f.bot.health,16)
})

test('observed subjects below solid floor have no independent MOVE grant while ordinary frontier survives', () => {
  const f=fixture()
  const fish=registry.entitiesByName.salmon
  for(let id=7;id<20;id++) f.bot.entities[id]={id,uuid:'salmon-'+id,name:'salmon',
    type:fish.type,entityType:fish.id,position:new Vec3(.5+(id%3)*.1,-5,.5),
    birth:{bornAt:1},width:.7,height:.4}
  for(let round=0;round<8;round++) {
    const row=f.project()
    assert.ok(row?.walk.frontiers?.length)
    assert.ok(!row.walk.destination?.subject)
    assert.equal(row.walk.approaches,undefined)
    for(let id=7;id<20;id++) f.bot.entities[id].position.x=.5+(id%3)*.14+round*.01
  }
  assert.ok(f.sample().nearby_entities.some(e=>e.name==='salmon'))
  assert.equal(f.writes.length,0)
  // No fish-specific exclusion: a fresh physically qualified route opens.
  f.bot.entities[7].position=new Vec3(.5,0,-9.5)
  const fresh=f.project()
  assert.ok(fresh.walk.approaches.some(d=>d.subject.entity_id===7 && /^[0-9a-f]{64}$/.test(d.route_key)))
  assert.equal(fresh.walk.approaches.length,1)
})

test('route key depends on first physical evidence, not repeated sequence or target distance',()=>{
  let support='grass_block', observed=true
  const f=fixture({pig:new Vec3(.5,0,-9.5),columns:p=>observed||p.z>=0,
    blockMap:p=>p.y===-1?support:'air'})
  const route=()=>f.project().walk.approaches?.find(d=>d.subject.entity_id===7)
  const first=route()
  assert.match(first.route_key,/^[0-9a-f]{64}$/)
  f.foreign.position.z=-10.2
  const moved=route()
  assert.notEqual(first.seq,moved.seq)
  assert.equal(first.route_key,moved.route_key)
  support='stone'
  assert.notEqual(route().route_key,first.route_key)
  observed=false
  assert.equal(f.project()?.walk.approaches,undefined)
  observed=true
  const restored=f.project()?.walk.approaches?.find(d=>d.subject.entity_id===7) ??
    route()
  assert.ok(restored?.route_key)
})


test('unqualified nearby subjects cannot consume the limit before a qualified LOOK target',()=>{
  const f=fixture()
  const fish=registry.entitiesByName.salmon,pig=registry.entitiesByName.pig
  for(let id=7;id<23;id++) f.bot.entities[id]={id,uuid:'fish-'+id,name:'salmon',
    type:fish.type,entityType:fish.id,position:new Vec3(.5+(id%3)*.1,-5,.5),
    birth:{bornAt:1},width:.7,height:.4}
  const far=f.bot.entities[30]={id:30,uuid:'far-pig',name:'pig',type:pig.type,entityType:pig.id,
    birth:{bornAt:1},position:new Vec3(.5,0,-18.5),width:.9,height:.9}
  const snapshot=f.sample()
  assert.equal(snapshot.nearby_entities.length,16)
  assert.equal(snapshot.nearby_entities_coverage.truncated,false)
  const looked={...snapshot,look_focus:{level:'overworld',epoch:1,yaw:0,sample:{
    witness:'look:before',entities:[{id:far.id,kind:'pig',born_seq:1,...far.position}]}}}
  const row=f.steps.project(looked,3,'look:after:0')
  assert.ok(row?.walk.frontiers?.length)
  assert.deepEqual(row.walk.approaches.map(d=>d.subject.entity_id),[30])
})

test('far LOOK subject keeps a current valid approach across unrelated snapshots but expires its real dynamic freshness',()=>{
  const f=fixture({pig:new Vec3(.5,0,-18.5)})
  const far=f.foreign
  const observed={...f.sample(),look_focus:{level:"overworld",epoch:1,yaw:0,sample:{
    witness:"look:before",entities:[{id:far.id,kind:"pig",born_seq:1,...far.position}]}}}
  const first=f.steps.project(observed,3,"look:after:0")
  assert.ok(first.walk.approaches?.some(d=>d.subject.entity_id===7))
  // These accepted sequence changes take no physical time in this fixture.
  const later=f.steps.project(f.sample(),150)
  assert.ok(later.walk.approaches?.some(d=>d.subject.entity_id===7))
  f.advanceClock(20001)
  const expired=f.steps.project(f.sample(),151)
  assert.ok(!expired.walk.approaches?.some(d=>d.subject.entity_id===7))
  assert.equal(f.writes.length,0)
})

test('Native qualification distinguishes real known closure from loading gaps and unstable stance',()=>{
  const cage=p=>p.y===-1?'grass_block':(p.x!==0||p.z!==0)&&p.y>=0&&p.y<3?'stone':'air'
  const blocked=fixture({blockMap:cage})
  assert.equal(blocked.project(),null)
  assert.equal(blocked.steps.qualification().reason,'NO_LANE')
  const unknown=fixture({blockMap:cage,columns:p=>p.x===0&&p.z===0})
  assert.equal(unknown.project(),null)
  assert.equal(unknown.steps.qualification().reason,'ROUTE_UNKNOWN')
  const motion=fixture({pig:new Vec3(.5,0,-9.5)})
  const old=motion.project()
  motion.self.velocity.x=.015
  assert.equal(motion.project(),null)
  assert.equal(motion.steps.qualification().reason,'QUIET_UNCONFIRMED')
  motion.self.velocity.x=0
  const fresh=motion.project()
  assert.ok(fresh.source_seq>old.source_seq)
  assert.equal(fresh.walk.frontiers.length,4)
  assert.ok(motion.steps.qualification().seq>old.source_seq)
})


test('direction intent diagnostics are separate from physical MOVE authority',()=>{
  const cage=p=>p.y===-1?'grass_block':(p.x!==0||p.z!==0)&&p.y>=0&&p.y<3?'stone':'air'
  const f=fixture({blockMap:cage})
  assert.equal(f.project(),null)
  const q=f.steps.qualification(), rows=q.intents
  assert.equal(q.reason,'NO_LANE')
  assert.deepEqual(rows.map(r=>r.control),['forward','left','right','back'])
  assert.ok(rows.every(r=>r.status==='BLOCKED'&&r.reason==='FOOT_CLEARANCE'&&
    /^[0-9a-f]{64}$/.test(r.evidence)&&Math.abs(Math.hypot(r.dx,r.dz)-1)<1e-9))
  // A logical intention and even a forged witness without a current
  // physical footing must not authorize native START.
  assert.ok(!f.steps.admit(f.sample(),{id:'try:before',footing:null},{
    witness:'try:before',action_id:'try:start',step_seq:q.seq,pulse_ms:200,
    state:true,remaining:1,control:'forward',destination:'frontier:'+q.seq+':forward:16'}))
  assert.equal(f.writes.length,0)
  for(let i=0;i<16;i++) {
    assert.equal(f.project(),null)
    assert.deepEqual(f.steps.qualification().intents,rows)
  }
})

test('one current frontier leaves other unconfirmed directions observable, never actuable',()=>{
  // Ground and one neighboring direction are loaded, the remaining
  // columns are not. The safe direction cannot be an unqualified intent.
  let expanded=false
  const f=fixture({columns:p=>expanded||(p.x===0&&p.z<=0)})
  const row=f.project()
  assert.ok(row)
  assert.deepEqual(row.walk.frontiers.map(r=>r.control),['forward'])
  const q=f.steps.qualification()
  assert.ok(['CANDIDATE','REQUALIFIED'].includes(q.reason))
  assert.deepEqual(q.intents.map(r=>r.control),['left','right','back'])
  assert.ok(q.intents.every(r=>r.status==='UNKNOWN'&&r.reason==='TERRAIN_UNKNOWN'))
  const before={id:'unconfirmed:before',footing:f.project('unconfirmed:before')}
  assert.deepEqual(f.steps.qualification().intents,q.intents)
  assert.equal(f.steps.admit(f.sample(),before,{
    witness:before.id,action_id:'unconfirmed:start',step_seq:row.source_seq,pulse_ms:200,
    state:true,remaining:1,control:'left',destination:'frontier:'+row.source_seq+':left:16'}),false)
  assert.equal(f.writes.length,0)
  // Qualifying new directions still comes from their own current proofs.
  expanded=true
  const fresh=f.project('all-loaded')
  assert.equal(fresh.walk.frontiers.length,4)
  assert.equal(f.steps.qualification().intents,undefined)
  assert.equal(f.writes.length,0)
})

test('unknown route intentions stay stable across ticks, then fresh direction qualifies',()=>{
  let loaded=false
  const f=fixture({columns:p=>loaded||p.x===0&&p.z===0})
  assert.equal(f.project(),null)
  const rows=f.steps.qualification().intents
  assert.equal(f.steps.qualification().reason,'ROUTE_UNKNOWN')
  assert.equal(rows.length,4)
  assert.ok(rows.every(r=>r.status==='UNKNOWN'&&r.reason==='TERRAIN_UNKNOWN'))
  // Same 2089-frame duration as the stagnant body trace: material keys
  // stay stable, no new grants and no control writes are created.
  for(let i=0;i<2089;i++) {
    assert.equal(f.project(),null)
    assert.deepEqual(f.steps.qualification().intents,rows)
  }
  assert.equal(f.writes.length,0)
  loaded=true
  const fresh=f.project('new-ordinary-proof')
  assert.equal(fresh.walk.frontiers.length,4)
  assert.equal(f.steps.qualification().intents,undefined)
  assert.equal(f.writes.length,0)
})

for(const material of ['ice','oak_slab','oak_stairs'])test('unsupported walking material is uncertainty, not NO_LANE: '+material,()=>{
  let support=material
  const f=fixture({blockMap:p=>p.y===-1?support:'air'})
  assert.equal(f.project(),null)
  const q=f.steps.qualification()
  assert.equal(q.reason,'ROUTE_UNKNOWN')
  assert.equal(q.intents.length,4)
  assert.ok(q.intents.every(r=>r.status==='UNKNOWN'&&r.reason==='MODEL_UNSUPPORTED'))
  support=material==='ice'?'packed_ice':'ice'
  assert.equal(f.project(),null)
  assert.ok(f.steps.qualification().intents.every((r,i)=>r.evidence!==q.intents[i].evidence))
  assert.equal(f.writes.length,0)
  support='stone'
  assert.ok(f.project())
  assert.equal(f.steps.qualification().intents,undefined)
})

test('a positive grid edge with unconfirmed swept clearance stays an intent, not physical impossibility',()=>{
  // The actual .30 half-width still fits. The additional conservative
  // .025 sweep margin reaches the wall at the starting position.
  const corridor=p=>p.y===-1?'stone':(p.x!==0||p.z>0)&&p.y>=0&&p.y<4?'stone':'air'
  const f=fixture({initial:new Vec3(.69,0,.5),blockMap:corridor})
  assert.equal(f.project(),null)
  const q=f.steps.qualification()
  assert.equal(q.reason,'ROUTE_UNKNOWN')
  assert.equal(q.intents.length,4)
  const forward=q.intents.find(r=>r.control==='forward')
  assert.equal(forward.status,'UNKNOWN')
  assert.ok(['FOOT_CLEARANCE','HEAD_CLEARANCE','SUPPORT'].includes(forward.reason),forward.reason)
  assert.equal(f.writes.length,0)
})

test('fractional grounded pose is observable but remains outside ordinary movement authority',()=>{
  const f=fixture({initial:new Vec3(.5,.5,.5),blockMap:p=>p.y===0?'oak_slab':p.y===-1?'stone':'air'})
  assert.equal(f.project(),null)
  const q=f.steps.qualification()
  assert.equal(q.reason,'ROUTE_UNKNOWN')
  assert.equal(q.intents.length,4)
  assert.ok(q.intents.every(r=>r.status==='UNKNOWN'&&r.reason==='MODEL_UNSUPPORTED'))
  // Motion, falling, stale body and invalid own position may not publish
  // observational directions for this ordinary grounded candidate lane.
  f.self.velocity.x=.01
  assert.equal(f.project(),null)
  assert.equal(f.steps.qualification().intents,undefined)
  f.self.velocity.x=0;f.self.onGround=false
  assert.equal(f.project(),null)
  assert.equal(f.steps.qualification().intents,undefined)
  assert.equal(f.writes.length,0)
})

test('a closed/replaced body never inherits previous direction intent material keys',()=>{
  const cage=p=>p.y===-1?'grass_block':(p.x!==0||p.z!==0)&&p.y>=0&&p.y<3?'stone':'air'
  const f=fixture({blockMap:cage})
  assert.equal(f.project(),null)
  const first=f.steps.qualification().intents
  f.freshActor()
  assert.equal(f.project(),null)
  assert.ok(f.steps.qualification().intents.every((r,i)=>r.evidence!==first[i].evidence))
  f.steps.close()
  assert.equal(f.project(),null)
  assert.equal(f.steps.qualification().intents,undefined)
  assert.equal(f.writes.length,0)
})

test('MOVE observes a registry animal outside legacy lists, preserving its exact identity',()=>{
  const f=fixture(), animal=registry.entitiesByName.sniffer
  f.bot.entities[7]={id:7,uuid:'new-animal',name:animal.name,type:animal.type,entityType:animal.id,
    position:new Vec3(.5,0,-9.5),birth:{bornAt:1},width:animal.width,height:animal.height}
  const row=f.project()
  assert.ok(row.walk.frontiers?.length)
  assert.ok(row.walk.approaches?.some(d=>d.kind==='sniffer'&&d.subject.entity_id===7&&d.subject.born_seq===1))
})

test('MOVE offers exact observed registry blocks outside legacy chest/log aliases',()=>{
  const point={x:0,y:0,z:-8}
  const f=fixture({blockMap:p=>p.y===-1?'grass_block':p.y===0&&p.x===0&&p.z===-8?'furnace':'air'})
  const snapshot=f.sample()
  const visible={...snapshot,observed_objects:{level:'overworld',epoch:1,
    blocks:[{...point,block:'furnace'}],drops:[]}}
  const row=f.steps.project(visible,3)
  assert.ok(row.walk.fixed_destinations.some(d=>d.kind==='furnace'&&d.x===0&&d.z===-8&&d.y===0))
  const unobserved=f.steps.project({...snapshot,observed_objects:{level:'overworld',epoch:1,blocks:[],drops:[]}},4)
  assert.ok(!unobserved.walk.fixed_destinations?.some(d=>d.kind==='furnace'))
})

test('MOVE keeps the observed upper block coordinate instead of projecting a log to body height',()=>{
  const point={x:0,y:1,z:-8}
  const f=fixture({blockMap:p=>p.y===-1||p.y===0&&p.z<=-4?'grass_block':
    p.x===0&&p.y===1&&p.z===-8?'oak_log':'air'})
  const snapshot={...f.sample(),observed_objects:{level:'overworld',epoch:1,
    blocks:[{...point,block:'oak_log'}],drops:[]}}
  const row=f.steps.project(snapshot,3)
  assert.ok(row.walk.fixed_destinations.some(d=>d.kind==='oak_log'&&d.x===0&&d.y===1&&d.z===-8))
  assert.ok(!row.walk.fixed_destinations.some(d=>d.kind==='trunk'||d.kind==='oak_log'&&d.y!==1))
})


// Fixed-seed rough terrain, with a broad observed starting region. Every
// scenario uses the same pinned movement physics and normal MOVE entry.
function roughTerrain(i) {
  let seed=i+1
  const random=()=>((seed=Math.imul(seed,1664525)+1013904223>>>0)/4294967296)
  const terrain=new Map()
  for(let x=-6;x<=6;x++) for(let z=-15;z<=3;z++) {
    if(z>=-1||z<=-13) continue
    const t=random()
    if(t<.15) terrain.set(x+':'+z,'hole')
    else if(t<.3) terrain.set(x+':'+z,'wall')
  }
  const initial=new Vec3(.37+(i%3)*.13,0,.5)
  const f=fixture({initial,blockMap:p=>{
    const t=terrain.get(p.x+':'+p.z)
    return t==='hole'&&p.y===-1?'air':t==='wall'&&(p.y===0||p.y===1)?'stone':undefined
  }})
  return {f,initial,terrain}
}

// Matched baseline case 8: the old continuation picked a grid edge whose
// actual sweep lacked support and released the entire MOVE.
test('actual first-edge proof and safe braking recover rough-terrain detour', () => {
  const {f,initial,terrain}=roughTerrain(8)
  const run=f.begin('rough',true)
  assert.equal(f.follow(run).status,'ARRIVED')
  assert.equal(f.finish(run).status,'ARRIVED')
  assert.ok(f.trajectory.every(([x,y,z])=>y===0&&Math.hypot(x-initial.x,z-initial.z)<=16+1e-9))
  assert.ok(f.trajectory.every(([x,,z])=>terrain.get(Math.floor(x)+':'+Math.floor(z))!=='hole'))
})

test('bounded local planning and actual idle controls have distinct causes', () => {
  const {f}=roughTerrain(0)
  const run=f.begin('no-plan',true)
  const stopped=f.follow(run)
  assert.equal(stopped.status,'NO_PROGRESS')
  assert.equal(stopped.cause,'PLAN_NO_PROGRESS')
  assert.equal(f.finish(run).cause,'PLAN_NO_PROGRESS')
  // A matched stationary-controller fixture exercises the existing progress
  // watchdog without an artificial change to the route.
  const stalled=fixture()
  const start=stalled.self.position.clone()
  const held=stalled.begin('no-motion',true)
  const result=stalled.follow(held,()=> {
    stalled.self.position=start.clone()
    stalled.self.velocity=new Vec3(0,-.0784,0)
  })
  assert.equal(result.status,'NO_PROGRESS')
  assert.equal(result.cause,'CONTROL_NO_PROGRESS')
  assert.equal(stalled.finish(held).cause,'CONTROL_NO_PROGRESS')
})

test('selected subject distinguishes current identity from a temporarily absent or ineligible approach', () => {
  const cases = [
    ['SUBJECT_ALREADY_REACHED', f => {f.foreign.position = new Vec3(.5,0,-1.5)}],
    ['ROUTE_BLOCKED', f => {f.foreign.position = new Vec3(.5,2,-9.5)}],
    ['SUBJECT_OBSERVATION_MISSING', f => {f.foreign.position = new Vec3(.5,0,-17.5)}],
    ['SUBJECT_REPLACED', f => {f.bot.entities[7]={...f.foreign,birth:{bornAt:4},uuid:'new-pig'}}],
    ['SUBJECT_MISSING', f => {delete f.bot.entities[7]}],
    ['SUBJECT_INELIGIBLE', f => {f.foreign.tamed=true}]
  ]
  for(const [reason,change] of cases) {
    const f=fixture({pig:new Vec3(.5,0,-9.5)})
    const row=f.project()
    const before={id:'classify:before',footing:f.project('classify:before')}
    const command={witness:before.id,action_id:'classify:start',step_seq:row.source_seq,
      pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:'subject:7:1'}
    change(f)
    assert.equal(f.steps.admit(f.sample(),before,command),false,reason)
    assert.equal(f.steps.admissionFailure(),reason)
    assert.equal(f.writes.length,0)
  }
})

test('same incarnation moving after before-probe is re-bound from coherent latest observation', () => {
  const f=fixture({pig:new Vec3(.5,0,-9.5)})
  const row=f.project()
  const before={id:'live:before',footing:f.project('live:before')}
  const command={witness:before.id,action_id:'live:start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:'subject:7:1'}
  f.foreign.position=new Vec3(4.5,0,-8.5)
  assert.equal(f.steps.admit(f.sample(),before,command),true)
  assert.equal(f.pulse.start(command.control,DESTINATION_WALK_MS,1,true),true)
  assert.equal(f.pulse.steer(null),true)
  const run={row,target:command.destination,id:'live'}
  assert.equal(f.follow(run).status,'ARRIVED')
  assert.equal(f.finish(run).subject.entity_id,7)
})

test('current subject without a current first-edge proof is a route refusal, not subject loss', () => {
  let closed=false
  const f=fixture({pig:new Vec3(.5,0,-9.5),
    blockMap:p=>p.y===-1?'grass_block':closed&&(p.x!==0||p.z!==0)&&p.y>=0&&p.y<3?'stone':'air'})
  const row=f.project()
  const before={id:'route:before',footing:f.project('route:before')}
  const command={witness:before.id,action_id:'route:start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:'subject:7:1'}
  closed=true
  assert.equal(f.steps.admit(f.sample(),before,command),false)
  assert.match(f.steps.admissionFailure(),/^ROUTE_(BLOCKED|UNKNOWN|UNCONFIRMED)$/)
  assert.ok(f.sample().nearby_entities.some(row=>row.id===7))
  assert.equal(f.writes.length,0)
  assert.equal(f.steps.retireUnissued(before,command),true)
  for(let i=0;i<8;i++){
    f.foreign.position.x=.5+i*.02
    assert.ok(!f.project()?.walk.approaches?.some(d=>d.subject.entity_id===7))
  }
  closed=false
  assert.ok(f.project().walk.approaches.some(d=>d.subject.entity_id===7&&d.subject.born_seq===1))
})

test('coordinate mismatch in the current observation cannot be repaired with unaudited registry position', () => {
  const f=fixture({pig:new Vec3(.5,0,-9.5)})
  const row=f.project()
  const before={id:'mismatch:before',footing:f.project('mismatch:before')}
  const command={witness:before.id,action_id:'mismatch:start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:'subject:7:1'}
  const snapshot=f.sample()
  f.foreign.position=new Vec3(4.5,0,-8.5)
  assert.equal(f.steps.admit(snapshot,before,command),false)
  assert.equal(f.steps.admissionFailure(),'SUBJECT_OBSERVATION_CHANGED')
  assert.equal(f.writes.length,0)
})

test('legacy primary cannot retain an approach withdrawn by the current subject qualification', () => {
  const f=fixture({pig:new Vec3(.5,0,-9.5)})
  const row=f.project()
  assert.ok(row.walk.destination?.subject)
  for(let i=0;i<20;i++){
    f.foreign.position=new Vec3(.5+i*.01,2,-9.5)
    const next=f.project('height')
    assert.ok(next.walk.frontiers.length)
    assert.ok(!next.walk.destination?.subject)
    assert.ok(!next.walk.approaches?.some(d=>d.subject.entity_id===7))
  }
  f.foreign.position=new Vec3(.5,0,-9.5)
  const restored=f.project('restore')
  assert.ok(restored.walk.approaches.some(d=>d.subject.entity_id===7&&d.subject.born_seq===1))
})

test('dropped item stays a recognised subject while current approach eligibility changes', () => {
  const f=fixture({food:new Vec3(.5,0,-8.5)})
  const row=f.project()
  assert.ok(row.walk.approaches.some(d=>d.kind==='item'&&d.subject.entity_id===7))
  const before={id:'drop:before',footing:f.project('drop:before')}
  const command={witness:before.id,action_id:'drop:start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:'subject:7:1'}
  f.foreign.position=new Vec3(.5,0,.15) // same item now already in pickup reach
  const current=f.sample()
  assert.ok(current.nearby_entities.some(e=>e.id===7&&e.name==='item'))
  assert.equal(f.steps.admit(current,before,command),false)
  assert.equal(f.steps.admissionFailure(),'SUBJECT_ALREADY_REACHED')
  assert.equal(f.writes.length,0)
  for(let i=0;i<20;i++) {
    const next=f.project('drop-near')
    assert.ok(next.walk.frontiers.length)
    assert.ok(!next.walk.approaches?.some(d=>d.subject.entity_id===7))
    assert.ok(next.walk.destination?.subject?.entity_id!==7)
  }
  f.foreign.position=new Vec3(.5,0,-8.3)
  assert.ok(f.project('drop-restored').walk.approaches.some(d=>d.kind==='item'&&d.subject.entity_id===7&&d.subject.born_seq===1))
})

test('same dropped stack on a fresh coherent pose can start, but stale observation cannot', () => {
  const f=fixture({food:new Vec3(.5,0,-8.5)})
  const row=f.project()
  const before={id:'drop-shift:before',footing:f.project('drop-shift:before')}
  const command={witness:before.id,action_id:'drop-shift:start',step_seq:row.source_seq,
    pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:'subject:7:1'}
  const stale=f.sample()
  f.foreign.position=new Vec3(.5,0,-8.28)
  assert.equal(f.steps.admit(stale,before,command),false)
  assert.equal(f.steps.admissionFailure(),'SUBJECT_OBSERVATION_CHANGED')
  assert.equal(f.writes.length,0)
  assert.equal(f.steps.admit(f.sample(),before,command),true)
  assert.equal(f.pulse.start(command.control,DESTINATION_WALK_MS,1,true),true)
  assert.equal(f.pulse.steer(null),true)
  const run={row,target:command.destination,id:'drop-shift'}
  assert.equal(f.follow(run).status,'ARRIVED')
  assert.equal(f.finish(run).subject.entity_id,7)
})

test('a fresh obstruction at rest chooses a different verified edge before any thrust', () => {
  let closed=false
  const f=fixture({blockMap:p=>closed&&p.x===0&&p.z===-1&&(p.y===0||p.y===1)?'stone':undefined})
  const run=f.begin('fresh-at-rest',true)
  closed=true
  assert.equal(f.follow(run).status,'ARRIVED')
  assert.equal(f.finish(run).status,'ARRIVED')
  assert.ok(f.trajectory.some(([x,,z])=>Math.floor(x)!==0&&Math.floor(z)===-1))
  assert.ok(f.trajectory.every(([x,y,z])=>!(Math.floor(x)===0&&Math.floor(z)===-1)&&y===0))
})


// Actual support, not target elevation, qualifies a multi-rise destination.
const multiRise=p=>{
  if(p.y===-1)return 'grass_block'
  if(Math.abs(p.x)>4)return undefined
  const height=p.z<=-8?2:p.z<=-4?1:0
  return p.y>=0&&p.y<height?'stone':undefined
}
for(const kind of ['pig','item','chest','home']) test('two verified rises qualify and reach '+kind,()=>{
  const opts=kind==='pig'?{pig:new Vec3(.5,2,-12.5)}:
    kind==='item'?{food:new Vec3(.5,2,-12.5)}:
    kind==='chest'?{chest:new Vec3(0,2,-12)}:{home:()=>({x:0,y:2,z:-12})}
  const f=fixture({...opts,blockMap:multiRise})
  const row=f.project()
  const d=kind==='pig'||kind==='item'?row.walk.approaches?.find(d=>d.subject.entity_id===7):
    row.walk.fixed_destinations?.find(d=>d.kind===kind)
  assert.ok(d,'missing qualified '+kind)
  assert.equal(d.y,2)
  const target=d.subject?'subject:7:1':key(d)
  const id='stairs-'+kind
  const before={id:id+':before',footing:f.project(id+':before')}
  const cmd={witness:before.id,action_id:id+':start',step_seq:row.source_seq,pulse_ms:200,state:true,
    remaining:1,control:row.walk.control,destination:target}
  assert.equal(f.steps.admit(f.sample(),before,cmd),true)
  assert.equal(f.pulse.start(cmd.control,DESTINATION_WALK_MS,1,true),true)
  assert.equal(f.pulse.steer(null),true)
  const run={row,target,id}
  assert.equal(f.follow(run).status,'ARRIVED')
  assert.equal(f.finish(run).status,'ARRIVED')
  assert.equal(f.self.position.y,2)
  assert.equal(f.writes.filter(w=>w.k==='jump'&&w.v).length,2)
})
test('known unqualified elevation reopens on current physical stair evidence, not target identity change',()=>{
  let ready=false
  const f=fixture({pig:new Vec3(.5,2,-12.5),blockMap:p=>ready?multiRise(p):undefined})
  const a=f.project()
  assert.ok(!a.walk.approaches?.length)
  assert.ok(f.sample().nearby_entities.some(e=>e.id===7))
  ready=true
  const b=f.project('stair-present')
  assert.ok(b.walk.approaches.some(d=>d.subject.entity_id===7&&d.subject.born_seq===1&&d.y===2))
  assert.equal(f.writes.length,0)
})
test('unread elevated destination is not declared impossible or physically arrived',()=>{
  const f=fixture({pig:new Vec3(.5,2,-12.5),blockMap:multiRise,columns:p=>p.z>=-7})
  const r=f.begin('unread-upper',false,'subject:7:1')
  const status=f.follow(r)
  assert.notEqual(status.status,'ARRIVED')
  assert.notEqual(f.finish(r).status,'ARRIVED')
  assert.ok(f.self.position.y<2)
})

// A deliberately crowded current Native frame tests the selection boundary;
// invalid candidates must not consume the fixed offer cap. The protocol's
// normal nearby+LOOK sample below also exercises the same bounded input.
test('seven unqualified fixed targets cannot consume slots before a current far target',()=>{
  const blocked=[[0,-2],[2,0],[-2,0],[0,2],[2,2],[-2,2],[2,-2]].map(([x,z])=>({x,y:1,z,block:'stone'}))
  const usable={x:0,y:0,z:-8,block:'chest'}
  const f=fixture({chest:new Vec3(usable.x,usable.y,usable.z),blockMap:p=>
    blocked.some(b=>b.x===p.x&&b.y===p.y&&b.z===p.z)?'stone':undefined})
  const snapshot={...f.sample(),observed_objects:{level:'overworld',epoch:1,blocks:[...blocked,usable],drops:[]}}
  const row=f.steps.project(snapshot,3)
  assert.ok(row.walk.fixed_destinations.some(d=>d.kind==='chest'&&d.z===-8))
  assert.ok(row.walk.fixed_destinations.length<=8)
})
test('bounded nearby and LOOK candidates share qualified fixed slots',()=>{
  const local=[{x:0,y:1,z:-2,block:'stone'},{x:2,y:1,z:-1,block:'dirt'},{x:-2,y:1,z:-1,block:'sandstone'}]
  const distant=[-6,-7,-8,-9].map(z=>({x:0,y:1,z,block:'stone',kind:'block'}))
  const usable={x:0,y:0,z:-11,block:'chest',kind:'chest'}
  const f=fixture({chest:new Vec3(0,0,-11),blockMap:p=>
    [...local,...distant].find(b=>b.x===p.x&&b.y===p.y&&b.z===p.z)?.block})
  const snapshot={...f.sample(),observed_objects:{level:'overworld',epoch:1,blocks:local,drops:[]},
    look_focus:{level:'overworld',epoch:1,yaw:0,sample:{witness:'crowd:before',entities:[],terrain:[...distant,usable]}}}
  const row=f.steps.project(snapshot,3,'crowd:after:0')
  assert.ok(row.walk.fixed_destinations.some(d=>d.kind==='chest'&&d.z===-11&&d.source==='look'))
  assert.ok(row.walk.fixed_destinations.length<=8)
})


test('primary and independent fixed offers use the same full spatial observation range',()=>{
  // Deliberately inject an out-of-range block cue: geometry is locally
  // traversable, but horizontal range alone must not authorize a target.
  const point={x:0,y:8,z:-15,block:'chest'}
  const f=fixture({chest:new Vec3(point.x,point.y,point.z),blockMap:p=>{
    const h=Math.max(0,Math.min(8,Math.floor((-p.z+1)/2)))
    return p.y>=-1&&p.y<h?'grass_block':undefined
  }})
  const snapshot={...f.sample(),observed_objects:{level:'overworld',epoch:1,blocks:[point],drops:[]}}
  const row=f.steps.project(snapshot,3)
  assert.ok(row?.walk.frontiers.length)
  assert.ok(!row.walk.destination)
  assert.ok(!row.walk.fixed_destinations?.length)
})

// Real START input used to be a bare snapshot even when the emitted before
// probe contained a positively observed drop. Reproduce that exact boundary.
test('bare START vs canonical sampled subject: 31 same-birth drop requests and true losses', () => {
  for (let i=0;i<31;i++) {
    const f=fixture({food:new Vec3(.5,0,-8.5+(i>=28?.0125:0))})
    const row=f.project()
    const before={id:'sample:before',footing:f.project('sample:before')}
    const command={witness:before.id,action_id:'sample:start',step_seq:row.source_seq,
      pulse_ms:200,state:true,remaining:1,control:row.walk.control,destination:'subject:7:1'}
    const raw=f.sample();delete raw.observed_objects
    assert.equal(f.steps.admit(raw,before,command),false)
    assert.equal(f.steps.admissionFailure(),'SUBJECT_OBSERVATION_MISSING')
    const slot=registry.supportFeature('metadataIxOfItem'), metadata={}
    f.foreign.metadata={[slot]:metadata}
    f.foreign.getDroppedItem=()=>({name:'porkchop',count:1,type:registry.itemsByName.porkchop.id})
    const observer=droppedObjects(f.bot,e=>e.birth)
    observer.appliedMetadata({entityId:7,metadata:[{key:slot,type:'item_stack',value:metadata}]})
    const resample=()=>{const snapshot=f.sample();delete snapshot.observed_objects;return enrichObservedObjects(snapshot,observer,row.source_seq+1,'overworld',1)}
    if(i===0){
      const entity=f.bot.entities[7];delete f.bot.entities[7]
      const absent={...raw,nearby_entities:raw.nearby_entities.filter(e=>e.id!==7),
        nearby_entities_coverage:{...raw.nearby_entities_coverage,candidate_count:0}}
      enrichObservedObjects(absent,observer,row.source_seq+1,'overworld',1)
      assert.equal(f.steps.admit(absent,before,command),false)
      assert.equal(f.steps.admissionFailure(),'SUBJECT_MISSING')
      f.bot.entities[7]=entity
    }
    assert.equal(f.steps.admit(resample(),before,command),true)
    assert.equal(f.writes.length,0) // Admission alone never actuates.
  }
})

// Return from the far arm of a U hallway. The initial reverse direction
// increases distance to home for more than the ordinary eight-edge horizon.
for(const change of ['none','no_history','forced','world','wall'])test('actual traversed flat route resolves local no-progress toward same fixed home: '+change,()=>{
 let home=null,blocked=false
 const f=fixture({home:()=>home,blockMap:p=>p.y===-1?'grass_block':
   blocked&&p.x===1&&p.z===4&&p.y>=0&&p.y<=2?'stone':
   p.y>=0&&p.y<=2&&!(p.x>=0&&p.x<=11&&(p.z===0||p.z===4)||p.x===11&&p.z>=0&&p.z<=4)?'stone':'air'})
 function travel(yaw,stop){
   f.self.yaw=yaw;f.bot.setControlState('forward',true)
   for(let i=0;i<200&&!stop();i++)f.tick()
   f.bot.setControlState('forward',false)
   for(let i=0;i<20;i++)f.tick()
   assert.ok(stop(),JSON.stringify(xyz(f.self.position)))
 }
 travel(-Math.PI/2,()=>f.self.position.x>11.05)
 travel(Math.PI,()=>f.self.position.z>4.05)
 travel(Math.PI/2,()=>f.self.position.x<.95)
 home={x:0,y:0,z:0}
 if(change==='no_history')f.bot.emit('respawn')
 if(change==='forced')f.bot.emit('forcedMove')
 if(change==='world')f.bot.world={}
 if(change==='wall')blocked=true
 if(change!=='none'){
   assert.ok(!f.project()?.walk.fixed_destinations?.some(d=>d.kind==='home'))
   return
 }
 const r=f.begin('witness-return',false,'home')
 assert.equal(f.follow(r).status,'ARRIVED',JSON.stringify(f.trajectory.slice(-5)))
 assert.equal(f.finish(r).status,'ARRIVED')
})

test('common entity overlap or missing standing never blacklists a direction; fresh proof restores grants',()=>{
  let support=false
  const cases=[
    [fixture({pig:new Vec3(.5,0,.5)}),'ENTITY_OCCUPIED',f=>{delete f.bot.entities[7]}],
    [fixture({blockMap:p=>p.y===-1&&(support||p.x!==0||p.z!==0)?'stone':'air'}),'STANCE',()=>{support=true}],
  ]
  for(const [f,reason,recover] of cases) {
    assert.equal(f.project(),null)
    const q=f.steps.qualification()
    assert.equal(q.reason,'ROUTE_UNKNOWN')
    assert.equal(q.intents.length,4)
    assert.ok(q.intents.every(r=>r.status==='UNKNOWN'&&r.reason===reason),JSON.stringify(q))
    for(let i=0;i<426;i++){
      assert.equal(f.project(),null)
      assert.deepEqual(f.steps.qualification().intents,q.intents)
    }
    assert.equal(f.writes.length,0)
    recover(f)
    const fresh=f.project()
    assert.equal(fresh.walk.frontiers.length,4)
    assert.equal(f.steps.qualification().intents,undefined)
    assert.equal(f.writes.length,0)
  }
})

test('known ordinary deep lip without directional enclosure is an unqualified intention, not BLACKLIST',()=>{
  const map=p=>p.x===0&&p.z===0&&p.y===-1?'stone':p.y===-18?'stone':'air'
  const f=fixture({blockMap:map})
  assert.equal(f.project(),null)
  const q=f.steps.qualification()
  assert.equal(q.reason,'ROUTE_UNKNOWN')
  assert.equal(q.intents.length,4)
  assert.ok(q.intents.every(r=>r.status==='UNKNOWN'&&r.reason==='PLAN_NO_PROGRESS'),JSON.stringify(q))
  assert.equal(f.writes.length,0)
})


for(const form of ['frontier','subject','fixed']) test('unissued '+form+' START rejects its old source without owning newer projection',()=>{
  const f=fixture({pig:new Vec3(.5,0,-9.5),chest:new Vec3(4,0,2)})
  const footing=f.project('stale:before')
  assert.ok(footing&&!footing.issued)
  const witness={id:'stale:before',footing,moveBefore:f.steps.captureMove(footing)}
  assert.ok(witness.moveBefore)
  const direction=form==='frontier'?footing.walk.frontiers[0]:null
  const fixed=form==='fixed'?footing.walk.fixed_destinations?.find(d=>d.kind==='chest'):null
  const target=form==='frontier'?`frontier:${footing.source_seq}:${direction.control}:16`:
    form==='subject'?'subject:7:1':key(fixed)
  const command={witness:witness.id,action_id:'stale:start',step_seq:footing.source_seq,
    pulse_ms:200,state:true,remaining:1,control:direction?.control??footing.walk.control,destination:target}
  f.bot._client.emit('entity_velocity',{entityId:f.bot.entity.id})
  const renewed=f.project()
  assert.ok(renewed&&renewed.source_seq>footing.source_seq)
  assert.equal(f.steps.admit(f.sample(),witness,command),false)
  assert.equal(f.steps.admissionFailure(),'SITE_SOURCE_CHANGED')
  assert.equal(f.steps.retireUnissued(witness,{...command,witness:'other:before'}),false)
  assert.equal(f.steps.retireUnissued(witness,{...command,destination:'wrong'}),false)
  assert.equal(f.steps.retireUnissued(witness,command),true)
  const fresh=f.project()
  assert.ok(fresh&&fresh.source_seq>renewed.source_seq)
  assert.equal(f.steps.admit(f.sample(),witness,command),false)
  assert.ok(f.writes.every(w=>!w.v))
})


test('unissued old route cannot certificate replacement body even if no site remains',()=>{
  const f=fixture()
  const footing=f.project('old:before'), direction=footing.walk.frontiers[0]
  const witness={id:'old:before',footing,moveBefore:f.steps.captureMove(footing)}
  const command={witness:witness.id,action_id:'old:start',step_seq:footing.source_seq,
    pulse_ms:200,state:true,remaining:1,control:direction.control,
    destination:`frontier:${footing.source_seq}:${direction.control}:16`}
  f.bot._client.emit('entity_velocity',{entityId:f.bot.entity.id})
  f.bot.entity={...f.bot.entity}
  f.bot.entities[1]=f.bot.entity
  assert.equal(f.steps.retireUnissued(witness,command),false)
  assert.ok(f.writes.every(w=>!w.v))
})

for (const mode of ['release','no-release','wrong-actor']) test('rejected old START next read refreshes only unowned same-scope projection '+mode,()=>{
  const f=fixture()
  const before=f.project('old:before')
  f.bot._client.emit('entity_velocity',{entityId:f.bot.entity.id})
  const renewed=f.project()
  assert.ok(renewed&&renewed.source_seq>before.source_seq)
  const dest=`frontier:${before.source_seq}:16`
  if(mode==='wrong-actor'){
    // Exact control proof cannot be applied to a different spawn.
    const snapshot=f.sample()
    snapshot.actor={...snapshot.actor,spawn_seq:snapshot.actor.spawn_seq+1}
    assert.equal(f.steps.project(snapshot,renewed.source_seq+1,'old:next',before.source_seq,dest,true),null)
    f.project() // align fixture sequence with the explicit read
  } else {
    assert.equal(f.project('old:next',before.source_seq,dest,mode==='release'),null)
  }
  assert.equal(f.steps.destinationStatus(),null)
  const fresh=f.project()
  assert.ok(fresh)
  assert.equal(fresh.source_seq>renewed.source_seq,mode==='release')
  assert.ok(f.writes.every(w=>!w.v))
})

test('unrelated old release read cannot withdraw an active destination owner',()=>{
  const f=fixture()
  const r=f.begin('current',true)
  assert.equal(f.project('old:next',r.row.source_seq,r.target,true),null)
  assert.equal(f.pulse.active(),true)
  assert.equal(f.follow(r).status,'ARRIVED')
  assert.equal(f.finish(r).status,'ARRIVED')
})

test('active grounded movement over a newly unsupported modeled surface retains a distinct uncertainty', () => {
  // A special floor enters the exact current swept-read footprint only
  // after the owner starts. It can never be newly admitted as support.
  let special=false
  const f=fixture({blockMap:p=>special&&p.y===-1&&p.z===0?'ice':undefined})
  const run=f.begin('changed-material',true)
  const stopped=f.follow(run,i=>{
    if(i===3) special=true
  })
  assert.notEqual(stopped.status,'ARRIVED')
  assert.ok(f.trajectory.every(([,y])=>y===0))
  assert.ok(f.trajectory.every(([, ,z])=>z>-2))
  assert.equal(stopped.status,'UNKNOWN')
  assert.equal(stopped.cause,'MODEL_UNSUPPORTED')
  const final=f.finish(run)
  assert.equal(final.status,'UNKNOWN')
  assert.equal(final.cause,'MODEL_UNSUPPORTED')
})


// A server collection while the exact tracking MOVE is owned resolves the
// collection objective, not the spatial arrival proof.
for (const kind of ['own','none','other','duplicate','replacement','changed-item','invalid-count','late-stop','body-change']) {
  test('automatic MOVE pickup evidence: '+kind,()=>{
    const f=fixture({food:new Vec3(.5,0,-8.5)})
    const r=f.begin('pickup',false,'subject:7:1')
    const packet={collectorEntityId:kind==='other'?88:1,collectedEntityId:7,pickupItemCount:kind==='invalid-count'?0:2}
    const watch=f.follow(r,i=>{
      if(i!==10)return
      if(kind==='replacement')f.bot.entities[7]={...f.foreign,birth:{bornAt:8}}
      if(kind==='changed-item')f.foreign.getDroppedItem=()=>({name:'birch_log'})
      if(kind==='body-change')f.self.uuid='new body'
      if(!['none','late-stop'].includes(kind))f.bot._client.emit('collect',packet)
      if(kind==='duplicate')f.bot._client.emit('collect',packet)
      if(kind==='body-change')f.self.uuid='Self'
      delete f.bot.entities[7]
    })
    assert.equal(watch.status,'TARGET_LOST')
    assert.equal(watch.collection,undefined)
    if(kind==='late-stop')f.bot._client.emit('collect',packet)
    const report=f.finish(r,true,true)
    assert.ok(report)
    assert.notEqual(report.status,'ARRIVED')
    assert.deepEqual(report.collection,kind==='own'?{entity_id:7,born_seq:1,item:'porkchop',count:2}:undefined)
    assert.equal(f.steps.destinationStatus()?.target,r.target)
    f.project()
    assert.equal(f.steps.destinationStatus(),null)
  })
}

test('idle pickup emits one common fact and confers no MOVE arrival',()=>{
  const f=fixture({food:new Vec3(.5,0,-3.5)})
  f.project()
  const packet={collectorEntityId:1,collectedEntityId:7,pickupItemCount:1}
  f.bot._client.emit('collect',packet)
  f.bot._client.emit('collect',packet)
  assert.equal(f.collectionFacts.length,1)
  assert.deepEqual(f.collectionFacts[0].collection,{entity_id:7,born_seq:1,item:'porkchop',count:1})
  assert.equal(f.steps.destinationStatus(),null)
})
