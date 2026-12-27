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
  let live=null,retired=null,release=null,active=0,aborted=false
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
      retired=release=null
      live={actor,scope:scope()}
      return returning && old?.respawned && old.actor.id===actor.id &&
        old.actor.since<old.death_seq && old.death_seq<actor.since &&
        active===0 && matches(actor) && controlsReleased(bot,pulse)
        ? {...actorKey(old.actor),death_seq:old.death_seq} : null
    },
    death(actor,death_seq,cleared) {
      const old=live
      live=release=retired=null
      if(old?.actor===actor && Number.isSafeInteger(death_seq) && death_seq>actor.since &&
          active===0 && cleared && controlsReleased(bot,pulse)) retired={actor,death_seq,respawned:false}
    },
    respawn(cleared) {
      live=release=null
      if(retired && active===0 && cleared && controlsReleased(bot,pulse)) retired.respawned=true
      else retired=null
    },
    invalidate() { live=retired=release=null },
    clearRelease() { release=null },
    capture(command) { queued.set(command,live);return command },
    accepts(command,actor) { return queued.has(command) && queued.get(command)===live && matches(actor) },
    terminal(command,actor) {
      return active===1 && queued.has(command) && queued.get(command)===live && matches(actor)
    },
    // An old plugin awaiting completion could retain internal write
    // authority. Sever this Native session before admitting another body.
    abortIfUnsafe(cleared,terminate) {
      if(active===0 && cleared)return false
      if(!aborted){aborted=true;live=retired=release=null;terminate()}
      return true
    },
    begin() { active++;release=null },
    end() { active-- },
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
