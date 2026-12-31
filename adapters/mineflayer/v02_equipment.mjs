import { readFileSync } from 'node:fs'

const profile = JSON.parse(readFileSync(new URL(
  '../../src/relay_v02/world_profiles/minecraft_armor.json', import.meta.url
), 'utf8'))
const armor = profile.slots.flatMap(({slot,suffix}) =>
  profile.materials.map(material=>({slot,name:material+'_'+suffix})))
const otherArmor = armor.length+1
const additional = profile.additional.flatMap(({slot,items}) => items.map(name=>({slot,name})))
const gearItems = [...armor, null, ...additional]
const roles = [...profile.slots, ...profile.additional]
const armorCode = new Map(gearItems.flatMap((item,index)=>item ? [[item.name,index+1]] : []))
const HEAD = 5
const names = ['leather_helmet', 'iron_helmet']
export const equipmentEffects = new Set(['equip_head', 'unequip_head', 'equip_armor', 'unequip_armor'])

export function admitEquipmentCommand (command, enabled) {
  return enabled === true && equipmentEffects.has(command.effect) &&
    (command.target === undefined || typeof command.target === 'string' && /^armor:[a-z_]+:[a-z0-9_]+:[0-9]{1,2}$/.test(command.target)) &&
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
  generic ? window.slots.slice(5,46) : [window.slots[HEAD], ...window.slots.slice(9, 45)]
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

function armorTransfer (effect, view, target) {
  if (!['equip_armor','unequip_armor'].includes(effect) || view.length!==41) return null
  const carry = view.slice(4,31)
  const plans = []
  for (const {slot,role} of roles) {
    const current = view[slot-5]
    if (current>0 && gearItems[current-1] && gearItems[current-1].slot!==slot) return null
    if (effect==='equip_armor' && current===0) {
      for (const [i,item] of carry.entries()) {
        const gear = gearItems[item-1]
        if (gear?.slot===slot) plans.push({item,source:i+9,dest:slot,target:`armor:${role}:${gear.name}:${i+9}`})
      }
    } else if (effect==='unequip_armor' && gearItems[current-1]?.slot===slot && carry.includes(0)) {
      const dest=carry.indexOf(0)+9
      plans.push({item:current,source:slot,dest,target:`armor:${role}:${gearItems[current-1].name}:${dest}`})
    }
  }
  return target === undefined ? (plans.length === 1 ? plans[0] : null) : plans.find(plan=>plan.target===target) ?? null
}

export function nativeEquipment (bot, readback, generic = false) {
  let active = null
  const cancelled = new WeakMap()
  let proof = null
  let verified = null
  const groundedSurvival = () => bot.game?.gameMode === 'survival' && bot.entity?.onGround === true
  const currentSlots = () => slots(bot.inventory,generic,bot.registry)
  // Pinned Mineflayer clickWindow waits 500ms after digging for *any* slot
  // >= QUICK_BAR_START, including offhand. Refuse that deferred write rather
  // than letting it occur after our current witness/owner has expired.
  const immediateClick = slot => slot < bot.QUICK_BAR_START || bot.lastDigTime == null ||
    Date.now() - bot.lastDigTime >= 500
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
      const plan = generic ? armorTransfer(command.effect, before, command.target) : transfer(command.effect, before)
      if (!plan) throw new Error('unavailable_equipment_transfer')
      proof = verified = null
      const stop = new AbortController()
      active = { action: command.action_id, witness, stop }
      const window = bot.inventory
      const bound = () => !stop.signal.aborted && current() && groundedSurvival() &&
        bot.inventory === window && bot.currentWindow == null
      try {
        const full = await readback.sync(bound, currentSlots, stop.signal)
        if (!bound() || !readback.ready() || !equal(full, before) || !equal(currentSlots(), before) ||
            !immediateClick(plan.source) || !immediateClick(plan.dest)) {
          throw new Error('stale_equipment_transfer')
        }
        // Two standard player-slot clicks. No slot in the command, no swap
        // over an occupied destination, no click outside or dropping fallback.
        markDispatched()
        await bot.clickWindow(plan.source, 0, 0)
        const intermediate = before.slice()
        intermediate[index(plan.source)] = 0
        if (!bound() || kind(window.selectedItem,generic,bot.registry) !== plan.item || !equal(currentSlots(), intermediate) ||
            !immediateClick(plan.dest)) {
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
