// Reproduce the bounded physical building vocabulary from the pinned registry.
// Registry shape alone cannot certify motion/damage behavior. Exclude physics
// exceptions and active/compound placement; do not prescribe what to build.
import {createRequire} from 'node:module'
import {writeFileSync} from 'node:fs'
const require=createRequire(import.meta.url)
const registry=require('prismarine-registry')('1.21.8')
const geometry=registry.blockCollisionShapes
const full=b=>{
  const shape=geometry.blocks[b.name]
  return shape!==undefined&&(Array.isArray(shape)?shape:[shape]).every(id=>
    JSON.stringify(geometry.shapes[id])==='[[0,0,0,1,1,1]]')
}
// Material physics exceptions, not Self values or build order. Allow only
// ordinary inert axis/variant states plus a furnace's registered single-cell
// block; compound/entity placements stay on their separately witnessed paths.
const exceptional=/^(?:.*(?:_leaves|_concrete_powder|_sand|_gravel|_ice|_pressure_plate|_coral_block|_ore|_sponge|_shulker_box|_command_block|_spawner|_candle|_piston|_sensor|_head|_skull|_door|_trapdoor|_fence|_wall)|sand|gravel|ice|sponge|tnt|magma_block|slime_block|honey_block|soul_sand|soul_soil|redstone_block|observer|dispenser|dropper|piston|sticky_piston|sculk|sculk_catalyst|sculk_shrieker|sculk_sensor|respawn_anchor|bedrock|barrier|light|structure_block|jigsaw|reinforced_deepslate|end_portal_frame|dragon_egg|suspicious_sand|suspicious_gravel|powder_snow|farmland|dried_kelp_block)$/
const ordinary=(b)=>registry.itemsByName[b.name] && Number.isFinite(b.hardness)&&b.hardness>=0&&full(b)&&!exceptional.test(b.name)
const building=registry.blocksArray.filter(b=>ordinary(b)&&
  (b.name==='furnace'||b.name==='crafting_table'||b.states.every(s=>['axis','variant'].includes(s.name))))
  .map(b=>b.name).sort()
// Actual registry's single fixed drop item is a *potential* material, not an
// observed drop. For safe neighboring wall digs, require physical full/stable
// shape and ordinary mining tool family; no ores, fixtures or arbitrary recipes.
const dig=Object.fromEntries(registry.blocksArray.filter(b=>ordinary(b)&&
  b.states.every(s=>['axis','snowy'].includes(s.name)) && ['mineable/pickaxe','mineable/shovel'].includes(b.material) &&
  b.drops.length===1 && registry.items[b.drops[0]] &&
  building.includes(registry.items[b.drops[0]].name))
  .sort((a,b)=>a.name.localeCompare(b.name,'en')).map(b=>[b.name,registry.items[b.drops[0]].name]))
const profile={minecraft:'1.21.8',building,dig}
const dest=new URL('../../src/relay_v02/world_profiles/minecraft_building.json',import.meta.url)
writeFileSync(dest,JSON.stringify(profile,null,2)+'\n')
console.log('building:',building.length,'wall dig:',Object.keys(dig).length)
