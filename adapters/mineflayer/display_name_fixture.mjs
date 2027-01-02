// CPU-only projection fixture. Actual locked Minecraft registry and, optionally,
// hash-checked operator-supplied official client locale data. No World connection.
import { createRequire } from 'node:module'
import { clientLanguages, publicDisplayNames } from './v02_display_names.mjs'
const require=createRequire(import.meta.url)
const version='1.21.8'
const registry=require('minecraft-data')(version)
const extra=clientLanguages(process.env.RELAY_MINECRAFT_CLIENT_ROOT,version,['ja_jp'])
const inventory=process.argv[2]==='empty'?[]:['bread','apple','oak_log','oak_planks'].map((name,i)=>({name,count:1,slot:i+9}))
const snapshot={health:20,food:12,food_saturation:0,oxygen_level:20,
  position:{x:0,y:70,z:0},time:null,actor:{entity_id:10,spawn_seq:1},
  readiness:{hand:true,nearby:true},inventory,nearby_entities:[],
  nearby_entities_coverage:{source_scope:'mineflayer_entity_registry',max_distance:16,max_entities:16,candidate_count:0,truncated:false}}
snapshot.display_names=publicDisplayNames(snapshot,registry,version,extra)
console.log(JSON.stringify({type:'observation',session_id:'native-fixture',seq:1,kind:'spawn',snapshot}))
