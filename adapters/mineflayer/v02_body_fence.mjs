// Native body-generation and control-release evidence. A clear ACK alone
// never qualifies release, nor does a respawn marker alone retire old work.
const movement=['forward','left','right','back','jump','sneak','sprint']
const afterSuffix=/^(?:0|[1-9][0-9]?|1[01][0-9]|12[0-7])$/
const actorKey=a=>({entity_id:a.id,spawn_seq:a.since})
// Explicit opt-in at pinned audited terminal provider boundaries. Adding a
// new Skill or effect must not automatically grant writer-release authority.
export const terminalAuthorityEffects=new Set([
  'craft_oak_planks','place_oak_plank','drop_dirt',
  'equip_head','unequip_head','equip_armor','unequip_armor',
  'prepare_farm_hand','till_soil','sow_wheat','harvest_wheat','attack_entity','swim_escape',
  'dig_block','look_at_observed','equip_item','consume_held'
])

export function controlsReleased(bot,pulse) {
  try {
    return pulse.active()===false && bot.jumpQueued===false &&
      movement.every(control=>bot.getControlState(control)===false)
  } catch { return false }
}

export function bodyFence(bot,pulse,scope) {
  let live=null,retired=null,deadRead=null,release=null,effectRelease=null,active=0,aborted=false,writeVersion=0
  const queued=new WeakMap()
  const matches=a=>live && a===live.actor && a.entity===bot.entity &&
    a.id===bot.entity?.id && a.uuid===bot.entity?.uuid &&
    bot.entities?.[a.id]===bot.entity && a.since>0 &&
    scope()===live.scope && bot.health>0 && bot._client?.state==='play'
  return {
    // Only bridge's fresh synchronized body admission calls this. The
    // gameplay command queue captures this exact object, not a reusable ID.
    admit(actor,returning) {
      if(aborted)return null
      const old=retired
      retired=deadRead=release=effectRelease=null
      live={actor,scope:scope()}
      return returning && old?.respawned && old.actor.id===actor.id &&
        old.actor.since<old.death_seq && old.death_seq<actor.since &&
        active===0 && matches(actor) && controlsReleased(bot,pulse)
        ? {...actorKey(old.actor),death_seq:old.death_seq} : null
    },
    death(actor,death_seq,cleared) {
      const old=live
      // Record the exact published death for queued read-only refusals. This
      // is not evidence of control/writer release and cannot grant authority.
      deadRead=null
      if(old?.actor===actor && old.scope===scope() &&
          Number.isSafeInteger(death_seq) && death_seq>actor.since) {
        old.death_seq=death_seq;deadRead=old
      }
      live=release=effectRelease=retired=null
      if(old?.actor===actor && Number.isSafeInteger(death_seq) && death_seq>actor.since &&
          active===0 && cleared && controlsReleased(bot,pulse)) retired={actor,death_seq,respawned:false}
    },
    respawn(cleared) {
      live=release=effectRelease=null
      if(retired && active===0 && cleared && controlsReleased(bot,pulse)) retired.respawned=true
      else retired=null
    },
    invalidate() { live=retired=deadRead=release=effectRelease=null },
    clearRelease() { release=effectRelease=null; writeVersion++ },
    clearEffectRelease() { effectRelease=null; writeVersion++ },
    capture(command) {
      if(command.type==='effect'||command.type==='chat_reply'||typeof command.effect==='string'){
        effectRelease=null;writeVersion++
      }
      // A read decoded while dead is never bound to the upcoming body.
      // The Host may correlate its rejection only to its existing old read.
      const unboundDeath=command.type==='observe'&&!live&&deadRead?.scope===scope()?deadRead:null
      queued.set(command,{live,unboundDeath,writeVersion});return command
    },
    accepts(command,actor) { return queued.has(command) && queued.get(command)?.live===live && matches(actor) },
    retiredObserve(command) {
      const mark=queued.get(command),old=mark?.live??mark?.unboundDeath
      if(command.type!=='observe'||typeof command.request_id!=='string'||!old||old===live||
          !Number.isSafeInteger(old.death_seq)||old.death_seq<=old.actor.since)return null
      // The old queued body, or the same-scope period after its published
      // death and before new admission. No read or effect was run.
      return {request_id:command.request_id,actor:actorKey(old.actor),death_seq:old.death_seq,
        capture:mark.live?'BOUND_OLD':'DEAD_UNBOUND'}
    },
    terminal(command,actor) {
      return active===1 && queued.has(command) && queued.get(command)?.live===live && matches(actor)
    },
    // An old plugin awaiting completion could retain internal write
    // authority. Sever this Native session before admitting another body.
    abortIfUnsafe(cleared,terminate) {
      if(active===0 && cleared)return false
      if(!aborted){aborted=true;live=retired=deadRead=release=effectRelease=null;terminate()}
      return true
    },
    begin() { active++;release=effectRelease=null },
    end() { active-- },
    // Only bridge, on the audited provider's actual awaited terminal, may
    // retain this request-local writer fact. New queued writes, not merely
    // later dispatched writes, supersede it.
    rememberEffect(command,actor,check) {
      const base=command.witness?.endsWith(':before')?command.witness.slice(0,-7):null
      if(active!==1 || !matches(actor) || !base || typeof check!=='function' ||
         !terminalAuthorityEffects.has(command.effect) || command.action_id!==base+':'+command.effect ||
         queued.get(command)?.live!==live || queued.get(command)?.writeVersion!==writeVersion)return false
      effectRelease={live,id:command.action_id,request:base+':effect_release:'+command.effect,check}
      return true
    },
    effectProof(request,actor) {
      if(!effectRelease || active!==0 || effectRelease.live!==live || !matches(actor) ||
         request!==effectRelease.request || !controlsReleased(bot,pulse))return null
      try {
        if(effectRelease.check()!==true)return null
        return {action_id:effectRelease.id,actor:actorKey(actor)}
      } catch { return null }
    },
    cleared(command,actor) {
      const id=command.action_id
      if(active===1 && matches(actor) && typeof id==='string' && id.endsWith(':stop') &&
          id.length>5 && (!command.witness || command.witness===id.slice(0,-5)+':before') &&
          controlsReleased(bot,pulse)) release={live,id}
    },
    proof(request,actor,next=false) {
      if(!release || active!==0 || release.live!==live || !matches(actor) ||
          !controlsReleased(bot,pulse) || typeof request!=='string') return null
      const base=release.id.slice(0,-5)
      if(next ? request!==base+':next' :
          !request.startsWith(base+':after:') || !afterSuffix.test(request.slice(base.length+7))) return null
      return {action_id:release.id,actor:actorKey(actor)}
    }
  }
}
