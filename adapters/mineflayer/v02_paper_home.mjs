// Fixed, read-only Paper payload on the existing connection. No coordinates
// can be requested. Replies cannot establish a route or dispatch a control.
export const homeChannel = 'relay:home_v1'

export function paperHome (bot, currentActor, changed, now = () => performance.now()) {
  let pending = null
  let advertised = false
  let last = -Infinity
  let next = 0
  let positive = false
  const clear = () => {
    pending = null
    positive = false
  }
  const uuid = value => typeof value === 'string' &&
      /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
    ? value.replaceAll('-', '').toLowerCase()
    : null

  bot.once('inject_allowed', () => {
    const client = bot._client
    client.prependListener('start_configuration', () => {
      clear()
      advertised = false
    })
    for (const name of ['login', 'respawn', 'position']) client.prependListener(name, clear)
    client.on('custom_payload', ({ channel, data }) => {
      if (channel !== homeChannel || !pending || !Buffer.isBuffer(data) || data.length !== 37 ||
          data.readUInt32BE(0) !== pending.id) return
      const { actor, sent } = pending
      pending = null // A matching reply is single-use, even if its readback is unusable.
      const p = bot.entity?.position
      const valid = now() - sent <= 400 && currentActor() === actor &&
        client.state === 'play' && bot.entity?.id === data.readInt32BE(4) &&
        uuid(client.uuid) === data.toString('hex', 8, 24) &&
        [p?.x, p?.y, p?.z].every((v, n) => Number.isFinite(v) &&
          Math.floor(v) === data.readInt32BE(24 + n * 4)) &&
        data[36] === 1
      if (valid || positive) changed(valid)
      positive = valid
    })
    bot.on('physicsTick', () => {
      const actor = currentActor()
      if (!actor || client.state !== 'play') return clear()
      const at = now()
      if (pending && at - pending.sent > 400) {
        if (positive) changed(false)
        clear()
      }
      if (pending || at - last < 500 || next === 0xFFFFFFFF || uuid(client.uuid) === null) return
      last = at
      if (!advertised) {
        client.write('custom_payload', {
          channel: 'minecraft:register', data: Buffer.from(homeChannel)
        })
        advertised = true
      }
      const data = Buffer.alloc(4)
      data.writeUInt32BE(++next)
      pending = { actor, id: next, sent: at }
      client.write('custom_payload', { channel: homeChannel, data })
    })
  })
  bot.on('death', clear)
  bot.on('end', clear)
}
