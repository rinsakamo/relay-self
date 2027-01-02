import assert from 'node:assert/strict'
import {EventEmitter} from 'node:events'
import {createRequire} from 'node:module'
import test from 'node:test'
import {swimWire,swimEscape,emergencySwimEscape,clearSwimHistory,SWIM_EFFECT} from './v02_swim.mjs'
import {readFileSync} from 'node:fs'
import {captureProbeWitness,entityBinding,sameEntity} from './bridge_hooks.mjs'
import {bodyFence,controlsReleased,terminalAuthorityEffects} from './v02_body_fence.mjs'
import {parseCommand} from './protocol.mjs'
const require=createRequire(import.meta.url)
const pinned=createRequire(require.resolve('mineflayer/package.json'))
const {Vec3}=pinned('vec3')
const {Physics,PlayerState}=pinned('prismarine-physics')
const registry=pinned('prismarine-registry')('1.21.8')
const Block=pinned('prismarine-block')(registry)
const physics=Physics(registry,{})
function fixture({map,loaded=()=>true,pose=new Vec3(.5,0,.5),yaw=0}={}){
 const entity={id:1,height:1.8,type:'player',yaw,pitch:0,onGround:false,isInWater:true,isInLava:false,
  effects:{},attributes:{},velocity:new Vec3(0,0,0),position:pose}
 const controls=Object.fromEntries(['forward','left','right','back','jump','sneak','sprint'].map(c=>[c,false]))
 const bot=Object.assign(new EventEmitter(),{entity,world:{},entities:{1:entity},registry,physics,version:"1.21.8",inventory:{slots:[],items:()=>[]},game:{gameMode:"survival"},
   jumpQueued:false,jumpTicks:0,fireworkRocketDuration:0,physicsEnabled:true,
   setControlState(c,v){controls[c]=v;if(c==='jump'&&v)this.jumpQueued=true},
   getControlState(c){return controls[c]},
   clearControlStates(){for(const c in controls)controls[c]=false},
   blockAt(point){const p=point.floored(),name=map?.(p)??(p.y<0?'stone':p.y<3?'water':'air')
     const b=Block.fromStateId(typeof name==="number"?name:registry.blocksByName[name].defaultState,0);b.position=p;return b}
 })
 const columns={level:()=> 'minecraft:overworld',epoch:()=>1,has:loaded}
 let dispatch=0,release=0,current=true
 const counts=()=>({dispatch,release,current})
 // Explicitly retain the primitive local-segment fixture; production uses continuous ordinary SWIM.
 const go=target=>swimEscape(bot,columns,target,()=>current,()=>dispatch++,()=>release++,false,false)
 const emergency=()=>emergencySwimEscape(bot,columns,()=>current,()=>dispatch++,()=>release++)
 function tick(){physics.simulatePlayer(new PlayerState(bot,controls),{getBlock:bot.blockAt}).apply(bot);bot.emit('physicsTick')}
 const clear=()=>Object.values(controls).every(v=>!v)&&!bot.jumpQueued
 async function run(target,before=()=>{}){
   const p=go(target)
   for(let i=0;i<100&&bot.listenerCount('physicsTick');i++){before(i);tick()}
   const result=await p
   assert.equal(bot.listenerCount('physicsTick'),0)
   return result
 }
 return {bot,columns,entity,counts,go,tick,clear,run,emergency,retire:()=>{current=false}}
}
test('pinned water physics reaches air and clears controls',async()=>{
 const f=fixture()
 assert.deepEqual(swimWire(f.bot,f.columns),{submerged:true,in_water:true,grounded:false,escape:'surface',escape_status:'CLEAR',return_status:'NONE',return_distance:null})
 assert.equal(await f.run('surface'),true)
 assert.equal(swimWire(f.bot,f.columns).submerged,false)
 assert.ok(f.entity.position.y>1.3)
 assert.equal(f.clear(),true)
 assert.deepEqual(f.counts(),{dispatch:1,release:1,current:true})
})
test('fully roofed/unknown immediate envelope/lava do not grant ascent',async()=>{
 for(const [f,reason] of [
  [fixture({map:p=>p.y===3?'stone':p.y<0?'stone':p.y<3?'water':'air'}),'OBSTRUCTED'],
  [fixture({loaded:p=>p.y<3}),'UNKNOWN'],
  [fixture({map:p=>p.y===3?'lava':p.y<0?'stone':p.y<3?'water':'air'}),'UNQUALIFIED'],
 ]){
  assert.equal(swimWire(f.bot,f.columns).escape,null)
  assert.equal(swimWire(f.bot,f.columns).escape_status,reason)
  assert.equal(await f.run('surface'),false)
  assert.equal(f.counts().dispatch,0)
  assert.ok(f.clear())
 }
})
test('shore only with current breathable pose and confirmed dry support',async()=>{
 const f=fixture({pose:new Vec3(.5,0,.5),map:p=>p.y<0?'stone':p.z<0?'air':p.y===0?'water':'air'})
 assert.equal(swimWire(f.bot,f.columns).escape,'shore')
 assert.equal(await f.run('shore'),true)
 assert.equal(swimWire(f.bot,f.columns).in_water,false)
 assert.ok(f.clear())
})
test('world hazard changes after START release controls without success',async()=>{
 let roof=false
 const f=fixture({map:p=>p.y===3&&roof?'stone':p.y<0?'stone':p.y<3?'water':'air'})
 assert.equal(await f.run('surface',i=>{if(i===3)roof=true}),false)
 assert.equal(f.counts().dispatch,1)
 assert.equal(f.counts().release,1)
 assert.ok(f.clear())
})
test('effect only accepts exact current-witness observed-steps shape',()=>{
 const cmd={type:'effect',action_id:'x:swim_escape',effect:'swim_escape',witness:'x:before',target:'surface'}
 assert.deepEqual(parseCommand(cmd,'observed_steps'),cmd)
 assert.throws(()=>parseCommand(cmd,'adjacent_once'))
 assert.throws(()=>parseCommand({...cmd,action_id:'y:swim_escape'},'observed_steps'))
 assert.throws(()=>parseCommand({...cmd,target:'dive'},'observed_steps'))
})

test('deep water advances one verified segment, never claims breathing early',async()=>{
 const f=fixture({map:p=>p.y<0?'stone':p.y<12?'water':'air'})
 assert.equal(swimWire(f.bot,f.columns).escape,'surface')
 assert.equal(await f.run('surface'),false)
 assert.equal(swimWire(f.bot,f.columns).submerged,true)
 assert.ok(f.entity.position.y>=2)
 assert.deepEqual(f.counts(),{dispatch:1,release:1,current:true})
 for(let i=0;i<8&&swimWire(f.bot,f.columns).submerged;i++){
   assert.equal(swimWire(f.bot,f.columns).escape,'surface')
   await f.run('surface')
   assert.ok(f.clear())
 }
 assert.equal(swimWire(f.bot,f.columns).submerged,false)
 assert.ok(f.entity.position.y>=10.3)
 assert.equal(f.counts().dispatch,f.counts().release)
})
test('high roof permits only a known prefix with stopping room, not pushing into roof',async()=>{
 const f=fixture({map:p=>p.y<0||p.y===5?'stone':p.y<5?'water':'air'})
 assert.equal(swimWire(f.bot,f.columns).escape,'surface')
 assert.equal(await f.run('surface'),false)
 assert.ok(f.entity.position.y>=2&&f.entity.position.y<3)
 assert.equal(swimWire(f.bot,f.columns).submerged,true)
 assert.equal(swimWire(f.bot,f.columns).escape,null)
 assert.equal(f.counts().dispatch,1)
 assert.ok(f.clear())
})
test('blocked overhead may move laterally only to an observed upward column',async()=>{
 const f=fixture({pose:new Vec3(.5,1,.5),map:p=>p.y<0?'stone':p.y===3&&p.z>=0?'stone':p.y<6?'water':'air'})
 assert.equal(swimWire(f.bot,f.columns).escape,'surface')
 assert.equal(await f.run('surface'),false)
 assert.ok(f.entity.position.z<-.8)
 assert.equal(swimWire(f.bot,f.columns).submerged,true)
 assert.deepEqual(f.counts(),{dispatch:1,release:1,current:true})
 assert.ok(f.clear())
 // Residual lateral velocity may settle before the next positive grant.
 for(let i=0;i<8&&swimWire(f.bot,f.columns).escape!=='surface';i++)f.tick()
 assert.equal(swimWire(f.bot,f.columns).escape,'surface')
 assert.equal(await f.run('surface'),true)
 assert.equal(swimWire(f.bot,f.columns).submerged,false)
})
test('blocked overhead cannot escape through an unobserved lateral column',async()=>{
 const f=fixture({pose:new Vec3(.5,1,.5),loaded:p=>p.z>=0,
   map:p=>p.y<0?'stone':p.y===3&&p.z>=0?'stone':p.y<6?'water':'air'})
 assert.equal(swimWire(f.bot,f.columns).escape,null)
 assert.equal(await f.run('surface'),false)
 assert.equal(f.counts().dispatch,0)
 assert.ok(f.clear())
})
test('a changing lateral path is retired, not blindly advanced',async()=>{
 let blocked=false
 const f=fixture({pose:new Vec3(.5,1,.5),map:p=>p.y<0?'stone':
   p.y===3&&p.z>=0?'stone':blocked&&p.z===-1&&p.y===1?'stone':p.y<6?'water':'air'})
 assert.equal(swimWire(f.bot,f.columns).escape,'surface')
 assert.equal(await f.run('surface',i=>{if(i===1)blocked=true}),false)
 assert.equal(f.counts().dispatch,1)
 assert.equal(f.counts().release,1)
 assert.ok(f.clear())
 assert.equal(swimWire(f.bot,f.columns).escape,null)
})
test('unknown outer column does not block known short rise, or grant blind movement',async()=>{
 const f=fixture({loaded:p=>p.y<5,map:p=>p.y<0?'stone':'water'})
 assert.equal(swimWire(f.bot,f.columns).escape,'surface')
 assert.equal(await f.run('surface'),false)
 assert.ok(f.entity.position.y>=1)
 assert.ok(f.clear())
 assert.equal(swimWire(f.bot,f.columns).escape,null)
})
test('non-source water stays unqualified even if physics permits a rise',async()=>{
 const flowing=registry.blocksByName.water.minStateId+1
 assert.notEqual(Block.fromStateId(flowing,0).getProperties().level,0)
 const f=fixture({map:p=>p.y<0?'stone':p.y<3?flowing:'air'})
 assert.equal(swimWire(f.bot,f.columns).escape,null)
 assert.equal(swimWire(f.bot,f.columns).escape_status,'UNQUALIFIED')
 assert.equal(await f.run('surface'),false)
 assert.equal(f.counts().dispatch,0)
 f.bot.setControlState('jump',true)
 for(let i=0;i<100&&f.entity.position.y<1.5;i++)f.tick()
 f.bot.clearControlStates()
 f.bot.jumpQueued=false
 assert.ok(f.entity.position.y>=1.5)
})

test('deep roof-edge rejects the actual upward sweep and selects the qualified lateral segment',async()=>{
 const f=fixture({pose:new Vec3(1.3915022771,1.1870882553,-.3),yaw:4.12699081699,
   map:p=>p.y<0||p.y===3&&p.z>=0?'stone':p.y<14?'water':'air'})
 f.entity.velocity=new Vec3(0,-.025,0)
 assert.equal(swimWire(f.bot,f.columns).escape,'surface')
 const former=f.entity.position.clone()
 assert.equal(await f.run('surface'),false)
 assert.equal(swimWire(f.bot,f.columns).submerged,true)
 assert.ok(f.entity.position.z<former.z-.5)
 assert.ok(f.clear())
 assert.deepEqual(f.counts(),{dispatch:1,release:1,current:true})
 for(let attempts=0;attempts<15&&swimWire(f.bot,f.columns).submerged;attempts++){
   for(let i=0;i<8&&swimWire(f.bot,f.columns).escape!=='surface';i++)f.tick()
   assert.equal(swimWire(f.bot,f.columns).escape,'surface')
   await f.run('surface')
   assert.ok(f.clear())
 }
 assert.equal(swimWire(f.bot,f.columns).submerged,false)
 assert.equal(f.counts().dispatch,f.counts().release)
})

test('verified level full-cube bottom supports lateral escape with downward momentum',async()=>{
 const f=fixture({pose:new Vec3(.5,0,.5),yaw:Math.PI/2,
   map:p=>p.y<0||p.y===3&&p.z>=0?'stone':p.y<9?'water':'air'})
 f.entity.velocity=new Vec3(0,-.025,0)
 assert.equal(swimWire(f.bot,f.columns).escape,'surface')
 assert.equal(await f.run('surface'),false)
 assert.equal(f.entity.position.y,0)
 assert.ok(f.entity.position.z<-.8)
 assert.equal(swimWire(f.bot,f.columns).submerged,true)
 assert.ok(f.clear())
 for(let attempts=0;attempts<10&&swimWire(f.bot,f.columns).submerged;attempts++){
   for(let i=0;i<8&&swimWire(f.bot,f.columns).escape!=='surface';i++)f.tick()
   assert.equal(swimWire(f.bot,f.columns).escape,'surface')
   await f.run('surface')
   assert.ok(f.clear())
 }
 assert.equal(swimWire(f.bot,f.columns).submerged,false)
 assert.equal(f.counts().dispatch,f.counts().release)
})

test('unverified, incomplete or unsafe bottom does not waive the downward clearance margin',async()=>{
 for(const mode of ['unknown','hole','partial','hazard','foot-solid']){
   const f=fixture({pose:new Vec3(.5,0,.5),yaw:Math.PI/2,
     loaded:p=>mode!=='unknown'||p.y!==-1||p.z!==-1,
     map:p=>{
       if(p.y===-1&&p.z===-1){
         if(mode==='hole')return 'water'
         if(mode==='partial')return 'stone_slab'
         if(mode==='hazard')return 'magma_block'
       }
       if(mode==='foot-solid'&&p.y===0&&p.z===-1)return 'stone'
       return p.y<0||p.y===3&&p.z>=0?'stone':p.y<9?'water':'air'
     }})
   assert.equal(swimWire(f.bot,f.columns).escape,null,mode)
   assert.equal(await f.run('surface'),false,mode)
   assert.equal(f.counts().dispatch,0,mode)
   assert.ok(f.clear(),mode)
 }
})

test('lateral authority retires when formerly verified support ceases to be safe',async()=>{
 let changed=false
 const f=fixture({pose:new Vec3(.5,0,.5),yaw:Math.PI/2,
    map:p=>changed&&p.y===-1&&p.z===-1?'magma_block':
            p.y<0||p.y===3&&p.z>=0?'stone':p.y<9?'water':'air'})
 assert.equal(swimWire(f.bot,f.columns).escape,'surface')
 assert.equal(await f.run('surface',i=>{if(i===1)changed=true}),false)
 assert.equal(swimWire(f.bot,f.columns).submerged,true)
 assert.ok(f.clear())
 assert.deepEqual(f.counts(),{dispatch:1,release:1,current:true})
})

function floodedJourney({blocked=()=>false,loaded=()=>true,ticks=45}={}){
 const f=fixture({pose:new Vec3(.5,0,.5),loaded,map:p=>blocked(p)?'stone':p.y<0?'stone':p.z>=2&&p.y===3?'stone':p.z>=2&&p.y<3?'water':p.y<1?'water':'air'})
 assert.equal(swimWire(f.bot,f.columns).submerged,false)
 f.bot.setControlState('back',true)
 for(let i=0;i<ticks;i++){f.tick();swimWire(f.bot,f.columns)}
 f.bot.clearControlStates()
 for(let i=0;i<10;i++){f.tick();swimWire(f.bot,f.columns)}
 return f
}
test('observed flooded journey can return to the last breathable approach under roof',async()=>{
 const f=floodedJourney()
 const initial=swimWire(f.bot,f.columns)
 assert.equal(initial.submerged,true,JSON.stringify([initial,f.entity.position]))
 assert.equal(initial.return_status,'QUALIFIED',JSON.stringify([initial,f.entity.position]))
 const start=f.entity.position.z
 let air=false
 for(let i=0;i<16&&!air;i++){
   for(let j=0;j<15&&swimWire(f.bot,f.columns).escape!=='surface';j++)f.tick()
   if(swimWire(f.bot,f.columns).escape!=='surface')break
   air=await f.run('surface',()=>swimWire(f.bot,f.columns))
   assert.ok(f.clear())
 }
 assert.ok(f.entity.position.z<start-1,JSON.stringify([swimWire(f.bot,f.columns),f.entity.position]))
 assert.equal(swimWire(f.bot,f.columns).submerged,false,JSON.stringify([swimWire(f.bot,f.columns),f.entity.position]))
 assert.equal(swimWire(f.bot,f.columns).submerged,false)
 assert.equal(f.counts().dispatch,f.counts().release)
})

test('a prior observed trace is not a grant through new obstruction or unknown',async()=>{
 for(const kind of ['obstruction','unknown']){
   let blockedAt=null
   const f=floodedJourney({blocked:p=>kind==='obstruction'&&p.z===blockedAt&&p.y>=0&&p.y<=2,
     loaded:p=>kind!=='unknown'||p.z!==blockedAt})
   assert.equal(swimWire(f.bot,f.columns).return_status,'QUALIFIED')
   blockedAt=Math.floor(f.entity.position.z)-1
   for(let i=0;i<8;i++){
     if(swimWire(f.bot,f.columns).escape!=='surface')break
     assert.equal(await f.run('surface',()=>swimWire(f.bot,f.columns)),false)
     assert.ok(f.clear())
   }
   assert.equal(swimWire(f.bot,f.columns).submerged,true)
   assert.ok(f.entity.position.z>=blockedAt+1-.32)
   assert.equal(f.counts().dispatch,f.counts().release)
 }
})
test('trace requires continuous current actor and observed air, retires on reset/gap/bound',()=>{
 const noHistory=fixture({map:p=>p.y<0||p.y===3?'stone':p.y<3?'water':'air'})
 assert.equal(swimWire(noHistory.bot,noHistory.columns).return_status,'NONE')
 for(const invalid of ['explicit','epoch','actor','gap','contradictory']){
   const f=floodedJourney()
   assert.equal(swimWire(f.bot,f.columns).return_status,'QUALIFIED')
   if(invalid==='explicit')clearSwimHistory(f.bot)
   if(invalid==='epoch')f.columns.epoch=()=>2
   if(invalid==='actor')f.bot.entity={...f.bot.entity}
   if(invalid==='contradictory')f.entity.isInWater=false
   if(invalid==='gap')f.entity.position.z+=1.5 // negative continuity injection, not a witnessed journey
   assert.equal(swimWire(f.bot,f.columns).return_status,'NONE')
   if(invalid==='contradictory'){
     f.entity.isInWater=true
     assert.equal(swimWire(f.bot,f.columns).return_status,'NONE')
   }
 }
 const f=floodedJourney({ticks:1400})
 assert.equal(swimWire(f.bot,f.columns).submerged,true)
 assert.equal(swimWire(f.bot,f.columns).return_status,'NONE')
})

// Exercise the production bridge dispatcher and real pinned CPU physics.
// It must correlate the original witness and low oxygen, not invent air
// from an accepted/released short jump command.
const bridgeSource=readFileSync(new URL('./bridge.mjs',import.meta.url),'utf8')
const bridgeEntry=bridgeSource.slice(bridgeSource.indexOf('function emitEffectResult (command'),
  bridgeSource.indexOf('\nfunction handleShutdown ()'))
function emergencyBridge(f,{beforeOxygen=4,currentOxygen=4,target='surface',stale=false,emergency=true,observe=false}={}){
  const {bot,columns}=f, actor=entityBinding(bot.entity,1)
  Object.assign(bot,{health:20,targetDigBlock:null,usingHeldItem:false,
    _client:{state:'play',ended:false,serializer:{writable:true},socket:{writable:true,destroyed:false}}})
  bot.inventory.selectedItem=null
  const witness=captureProbeWitness(bot,stale?'old:before':'run:before',{food:20,inventory:[]},null,actor)
  witness.waterState=swimWire(bot,columns)
  witness.oxygenLevel=beforeOxygen
  const command=parseCommand({type:'effect',action_id:'run:swim_escape',effect:'swim_escape',witness:'run:before',target,...(emergency?{emergency:true}:{})},'observed_steps')
  const pulse={active:()=>false}
  const fence=bodyFence(bot,pulse,()=>1);fence.admit(actor,false)
  const receipts=[]
  const env={bot,columns,actor,witness,fence,step:{},corridor:null,SWIM_EFFECT,BRACE_EFFECT:'brace_item',
    swimWire,swimEscape,emergencySwimEscape,sameEntity,movePulse:pulse,controlsReleased,terminalAuthorityEffects,
    seenActionIds:new Set(),emit:(kind,payload)=>receipts.push({kind,...payload}),
    spawned:true,pulseReady:true,closing:false,ended:false,parentGone:false,bodyAborted:false,nativeErrorVersion:0,
    sleep:null,config:{},freshInventory:{currentSelf:()=>true,handKnown:()=>true,oxygenLevel:()=>currentOxygen}}
  const handle=new Function(...Object.keys(env),bridgeEntry+'\nreturn handleEffect;')(...Object.values(env))
  return {receipts,witness,async run(){
    fence.capture(command);fence.begin()
    try{
      const promise=handle(command)
      let ticks=0
      for(;ticks<170&&bot.listenerCount('physicsTick');ticks++){f.tick();if(observe)swimWire(bot,columns)}
      await promise
      assert.equal(bot.listenerCount('physicsTick'),0)
      return ticks
    }finally{fence.end()}
  },release:()=>fence.effectProof('run:effect_release:swim_escape',actor)}
}
test('low oxygen accepts one short actual jump with no ordinary route or clear stance',async()=>{
  for(const make of [
    ()=>fixture({loaded:p=>p.y<2,map:p=>p.y<0?'stone':'water'}),
    ()=>{const f=fixture({map:p=>p.y<0?'stone':'water'});f.entity.velocity=new Vec3(.3,-.08,0);return f}
  ]){
    const f=make(),bridge=emergencyBridge(f,{beforeOxygen:5.9,currentOxygen:5.6})
    assert.equal(bridge.witness.waterState.escape,null)
    const ticks=await bridge.run()
    assert.ok(ticks>0&&ticks<=4)
    assert.equal(bridge.receipts.length,1)
    assert.equal(bridge.receipts[0].result,'applied')
    assert.equal(bridge.receipts[0].authority_released,true)
    assert.equal(f.clear(),true)
    assert.equal(bridge.release().action_id,'run:swim_escape')
    assert.notEqual(swimWire(f.bot,f.columns).submerged,false)
  }
})
test('low oxygen still refuses a witnessed immediate roof or lava and stale scope',async()=>{
  for(const [f,opts] of [
    [fixture({map:p=>p.y<0?'stone':p.y===2?'stone':'water'}),{}],
    [fixture({map:p=>p.y<0?'stone':p.y===2?'lava':'water'}),{}],
    [fixture({loaded:p=>p.y<2}),{currentOxygen:12}],
    [fixture({loaded:p=>p.y<2}),{beforeOxygen:null}],
    [fixture({loaded:p=>p.y<2}),{stale:true}],
    [fixture({loaded:p=>p.y<2}),{currentOxygen:null}],
    [fixture({loaded:p=>p.y<2}),{beforeOxygen:NaN}],
  ]){
    const bridge=emergencyBridge(f,opts)
    assert.equal(await bridge.run(),0)
    assert.equal(bridge.receipts[0].result,'rejected')
    assert.notEqual(bridge.receipts[0].authority_released,true)
    assert.equal(f.clear(),true)
    assert.equal(bridge.release(),null)
  }
})
test('a roof may retain the existing physically qualified lateral escape option', async()=>{
  const f=fixture({pose:new Vec3(.5,1,.5),map:p=>p.y<0?'stone':p.y===3&&p.z>=0?'stone':p.y<6?'water':'air'})
  const bridge=emergencyBridge(f)
  assert.ok(await bridge.run()>4)
  assert.equal(bridge.receipts[0].result,'applied') // qualified bounded input, not air
  assert.equal(swimWire(f.bot,f.columns).submerged,true)
  assert.ok(f.entity.position.z<-.8)
  assert.equal(f.clear(),true)
})
test('emergency jump does not overwrite a live old controller or clear a retired body',async()=>{
  const occupied=fixture()
  occupied.bot.setControlState('forward',true)
  assert.equal(await occupied.emergency(),false)
  assert.deepEqual(occupied.counts(),{dispatch:0,release:0,current:true})
  assert.equal(occupied.bot.getControlState('forward'),true)
  const retired=fixture()
  const promise=retired.emergency()
  assert.equal(retired.counts().dispatch,1)
  retired.retire()
  retired.bot.emit('physicsTick')
  assert.equal(await promise,true)
  assert.equal(retired.counts().release,0) // native cannot certify a retired writer
  assert.equal(retired.bot.listenerCount('physicsTick'),0)
})

test('a fresh repeated lower-oxygen pulse advances through known deep water',async t=>{
  const f=fixture({map:p=>p.y<0?'stone':p.y<4?'water':'air'})
  let physicsTicks=0
  for(let attempts=0;attempts<30&&swimWire(f.bot,f.columns).submerged===true;attempts++){
    const promise=f.emergency()
    for(let i=0;i<4&&f.bot.listenerCount('physicsTick');i++){physicsTicks++;f.tick()}
    assert.equal(await promise,true)
    assert.equal(f.clear(),true)
    // Simulated effect-readback interval; no second writer overlaps.
    for(let idle=0;idle<10&&swimWire(f.bot,f.columns).submerged===true;idle++){physicsTicks++;f.tick()}
  }
  assert.equal(swimWire(f.bot,f.columns).submerged,false,JSON.stringify(f.entity.position))
  assert.equal(f.counts().dispatch,f.counts().release)
  t.diagnostic(`simulated physics ticks=${physicsTicks}, pulses=${f.counts().dispatch}`)
  assert.ok(physicsTicks<=200)
})

test('new witnessed hazard during an emergency pulse ends just that writer',async()=>{
  let roof=false
  const f=fixture({map:p=>p.y<0?'stone':roof&&p.y===2?'stone':'water'})
  const promise=f.emergency()
  assert.equal(f.counts().dispatch,1)
  roof=true
  f.tick()
  assert.equal(await promise,true)
  assert.equal(f.counts().release,1)
  assert.equal(f.clear(),true)
  assert.equal(f.bot.listenerCount('physicsTick'),0)
  assert.notEqual(swimWire(f.bot,f.columns).submerged,false)
})

test('crouching eyes remain submerged despite the standing offset being in air',async()=>{
  const f=fixture({pose:new Vec3(.5,.5,.5),map:p=>p.y<0?'stone':p.y<2?'water':'air'})
  Object.assign(f.entity,{height:1.5,eyeHeight:1.27})
  assert.equal(swimWire(f.bot,f.columns).submerged,true)
  assert.equal(f.bot.blockAt(f.entity.position.offset(0,1.62,0)).name,'air')
  const bridge=emergencyBridge(f)
  assert.ok(await bridge.run()>0)
  assert.equal(bridge.receipts[0].result,'applied')
  assert.equal(f.clear(),true)
})
test('a valid smaller simulated pose may receive jump without the old height threshold',async()=>{
  const f=fixture({map:p=>p.y<0?'stone':p.y<3?'water':'air'})
  Object.assign(f.entity,{height:.6,eyeHeight:.4})
  assert.equal(swimWire(f.bot,f.columns).submerged,true)
  // The pinned physics model itself still uses the standing collision box;
  // this only tests the input and observed-eye boundary, not crawl physics.
  const bridge=emergencyBridge(f)
  assert.ok(await bridge.run()>0)
  assert.equal(bridge.receipts[0].result,'applied')
  assert.equal(f.clear(),true)
})


test('ordinary surface command continues fresh qualified segments under one writer even at low oxygen', async()=>{
  for(const depth of [3, 6, 9, 12, 14]){
    const f=fixture({map:p=>p.y<0?'stone':p.y<depth?'water':'air'})
    const bridge=emergencyBridge(f,{beforeOxygen:4,currentOxygen:4,emergency:false})
    const ticks=await bridge.run()
    assert.ok(ticks>4&&ticks<155, `depth=${depth}, ticks=${ticks}`)
    assert.equal(bridge.receipts[0].result,'applied', `depth=${depth}, y=${f.entity.position.y}`)
    assert.equal(swimWire(f.bot,f.columns).submerged,false)
    assert.equal(bridge.receipts[0].authority_released,true)
    assert.ok(f.clear())
    assert.notEqual(bridge.release(),null)
  }
})
test('ordinary surface under a roof moves to a qualified adjacent ascent and then reaches air', async()=>{
  const f=fixture({pose:new Vec3(.5,1,.5),map:p=>p.y<0?'stone':p.y===3&&p.z>=0?'stone':p.y<6?'water':'air'})
  const bridge=emergencyBridge(f,{beforeOxygen:15,currentOxygen:15,emergency:false})
  assert.ok(await bridge.run()>4)
  assert.equal(bridge.receipts[0].result,'applied')
  assert.equal(swimWire(f.bot,f.columns).submerged,false)
  assert.ok(f.entity.position.z<-.8)
  assert.ok(f.clear())
})
test('ordinary surface never becomes an emergency based solely on low oxygen', async()=>{
  for(const emergency of [false,true]){
    const f=fixture({loaded:p=>p.y<2,map:p=>p.y<0?'stone':'water'})
    const bridge=emergencyBridge(f,{emergency,beforeOxygen:4,currentOxygen:4})
    const ticks=await bridge.run()
    assert.equal(bridge.receipts[0].result,emergency?'applied':'rejected')
    assert.equal(ticks>0,emergency)
    assert.notEqual(swimWire(f.bot,f.columns).submerged,false)
    assert.ok(f.clear())
  }
})
test('ordinary surface remains bounded for unknown or deep water, without claiming air',async()=>{
  for(const make of [
    ()=>fixture({map:p=>p.y<0?'stone':'water',loaded:p=>p.y<6}),
    ()=>fixture({map:p=>p.y<0?'stone':'water'}),
  ]){
    const f=make(),bridge=emergencyBridge(f,{emergency:false,beforeOxygen:15,currentOxygen:15})
    const ticks=await bridge.run()
    assert.ok(ticks>4&&ticks<=155)
    assert.equal(bridge.receipts[0].result,'rejected')
    assert.equal(bridge.receipts[0].authority_released,true)
    assert.equal(swimWire(f.bot,f.columns).submerged,true)
    assert.ok(f.clear())
    assert.notEqual(bridge.release(),null)
  }
})
test('emergency wire is explicit, surface-only, and refuses false or nonboolean fields',()=>{
 const cmd={type:'effect',action_id:'x:swim_escape',effect:'swim_escape',witness:'x:before',target:'surface'}
 assert.deepEqual(parseCommand({...cmd,emergency:true},'observed_steps'),{...cmd,emergency:true})
 for(const emergency of [false,1,'true',null])
   assert.throws(()=>parseCommand({...cmd,emergency},'observed_steps'))
 assert.throws(()=>parseCommand({...cmd,target:'shore',emergency:true},'observed_steps'))
})


test('ordinary follows an actually traversed flooded route to known air under the same writer',async()=>{
 const f=floodedJourney()
 assert.equal(swimWire(f.bot,f.columns).return_status,'QUALIFIED')
 const initial=f.entity.position.z
 const bridge=emergencyBridge(f,{emergency:false,beforeOxygen:14,currentOxygen:14,observe:true})
 assert.ok(await bridge.run()>4)
 assert.equal(bridge.receipts[0].result,'applied',JSON.stringify([f.entity.position,swimWire(f.bot,f.columns)]))
 assert.equal(swimWire(f.bot,f.columns).submerged,false)
 assert.ok(f.entity.position.z<initial-1)
 assert.ok(f.clear())
})

test('ordinary ascent stress: observed depths, oxygen, and writer-released outcomes',async()=>{
 let n=0,surfaced=0,released=0
 for(const depth of [3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,20,25])
   for(const oxygen of [0,4,5.9,6,10,15,19])
     for(const known of [true,false]){
       const cutoff=Math.max(4,Math.floor(depth/2))
       const f=fixture({map:p=>p.y<0?'stone':p.y<depth?'water':'air',loaded:p=>known||p.y<cutoff})
       const began=swimWire(f.bot,f.columns).escape==='surface'
       const bridge=emergencyBridge(f,{beforeOxygen:oxygen,currentOxygen:oxygen,emergency:false})
       const ticks=await bridge.run()
       const receipt=bridge.receipts[0]
       assert.ok(ticks<=155)
       assert.ok(f.clear(),`depth=${depth} oxygen=${oxygen} known=${known}`)
       assert.equal(receipt.authority_released===true,began)
       if(began)released++
       if(receipt.result==='applied'){
         assert.equal(swimWire(f.bot,f.columns).submerged,false)
         surfaced++
       }else assert.notEqual(swimWire(f.bot,f.columns).submerged,false)
       if(known&&depth<=16)assert.equal(receipt.result,'applied')
       if(!known)assert.equal(receipt.result,'rejected')
       n++
     }
 console.log(`ordinary ascent matrix cases=${n}, confirmed_air=${surfaced}, released=${released}`)
 assert.equal(n,252)
})
