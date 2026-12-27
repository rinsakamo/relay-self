import { readFileSync } from 'node:fs'

const profile = JSON.parse(readFileSync(new URL(
  '../../src/relay_v02/world_profiles/minecraft_armor.json', import.meta.url
), 'utf8'))
const armor = profile.slots.flatMap(({slot,suffix}) =>
  profile.materials.map((material,index)=>({slot,name:material+'_'+suffix,rank:index+1})))
const armorCode = new Map(armor.map((item,index)=>[item.name,index+1]))
const otherArmor = armor.length+1
const HEAD = 5
const names = ['leather_helmet', 'iron_helmet']
export const equipmentEffects = new Set(['equip_head', 'unequip_head', 'equip_armor', 'unequip_armor'])

export function admitEquipmentCommand (command, enabled) {
  return enabled === true && equipmentEffects.has(command.effect) &&
    typeof command.witness === 'string' && command.witness.endsWith(':before') &&
    command.action_id === command.witness.slice(0, -7) + ':' + command.effect
}

export function admitEquipmentCancel (command, enabled) {
  return command.type === 'cancel_equipment' && [...equipmentEffects].some(
    effect => admitEquipmentCommand({ ...command, effect }, enabled)
  )
}

function plain (item) {
  // Pinned prismarine-item locally attaches legacy Damage:0 to even an
  // undecorated 1.21.8 armor item. Components expose real customized items.
  const nbt = item?.nbt
  const vanilla = nbt == null || (nbt.type === 'compound' && Object.keys(nbt.value ?? {}).length === 1 &&
    nbt.value.Damage?.type === 'int' && nbt.value.Damage?.value === 0)
  return item?.count === 1 && vanilla && item.components?.length === 0 &&
    item.removedComponents?.length === 0
}

function kind (item, generic, registry) {
  if (item === null) return 0
  if (!generic) return plain(item) && names.includes(item.name) ? 1 + names.indexOf(item.name) : 3
  const code = armorCode.get(item?.name)
  return code && plain(item) && registry?.itemsByName?.[item.name]?.id === item.type
    ? code : otherArmor
}

const slots = (window, generic, registry) => (
  generic ? window.slots.slice(5,45) : [window.slots[HEAD], ...window.slots.slice(9, 45)]
).map(item=>kind(item,generic,registry))
const equal = (a, b) => a?.length === b?.length && a?.every((x, i) => x === b[i])

function transfer (effect, view) {
  const head = view[0]
  // Only main storage 9..35. Quickbar clicks have an internal post-DIG await
  // before the actual native write; ordinary storage clicks have no such gap.
  const carry = view.slice(1, 28)
  if (effect === 'equip_head' && head === 0) {
    const item = carry.includes(2) ? 2 : carry.includes(1) ? 1 : null
    if (item !== null) return { item, source: carry.indexOf(item) + 9, dest: HEAD }
  }
  if (effect === 'unequip_head' && head === 1 && carry.includes(2) && carry.includes(0)) {
    return { item: 1, source: HEAD, dest: carry.indexOf(0) + 9 }
  }
  return null
}

function armorTransfer (effect, view) {
  if (!['equip_armor','unequip_armor'].includes(effect) || view.length!==40) return null
  const carry = view.slice(4,31)
  const plans = []
  for (const {slot} of profile.slots) {
    const current = view[slot-5]
    if (current>0 && current<=armor.length && armor[current-1].slot!==slot) return null
    const matches = carry.map((item,index)=>({item,source:index+9,gear:armor[item-1]}))
      .filter(({gear})=>gear?.slot===slot)
      .sort((a,b)=>b.gear.rank-a.gear.rank || a.source-b.source)
    if (!matches.length) continue
    const desired = matches[0]
    if (effect==='equip_armor' && current===0) {
      plans.push({item:desired.item,source:desired.source,dest:slot,gearSlot:slot,gain:desired.gear.rank})
    } else if (effect==='unequip_armor' && armor[current-1]?.slot===slot &&
        desired.gear.rank>armor[current-1].rank && carry.includes(0)) {
      plans.push({item:current,source:slot,dest:carry.indexOf(0)+9,gearSlot:slot,
        gain:desired.gear.rank-armor[current-1].rank})
    }
  }
  return plans.sort((a,b)=>b.gain-a.gain || a.gearSlot-b.gearSlot ||
    (a.source===a.gearSlot?a.dest:a.source)-(b.source===b.gearSlot?b.dest:b.source))[0] ?? null
}

export function nativeEquipment (bot, readback, generic = false) {
  let active = null
  const cancelled = new WeakMap()
  let proof = null
  let verified = null
  const groundedSurvival = () => bot.game?.gameMode === 'survival' && bot.entity?.onGround === true
  const currentSlots = () => slots(bot.inventory,generic,bot.registry)
  const index = n => generic ? n-5 : n === HEAD ? 0 : n - 8
  return {
    invalidate () {
      proof = verified = null
      active?.stop.abort()
      return active !== null
    },
    cancelRequest (command, witness) {
      if (!admitEquipmentCancel(command, true) || !witness?.equipment ||
          command.witness !== witness.id) return
      const ids = cancelled.get(witness) ?? new Set()
      ids.add(command.action_id) // At most the four typed effects for this exact before-probe.
      cancelled.set(witness, ids)
      if (active?.witness === witness && active.action === command.action_id) active.stop.abort()
    },
    read () {
      if (!groundedSurvival() || !readback.ready()) return null
      const view = currentSlots()
      return { slots: view, proof: equal(view, verified) ? proof : null }
    },
    async perform (command, witness, current, markDispatched = () => {}, markAuthorityReleased = () => {}) {
      if (active || !admitEquipmentCommand(command, true) || !witness?.equipment ||
          witness.id !== command.witness || cancelled.get(witness)?.has(command.action_id) ||
          !current() || !groundedSurvival()) {
        throw new Error('equipment_unavailable')
      }
      const before = witness.equipment.slots
      const plan = generic ? armorTransfer(command.effect, before) : transfer(command.effect, before)
      if (!plan) throw new Error('unavailable_equipment_transfer')
      proof = verified = null
      const stop = new AbortController()
      active = { action: command.action_id, witness, stop }
      const window = bot.inventory
      const bound = () => !stop.signal.aborted && current() && groundedSurvival() &&
        bot.inventory === window && bot.currentWindow == null
      try {
        const full = await readback.sync(bound, currentSlots, stop.signal)
        if (!bound() || !readback.ready() || !equal(full, before) || !equal(currentSlots(), before)) {
          throw new Error('stale_equipment_transfer')
        }
        // Two standard player-slot clicks. No slot in the command, no swap
        // over an occupied destination, no click outside or dropping fallback.
        markDispatched()
        await bot.clickWindow(plan.source, 0, 0)
        const intermediate = before.slice()
        intermediate[index(plan.source)] = 0
        if (!bound() || kind(window.selectedItem,generic,bot.registry) !== plan.item || !equal(currentSlots(), intermediate)) {
          throw new Error('stale_equipment_before_deposit')
        }
        await bot.clickWindow(plan.dest, 0, 0)
        intermediate[index(plan.dest)] = plan.item
        const after = await readback.sync(bound, currentSlots, stop.signal)
        if (!bound() || !equal(after, intermediate) || !equal(currentSlots(), after)) {
          throw new Error('unconfirmed_equipment_transfer')
        }
        verified = after
        proof = command.action_id
      } finally {
        active = null
        // All pinned player-slot writes/readback calls have returned.
        markAuthorityReleased()
      }
    }
  }
}
