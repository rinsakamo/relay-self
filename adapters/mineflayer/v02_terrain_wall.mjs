import { buildingBlocks, wallDigProducts } from './materials_profile.mjs'

export const terrainDig = new Set(['dirt', 'grass_block', ...Object.keys(wallDigProducts)])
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
