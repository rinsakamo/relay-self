import { buildingBlocks } from './materials_profile.mjs'

// Product identity is not a movement or DIG qualification. Keep positive
// loaded collision/registry and the existing bounded native DIG capability.
export function terrainDiggable(bot, block) {
  try {
    return !!block && Number.isSafeInteger(block.stateId) && !block.missingStateShape &&
      !!bot.registry?.blocksByName?.[block.name] && Array.isArray(block.shapes) && block.shapes.length>0 &&
      !['air','cave_air','void_air','water','lava','unknown'].includes(block.name) &&
      ![true,'true'].includes(block.getProperties?.()?.waterlogged) &&
      bot.canDigBlock(block)===true && validDigTime(bot.digTime(block))
  } catch { return false }
}
const validDigTime = ms => Number.isFinite(ms) && ms>=0 && ms<=6000
export function terrainWall (bot, columns, at, read = null) {
  const position=bot.entity?.position
  if (!position || !Number.isInteger(position.y) ||
      Math.abs(at.x-Math.floor(position.x))+Math.abs(at.z-Math.floor(position.z))!==1 ||
      ![position.y,position.y+1].includes(at.y)) return false
  const above=at.offset(0,1,0)
  if (!columns.has(above)) return false
  // A loaded stable upper cell is necessary; no falling or unknown material.
  const upper=read ? read(above) : bot.blockAt(above,false)
  return !!upper && (['air','cave_air'].includes(upper.name) && upper.shapes?.length===0 ||
    ['dirt','grass_block','stone','cobblestone','deepslate'].includes(upper.name) ||
    buildingBlocks.has(upper.name) && JSON.stringify(upper.shapes)==='[[0,0,0,1,1,1]]')
}
