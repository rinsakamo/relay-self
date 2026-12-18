import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import test from 'node:test'
import { parseArgs, parseCommand } from './protocol.mjs'
import { publicChat } from './v02_chat.mjs'

const own = '12345678-1234-4321-abcd-098765432100'
const other = '12345678-1234-4321-abcd-098765432101'
const args = ['--host', '127.0.0.1', '--port', '25579', '--version', '1.21.8']

function setup (mode = 'reply_public', now = () => 100, monotonic) {
  const bot = new EventEmitter()
  const events = []
  const sends = []
  let timeout
  bot.player = { uuid: own }
  bot.chat = x => sends.push(x)
  const emit = (type, fields) => events.push({ type, ...fields })
  const chat = publicChat(bot, mode, emit, () => true, now, cb => { timeout = cb; return 1 }, () => {}, monotonic)
  const hear = (text, sender = other, translate = 'chat.type.text') =>
    bot.emit('message', { json: { translate, with: [{ text: 'Name' }, { text }] } }, 'chat', sender)
  const say = (input, text, expires = 300) =>
    chat.reply(parseCommand({ type: 'chat_reply', input_seq: input, request_id: 'request-' + input, text, expires_at: expires }))
  return { bot, hear, say, chat, sends, events, expire: () => timeout() }
}

test('chat requires explicit isolated launch and no legacy opt-in by omission', () => {
  assert.equal(parseArgs(args).chat, undefined)
  assert.equal(parseArgs([...args, '--chat', 'receive']).chat, 'receive')
  assert.throws(() => parseArgs(['--chat', 'receive']))
  assert.throws(() => parseArgs([...args, '--chat', 'on']))
  assert.throws(() => parseArgs([...args, '--chat', 'receive', '--chat', 'reply_public']))
  assert.throws(() => parseArgs([...args, '--chat', 'reply_public', '--host', 'host']))
  const off = setup('off')
  assert.equal(off.bot.listenerCount('message'), 0)
  off.say(1, 'blocked')
  assert.deepEqual(off.sends, [])
})

test('receive-only hears public speech, not private, rendered, unsolicited system or self', () => {
  const { bot, hear, say, events, sends } = setup('receive')
  hear('one')
  hear('private', other, 'commands.message.display.incoming')
  hear('team', other, 'chat.type.team.text')
  hear('self', own)
  hear('rendered', null)
  bot.emit('message', { json: { text: '<Oracle> request' } }, 'system', null)
  bot.emit('message', { json: { text: '[Oracle] ', extra: [{ text: 'question?', clickEvent: {} }] } }, 'system', null)
  bot.emit('message', { json: { text: '[Oracle] ', extra: [{ text: 'question?' }] } }, 'system', null)
  assert.deepEqual(events, [
    { type: 'public_speech', sender: other, text: 'one' },
    { type: 'public_speech', sender: null, text: 'question?' }
  ])
  say(1, 'no')
  assert.equal(events.at(-1).status, 'REJECTED')
  assert.deepEqual(sends, [])
})

test('receive-only accepts the compact plain Oracle part from Paper', () => {
  const { bot, events } = setup('receive')
  // Paper compact NBT text reaches Mineflayer as a single string in extra.
  const text = 'compact Oracle message'
  const json = { text: '[Oracle] ', extra: [text] }
  bot.emit('message', { json }, 'game_info', null)
  bot.emit('message', { json }, 'system', other)
  bot.emit('message', { json, unsigned: {} }, 'system', null)
  bot.emit('message', { json: { ...json, text: '[Other] ' } }, 'system', null)
  bot.emit('message', { json: { ...json, extra: [text, 'extra'] } }, 'system', null)
  bot.emit('message', { json: { ...json, extra: [{ text, bold: true }] } }, 'system', null)
  bot.emit('message', { json: { ...json, extra: ['not\na plain line'] } }, 'system', null)
  bot.emit('message', { json }, 'system', null)
  assert.deepEqual(events, [{ type: 'public_speech', sender: null, text }])
})

test('only the exact own echo confirms one public send without feeding back', () => {
  const { hear, say, events, sends } = setup()
  hear('a')
  hear('b')
  say(1, 'あったよ！')
  assert.equal(events.length, 2)
  hear('あったよ！') // someone else said it
  hear('wrong', own)
  assert.equal(events.length, 3)
  hear('あったよ！', own)
  assert.deepEqual(events.at(-1), { type: 'chat_result', request_id: 'request-1', input_seq: 1, status: 'SENT' })
  say(1, 'again')
  assert.equal(events.at(-1).status, 'REJECTED')
  assert.deepEqual(sends, ['あったよ！'])
})

test('invalid text, stale body, expired input and unseen source cannot trigger a send', () => {
  const { chat, hear, say, events, sends } = setup()
  for (const text of ['/stop', '  /stop', 'a\n/stop', 'a\r/stop', '\u202efoo', '§x', '\ud800', '🐦'.repeat(129)]) {
    hear('q')
    say(events.length, text)
    assert.equal(events.at(-1).status, 'REJECTED')
  }
  hear('q')
  say(events.length, 'late', 100)
  hear('q')
  chat.reset()
  say(events.length, 'old life')
  say(999, 'unknown source')
  assert.deepEqual(sends, [])
})

test('missing echo is UNKNOWN, late own echo cannot qualify a future send', () => {
  const { hear, say, events, sends, expire } = setup()
  hear('q1')
  say(1, 'a')
  expire()
  assert.equal(events.at(-1).status, 'UNKNOWN')
  hear('q2')
  say(3, 'a')
  hear('a', own)
  assert.deepEqual(sends, ['a'])
  assert.equal(events.at(-1).status, 'REJECTED')
})

test('ordinary Japanese spacing is normalized; decoration and private tails are not truncated', () => {
  const { bot, hear, events } = setup()
  hear('こんにちは　今どこ？')
  hear('hi\u00a0there')
  const json = { translate: 'chat.type.text', with: ['Name', { text: 'prefix' }] }
  bot.emit('message', { json: { ...json, extra: [{ text: ' omitted' }] } }, 'chat', other)
  bot.emit('message', { json, unsigned: { text: 'modified' } }, 'chat', other)
  assert.deepEqual(events.map(x => x.text), ['こんにちは 今どこ？', 'hi there'])
})

test('a duplicate own echo cannot confirm the same text twice or become an Oracle question', () => {
  const { bot, hear, say, events, sends } = setup()
  hear('first?')
  say(1, 'そうだね')
  hear('そうだね', own)
  assert.equal(events.at(-1).status, 'SENT')
  hear('next?')
  say(3, 'そうだね')
  hear('そうだね', own)
  assert.equal(events.at(-1).status, 'REJECTED')
  bot.emit('message', { json: { text: '[Oracle] ', extra: [{ text: 'そうだね' }] } }, 'system', null)
  assert.deepEqual(sends, ['そうだね'])
  assert.equal(events.length, 4)
})

test('a queued timer cannot extend the monotonic own-echo deadline or allow retry', () => {
  for (const delay of [-1, 999, 1000, 1250]) {
    let elapsed = 0
    const { hear, say, events, sends, expire } = setup('reply_public', () => 100, () => 100 + elapsed)
    hear('q1')
    say(1, 'a', 850)
    elapsed = delay
    hear('a', own)
    const within = delay === 999
    assert.equal(events.at(-1).status, within ? 'SENT' : 'UNKNOWN')
    const n = events.length
    expire()
    assert.equal(events.length, n)
    hear('q2')
    say(events.length, 'b')
    assert.deepEqual(sends, within ? ['a', 'b'] : ['a'])
  }
  let now = 100
  const { hear, say, events } = setup('reply_public', () => now)
  hear('q1')
  say(1, 'a', 850)
  now += 1250
  hear('a', own)
  assert.equal(events.at(-1).status, 'UNKNOWN')
})

test('registry-resolved public format must be unique and exact, not a rendered prefix', () => {
  const { bot, hear, events } = setup()
  const formatString = '<%s> %s'
  const entry = { name: 'minecraft:chat', formatString, parameters: ['sender', 'content'] }
  hear('registry absent', other, formatString)
  bot.registry = { chatFormattingById: { 0: entry }, chatFormattingByName: { 'minecraft:chat': entry } }
  hear('public', other, formatString)
  hear('not the registered spelling', other)
  bot.registry.chatFormattingById[1] = { ...entry, name: 'minecraft:msg_command_incoming' }
  hear('ambiguous', other, formatString)
  delete bot.registry.chatFormattingById[1]
  entry.parameters.reverse()
  hear('reordered', other, formatString)
  entry.parameters.reverse()
  const json = { translate: formatString, with: [{ text: 'Friend', extra: [{ text: 'prefix' }] }, { text: 'hidden' }] }
  bot.emit('message', { json }, 'chat', other)
  assert.deepEqual(events.map(event => event.text), ['public'])
})
