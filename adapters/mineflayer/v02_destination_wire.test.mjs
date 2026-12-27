import assert from 'node:assert/strict'
import test from 'node:test'
import { parseCommand } from './protocol.mjs'

test('only a bounded canonical destination identifier may join a settled read', () => {
  const read = { type: 'observe', request_id: 'run:next', settled_step: 8, destination: 'place:5:1:64:-29' }
  assert.deepEqual(parseCommand(read, 'observed_steps'), read)
  for (const mode of [undefined, 'adjacent_once', 'home_corridor']) assert.throws(() => parseCommand(read, mode))
  for (const value of [
    { request_id: 'run:before' }, { settled_step: undefined }, { x: 1 }, { destination: [1, 64, -29] },
    { destination: 'place:01:1:64:-29' }, { destination: 'place:5:-0:64:-29' },
    { destination: 'place:9:1:64:-29' }, { destination: 'place:5:1:64:-29\n' },
    { destination: 'place:5:1:2049:-29' }, { destination: 'place:5:30000000:64:-29' }
  ]) assert.throws(() => parseCommand({ ...read, ...value }, 'observed_steps'))
  assert.throws(() => parseCommand({ type: 'observe', destination: read.destination }, 'observed_steps'))
})


test('continuous destination START is scoped to a witnessed observed step', () => {
  const start = { type: 'effect', effect: 'set_control', control: 'left', state: true,
    pulse_ms: 200, action_id: 'route:part:0:start', witness: 'route:part:0:before',
    remaining: 1, step_seq: 9, destination: 'place:5:1:64:-29' }
  assert.deepEqual(parseCommand(start, 'observed_steps'), start)
  const { witness, ...unbound } = start
  assert.throws(() => parseCommand(unbound, 'observed_steps'))
  for (const change of [
    { destination: 'place:10:1:64:-29' }, { destination: [1, 64, -29] },
    { action_id: 'different:start' }, { witness: 'route:part:0:watch:0' },
    { pulse_ms: 15000 }, { state: false }, { step_seq: undefined },
  ]) assert.throws(() => parseCommand({ ...start, ...change }, 'observed_steps'))
  assert.throws(() => parseCommand(start, 'adjacent_once'))
})


test('a tracked subject identifier uses identity, not an invented coordinate or grant', () => {
  const subject = 'subject:7:12'
  const read = { type: 'observe', request_id: 'run:next', settled_step: 8, destination: subject }
  const start = { type: 'effect', effect: 'set_control', control: 'left', state: true,
    pulse_ms: 200, action_id: 'run:start', witness: 'run:before',
    remaining: 1, step_seq: 8, destination: subject }
  // Step 8 may be a still-current physical witness; a later observed
  // subject birth 12 is checked against live observation on admission.
  assert.deepEqual(parseCommand(read, 'observed_steps'), read)
  assert.deepEqual(parseCommand(start, 'observed_steps'), start)
  for (const value of ['subject:07:12', 'subject:7:012', 'subject:-1:12', 'subject:-0:12',
    'subject:7:0', 'subject:7:-1', 'subject:9007199254740992:1',
    'subject:1:9007199254740992', 'subject:7:12:1:0:1', 'subject:7:12\n']) {
    assert.throws(() => parseCommand({ ...read, destination: value }, 'observed_steps'))
    assert.throws(() => parseCommand({ ...start, destination: value }, 'observed_steps'))
  }
  assert.throws(() => parseCommand({ ...start, witness: undefined }, 'observed_steps'))
  assert.throws(() => parseCommand({ ...read, settled_step: undefined }, 'observed_steps'))
  assert.throws(() => parseCommand(start, 'adjacent_once'))
})
