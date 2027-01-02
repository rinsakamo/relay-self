// Only built-in, player-visible type labels for *already observed* subjects.
// No server custom names, player names, chat, unobserved registry enumeration,
// recipe information, or remote fetches in the observation loop.
import { readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { createHash } from 'node:crypto'

const languageId = /^[a-z]{2,8}(?:[-_][a-z0-9]{2,8}){0,3}$/
const versionId = /^[0-9][0-9a-z._-]{0,31}$/
const typeId = /^[a-z][a-z0-9_]{0,95}$/
const sha1 = /^[a-f0-9]{40}$/
const MAX = 96
const read = (file, max) => {
  const size = statSync(file).size
  if (size < 2 || size > max) throw new Error('invalid language resource length')
  const bytes = readFileSync(file)
  if (bytes.length !== size) throw new Error('changed language resource')
  return bytes
}
function checked(file, hash, size, max) {
  if (!sha1.test(hash) || !Number.isSafeInteger(size) || size < 2 || size > max) throw new Error('invalid asset entry')
  const bytes = read(file,max)
  if (bytes.length !== size || createHash('sha1').update(bytes).digest('hex') !== hash) throw new Error('asset hash mismatch')
  return JSON.parse(bytes.toString('utf8'))
}
export function clientLanguages(root, version, languages) {
  const out = []
  // Same layout as an installed official Java client. File identity and size
  // are checked against that version's asset index; operators configure root.
  if (!root || !versionId.test(version)) return out
  try {
    const meta = JSON.parse(read(join(root,'versions',version,version+'.json'), 2*1024*1024))
    const index = meta.assetIndex
    if (meta.id !== version || !/^[0-9a-z._-]{1,64}$/.test(index?.id)) return out
    const data = checked(join(root,'assets','indexes',index.id+'.json'), index.sha1,index.size,16*1024*1024)
    for (const language of [...new Set(languages)].filter(v=>languageId.test(v)&&v!=='en_us').slice(0,3)) {
      try {
        const row=data.objects?.['minecraft/lang/'+language+'.json']
        if (!row || !sha1.test(row.hash)) continue
        const terms=checked(join(root,'assets','objects',row.hash.slice(0,2),row.hash),row.hash,row.size,4*1024*1024)
        if (terms && typeof terms==='object' && !Array.isArray(terms)) out.push({language,terms,digest:row.hash})
      } catch { /* optional unavailable/corrupt locale is UNKNOWN */ }
    }
  } catch { /* optional unavailable/corrupt client is UNKNOWN */ }
  return out
}
export function publicDisplayNames(snapshot, registry, version, extra=[]) {
  if (!versionId.test(version) || registry?.version?.minecraftVersion !== version || !snapshot.actor || !(snapshot.health>0) || !registry?.language) return []
  const keys = new Map()
  function add(kind, id, entry) {
    if (typeof id !== 'string' || !typeId.test(id) || id==='unknown' || entry?.name!==id) return
    const primary = kind+'.minecraft.'+id
    const alternative = 'block.minecraft.'+id
    // Vanilla BlockItem's description ID is its block's translation key.
    const key = Object.hasOwn(registry.language,primary) ? primary :
      kind==='item' && registry.blocksByName?.[id]?.name===id
      && Object.hasOwn(registry.language,alternative) ? alternative : null
    if (key) keys.set(kind+':'+id,{kind,subject:id,key})
  }
  // A correlated LOOK sample is positive-only perception, even when
  // nearby/hand are not otherwise ready. Its registry names are not offers.
  const focus=snapshot.look_focus?.sample
  if (focus?.witness) {
    for (const e of focus.entities??[])
      if (e.kind!=='player' && e.kind!=='item') add('entity',e.kind,registry.entitiesByName?.[e.kind])
    for (const b of [...(focus.terrain??[]),...(focus.front_surface?[focus.front_surface]:[])])
      if (!['air','cave_air','void_air'].includes(b.block)) add('block',b.block,registry.blocksByName?.[b.block])
  }
  if (snapshot.readiness?.hand) {
    for (const v of snapshot.inventory??[]) if (v.count>0) add('item',v.name,registry.itemsByName?.[v.name])
  }
  if (snapshot.readiness?.nearby) {
    for (const e of snapshot.nearby_entities??[]) {
      // Player labels and user-defined names are not language resources.
      if (e.entity_type!=='player' && e.name!=='player' && e.name!=='item')
        add('entity',e.name,registry.entitiesByName?.[e.name])
    }
    for (const d of snapshot.observed_objects?.drops??[]) if (d.item)
      add('item',d.item,registry.itemsByName?.[d.item])
  }
  for (const b of [...(snapshot.observed_objects?.blocks??[]),...(snapshot.observed_objects?.adjacent_walls??[])])
    add('block',b.block,registry.blocksByName?.[b.block])
  const locales = [{language:'en_us',terms:registry.language}, ...extra]
  const rows=[]
  for (const k of keys.values()) for (const locale of locales) {
    const label=locale.terms[k.key]
    if (typeof label!=='string'||label.length<1||[...label].length>64||label.trim()!==label||/\p{C}/u.test(label)) continue
    rows.push({domain:'minecraft:'+version,kind:k.kind,subject:k.subject,language:locale.language,text:label,
      source:locale.digest?'CLIENT_LANGUAGE':'REGISTRY_LANGUAGE',digest:locale.digest??null})
    if (rows.length===MAX) return rows
  }
  return rows
}
