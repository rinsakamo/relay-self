import assert from 'node:assert/strict'
import {EventEmitter} from 'node:events'
import {createRequire} from 'node:module'
import test from 'node:test'
import {swimWire,swimEscape} from './v02_swim.mjs'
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
     const b=Block.fromStateId(registry.blocksByName[name].defaultState,0);b.position=p;return b}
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
 assert.deepEqual(swimWire(f.bot,f.columns),{submerged:true,in_water:true,grounded:false,escape:'surface'})
 assert.equal(await f.run('surface'),true)
 assert.equal(swimWire(f.bot,f.columns).submerged,false)
 assert.ok(f.entity.position.y>1.3)
 assert.equal(f.clear(),true)
 assert.deepEqual(f.counts(),{dispatch:1,release:1,current:true})
})
test('roofed/unknown/lava/deeper-than-bound do not grant ascent',async()=>{
 for(const f of [
  fixture({map:p=>p.y===3?'stone':p.y<0?'stone':p.y<3?'water':'air'}),
  fixture({loaded:p=>p.y<3}),
  fixture({map:p=>p.y===3?'lava':p.y<0?'stone':p.y<3?'water':'air'}),
  fixture({map:p=>p.y<0?'stone':p.y<12?'water':'air'}),
 ]){
  assert.equal(swimWire(f.bot,f.columns).escape,null)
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
