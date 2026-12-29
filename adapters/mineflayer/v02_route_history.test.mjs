import assert from 'node:assert/strict'
import test from 'node:test'
import { createRequire } from 'node:module'
import { observedRouteHistory, precedingFlatCell } from './v02_route_history.mjs'
const require=createRequire(import.meta.url)
const {Vec3}=require('vec3')
const point=(x,z=0,y=0)=>new Vec3(x,y,z)
test('generic fixed target uses an exact earlier observed cell with no purpose metadata',()=>{
 const bot={entity:{},world:{}}
 let epoch=1
 const columns={level:()=> 'world',epoch:()=>epoch}
 const route=observedRouteHistory({cellwise:true})
 for(const p of [point(.5,.5),point(1,.5),point(1.5,.5),point(1.5,1),point(1.5,1.5)]){
   route.observe(bot,columns,p,{start:true})
 }
 const pose=point(1.5,1.5),target=point(0,0)
 assert.deepEqual(precedingFlatCell(route.get(bot,columns),pose,target),point(1,0))
 assert.equal(precedingFlatCell(route.get(bot,columns),pose,point(0,1)),null)
 route.observe(bot,columns,point(1.5,1),{start:true})
 route.observe(bot,columns,point(1.5,.5),{start:true})
 assert.deepEqual(precedingFlatCell(route.get(bot,columns),point(1.5,.5),target),point(0,0))
 epoch++
 assert.equal(route.get(bot,columns),null)
})
test('observed jump, diagonal or discontinuous displacement cannot create a flat return hint',()=>{
 const bot={entity:{},world:{}},columns={level:()=> 'world',epoch:()=>1}
 for(const next of [point(.9, .9, .5),point(20,.5),point(1.2,1.2)]){
   const route=observedRouteHistory({cellwise:true})
   route.observe(bot,columns,point(.7,.7),{start:true})
   route.observe(bot,columns,next,{start:true})
   assert.equal(precedingFlatCell(route.get(bot,columns),next,point(0,0)),null)
 }
})

test('history accepts the body position contract without clone and fails closed on bare coordinates',()=>{
 class Position {
   constructor(x,y,z){Object.assign(this,{x,y,z})}
   offset(x,y,z){return new Position(this.x+x,this.y+y,this.z+z)}
   floored(){return new Position(Math.floor(this.x),Math.floor(this.y),Math.floor(this.z))}
 }
 const bot={entity:{},world:{}},columns={level:()=> 'world',epoch:()=>1}
 const route=observedRouteHistory({cellwise:true})
 const original=new Position(.5,0,.5)
 route.observe(bot,columns,original,{start:true})
 original.x=123
 route.observe(bot,columns,new Position(1,0,.5),{start:true})
 const current=new Position(1.5,0,.5)
 route.observe(bot,columns,current,{start:true})
 assert.deepEqual(precedingFlatCell(route.get(bot,columns),current,new Position(0,0,0)),new Position(0,0,0))
 assert.equal(precedingFlatCell(route.get(bot,columns),{x:1.5,y:0,z:.5},new Position(0,0,0)),null)
 route.observe(bot,columns,{x:1.5,y:0,z:.6},{start:true})
 assert.equal(route.get(bot,columns),null)
})
