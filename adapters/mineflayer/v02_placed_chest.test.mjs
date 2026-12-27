import assert from 'node:assert/strict'
import test from 'node:test'
import {EventEmitter} from 'node:events'
import {nativePlacedChest} from './v02_placed_chest.mjs'
class Vec {constructor(x,y,z){Object.assign(this,{x,y,z})} scaled(n){return new Vec(this.x*n,this.y*n,this.z*n)} offset(x,y,z){return new Vec(this.x+x,this.y+y,this.z+z)}}
const site={level:'minecraft:overworld',epoch:1,x:-1,y:64,z:3,material:'chest'}
function fixture(inject=true){
 const bot=new EventEmitter(),client=new EventEmitter();client.state='play'
 Object.assign(bot,{_client:client,world:{},entity:{id:5,position:new Vec(0,64,0)},health:20,game:{gameMode:'survival'},currentWindow:{id:7}})
 let owner='5:1:1',epoch=1,level=site.level,loaded=true,state=123,type='single',name='chest'
 bot.blockAt=p=>({position:p,stateId:state,name,getProperties:()=>({type})})
 const columns={level:()=>level,epoch:()=>epoch,has:()=>loaded}
 const tracker=nativePlacedChest(bot,columns,()=>owner)
 if(inject)bot.emit('inject_allowed')
 const receipt={scope:owner,actor:5,window:7,shape:{kind:'chest',top:27,size:63},target:{kind:'chest',level,cell:[-1,64,3]}}
 return {bot,client,tracker,receipt,record:()=>tracker.recordPlacement(site,owner),
 set:(key,v)=>{if(key==='owner')owner=v;if(key==='epoch')epoch=v;if(key==='level')level=v;if(key==='loaded')loaded=v;if(key==='state')state=v;if(key==='type')type=v;if(key==='name')name=v}}
}
test('positive placement and exact verified current single holder required',()=>{
 const f=fixture();assert.equal(f.tracker.matchesHolder(f.receipt),false)
 assert.equal(f.record(),true);assert.equal(f.tracker.matchesHolder(f.receipt),true)
 for(const r of [{...f.receipt,scope:'old'},{...f.receipt,actor:6},{...f.receipt,window:8},{...f.receipt,shape:{kind:'chest',top:54,size:90}},
 {...f.receipt,target:{...f.receipt.target,cell:[0,64,3]}},{...f.receipt,target:{...f.receipt.target,level:'minecraft:nether'}}])assert.equal(f.tracker.matchesHolder(r),false)
 assert.equal(f.tracker.matchesHolder(f.receipt),true)
})
test('no tracking before packet listeners, no non-chest/double/absent block record',()=>{
 assert.equal(fixture(false).record(),false)
 for(const [key,v] of [['loaded',false],['name','air'],['type','left'],['epoch',2]]){const f=fixture();f.set(key,v);assert.equal(f.record(),false)}
 const f=fixture();assert.equal(f.tracker.recordPlacement({...site,material:'dirt'},f.receipt.scope),false)
 assert.equal(f.tracker.recordPlacement(site,'foreign'),false)
})
const variants=[
 ['same blockUpdate',f=>f.bot.emit('blockUpdate',site,{position:site})],
 ['raw exact same state',f=>f.client.emit('block_change',{location:site,type:123})],
 ['raw section exact',f=>f.client.emit('multi_block_change',{chunkCoordinates:{x:-1,y:4,z:0},records:[(123<<12)|(15<<8)|(3<<4)]})],
 ['raw unknown',f=>f.client.emit('multi_block_change',{})],
 ['chunk unload/reload',f=>{f.bot.emit('chunkColumnUnload',new Vec(-16,0,0));f.bot.emit('chunkColumnLoad',new Vec(-16,0,0))}],
 ['full chunk replacement',f=>f.client.emit('map_chunk',{x:-1,z:0})],
 ['raw unload',f=>f.client.emit('unload_chunk',{chunkX:-1,chunkZ:0})],
 ['same coordinate replacement',f=>f.set('state',124)],
 ['double chest',f=>f.set('type','right')],['actor changed',f=>{f.bot.entity={...f.bot.entity}}],
 ['owner changed',f=>f.set('owner','5:2:1')],['epoch changed',f=>f.set('epoch',2)],
 ['world changed',f=>{f.bot.world={}}],['dimension changed',f=>f.set('level','minecraft:nether')],
 ['unqualified chunk',f=>f.set('loaded',false)],['death',f=>f.bot.emit('death')],
 ['respawn',f=>f.client.emit('respawn',{})],['configuration loss',f=>f.client.emit('start_configuration')],
 ['end',f=>f.bot.emit('end')],['client replaced',f=>{f.bot._client=new EventEmitter();f.bot._client.state='play'}],
]
for(const [label,change] of variants)test(`expires permanently: ${label}`,()=>{
 const f=fixture();assert.equal(f.record(),true);change(f)
 // Recheck exact current holder or owner scope. Invalid old state cannot renew.
 assert.equal(f.tracker.qualifies(f.receipt.target,f.receipt.scope),false)
 f.set('owner',f.receipt.scope);f.set('epoch',1);f.set('loaded',true);f.set('state',123);f.set('type','single');f.set('level',site.level)
 assert.equal(f.tracker.qualifies(f.receipt.target,f.receipt.scope),false)
})
test('unrelated loaded column and block changes do not invent invalidation',()=>{
 const f=fixture();assert.equal(f.record(),true)
 f.client.emit('block_change',{location:{x:0,y:64,z:3},type:123})
 f.client.emit('multi_block_change',{chunkCoordinates:{x:-1,y:4,z:0},records:[0]})
 f.client.emit('map_chunk',{x:0,z:0});f.bot.emit('chunkColumnUnload',new Vec(0,0,0))
 assert.equal(f.tracker.matchesHolder(f.receipt),true)
})
