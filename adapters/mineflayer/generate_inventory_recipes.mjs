// Pinned two-by-two registry facts, not a list of desired products.
import {createRequire} from 'node:module'
import {readFileSync,writeFileSync} from 'node:fs'
const require=createRequire(import.meta.url)
const r=require('prismarine-registry')('1.21.8')
const valid=n=>typeof n==='string'&&/^[a-z][a-z0-9_]{0,63}$/.test(n)
const result={}
const prior=Object.entries(JSON.parse(readFileSync(new URL('../../src/relay_v02/world_profiles/minecraft_materials.json',import.meta.url),'utf8')).recipes)

for(const [id,variants] of Object.entries(r.recipes)){
  const item=r.items[id]
  if(!item||!valid(item.name))continue
  const seen=new Set()
  for(const v of variants){
    if(v.outShape||v.result?.id!==Number(id)||!Number.isSafeInteger(v.result.count)||v.result.count<1||v.result.count>item.stackSize)continue
    const parts=Array.isArray(v.inShape)&&v.inShape.length<=2&&v.inShape.every(row=>Array.isArray(row)&&row.length<=2)
      ?v.inShape.flat().filter(x=>x!==null):Array.isArray(v.ingredients)&&v.ingredients.length<=4?v.ingredients:null
    if(!parts?.length||parts.some(n=>!Number.isSafeInteger(n)||n<=0||n===Number(id)||!valid(r.items[n]?.name)))continue
    const costs=new Map()
    for(const n of parts){const name=r.items[n].name;costs.set(name,(costs.get(name)??0)+1)}
    const ingredients=[...costs].sort((a,b)=>a[0].localeCompare(b[0],'en'))
    if(ingredients.length===1&&prior.some(([key,row])=>(row.product??key)===item.name&&row.material===ingredients[0][0]&&row.consumed===ingredients[0][1]&&row.produced===v.result.count))continue
    const signature=JSON.stringify([ingredients,v.result.count]);if(seen.has(signature))continue;seen.add(signature)
    result[item.name+'#mix'+seen.size]={product:item.name,ingredients,produced:v.result.count}
  }
}
writeFileSync(new URL('../../src/relay_v02/world_profiles/minecraft_inventory_recipes.json',import.meta.url),JSON.stringify(result,null,2)+'\n')
console.log(Object.keys(result).length)
