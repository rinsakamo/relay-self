import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { createHash } from 'node:crypto'
import { createRequire } from 'node:module'
import { clientLanguages, publicDisplayNames } from './v02_display_names.mjs'

const require=createRequire(import.meta.url)
const registry=require('minecraft-data')('1.21.8')
const sample={health:20,actor:{entity_id:10,spawn_seq:1},readiness:{hand:true,nearby:true},
  inventory:[{name:'bread',count:1},{name:'oak_planks',count:2},{name:'apple',count:0}],
  nearby_entities:[{name:'cow',entity_type:'mob'},{name:'player',entity_type:'player'}],
  observed_objects:{blocks:[{block:'oak_log'}],drops:[{item:'carrot'}]}}
const project=(snapshot=sample,extra=[])=>publicDisplayNames(snapshot,registry,'1.21.8',extra)
test('actual versioned registry yields only positively seen public display names',()=>{
  const rows=project(), ids=rows.map(r=>r.kind+':'+r.subject)
  assert.deepEqual(ids,['item:bread','item:oak_planks','entity:cow','item:carrot','block:oak_log'])
  assert.equal(rows[0].text,registry.language['item.minecraft.bread'])
  assert.equal(rows[1].text,registry.language['block.minecraft.oak_planks'])
  assert(rows.every(r=>r.language==='en_us'&&r.domain==='minecraft:1.21.8'&&r.source==='REGISTRY_LANGUAGE'))
  assert.deepEqual(project({...sample,actor:null}),[])
  assert.deepEqual(project({...sample,health:0}),[])
  assert.deepEqual(project({...sample,readiness:{hand:false,nearby:false},observed_objects:null}),[])
  assert.deepEqual(project({...sample,inventory:[{name:'secret_custom',count:1}],nearby_entities:[],observed_objects:null}),[])
})
test('versioned locale resource hash verified; corrupt/missing/wrong version is unknown',()=>{
  const root=mkdtempSync(join(tmpdir(),'relay-lang-test-'))
  try {
    function put(rel,data) { const path=join(root,rel);mkdirSync(dirname(path),{recursive:true});writeFileSync(path,data) }
    const sha=data=>createHash('sha1').update(data).digest('hex')
    const raw=JSON.stringify({'item.minecraft.bread':'TEST_LOCALE_TEXT','item.minecraft.apple':'NOT_OBSERVED'})
    const hash=sha(raw)
    const index=JSON.stringify({objects:{'minecraft/lang/ja_jp.json':{hash,size:Buffer.byteLength(raw)}}})
    put('versions/1.21.8/1.21.8.json',JSON.stringify({id:'1.21.8',assetIndex:{id:'abc',sha1:sha(index),size:Buffer.byteLength(index)}}))
    put('assets/indexes/abc.json',index)
    put('assets/objects/'+hash.slice(0,2)+'/'+hash,raw)
    const locales=clientLanguages(root,'1.21.8',['ja_jp','../bad','ja_jp'])
    assert.equal(locales.length,1)
    const rows=project(sample,locales)
    assert.equal(rows.find(r=>r.language==='ja_jp').text,'TEST_LOCALE_TEXT')
    assert.equal(rows.filter(r=>r.language==='ja_jp').length,1)
    assert.deepEqual(clientLanguages(root,'1.21.9',['ja_jp']),[])
    put('assets/objects/'+hash.slice(0,2)+'/'+hash,raw.replace('TEST','RUST'))
    assert.deepEqual(clientLanguages(root,'1.21.8',['ja_jp']),[])
  } finally {rmSync(root,{force:true,recursive:true})}
})


test('correlated LOOK registry names are positive, exact types only',()=>{
  const look={...sample,readiness:{hand:false,nearby:false},observed_objects:null,
    look_focus:{sample:{witness:'r:before',entities:[{kind:'salmon'},{kind:'player'}],
      terrain:[{block:'oak_log'},{block:'cave_air'}],front_surface:{block:'stone'}}}}
  assert.deepEqual(project(look).map(r=>r.kind+':'+r.subject),
    ['entity:salmon','block:oak_log','block:stone'])
  delete look.look_focus.sample.witness
  assert.deepEqual(project(look),[])
})
