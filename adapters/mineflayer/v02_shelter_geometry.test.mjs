import assert from 'node:assert/strict'
import test from 'node:test'
import { createRequire } from 'node:module'
import { shelterGeometry } from './v02_shelter_geometry.mjs'
const require=createRequire(import.meta.url)
const pinned=createRequire(require.resolve('mineflayer/package.json'))
const { Vec3 }=pinned('vec3')
const registry=pinned('prismarine-registry')('1.21.8')
const Block=pinned('prismarine-block')(registry)
const key=p=>`${p.x}:${p.y}:${p.z}`
function fixture(){
  const cells=new Map(), unknown=new Set(), reads=new Set()
  let epoch=1
  const bot={registry,entity:{onGround:true,position:new Vec3(.5,0,.5)},
    blockAt(p){assert.ok(!unknown.has(key(p)));reads.add(key(p));const block=Block.fromStateId(registry.blocksByName[cells.get(key(p))??(p.y===-1?'stone':'air')].defaultState,0);return Object.assign(block,{position:p})}}
  const columns={level:()=> 'minecraft:overworld',epoch:()=>epoch,has:p=>!unknown.has(key(p))}
  return {bot,columns,unknown,reads, set:(x,y,z,name)=>cells.set(`${x}:${y}:${z}`,name), read:()=>shelterGeometry(bot,columns), change:()=>epoch++}
}
function rockRoom(f){
  for(let x=-1;x<=1;x++)for(let z=-1;z<=1;z++){
    f.set(x,2,z,'stone')
    if(Math.abs(x)===1||Math.abs(z)===1)for(let y=0;y<=1;y++) f.set(x,y,z,'stone')
  }
}
test('flat natural surface: known local floor/headroom, explicitly bounded open component, no cover claim',()=>{
  const f=fixture(), s=f.read()
  assert.equal(s.floor,true);assert.equal(s.headroom,true);assert.equal(s.cover,false)
  assert.equal(s.connected.length,25);assert.equal(s.boundary.length,20)
  assert.ok(s.boundary.every(b=>b.state==='EDGE'));assert.ok(f.reads.size<=150)
  assert.deepEqual(Object.keys(s),['level','epoch','anchor','floor','headroom','cover','connected','boundary','fixtures'])
})
test('naturally formed cave geometry: rock full walls and overhead cover are facts, not home ownership or safety',()=>{
  const f=fixture();rockRoom(f); const s=f.read()
  assert.equal(s.cover,true);assert.deepEqual(s.connected,[[0,0,0]])
  assert.equal(s.boundary.length,4);assert.ok(s.boundary.every(b=>b.state==='SOLID'))
  assert.equal(s.home,undefined);assert.equal(s.safe,undefined);assert.equal(s.grants,undefined)
})
test('doorway connected to outdoor extent, incomplete wall never asserted as full boundary',()=>{
  const f=fixture();rockRoom(f); for(let y=0;y<=1;y++)f.set(0,y,-1,'air')
  let s=f.read(); assert.ok(s.connected.some(c=>c.join(':')==='0:0:-2'))
  assert.ok(s.boundary.some(b=>b.state==='EDGE'))
  f.set(0,-1,-1,'air'); s=f.read()
  assert.ok(s.boundary.some(b=>b.direction==='north'&&b.state==='OPEN'))
})
test('unloaded rock walls/cover/foot cannot become known positives, and never read unloaded cells',()=>{
  const f=fixture();rockRoom(f)
  f.unknown.add('0:2:0');f.unknown.add('0:0:-1')
  let s=f.read();assert.equal(s.cover,null);assert.ok(s.boundary.some(b=>b.direction==='north'&&b.state==='UNKNOWN'))
  f.unknown.add('0:-1:0');s=f.read();assert.equal(s.floor,null);assert.deepEqual(s.connected,[])
})
test('observed fixtures only; missing one is omitted, replacing scope obtains a fresh observation',()=>{
  const f=fixture();f.set(1,0,0,'crafting_table');f.set(-1,0,0,'chest');f.set(0,0,1,'furnace');f.set(0,0,-1,'white_bed')
  let s=f.read();assert.deepEqual(new Set(s.fixtures.map(x=>x.kind)),new Set(['bed','container','furnace','workstation']))
  f.unknown.add('-1:0:0');f.change();s=f.read();assert.equal(s.epoch,2);assert.ok(!s.fixtures.some(x=>x.kind==='container'))
  f.bot.entity.onGround=false;assert.equal(f.read(),null)
})
test('incremental roof and wall observations on flat terrain do not assert complete residence',()=>{
  const f=fixture()
  const flat=f.read()
  assert.equal(flat.cover,false); assert.equal(flat.connected.length,25)
  // Actual registry blocks are applied by the fixture; no placement grant is
  // implied. The existing Native operation tests prove placement separately.
  f.set(1,0,0,'oak_planks')
  let wall=f.read()
  assert.equal(wall.cover,false)
  assert.ok(wall.boundary.some(row=>row.cell.join(':')==='0:0:0' && row.direction==='east' && row.state==='UNKNOWN'))
  f.set(1,1,0,'oak_planks')
  wall=f.read()
  assert.ok(wall.boundary.some(row=>row.cell.join(':')==='0:0:0' && row.direction==='east' && row.state==='SOLID'))
  f.set(0,2,0,'oak_planks')
  const roof=f.read()
  assert.equal(roof.cover,true)
  assert.ok(roof.boundary.some(row=>row.state==='EDGE'))
  assert.equal(roof.safe,undefined); assert.equal(roof.home,undefined)
})
