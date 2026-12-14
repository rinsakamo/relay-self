// No command bridge. Plain, public messages only. Default is no chat listener.
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

export function plainLine (value) {
  // Mineflayer splits long strings and newlines, and treats '/' as a command.
  return typeof value === 'string' && value.length <= 256 && value.trim() !== '' &&
    value.isWellFormed() && !/[\p{C}\p{Zl}\p{Zp}§]/u.test(value)
}

function publicFormat (registry, translation) {
  // 1.21.8 prismarine-chat replaces the type ID with the registry's format.
  // Another format sharing that spelling would make attribution ambiguous.
  if (!registry) return translation === 'chat.type.text'
  if (translation !== 'chat.type.text' && translation !== '<%s> %s') return false
  const entry = registry.chatFormattingByName?.['minecraft:chat']
  const types = registry.chatFormattingById
  const params = entry?.parameters
  if (!types || entry?.name !== 'minecraft:chat' || entry.formatString !== translation ||
      !Array.isArray(params) || params.length !== 2 ||
      params[0] !== 'sender' || params[1] !== 'content') return false
  const matching = Object.values(types).filter(row => row?.formatString === translation)
  return matching.length === 1 && matching[0] === entry
}

function plainComponent (part) {
  if (typeof part === 'string') return part
  return part && typeof part === 'object' && !Array.isArray(part) &&
    Object.hasOwn(part, 'text') && Object.keys(part).length === 1 ? part.text : null
}

function messageData (registry, msg, position, sender) {
  // Read only the narrow public translation. Whispers, team chats and
  // rendered lines with a forged "<name>" prefix do not supply identity.
  const raw = msg?.json
  if (msg?.unsigned) return null
  if (position === 'chat' && typeof sender === 'string' && uuid.test(sender) &&
      publicFormat(registry, raw?.translate) && Object.keys(raw).length === 2 &&
      Array.isArray(raw.with) && raw.with.length === 2 && plainLine(plainComponent(raw.with[0]))) {
    const text = plainComponent(raw.with[1])
    if (plainLine(text)) return { sender: sender.toLowerCase(), text }
  }
  // The single configured Paper format is dialogue data, not a trusted
  // speaker or a privileged source. Never accept arbitrary system messages.
  if (position === 'system' && sender == null && raw?.text === '[Oracle] ' &&
      Object.keys(raw).length === 2 && Array.isArray(raw.extra) && raw.extra.length === 1) {
    const part = raw.extra[0]
    if (part && Object.keys(part).length === 1 && plainLine(part.text)) {
      return { sender: null, text: part.text }
    }
  }
  return null
}

export function publicChat (bot, mode, emit, live, now, schedule = setTimeout, cancel = clearTimeout, monotonic = now ?? (() => performance.now())) {
  const wall = now ?? Date.now
  const offered = new Set()
  // A public echo has no request ID on this transport. Identical wire
  // replies cannot be correlated safely twice in one native DEV session.
  const sent = new Set()
  const canonical = text => text.replace(/\p{Zs}/gu, ' ')
  let pending = null
  let uncertain = false

  function result (command, status) {
    emit('chat_result', { request_id: command.request_id, input_seq: command.input_seq, status })
  }

  function finish (status) {
    if (pending === null) return
    const { command, timer } = pending
    pending = null
    cancel(timer)
    if (status === 'UNKNOWN') uncertain = true
    result(command, status)
  }

  function receive (msg, position, sender) {
    if (!live()) return
    const own = bot.player?.uuid
    if (typeof own !== 'string' || !uuid.test(own)) return
    const data = messageData(bot.registry, msg, position, sender)
    if (!data) return
    if (data.sender === own.toLowerCase()) {
      // A local method return is not delivery. Only our matching public echo
      // completes this send. Never feed our own echo to Perception.
      if (pending && pending.command.text === data.text) {
        // A delayed timer must never extend the admitted receipt window.
        const received = monotonic()
        finish(received >= pending.started && received < pending.deadline ? 'SENT' : 'UNKNOWN')
      }
      return
    }
    data.text = canonical(data.text)
    if (data.sender === null && sent.has(data.text)) return
    const id = emit('public_speech', data)
    if (mode === 'reply_public' && !uncertain && Number.isSafeInteger(id)) {
      offered.add(id)
      if (offered.size > 32) offered.delete(offered.values().next().value)
    }
  }

  function reply (command) {
    const ttl = command.expires_at - wall()
    if (mode !== 'reply_public' || !offered.delete(command.input_seq) ||
        !live() || pending || uncertain || !plainLine(command.text) ||
        sent.size >= 128 || sent.has(canonical(command.text)) ||
        command.text.trimStart().startsWith('/') || !(ttl > 0 && ttl <= 1000)) {
      result(command, 'REJECTED')
      return
    }
    sent.add(canonical(command.text))
    const started = monotonic()
    const ticket = { command, started, deadline: started + 1000 }
    pending = ticket
    ticket.timer = schedule(() => {
      if (pending === ticket) finish('UNKNOWN')
    }, 1000)
    try {
      bot.chat(command.text)
    } catch {
      finish('UNKNOWN')
    }
  }

  if (mode === 'receive' || mode === 'reply_public') bot.on('message', receive)
  return {
    reply,
    reset () {
      offered.clear()
      finish('UNKNOWN')
    }
  }
}
