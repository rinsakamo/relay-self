// The pinned web renderer falls back from 1.21.8 to 1.21.4. Numeric state IDs
// differ between them; project by registry name/properties, never reinterpret
// a native ID as a viewer ID. This projection only goes to local browser.
export const DISPLAY_VERSION = '1.21.4'

export function viewerProjection (viewerRequire, sourceVersion) {
  const minecraftData = viewerRequire('minecraft-data')
  const Block = viewerRequire('prismarine-block')
  const source = minecraftData(sourceVersion)
  const target = minecraftData(DISPLAY_VERSION)
  const SourceBlock = Block(sourceVersion)
  const TargetBlock = Block(DISPLAY_VERSION)
  const BitArray = viewerRequire('prismarine-chunk/src/pc/common/BitArrayNoSpan')
  const blocks = new Map()
  const missing = target.blocksByName.magenta_concrete.defaultState
  const state = id => {
    if (blocks.has(id)) return blocks.get(id)
    const name = source.blocksByStateId[id]?.name
    const output = target.blocksByName[name]
    let result = output?.defaultState ?? missing
    if (output) {
      try {
        const all = SourceBlock.fromStateId(id).getProperties()
        const props = Object.fromEntries(output.states.map(({ name }) => [name, all[name]]))
        if (Object.values(props).every(value => value !== undefined)) {
          const translated = TargetBlock.fromProperties(name, props)
          const check = translated.getProperties()
          if (translated.name === name && Object.entries(props).every(([key,value]) => check[key] === value)) result = translated.stateId
        }
      } catch { /* missing state uses that same block's default appearance */ }
    }
    blocks.set(id,result)
    return result
  }
  const biome = id => target.biomesByName[source.biomes[id]?.name]?.id ?? target.biomesByName.plains.id
  function palette (raw, translate) {
    const p = JSON.parse(raw)
    if (p.type === 'single') p.value = translate(p.value)
    else if (p.type === 'indirect') p.palette = p.palette.map(translate)
    else if (p.type === 'direct') {
      // Browser JSON only: encode indexes in a local palette even when the
      // native network palette is global. This avoids any ID-size mismatch
      // and the pinned chunk library's direct JSON decoder limitation.
      const old = BitArray.fromJson(p.data)
      const values = []
      const indices = new Map()
      const mapped = old.toArray().map(id => {
        const v = translate(id)
        if (!indices.has(v)) { indices.set(v,values.length); values.push(v) }
        return indices.get(v)
      })
      return JSON.stringify({ type:'indirect',palette:values,maxBits:15,maxBitsPerBlock:15,
        data:BitArray.fromArray(mapped,Math.max(4,Math.ceil(Math.log2(values.length)))).toJson() })
    } else throw new Error('unknown viewer palette encoding')
    return JSON.stringify(p)
  }
  return Object.freeze({
    state,
    column (raw) {
      const column = JSON.parse(raw)
      column.sections = column.sections.map(rawSection => {
        const section = JSON.parse(rawSection)
        section.data = palette(section.data,state)
        return JSON.stringify(section)
      })
      column.biomes = column.biomes.map(rawBiome => palette(rawBiome,biome))
      // Viewer does not render arbitrary NBT. Keep signs/container contents
      // and other block-entity data out of this observation stream.
      column.blockEntities = {}
      return JSON.stringify(column)
    }
  })
}
