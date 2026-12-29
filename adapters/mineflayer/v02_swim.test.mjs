import assert from 'node:assert/strict'
import {EventEmitter} from 'node:events'
import {createRequire} from 'node:module'
import test from 'node:test'
import {swimWire,swimEscape,clearSwimHistory} from './v02_swim.mjs'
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
 const bot=Object.assign(new EventEmitter(),{entity,entities:{1:entity},registry,physics,version:"1.21.8",inventory:{slots:[],items:()=>[]},game:{gameMode:"survival"},
   jumpQueued:false,jumpTicks:0,fireworkRocketDuration:0,
   setControlState(c,v){controls[c]=v;if(c==='jump'&&v)this.jumpQueued=true},
   getControlState(c){return controls[c]},
   clearControlStates(){for(const c in controls)controls[c]=false},
   blockAt(point){const p=point.floored(),name=map?.(p)??(p.y<0?'stone':p.y<3?'water':'air')
     const b=Block.fromStateId(typeof name==="number"?name:registry.blocksByName[name].defaultState,0);b.position=p;return b}
 })
 const columns={level:()=> 'minecraft:overworld',epoch:()=>1,has:loaded}
 let dispatch=0,release=0,current=true
 const counts=()=>({dispatch,release,current})
 const go=target=>swimEscape(bot,columns,target,()=>current,()=>dispatch++,()=>release++)
 function tick(){physics.simulatePlayer(new PlayerState(bot,controls),{getBlock:bot.blockAt}).apply(bot);bot.emit('physicsTick')}
 const clear=()=>Object.values(controls).every(v=>!v)&&!bot.jumpQueued
 async function run(target,before=()=>{}){
   const p=go(target)
   for(let i=0;i<100&&bot.listenerCount('physicsTick');i++){before(i);tick()}
   const result=await p
   assert.equal(bot.listenerCount('physicsTick'),0)
   return result
 }
 return {bot,columns,entity,counts,go,tick,clear,run,retire:()=>{current=false}}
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
