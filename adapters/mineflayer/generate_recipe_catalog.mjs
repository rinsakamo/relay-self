// Immutable neutral production relations from pinned Minecraft registry.
// Match the ordinary loaded table operator's supported shape and delta subset.
import {createRequire} from 'node:module'
import {writeFileSync} from 'node:fs'
const require=createRequire(import.meta.url)
const registry=require('prismarine-registry')('1.21.8')
const valid=n=>typeof n==='string'&&/^[a-z][a-z0-9_]{0,63}$/.test(n)
const result=[]
for(const [id,variants] of Object.entries(registry.recipes)){
  const item=registry.items[id]
  if(!item||!valid(item.name)||!Array.isArray(variants))continue
  const seen=new Set()
  for(const v of variants){
    if(v.result?.id!==Number(id)||!Number.isSafeInteger(v.result.count)||v.result.count<1||
        v.result.count>item.stackSize||v.result.count>64||v.outShape||v.result.id===0)continue
    const parts=Array.isArray(v.inShape)&&v.inShape.length<=3&&v.inShape.every(row=>Array.isArray(row)&&row.length<=3)
      ?v.inShape.flat().filter(x=>x!==null):Array.isArray(v.ingredients)&&v.ingredients.length<=9?v.ingredients:null
    if(!parts?.length||parts.some(n=>!Number.isSafeInteger(n)||n<=0||n===Number(id)||!valid(registry.items[n]?.name)))continue
    const costs=new Map()
    for(const n of parts){const name=registry.items[n].name;costs.set(name,(costs.get(name)??0)+1)}
    if(costs.size>8)continue
    const inputs=[...costs].sort((a,b)=>a[0].localeCompare(b[0],'en'))
    const key=JSON.stringify([inputs,v.result.count])
    if(seen.has(key))continue
    seen.add(key)
    result.push({rule_id:'registry:table:'+item.name+':'+seen.size,operation:'TABLE_CRAFT',
                 product:item.name,ingredients:inputs,produced:v.result.count})
  }
}
result.sort((a,b)=>a.rule_id.localeCompare(b.rule_id,'en'))
writeFileSync(new URL('../../src/relay_v02/world_profiles/minecraft_table_recipes.json',import.meta.url),JSON.stringify({minecraft:'1.21.8',rules:result},null,2)+'\n')
console.log(result.length)
