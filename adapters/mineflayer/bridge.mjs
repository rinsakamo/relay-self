import { previewLifecycle } from './preview/local_viewer.mjs'
import { clientLanguages, publicDisplayNames } from './v02_display_names.mjs'
import { prepareMicrosoft, silenceMicrosoftDiagnostics, microsoftDiagnostic, MICROSOFT_BODY_UNVERIFIED } from './v02_microsoft_auth.mjs'
import { bodyFence, controlsReleased, terminalAuthorityEffects } from './v02_body_fence.mjs'
import { nativeMenu, menuEffects } from './v02_menu_physical.mjs'
import { nativePlacedChest, serverPlacedChest } from './v02_placed_chest.mjs'
import { randomUUID } from 'node:crypto'
import { createRequire } from 'node:module'
import readline from 'node:readline'
import { gatherObserver } from './v02_gather.mjs'
import { observeCollections } from './v02_collection.mjs'
import { agroEffects, nativeAgro } from './v02_agro.mjs'
import { DROP_EFFECT, nativeRelease } from './v02_release.mjs'
import { publicChat } from './v02_chat.mjs'
import { creationEffects, nativeCreation } from './v02_creation.mjs'
import { equipmentEffects, nativeEquipment } from './v02_equipment.mjs'
import { checkedPlayerWindow } from './v02_player_window.mjs'
import { adjacentOnce } from './v02_route.mjs'
import { DESTINATION_WALK_MS, observedSteps } from './v02_walk.mjs'
import { SWIM_EFFECT, swimWire, swimEscape, emergencySwimEscape, clearSwimHistory } from './v02_swim.mjs'
import { loadedLifeColumns, observeBed } from './v02_bed.mjs'
import { environmentObserver } from './v02_environment.mjs'
import { LOOK_EFFECT, nativeLook } from './v02_look.mjs'
import { droppedObjects, enrichObservedObjects } from './v02_objects.mjs'
import { registeredPadProbe } from './v02_home_probe.mjs'
import { homeCorridor } from './v02_home_corridor.mjs'
import { paperHome } from './v02_paper_home.mjs'
import { observedSleep } from './v02_sleep.mjs'
import { shelterGeometry } from './v02_shelter_geometry.mjs'
import { BRACE_EFFECT, nativeDefense } from './v02_defense.mjs'

import {
  attachHealthSynchronizedSpawnListeners,
  attachInventoryUpdateListenerAfterInjection,
  createControlPulse,
  attachRestoreInventoryGate,
  onParentLoss,
  queueBridgeCommands,
  captureProbeWitness,
  observedMobs,
  attackableMob,
  entityBinding,
  sameEntity,
  admitWitnessedEffect,
  scopedHurt,
  attachSelfDamage, attachAttackCue, attachIncomingCue,
  observedDamageSubjects,
  resolveAttackEntity
} from './bridge_hooks.mjs'
import {
  admitProbeRequestId,
  makeEnvelope,
  makeProbePayload,
  parseArgs,
  parseCommand,
  shouldEmitTimeObservation,
  snapshotFromBot
} from './protocol.mjs'

let config
try {
  config = parseArgs(process.argv.slice(2))
} catch (error) {
  process.stderr.write('invalid adapter arguments: ' + String(error.message || error) + '\n')
  process.exit(2)
}

// Before requiring any auth/debug libraries. Offline behavior is unchanged.
if(config.auth==='microsoft'){
  silenceMicrosoftDiagnostics()
  const failUnexpected=()=>{process.stderr.write('MICROSOFT_ADAPTER_ERROR\n');process.exit(2)}
  process.once('uncaughtException',failUnexpected)
  process.once('unhandledRejection',failUnexpected)
}

const EXPECTED_MINEFLAYER_VERSION = '4.39.0'
const require = createRequire(import.meta.url)
const mineflayer = require('mineflayer')
const mineflayerPackage = require('mineflayer/package.json')
const requireMineflayer = createRequire(require.resolve('mineflayer/package.json'))
const { RaycastIterator } = requireMineflayer('prismarine-world').iterators

if (mineflayerPackage.version !== EXPECTED_MINEFLAYER_VERSION) {
  process.stderr.write(
    'expected mineflayer ' + EXPECTED_MINEFLAYER_VERSION +
    ' but loaded ' + String(mineflayerPackage.version) + '\n'
  )
  process.exit(2)
}


const clientDisplayLanguages = clientLanguages(process.env.RELAY_MINECRAFT_CLIENT_ROOT,
  config.version ?? '', (process.env.RELAY_MINECRAFT_LANGUAGES ?? 'ja_jp').split(','))
const sessionId = randomUUID()
let seq = 0
let spawned = false
let closing = false
let ended = false
let parentGone = false
let bodyAborted = false
let nativeErrorVersion = 0
let inputReader = null
let witness = null
let currentMobs = new Map()
let currentDamageSubjects = new Map()
let issuedNpc = null
let actor = null
let lastObservedDay = null
let lastObservedIsDay = null
let lastLifeTick = config.life_view ? null : undefined
const seenActionIds = new Set()
const seenProbeRequestIds = new Set()

function emit (type, payload = {}) {
  if (parentGone) return
  const message = makeEnvelope(sessionId, seq, type, payload)
  seq += 1
  process.stdout.write(JSON.stringify(message) + '\n')
  return message.seq
}

function emitAdapterError (error) {
  const message = config.auth==='microsoft'
    ? microsoftDiagnostic(error,config.port)
    : String(error && error.message ? error.message : error)
  process.stderr.write(message + '\n')
  emit('adapter_error', { message })
}

function emitObservation (kind, requestId = undefined, goneId = undefined, atHome = false,
  settledStep = undefined, destination = undefined, retiredBody = null, retreatDirection = undefined) {
  if (closing || ended || bodyAborted) return
  try {
    if (spawned && !freshInventory.currentSelf()) return
    const watchingDrive = config.move === 'observed_steps' && kind === 'probe' &&
      /^.+:watch:(?:0|[1-9][0-9]?|1[01][0-9]|12[0-7])$/.test(requestId ?? '')
    const snapshot = snapshotFromBot(bot, goneId, freshInventory)
    if (spawned) snapshot.actor = { entity_id: actor.id, spawn_seq: actor.since }
    if (defense && spawned && pulseReady) Object.assign(snapshot,defense.read())
    if (spawned && pulseReady && kind==='probe') {
      const released=fence.proof(requestId,actor)
      if(released)snapshot.control_release=released
      const effectReleased=fence.effectProof(requestId,actor)
      if(effectReleased){
        snapshot.effect_release=effectReleased
        if (defense && effectReleased.action_id.endsWith(':'+BRACE_EFFECT))
          snapshot.defense_used=defense.used({action_id:effectReleased.action_id})
      }
    }
    // A delayed quiescent observation can settle old writer authority
    // after the host's original read was inconclusive. Never attach a
    // success/readback or a new-body proof to this passive certificate.
    if (spawned && pulseReady && requestId===undefined &&
        !['probe','spawn','death','respawn'].includes(kind)) {
      const released=fence.effectProof(undefined,actor,true)
      if(released)snapshot.effect_release=released
    }
    if (spawned && pulseReady && kind==='spawn' && retiredBody) snapshot.retired_body=retiredBody
    let sight
    if (spawned && pulseReady && snapshot.health > 0 && !closing) {
      sight = environment.read()
      // A block update only asks the same sight sampler to check again.
      if (kind === 'surroundings' && !sight.watchedEmpty) return
      snapshot.environment_features = sight.features
      if (sight.cells.length) snapshot.environment_cells = sight.cells
      enrichObservedObjects(snapshot, items, seq, columns.level(), columns.epoch(), sight)
      if (kind === 'respawn') delete snapshot.observed_objects
    } else if (kind === 'surroundings') return
    if (look) {
      const ready = kind !== 'respawn' && kind !== 'forcedMove' && kind !== 'death' &&
        lookAvailable()
      const view = kind === 'probe' ? look.read(requestId, seq, ready, sight?.frontSurface) : ready ? look.view() : null
      if (view) snapshot.look_focus = view
    }
    if (spawned && pulseReady && kind !== 'respawn' && config.version) {
      const names = publicDisplayNames(snapshot, bot.registry, config.version, clientDisplayLanguages)
      if (names.length) snapshot.display_names = names
    }
    const lifeReady = bed && spawned && pulseReady && snapshot.health > 0
    if (bed && (!lifeReady || lastLifeTick === null)) snapshot.time = null
    if (atHome && lifeReady && homeProbe) homeProbe.confirmVisited(snapshot)
    const access = homeProbe && lifeReady ? homeProbe.read(snapshot) : null
    if (step) {
      if(!spawned||!pulseReady)clearSwimHistory(bot)
      // Presence advertises the observed-steps aquatic extension only.
      snapshot.water_state = spawned && pulseReady
        ? swimWire(bot,columns) ?? {submerged:null,in_water:null,grounded:null,escape:null,escape_status:"UNKNOWN"}
        : {submerged:null,in_water:null,grounded:null,escape:null,escape_status:"UNKNOWN"}
      snapshot.footing = spawned && pulseReady
        ? step.project(snapshot, seq, requestId, settledStep, destination,
          !!fence.proof(requestId,actor,true), retreatDirection, !!snapshot.control_release) : null
      if (spawned && pulseReady) {
        if(retreatDirection!==undefined){
          const input=step.reflexInput?.(seq,requestId)
          if(input)snapshot.reflex_input=input
          else {
            const refusal=step.reflexRefusal?.(seq,requestId)
            if(refusal)snapshot.reflex_input_refusal=refusal
          }
        }
        const qualification = step.qualification?.()
        // This observation does not authorize a MOVE. In particular, a
        // no-grant/unknown result is not automatically a physical obstacle.
        if (retreatDirection===undefined && qualification?.seq === seq) {
          snapshot.walk_qualification = qualification.reason
          // Independent unconfirmed directions may coexist with an ordinary
          // unissued footing for other directions, but never an owned MOVE.
          // A directional observation is not part of footing authority.
          if (!snapshot.footing?.issued && qualification.intents?.length)
            snapshot.walk_intents = qualification.intents
        }
        const status = watchingDrive ? step.driveStatus(requestId) :
          settledStep !== undefined && destination !== undefined ? step.destinationStatus?.() : null
        if (status) snapshot.destination_status = status
      }
    }
    if (corridor) snapshot.footing = lifeReady
      ? corridor.project(snapshot, seq, requestId, access)
      : null
    currentMobs = pulseReady ? observedMobs(bot, snapshot, seq, currentMobs) : new Map()
    const nextDamageSubjects = spawned && pulseReady
      ? observedDamageSubjects(bot, snapshot, seq, actor, freshInventory.serverBirth) : new Map()
    if(menu) snapshot.menu=spawned&&pulseReady&&snapshot.health>0?menu.read(sight?.blocks??[],requestId):null
    if (creation) snapshot.creation = spawned && pulseReady ? creation.read(snapshot.inventory) : null
    if (release) snapshot.release = spawned && pulseReady && !closing && snapshot.health > 0
      ? release.read(snapshot, requestId, seq) : null
    if (equipment) snapshot.equipment = spawned && pulseReady && snapshot.readiness.hand ? equipment.read() : null
    if (agro) snapshot.agro = spawned && pulseReady && snapshot.health > 0 && kind !== 'respawn'
      ? agro.read(snapshot, requestId) : null
    if (kind === 'probe' && !watchingDrive) {
      witness = requestId === undefined ? null : captureProbeWitness(bot, requestId, snapshot, currentMobs, actor)
      if ((step || corridor) && witness) witness.footing = snapshot.footing
      if (defense && witness) witness.defense=defense.read()
      if (step && witness && requestId?.endsWith(':before')) {
        if(snapshot.reflex_input){
          witness.reflexInput=snapshot.reflex_input
          witness.reflexBefore=step.captureReflex(snapshot.reflex_input,requestId)
        }
        witness.moveBefore = step.captureMove(witness.footing)
        witness.directBefore = step.captureDirect(witness.footing)
      }
      if(step&&witness){
        witness.waterState=snapshot.water_state
        witness.oxygenLevel=snapshot.oxygen_level
      }
      if(menu&&witness)witness.menu=snapshot.menu
      if (creation && witness) witness.creation = snapshot.creation
      if (release && witness) witness.release = snapshot.release
      if (equipment && witness) witness.equipment = snapshot.equipment
      if (look && witness && snapshot.look_focus && !snapshot.look_focus.sample) {
        witness.look = look.capture()
      }
    }
    if (gather && kind === 'probe') {
      gather.before(requestId, snapshot)
      const proof = gather.proof(requestId)
      if (proof !== null) snapshot.gather = proof
    }
    const payload = kind === 'probe'
      ? makeProbePayload(snapshot, requestId)
      : { kind, snapshot }
    if (bed) {
      payload.life_view = { bed_reachable: lifeReady ? bed() : null }
      if (config.life_view === 'v1' && config.creation) {
        payload.life_view.shelter_geometry = lifeReady && kind !== 'respawn'
          ? shelterGeometry(bot,columns) : null
      }
      if (sleep) {
        // Independent current bed-area observation, even at the anchor.
        // This says nothing about routes, shelter coverage or container ownership.
        const home = lifeReady && kind !== 'respawn' && !sleep.blocksEffects() ? sleep.home() : null
        payload.life_view.current_home = home ? {
          level: columns.level(), epoch: columns.epoch(), cell: [home.x, home.y, home.z]
        } : null
      }
      if (config.life_view === 'paper_home_v1') {
        payload.life_view.home_present = lifeReady && snapshot.readiness.nearby && atHome ? true : null
      } else if (homeProbe) {
        payload.life_view.home_access = access
        if (kind === 'probe' && witness) witness.homeAccess = access
      }
    }
    if (sleep) {
      payload.sleep = lifeReady ? sleep.view(snapshot) : null
      if (kind === 'probe' && witness) {
        witness.sleep = payload.sleep
        witness.sleepPosition = snapshot.position
        witness.sleepHealth = snapshot.health
      }
    }
    const published = emit('observation', payload)
    currentDamageSubjects = published === undefined ? new Map() : nextDamageSubjects
    return published
  } catch (error) {
    currentDamageSubjects = new Map()
    step?.close()
    corridor?.retire()
    fence.clearRelease()
    emitAdapterError(error)
  }
}

const options = {
  host: config.host,
  port: config.port,
  username: config.username,
  auth: 'offline',
  logErrors: false,
  respawn: true
}
if (config.version !== null) {
  options.version = config.version
}

emit('adapter_started', {
  mineflayer_version: mineflayerPackage.version,
  config
})

let microsoft=null
if(config.auth==='microsoft'){
  try {
    const prepared=prepareMicrosoft(config)
    microsoft=prepared.connection
    // The auth lease remains owned until the Native child exits; pending
    // upstream auth cannot race an owner's separate profile login.
    process.once('exit',()=>{try{prepared.release()}catch{}})
    process.once('SIGTERM',()=>process.exit(143))
    process.once('SIGINT',()=>process.exit(130))
    Object.assign(options,microsoft.options)
  } catch(error){
    emitAdapterError(error)
    // Flush the bounded startup diagnostic before exiting, with no game
    // socket or body authority granted. No device-code text is emitted.
    await new Promise(resolve=>process.stdout.write('',resolve))
    process.exit(2)
  }
}
const bot = mineflayer.createBot(options)
const preview = previewLifecycle(bot, config)
const columns = loadedLifeColumns(bot)
const playerWindow = config.creation || config.equipment || config.release || config.agro
  ? checkedPlayerWindow(bot) : null
const agro = config.agro ? nativeAgro(
  bot, columns, RaycastIterator, playerWindow,
  () => spawned && pulseReady && !closing && !ended && !parentGone &&
    bot.health > 0 && freshInventory.handKnown() &&
    !movePulse.active() && !sleep?.blocksEffects(),
  () => emitObservation('crop')
) : null
const menuOwner=()=>spawned&&actor&&pulseReady&&!closing&&!ended&&bot.health>0?`${actor.id}:${actor.since}:${columns.level()}:${columns.epoch()}`:null
const placedChest=config.menu_extended&&config.creation?nativePlacedChest(bot,columns,menuOwner):null
function nearCurrentHome(cell) {
  const home=sleep?.home()
  return !!home && !!cell && Math.max(Math.abs(cell.x-home.x),Math.abs(cell.z-home.z))<=2 &&
    cell.y>=home.y && cell.y<=home.y+2
}
const menu=config.menu?nativeMenu(bot,columns,menuOwner,undefined,config.menu_extended===true,receipt=>{
  const cell=receipt?.target?.cell
  return Array.isArray(cell)&&cell.length===3&&nearCurrentHome({x:cell[0],y:cell[1],z:cell[2]})&&
    (serverPlacedChest(bot,columns,menuOwner,receipt)||placedChest?.matchesHolder(receipt)===true)
}):null
const creation = config.creation ? nativeCreation(bot, columns, config.creation, playerWindow, placedChest&&{
  owner:menuOwner,
  placed:(site,boundOwner)=>nearCurrentHome(site)&&placedChest.recordPlacement(site,boundOwner)
}) : null
const equipment = config.equipment ? nativeEquipment(bot, playerWindow, true) : null
const environment = environmentObserver(bot, columns, RaycastIterator, false, Boolean(config.gather))
const look = config.look ? nativeLook(bot, columns,
  entity => freshInventory.serverIncarnation(entity), environment.focus, true) : null

// A LOOK is a bounded logical read, never a clearance or movement grant.
// nativeLook captures its own live pose, loaded cells and released controls.
function lookAvailable () {
  return spawned && pulseReady && !closing && !ended && bot.health > 0 &&
    freshInventory.currentSelf() && !movePulse.active() && !sleep?.blocksEffects()
}
const bed = config.life_view ? observeBed(bot, columns) : null
const homeProbe = config.life_view === 'paper_home_return_v1' ? registeredPadProbe(bot, columns) : null
let pulseReady = false
const chat = publicChat(bot, config.chat, emit, () =>
  spawned && pulseReady && !closing && !ended && bot.health > 0 && freshInventory.currentSelf())
const movePulse = createControlPulse(bot, (error) => {
  pulseReady = false
  emitAdapterError(error)
  bot.quit('timed movement release failed')
})

const fence=bodyFence(bot,movePulse,()=>`${columns.level()}:${columns.epoch()}`)
function abortUnsafeBody(cleared){
  fence.abortIfUnsafe(cleared,()=>{
    bodyAborted=true
    pulseReady=spawned=false
    preview.retire()
    // Pinned client.end closes the serializer synchronously; don't let
    // old asynchronous helpers produce a mutation or receipt on a new body.
    bot.end('RelaySelf old body authority unconfirmed')
  })
}
function clearBodyControls(){
  try {
    movePulse.stop()
    bot.clearControlStates()
    bot.jumpQueued=false
    return controlsReleased(bot,movePulse)
  } catch { return false }
}

const step = config.move === 'observed_steps' ? observedSteps(bot, movePulse, columns,
  entity => freshInventory.serverIncarnation(entity), true, true, undefined, () => sleep?.home() ?? null)
  : config.move === 'adjacent_once' ? adjacentOnce(bot, movePulse) : null
const corridor = config.move === 'home_corridor' ? homeCorridor(bot, columns, movePulse) : null
const freshInventory = attachRestoreInventoryGate(bot, returning => {
  if (closing || ended || parentGone || bodyAborted) return
  // Match the authenticated Java session to the server's actual encrypted
  // body before any spawn observation, fence or action can be granted.
  if(microsoft&&!microsoft.admits(bot)){
    microsoft.stop()
    fence.invalidate()
    spawned=pulseReady=false
    bodyAborted=true
    preview.close()
    clearBodyControls()
    emitAdapterError(new Error(MICROSOFT_BODY_UNVERIFIED))
    bot.end(MICROSOFT_BODY_UNVERIFIED)
    return
  }
  // Keep old coordinates and slots off the wire even on the lifecycle marker.
  if (returning) emitObservation('respawn')
  spawned = true
  invalidateCheckedEffects()
  environment.reset()
  chat.reset()
  issuedNpc = null
  currentMobs = new Map()
  currentDamageSubjects = new Map()
  pulseReady = true
  witness = null
  actor = entityBinding(bot.entity, seq)
  freshInventory.admitBody(actor.since)
  const retiredBody=fence.admit(actor,returning)
  if(retiredBody && config.move==='observed_steps' && !step.rearm(actor)) {
    // Old controller still has authority or cannot be proved released.
    fence.invalidate()
    pulseReady=false
    preview.retire()
    emitAdapterError(new Error('old_move_controller_unreleased'))
    return
  }
  if (bed) lastLifeTick = null
  // Only a successfully published, admitted Native spawn opens a passive
  // preview. The renderer cannot make an unverified body current.
  if (emitObservation('spawn',undefined,undefined,false,undefined,undefined,retiredBody) !== undefined) {
    preview.spawn()
  }
}, () => {
  if (spawned && pulseReady) emitObservation('inventory')
}, actorLost, config.version === '1.21.8' ? () => seq : null, () => {
  // This is a normal physiological observation, not a new command or grant.
  // In particular a stationary submerged body must see its changing oxygen.
  if (spawned && pulseReady && !closing && !ended && !parentGone && bot.health > 0 &&
      freshInventory.currentSelf()) emitObservation('health')
}, row => process.stderr.write(JSON.stringify({ kind: 'nearby_coverage', seq, ...row }) + '\n'), () => {
  // Event-driven requalification after a freshly applied Native observation.
  // Never rearm from a time delay or from the old body's operation authority.
  if (spawned && pulseReady && !closing && !ended && !parentGone && bot.health > 0 &&
      freshInventory.currentSelf()) emitObservation('entities')
})

const gather = config.gather && gatherObserver(bot, columns, environment, freshInventory, () =>
  spawned && pulseReady && !closing && !ended && !parentGone && bot.health > 0 &&
  freshInventory.currentSelf(), config.gather)

// Publish collection as a passive event, not a full probe or a new grant.
// The same scoped fact feeds only currently matching skill witnesses.
observeCollections(bot,freshInventory.serverIncarnation,()=>
  spawned && pulseReady && !closing && !ended && !parentGone && !bodyAborted &&
  bot.health>0 && freshInventory.currentSelf() && actor
    ? {actor:actor.entity,body_spawn:actor.since,level:columns.level(),epoch:columns.epoch(),sequence:seq}
    : null,
(fact,duplicate)=>{
  step?.noteCollection?.(fact,duplicate)
  gather?.noteCollection(fact,duplicate)
  if(!duplicate)emit('item_collection',{fact})
},entity=>items.currentItem(entity))

const sleep = config.sleep ? observedSleep(bot, columns, () =>
  spawned && pulseReady && !closing && !ended && !parentGone && bot.health > 0 &&
  freshInventory.currentSelf() ? actor : null,
freshInventory, () => emitObservation('sleep')) : null

const defense = config.version === '1.21.8' ? nativeDefense(bot, () =>
  spawned && pulseReady && !closing && !ended && !parentGone && !bodyAborted &&
  bot.health > 0 && freshInventory.currentSelf() && actor
    ? {actor,world:bot.world,level:columns.level(),epoch:columns.epoch()} : null,
  freshInventory.handKnown, () => emitObservation('entities')) : null

const items = droppedObjects(bot, freshInventory.serverIncarnation)
const release = config.release ? nativeRelease(
  bot, columns, () => snapshotFromBot(bot, undefined, freshInventory),
  () => seq, freshInventory.serverIncarnation, playerWindow
) : null
bot.once('inject_allowed', () => {
  // Registered after Mineflayer's own entity plugin has installed its packet handler.
  bot._client.on('entity_metadata', packet => {
    if (items.appliedMetadata(packet) && spawned && pulseReady && !closing && !ended) {
      emitObservation('entities')
    }
  })
})

if (config.version === '1.21.8') {
  attachSelfDamage(bot, () =>
    spawned && pulseReady && !closing && !ended && bot.health > 0 &&
    freshInventory.currentSelf() ? { actor, subjects: currentDamageSubjects } : null,
  freshInventory.serverBirth, damage => emit('self_damage', damage))
  attachAttackCue(bot, () =>
    spawned && pulseReady && !closing && !ended && !parentGone && bot.health > 0 &&
    freshInventory.currentSelf() ? { actor, subjects: currentDamageSubjects } : null,
  freshInventory.serverBirth, cue => emit('attack_cue', cue))
  attachIncomingCue(bot, () =>
    spawned && pulseReady && !closing && !ended && !parentGone && bot.health > 0 &&
    freshInventory.currentSelf() ? { actor, subjects: currentDamageSubjects,
      scope: `${columns.level()}:${columns.epoch()}` } : null,
  freshInventory.serverBirth, cue => {
    // Publish the current source position before the occurrence. A source
    // which has dropped out of positive coverage is not a bound hazard.
    if(emitObservation('entities')===undefined)return
    if(currentDamageSubjects.get(cue.source_entity_id)?.since!==cue.source_seen_since)return
    emit('attack_cue',cue)
  })
}

if (config.life_view === 'paper_home_v1' || homeProbe) {
  paperHome(bot, () => spawned && pulseReady && !closing && !ended &&
    bot.health > 0 && freshInventory.currentSelf() ? actor : null,
  present => emitObservation('shelter', undefined, undefined, present))
}

attachHealthSynchronizedSpawnListeners(
  bot,
  freshInventory.ready,
  () => {
    if (spawned) emitObservation('health')
  }
)

bot.on('time', () => {
  if (!spawned || (bed && (!pulseReady || closing || ended || parentGone ||
      bot.health <= 0 || !freshInventory.currentSelf()))) return
  if (
    !bot.time ||
    !Number.isFinite(bot.time.day) ||
    typeof bot.time.isDay !== 'boolean'
  ) return

  if (!shouldEmitTimeObservation(
    lastObservedDay,
    lastObservedIsDay,
    bot.time,
    lastLifeTick
  )) return

  lastObservedDay = bot.time.day
  lastObservedIsDay = bot.time.isDay
  if (bed) lastLifeTick = bot.time.timeOfDay
  emitObservation('time')
})

attachInventoryUpdateListenerAfterInjection(bot, () => {
  if (spawned) emitObservation('inventory')
})

function invalidateCheckedEffects (reason = null) {
  defense?.invalidate()
  placedChest?.invalidate()
  look?.clear()
  agro?.invalidate()
  const creating = creation?.invalidate()
  const equipping = equipment?.invalidate()
  if (reason && (creating || equipping)) {
    bot.quit('checked effect body ' + reason)
  }
}

function actorLost () {
  fence.invalidate()
  release?.invalidate()
  menu?.invalidate()
  if (!spawned) { preview.retire(); return }
  gather?.cancel()
  step?.close()
  sleep?.clear()
  spawned = pulseReady = false
  invalidateCheckedEffects('changed')
  witness = issuedNpc = actor = null
  currentMobs = new Map()
  currentDamageSubjects = new Map()
  chat.reset()
  const cleared=clearBodyControls()
  abortUnsafeBody(cleared)
  preview.retire()
  emitAdapterError(new Error('current_body_replaced'))
}

bot.on('entitySpawn', (entity) => {
  if (!spawned || entity.id === bot.entity.id) return
  const replaced = currentMobs.has(entity.id)
  currentDamageSubjects.delete(entity.id)
  emitObservation(replaced ? 'entity_renewed' : 'entities')
})

bot.on('entityGone', (entity) => {
  // Mineflayer may notify before removing the object from its registry.
  currentMobs.delete(entity.id)
  currentDamageSubjects.delete(entity.id)
  if (spawned && entity.id !== bot.entity.id) emitObservation('entities', undefined, entity.id)
})

bot.on('entityHurt', (entity, source) => {
  if (!spawned) return
  try {
    if (!freshInventory.currentSelf()) return
    emit('entity_hurt', scopedHurt(bot, issuedNpc, actor, currentMobs.get(entity.id), entity, source))
  } catch (error) {
    emitAdapterError(error)
  }
})

bot.on('blockUpdate', (_before, after) => {
  if (spawned && pulseReady && !closing && !ended && environment.needsObservation(after)) {
    emitObservation('surroundings')
  }
})

bot.on('move', () => {
  if (spawned) emitObservation('move')
})

bot.on('forcedMove', () => {
  clearSwimHistory(bot)
  fence.clearEffectRelease()
  if (spawned) emitObservation('forcedMove')
})

bot.on('death', () => {
  clearSwimHistory(bot)
  currentDamageSubjects = new Map()
  release?.invalidate()
  menu?.invalidate()
  gather?.cancel()
  invalidateCheckedEffects('died')
  step?.close()
  sleep?.clear()
  chat.reset()
  witness = null
  pulseReady = false
  const cleared=clearBodyControls()
  const deathSeq=spawned?emitObservation('death'):undefined
  fence.death(actor,deathSeq,cleared)
  spawned = false
  abortUnsafeBody(cleared)
  preview.retire()
})

bot.on('respawn', () => {
  clearSwimHistory(bot)
  currentDamageSubjects = new Map()
  release?.invalidate()
  menu?.invalidate()
  gather?.cancel()
  invalidateCheckedEffects('respawned')
  step?.close()
  sleep?.clear()
  chat.reset()
  witness = null
  pulseReady = false
  const cleared=clearBodyControls()
  fence.respawn(cleared)
  abortUnsafeBody(cleared)
  // A lifecycle marker is not a body grant, even for legacy untimed commands.
  spawned = false
  preview.retire()
})

bot.on('error', (error) => {
  if(microsoft&&!spawned)microsoft.stop()
  nativeErrorVersion++
  fence.clearEffectRelease()
  emitAdapterError(error)
})

bot.on('end', (reason) => {
  microsoft?.stop()
  fence.invalidate()
  release?.invalidate()
  menu?.invalidate()
  invalidateCheckedEffects()
  ended = true
  gather?.cancel()
  chat.reset()
  witness = null
  pulseReady = false
  movePulse.stop()
  spawned = false
  preview.close()
  const endedReason = config.auth==='microsoft' && !['Server closed','Server shutting down'].includes(reason)
    ? (closing?'RelaySelf adapter shutdown':'authenticated connection ended') : String(reason || 'connection ended')
  emit('connection_end', { reason: endedReason })
  if (inputReader !== null) inputReader.close()
  process.exitCode = closing && !parentGone ? 0 : 3
})

function emitEffectResult (command, result, error = null, dispatch = undefined, authorityReleased = false) {
  if (closing || ended || bodyAborted) return
  emit('effect_result', {
    action_id: command.action_id,
    effect: command.effect,
    result,
    error,
    ...(result==='rejected' && dispatch==='NOT_APPLIED' ? {dispatch} : {}),
    ...(authorityReleased===true && dispatch!=='NOT_APPLIED' ? {authority_released:true} : {})
  })
}

async function handleEffect (command) {
  if (seenActionIds.has(command.action_id)) {
    emitEffectResult(command, 'rejected', 'duplicate_action_id')
    return
  }
  seenActionIds.add(command.action_id)
  // One request-local monotonic latch. Mark before calling any potentially
  // mutating game API (or acquiring ongoing MOVE authority), not after its
  // ACK. Only a witnessed command whose latch stays clear can attest that
  // this command did not apply a physical effect. Error text is diagnostic.
  let dispatched = false
  let writerEnded = false
  let prepared = null
  const markDispatched = () => { dispatched = true }
  const markAuthorityReleased = () => { writerEnded = true }
  const transportCurrent=()=>{
    try {
      const client=bot._client
      return client?.state==='play' && client.ended===false &&
        client.serializer?.writable===true && client.socket?.writable===true &&
        client.socket?.destroyed===false
    } catch { return false }
  }
  const sameEffectBody = () => spawned && pulseReady && !closing && !ended && !parentGone && !bodyAborted &&
    !movePulse.active() && !sleep?.blocksEffects() && sameEntity(actor,bot.entity) && bot.entities?.[actor.id]===bot.entity &&
    bot.health>0 && bot.world && typeof columns.level()==='string' &&
    Number.isSafeInteger(columns.epoch()) && typeof command.witness==='string'
  const samePreparedBody=()=>sameEffectBody() && witness?.id===command.witness && witness?.actor===actor
  // This is a distinct, command-local terminal authority fact. It is
  // never proof of success or no effect: equipment, inventory or a block
  // may already have changed. Only explicitly audited providers can mark
  // writerEnded, after all awaited sends and their own cleanup.
  const terminalBindingFailure=()=>{ try {
    if(!terminalAuthorityEffects.has(command.effect) || !dispatched || !writerEnded || !prepared)
      return 'WRITER_END_UNCONFIRMED'
    if(prepared.witness!==witness)return 'WITNESS_REPLACED'
    if(!samePreparedBody())return 'CURRENT_BODY_UNCONFIRMED'
    if(prepared.world!==bot.world || prepared.level!==columns.level() || prepared.epoch!==columns.epoch())
      return 'WORLD_BINDING_CHANGED'
    if(nativeErrorVersion!==prepared.errorVersion || !prepared.transport)return 'TRANSPORT_BINDING_CHANGED'
    if(bot._client!==prepared.client || bot._client.serializer!==prepared.serializer || bot._client.socket!==prepared.socket)
      return 'TRANSPORT_OWNER_CHANGED'
    if(!command.witness?.endsWith(':before') || command.action_id!==command.witness.slice(0,-7)+':'+command.effect)
      return 'REQUEST_BINDING_CHANGED'
    if(!fence.terminal(command,actor))return 'QUEUED_BODY_BINDING_CHANGED'
    return null
    } catch { return 'CURRENT_STATE_UNREADABLE' }
  }
  const terminalBinding=()=>terminalBindingFailure()===null
  const releaseReadback=()=>{ try { return Boolean(prepared && sameEffectBody() &&
    prepared.world===bot.world && prepared.level===columns.level() && prepared.epoch===columns.epoch() &&
    nativeErrorVersion===prepared.errorVersion && prepared.transport && transportCurrent() &&
    bot._client===prepared.client && bot._client.serializer===prepared.serializer &&
    bot._client.socket===prepared.socket && controlsReleased(bot,movePulse) &&
    bot.targetDigBlock===null && bot.usingHeldItem===false &&
    (command.effect!==BRACE_EFFECT || defense?.releaseCurrent(command)===true) &&
    bot.currentWindow==null && bot.inventory?.selectedItem===null)
    } catch { return false }
  }
  const authorityReleased=()=>terminalBinding()&&releaseReadback()
  const retainTerminal=()=>{
    const bindingFailure=terminalBindingFailure()
    if(bindingFailure===null)fence.rememberEffect(command,actor,releaseReadback)
    if(terminalAuthorityEffects.has(command.effect) && dispatched && !authorityReleased()){
      let reason=bindingFailure??'CURRENT_STATE_UNREADABLE'
      if(bindingFailure===null){
        try {
          if(!transportCurrent())reason='TRANSPORT_UNCONFIRMED'
          else if(!controlsReleased(bot,movePulse))reason='CONTROLS_ACTIVE'
          else if(bot.targetDigBlock!==null)reason='DIG_STATE_UNCONFIRMED'
          else if(bot.usingHeldItem!==false)reason='HELD_ITEM_STATE_UNCONFIRMED'
          else if(bot.currentWindow!=null)reason='WINDOW_ACTIVE'
          else if(bot.inventory?.selectedItem!==null)reason='CURSOR_UNCONFIRMED'
          else reason='CURRENT_BODY_UNCONFIRMED'
        } catch {reason='CURRENT_STATE_UNREADABLE'}
      }
      process.stderr.write('EFFECT_AUTHORITY_UNCONFIRMED '+command.effect+' '+reason+'\n')
    }
  }
  const applied=()=>{
    retainTerminal()
    emitEffectResult(command,'applied',null,undefined,authorityReleased())
  }
  const reject = error => {
    let proven = !dispatched && prepared && prepared.witness===witness && samePreparedBody() &&
      prepared.world===bot.world && prepared.level===columns.level() && prepared.epoch===columns.epoch()
    if (proven && command.effect==='set_control' && command.state===true && (step || corridor))
      proven = (step ?? corridor).retireUnissued(witness,command)
    if(!proven)retainTerminal()
    emitEffectResult(command,'rejected',error,proven?'NOT_APPLIED':undefined,!proven && authorityReleased())
  }

  if (spawned) freshInventory.currentSelf()
  if (!spawned) {
    reject('not_spawned')
    return
  }

  if (samePreparedBody()) prepared = {witness,world:bot.world,level:columns.level(),epoch:columns.epoch(),
    errorVersion:nativeErrorVersion,transport:transportCurrent(),client:bot._client,
    serializer:bot._client?.serializer,socket:bot._client?.socket}
  try {
    if(config.menu&&bot.currentWindow&&!menuEffects.has(command.effect)&&command.effect!=='clear_controls')throw new Error('active_menu_excludes_other_effects')
    if (['sleep_at_bed', 'wake_self'].includes(command.effect)) {
      if (!sleep || !pulseReady || closing || ended || lastLifeTick === null) {
        throw new Error('sleep_unavailable')
      }
      sleep.apply(command, witness, sleep.snapshot(), movePulse.active(), markDispatched)
      emitEffectResult(command, 'applied')
      return
    }
    if (sleep?.blocksEffects() && command.effect !== 'clear_controls') {
      throw new Error('sleeping_or_unconfirmed')
    }
    if (!freshInventory.handKnown() && ['equip_item', 'consume_held', 'attack_entity'].includes(command.effect)) {
      reject('selected_slot_unconfirmed')
      return
    }
    const starting = command.effect === 'set_control' && command.state
    const current = starting || command.effect === 'attack_entity'
      ? snapshotFromBot(bot, undefined, freshInventory)
      : null
    if (current && !current.readiness.nearby) {
      reject('nearby_scope_unconfirmed')
      return
    }
    if (!step && !corridor && command.step_seq !== undefined) throw new Error('adjacent_mode_unavailable')
    if (corridor && !starting && command.effect !== 'clear_controls') {
      throw new Error('home_corridor_allows_only_timed_move_and_stop')
    }
    if (command.effect === BRACE_EFFECT) {
      const bound=witness
      const current=()=>!!prepared&&witness===bound&&samePreparedBody()&&
        prepared.world===bot.world&&prepared.level===columns.level()&&prepared.epoch===columns.epoch()&&
        !bot.currentWindow&&controlsReleased(bot,movePulse)&&bot.targetDigBlock===null
      if(!defense||!bound||!current()){reject('defense_unavailable');return}
      await defense.perform(command,bound,current,markDispatched,markAuthorityReleased)
      applied()
      return
    }
    if (command.effect === SWIM_EFFECT) {
      const bound=witness
      const current=()=>!!prepared&&witness===bound&&samePreparedBody()&&
        prepared.world===bot.world&&prepared.level===columns.level()&&prepared.epoch===columns.epoch()&&
        !bot.currentWindow
      const lowOxygen=value=>Number.isFinite(value)&&value>=0&&value<6
      const emergency=command.emergency===true
      if(!step||!current()||bound.stage!=='ready'||(emergency?
         bound.waterState?.submerged!==true||bound.waterState?.in_water!==true||
         !lowOxygen(bound.oxygenLevel)||!lowOxygen(freshInventory.oxygenLevel()):
         bound.waterState?.escape!==command.target||swimWire(bot,columns)?.escape!==command.target)){
        reject('aquatic_move_unavailable');return
      }
      bound.stage=SWIM_EFFECT
      // For the low-oxygen request the ACK settles the bounded input, not
      // breathing. Only subsequent independent water observations certify air.
      const completed=emergency?
        await emergencySwimEscape(bot,columns,current,markDispatched,markAuthorityReleased):
        await swimEscape(bot,columns,command.target,current,markDispatched,markAuthorityReleased)
      if(completed&&authorityReleased())applied()
      else reject('aquatic_move_unconfirmed')
      return
    }
    if (command.effect === DROP_EFFECT) {
      const bound = witness
      const current = () => witness === bound && spawned && pulseReady && !closing && !ended &&
        !parentGone && bot.health > 0 && freshInventory.handKnown() && !movePulse.active()
      if (!release || !current()) throw new Error('drop_unavailable')
      await release.perform(command, bound, current, markDispatched, markAuthorityReleased)
      applied()
      return
    }
    if (agroEffects.has(command.effect)) {
      const bound = witness
      const current = () => witness === bound && spawned && pulseReady && !closing && !ended &&
        !parentGone && bot.health > 0 && freshInventory.handKnown() && !movePulse.active() &&
        !sleep?.blocksEffects()
      if (!agro || !current()) throw new Error('agro_unavailable')
      await agro.perform(command, bound, current, markDispatched, markAuthorityReleased)
      applied()
      return
    }
    if (command.effect === 'dig_block') {
      if (!gather) throw new Error('gather_unavailable')
      await gather.dig(command, witness, movePulse.active(), markDispatched, markAuthorityReleased)
      applied()
      return
    }
    if (command.witness !== undefined) {
      if (!pulseReady || closing) throw new Error('body_unavailable')
      admitWitnessedEffect(bot, witness, command, currentMobs)
    }
    if (command.effect === 'set_control') {
      if (command.destination !== undefined && (homeProbe || movePulse.active())) {
        throw new Error('continuous_move_unavailable')
      }
      if (corridor && starting) {
        current.actor = { entity_id: actor.id, spawn_seq: actor.since }
        if (!corridor.admit(current, homeProbe.read(current), witness, command)) {
          throw new Error('unconfirmed_home_corridor_leg')
        }
        markDispatched() // ongoing corridor authority was admitted
      }
      if (homeProbe && !corridor && starting) {
        current.actor = { entity_id: actor.id, spawn_seq: actor.since }
        const access = homeProbe.read(current)
        const before = witness?.homeAccess
        if (!before?.forward_clear || !access?.forward_clear || access.level !== before.level ||
            !access.pad.every((cell, i) => cell === before.pad[i]) ||
            command.control !== 'forward' || command.pulse_ms !== 200 ||
            !command.witness?.endsWith(':before') ||
            command.action_id !== command.witness.slice(0, -7) + ':start') {
          throw new Error('return_access_unconfirmed')
        }
      }
      if (step && starting) {
        current.actor = { entity_id: actor.id, spawn_seq: actor.since }
        // Admission must see the same current subject classification as the
        // before probe, not just the bare nearby registry projection.
        if (typeof command.destination === 'string' && command.destination.startsWith('subject:'))
          enrichObservedObjects(current, items, seq, columns.level(), columns.epoch())
        if (!step.admit(current, witness, command)) {
          const reason = step.admissionFailure?.()
          throw new Error(reason ? 'move_start_' + reason : 'unconfirmed_adjacent_step')
        }
        markDispatched() // ongoing MOVE authority was admitted
      }
      if (command.pulse_ms !== undefined) {
        const adaptive = command.destination !== undefined && typeof bot.look === 'function'
        if (!pulseReady || closing) { reject('timed_control_unavailable'); return }
        markDispatched()
        if (!movePulse.start(
          command.control, command.destination === undefined ? command.pulse_ms : DESTINATION_WALK_MS,
          corridor ? undefined : command.remaining, adaptive
        )) {
          reject('timed_control_unavailable')
          return
        }
      } else {
        if (movePulse.active()) {
          reject('timed_control_active')
          return
        }
        markDispatched()
        bot.setControlState(command.control, command.state)
      }
      emitEffectResult(command, 'applied')
      return
    }

    if (command.effect === 'clear_controls') {
      markDispatched()
      movePulse.stop()
      bot.clearControlStates()
      bot.jumpQueued=false
      step?.noteStop?.(command)
      corridor?.noteStop(command)
      emitEffectResult(command, 'applied')
      if(pulseReady && !closing && !ended && !parentGone && !bodyAborted) fence.cleared(command,actor)
      return
    }

    if (equipmentEffects.has(command.effect)) {
      const bound = witness
      const current = () => witness === bound && spawned && pulseReady && !closing && !ended &&
        bot.health > 0 && freshInventory.handKnown() && !movePulse.active() && !sleep?.blocksEffects()
      if (!equipment || !current()) throw new Error('equipment_unavailable')
      await equipment.perform(command, bound, current, markDispatched, markAuthorityReleased)
      applied()
      return
    }
    if (command.effect === LOOK_EFFECT) {
      const bound = witness
      if (!look) throw new Error('look_unavailable')
      look.arm(bound, () => witness === bound && lookAvailable(), markDispatched, command.direction)
      // A pending correlated sample is read-only (consumed by the next
      // probe, or cleared by a forced move). No physical writer remains.
      markAuthorityReleased()
      applied()
      return
    }

    if(menuEffects.has(command.effect)) {
      const bound=witness
      const current=()=>witness===bound&&spawned&&pulseReady&&!closing&&!ended&&!parentGone&&bot.health>0&&!movePulse.active()&&!sleep?.blocksEffects()&&sameEntity(bound?.actor,bot.entity)
      if(!menu||!current()||command.effect==='menu_open'&&!freshInventory.handKnown()||bound.id!==command.witness||bound.stage!=='ready')throw new Error('menu_unavailable')
      bound.stage=command.effect
      await menu.perform(command,bound,current,markDispatched)
      emitEffectResult(command,'applied');return
    }
    if (creationEffects.has(command.effect)) {
      const bound = witness
      const current = () => witness === bound && spawned && pulseReady && !closing && !ended &&
        bot.health > 0 && freshInventory.handKnown() && !movePulse.active()
      if (!creation || !current()) throw new Error('creation_unavailable')
      await creation.perform(command, bound, current, markDispatched, markAuthorityReleased)
      applied()
      return
    }

    if (command.effect === 'equip_item') {
      const item = bot.inventory.items().find(
        (candidate) => candidate.name === command.item_name
      )
      if (!item) {
        reject('item_not_found')
        return
      }
      markDispatched()
      await bot.equip(item, 'hand')
      if (command.witness !== undefined) {
        if (witness?.id !== command.witness) throw new Error('stale_equip')
        witness.equipped = item.name
      }
      // Fulfillment has joined all equip clicks. Rejection does not prove
      // that a click/window transaction has stopped.
      markAuthorityReleased()
      applied()
      return
    }

    if (command.effect === 'consume_held') {
      if (!bot.heldItem) {
        reject('no_held_item')
        return
      }
      markDispatched()
      await bot.consume()
      // A timeout/rejection may leave the stock eatingTask active. Only a
      // fulfilled completion can reach this marker; the bridge also checks
      // that usingHeldItem, cursor and controls are released.
      markAuthorityReleased()
      applied()
      return
    }

    if (command.effect === 'look') {
      markDispatched()
      await bot.look(command.yaw, command.pitch)
      emitEffectResult(command, 'applied')
      return
    }

    if (command.effect === 'attack_entity') {
      const target = resolveAttackEntity(bot, command.entity_id)
      issuedNpc = command.witness !== undefined ? witness : null
      if (!attackableMob(bot, target) || !(bot.entity.position.distanceTo(target.position) <= 3)) throw new Error('stale_mob')
      markDispatched()
      // Mineflayer 4.39 attack is a synchronous use_entity / swing pair,
      // with no scheduled continuation. Its result may still be unknown.
      try { await bot.attack(target) } finally { markAuthorityReleased() }
      applied()
      return
    }

    reject('unsupported_effect')
  } catch (error) {
    reject(String(error && error.message ? error.message : error))
  }
}

function handleShutdown () {
  // Latch before any callback can resume; no in-flight command retains authority.
  closing = true
  preview.close()
  microsoft?.stop()
  fence.invalidate()
  pulseReady = false
  try {
    movePulse.stop()
    if (spawned) bot.clearControlStates()
    gather?.cancel()
    sleep?.clear()
    invalidateCheckedEffects()
    release?.invalidate()
    menu?.invalidate()
    chat.reset()
    witness = null
    emit('shutdown_ack')
    inputReader?.close()
  } finally {
    // Pinned protocol end synchronously closes the outbound serializer. A
    // multi-click plugin already in flight cannot emit a follow-up write.
    try { bot.end('RelaySelf adapter shutdown') } finally { preview.close() }
  }
}

function decodeLine (line) {
  let raw
  try {
    raw = JSON.parse(line)
  } catch {
    return { type: 'command_error', message: 'invalid_json' }
  }
  try {
    const command=parseCommand(raw, config.move, config.creation, config)
    return ['effect','observe','chat_reply'].includes(command.type)?fence.capture(command):command
  } catch (error) {
    return { type: 'command_error', message: String(error && error.message ? error.message : error) }
  }
}

async function handleCommand (command) {
  if (command.type === 'command_error') {
    emit('command_error', { message: command.message })
    return
  }
  // Decoding occurs before the awaited command queue. An older unbound
  // command must not acquire the new actor after a death/respawn.
  if (['effect','observe','chat_reply'].includes(command.type) && !fence.accepts(command,actor)) {
    if(command.type==='effect'){
      const first=!seenActionIds.has(command.action_id)
      seenActionIds.add(command.action_id)
      const old=first?fence.retiredCommand(command):null
      if(old){emit('retired_effect',old);return}
      emitEffectResult(command,'rejected','retired_body_command')
    } else {
      if(command.type==='observe' && command.request_id!==undefined) {
        const first=admitProbeRequestId(seenProbeRequestIds,command.request_id)
        const old=first?fence.retiredObserve(command):null
        if(old){emit('retired_observe',old);return}
      }
      emit('command_error',{message:'retired_body_command'})
    }
    return
  }
  if (command.type === 'chat_reply') {
    chat.reply(command)
    return
  }
  if (command.type === 'effect') {
    fence.begin()
    try { await handleEffect(command) } finally { fence.end() }
    return
  }

  if (command.type === 'observe') {
    if (!spawned) {
      emit('command_error', { message: 'observe_before_spawn' })
      return
    }
    if (command.request_id !== undefined &&
        !admitProbeRequestId(seenProbeRequestIds, command.request_id)) {
      emit('command_error', { message: 'duplicate_probe_request_id' })
      return
    }
    emitObservation('probe', command.request_id, undefined, false, command.settled_step, command.destination, null, command.retreat_direction)
  }
}

inputReader = readline.createInterface({
  input: process.stdin,
  crlfDelay: Infinity
})

const lostParent = onParentLoss(bot, movePulse, () => {
  closing = parentGone = true
  microsoft?.stop()
  fence.invalidate()
  gather?.cancel()
  sleep?.clear()
  invalidateCheckedEffects()
  release?.invalidate()
  menu?.invalidate()
  chat.reset()
  pulseReady = false
  witness = null
  preview.close()
  process.exitCode = 3
})
function disconnectParent () {
  if (!closing && !ended) lostParent()
}
inputReader.on('close', disconnectParent)
process.stdout.on('error', disconnectParent)
inputReader.on('line', queueBridgeCommands(
  decodeLine, handleCommand, () => !closing && !ended && !bodyAborted, handleShutdown, emitAdapterError,
  command => gather?.cancelRequest(command),
  command => release?.cancelRequest(command, witness),
  command => equipment?.cancelRequest(command, witness),
  command => agro?.cancelRequest(command, witness)
))
