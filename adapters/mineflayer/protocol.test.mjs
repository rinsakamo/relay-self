import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'

import {
  admitProbeRequestId,
  makeEnvelope,
  makeProbePayload,
  parseArgs,
  parseCommand,
  shouldEmitTimeObservation,
  snapshotFromBot
} from './protocol.mjs'

test('package pins the qualified Mineflayer major surface and Node floor', () => {
  const manifest = JSON.parse(
    readFileSync(new URL('./package.json', import.meta.url), 'utf8')
  )
  assert.equal(manifest.dependencies.mineflayer, '4.39.0')
  assert.equal(manifest.engines.node, '>=22')
})

test('adapter arguments default to local offline MVP connection values', () => {
  assert.deepEqual(parseArgs([]), {
    host: '127.0.0.1',
    port: 25565,
    username: 'RelaySelf',
    version: null
  })
})

test('adapter arguments accept explicit local server coordinates', () => {
  assert.deepEqual(
    parseArgs([
      '--host', 'localhost',
      '--port', '25566',
      '--username', 'Rin',
      '--version', '1.21.8'
    ]),
    {
      host: 'localhost',
      port: 25566,
      username: 'Rin',
      version: '1.21.8'
    }
  )
})

test('adapter arguments reject unknown or malformed values', () => {
  assert.throws(() => parseArgs(['--port', '0']), /1\.\.65535/)
  assert.throws(() => parseArgs(['--mystery', 'x']), /unknown argument/)
  assert.throws(() => parseArgs(['--host']), /missing value/)
})

test('set_control accepts only exact bounded control commands', () => {
  const command = parseCommand({
    type: 'effect',
    action_id: 'action-1',
    effect: 'set_control',
    control: 'forward',
    state: true
  })
  assert.deepEqual(command, {
    type: 'effect',
    action_id: 'action-1',
    effect: 'set_control',
    control: 'forward',
    state: true
  })

  assert.throws(
    () => parseCommand({
      type: 'effect',
      action_id: 'action-2',
      effect: 'set_control',
      control: 'teleport',
      state: true
    }),
    /unsupported control/
  )
  assert.throws(
    () => parseCommand({
      type: 'effect',
      action_id: 'action-3',
      effect: 'set_control',
      control: 'forward',
      state: true,
      duration: 10
    }),
    /fields are invalid/
  )
})

test('observe is a target-local snapshot probe, not an effect', () => {
  assert.deepEqual(
    parseCommand({ type: 'observe' }),
    { type: 'observe' }
  )
  assert.throws(
    () => parseCommand({ type: 'observe', action_id: 'not-an-action' }),
    /fields are invalid/
  )
})

test('clear_controls remains a primitive effect without hidden duration', () => {
  assert.deepEqual(
    parseCommand({
      type: 'effect',
      action_id: 'action-4',
      effect: 'clear_controls'
    }),
    {
      type: 'effect',
      action_id: 'action-4',
      effect: 'clear_controls'
    }
  )
})

test('look accepts only explicit finite yaw and pitch', () => {
  assert.deepEqual(
    parseCommand({
      type: 'effect',
      action_id: 'action-look',
      effect: 'look',
      yaw: Math.PI / 2,
      pitch: 0
    }),
    {
      type: 'effect',
      action_id: 'action-look',
      effect: 'look',
      yaw: Math.PI / 2,
      pitch: 0
    }
  )

  assert.throws(
    () => parseCommand({
      type: 'effect',
      action_id: 'action-look-bad',
      effect: 'look',
      yaw: Infinity,
      pitch: 0
    }),
    /finite number/
  )
  assert.throws(
    () => parseCommand({
      type: 'effect',
      action_id: 'action-look-extra',
      effect: 'look',
      yaw: 0,
      pitch: 0,
      destination: 'cave'
    }),
    /fields are invalid/
  )
})

test('equip_item and consume_held remain separate primitive effects', () => {
  assert.deepEqual(
    parseCommand({
      type: 'effect',
      action_id: 'action-equip',
      effect: 'equip_item',
      item_name: 'bread'
    }),
    {
      type: 'effect',
      action_id: 'action-equip',
      effect: 'equip_item',
      item_name: 'bread'
    }
  )
  assert.deepEqual(
    parseCommand({
      type: 'effect',
      action_id: 'action-consume',
      effect: 'consume_held'
    }),
    {
      type: 'effect',
      action_id: 'action-consume',
      effect: 'consume_held'
    }
  )
  assert.throws(
    () => parseCommand({
      type: 'effect',
      action_id: 'action-eat',
      effect: 'consume_held',
      item_name: 'bread'
    }),
    /fields are invalid/
  )
})

test('attack_entity requires one explicit non-negative entity id', () => {
  assert.deepEqual(
    parseCommand({
      type: 'effect',
      action_id: 'action-attack',
      effect: 'attack_entity',
      entity_id: 7
    }),
    {
      type: 'effect',
      action_id: 'action-attack',
      effect: 'attack_entity',
      entity_id: 7
    }
  )

  assert.throws(
    () => parseCommand({
      type: 'effect',
      action_id: 'action-attack-negative',
      effect: 'attack_entity',
      entity_id: -1
    }),
    /non-negative integer/
  )
  assert.throws(
    () => parseCommand({
      type: 'effect',
      action_id: 'action-attack-float',
      effect: 'attack_entity',
      entity_id: 7.5
    }),
    /non-negative integer/
  )
  assert.throws(
    () => parseCommand({
      type: 'effect',
      action_id: 'action-attack-extra',
      effect: 'attack_entity',
      entity_id: 7,
      repeat: true
    }),
    /fields are invalid/
  )
})

test('snapshot exposes survival facts without appraisal labels', () => {
  const snapshot = snapshotFromBot({
    health: 12,
    food: 7,
    foodSaturation: 5,
    oxygenLevel: 20,
    time: {
      timeOfDay: 13000,
      day: 2,
      isDay: false
    },
    entity: {
      id: 1,
      position: { x: 1.5, y: 64, z: -2.25 }
    },
    inventory: {
      items: () => [
        { name: 'bread', count: 3, slot: 10 },
        { name: 'oak_log', count: 5, slot: 9 }
      ]
    },
    entities: {
      1: {
        id: 1,
        name: 'player',
        type: 'player',
        position: { x: 1.5, y: 64, z: -2.25 }
      },
      2: {
        id: 2,
        name: 'zombie',
        type: 'mob',
        position: { x: 4.5, y: 64, z: -2.25 }
      },
      3: {
        id: 3,
        name: 'cow',
        type: 'mob',
        position: { x: 100, y: 64, z: 100 }
      }
    }
  })

  assert.deepEqual(snapshot, {
    health: 12,
    food: 7,
    food_saturation: 5,
    oxygen_level: null,
    position: { x: 1.5, y: 64, z: -2.25 },
    time: {
      time_of_day: 13000,
      day: 2,
      is_day: false
    },
    inventory: [
      { name: 'oak_log', count: 5, slot: 9 },
      { name: 'bread', count: 3, slot: 10 }
    ],
    nearby_entities: [
      {
        id: 2,
        name: 'zombie',
        type: 'mob',
        distance: 3,
        position: { x: 4.5, y: 64, z: -2.25 }
      }
    ],
    nearby_entities_coverage: {
      source_scope: 'mineflayer_entity_registry',
      max_distance: 16,
      max_entities: 16,
      candidate_count: 1,
      truncated: false
    }
  })
  const serialized = JSON.stringify(snapshot)
  assert.equal(serialized.includes('danger'), false)
  assert.equal(serialized.includes('fear'), false)
  assert.equal(serialized.includes('hostile'), false)
})

test('bounded entity snapshot declares truncation coverage', () => {
  const entities = {
    1: {
      id: 1,
      name: 'player',
      type: 'player',
      position: { x: 0, y: 64, z: 0 }
    }
  }
  for (let id = 2; id <= 18; id += 1) {
    entities[id] = {
      id,
      name: 'zombie',
      type: 'mob',
      position: { x: id - 1, y: 64, z: 0 }
    }
  }

  const snapshot = snapshotFromBot({
    health: 20,
    food: 20,
    foodSaturation: 5,
    oxygenLevel: 20,
    time: {
      timeOfDay: null,
      day: null,
      isDay: null
    },
    entity: {
      id: 1,
      position: { x: 0, y: 64, z: 0 }
    },
    inventory: {
      items: () => []
    },
    entities
  })

  assert.equal(snapshot.nearby_entities.length, 16)
  assert.deepEqual(
    snapshot.nearby_entities.map((entity) => entity.id),
    Array.from({ length: 16 }, (_, index) => index + 2)
  )
  assert.deepEqual(snapshot.nearby_entities_coverage, {
    source_scope: 'mineflayer_entity_registry',
    max_distance: 16,
    max_entities: 16,
    candidate_count: 16,
    truncated: false
  })
})

test('bounded entity snapshot marks in-radius candidates truncated at cap', () => {
  const entities = {
    1: {
      id: 1,
      name: 'player',
      type: 'player',
      position: { x: 0, y: 64, z: 0 }
    }
  }
  for (let id = 2; id <= 19; id += 1) {
    const angle = (id - 2) * (Math.PI * 2 / 18)
    entities[id] = {
      id,
      name: 'zombie',
      type: 'mob',
      position: {
        x: Math.cos(angle) * 5,
        y: 64,
        z: Math.sin(angle) * 5
      }
    }
  }

  const snapshot = snapshotFromBot({
    health: 20,
    food: 20,
    foodSaturation: 5,
    oxygenLevel: 20,
    time: {
      timeOfDay: null,
      day: null,
      isDay: null
    },
    entity: {
      id: 1,
      position: { x: 0, y: 64, z: 0 }
    },
    inventory: {
      items: () => []
    },
    entities
  })

  assert.equal(snapshot.nearby_entities.length, 16)
  assert.equal(snapshot.nearby_entities_coverage.candidate_count, 18)
  assert.equal(snapshot.nearby_entities_coverage.truncated, true)
})

test('snapshot still fails closed when health is not initialized', () => {
  assert.throws(
    () => snapshotFromBot({
      health: undefined,
      food: 20,
      foodSaturation: 5,
      oxygenLevel: 20,
      time: {
        timeOfDay: null,
        day: null,
        isDay: null
      },
      entity: {
        id: 1,
        position: { x: 0, y: 64, z: 0 }
      },
      inventory: {
        items: () => []
      },
      entities: {}
    }),
    /bot\.health must be a finite number/
  )
})

test('snapshot represents unobserved oxygen as null', () => {
  const snapshot = snapshotFromBot({
    health: 20,
    food: 20,
    foodSaturation: 5,
    oxygenLevel: undefined,
    time: {
      timeOfDay: null,
      day: null,
      isDay: null
    },
    entity: {
      id: 1,
      position: { x: 0, y: 64, z: 0 }
    },
    inventory: {
      items: () => []
    },
    entities: {}
  })

  assert.equal(snapshot.oxygen_level, null)
})

test('snapshot uses only nonnegative scoped oxygen, never the mutable bot cache', () => {
  const bot = {
    health: 20, food: 20, foodSaturation: 5,
    entity: { id: 1, position: { x: 0, y: 64, z: 0 } },
    inventory: { items: () => [] }, entities: {}
  }
  for (const cache of [20, -1, Number.NaN, undefined]) {
    bot.oxygenLevel = cache
    assert.equal(snapshotFromBot(bot).oxygen_level, null)
  }
  const scope = { handKnown: () => false, currentEntity: () => false }
  for (const [value, expected] of [[20, 20], [0, 0], [null, null], [-1, null], [Infinity, null]]) {
    assert.equal(snapshotFromBot(bot, undefined, {
      ...scope, oxygenLevel: () => value
    }).oxygen_level, expected)
  }
})

test('snapshot allows time to remain null before first time update', () => {
  const snapshot = snapshotFromBot({
    health: 20,
    food: 20,
    foodSaturation: 5,
    oxygenLevel: 20,
    time: {
      timeOfDay: null,
      day: null,
      isDay: null
    },
    entity: {
      id: 1,
      position: { x: 0, y: 64, z: 0 }
    },
    inventory: {
      items: () => []
    },
    entities: {}
  })

  assert.equal(snapshot.time, null)
  assert.deepEqual(snapshot.inventory, [])
  assert.deepEqual(snapshot.nearby_entities, [])
  assert.deepEqual(snapshot.nearby_entities_coverage, {
    source_scope: 'mineflayer_entity_registry',
    max_distance: 16,
    max_entities: 16,
    candidate_count: 0,
    truncated: false
  })
})

test('time admission ignores ordinary clock progression within one phase', () => {
  assert.equal(
    shouldEmitTimeObservation(null, null, { day: 2, isDay: true }),
    true
  )
  assert.equal(
    shouldEmitTimeObservation(2, true, { day: 2, isDay: true }),
    false
  )
  assert.equal(
    shouldEmitTimeObservation(2, true, { day: 2, isDay: false }),
    true
  )
  assert.equal(
    shouldEmitTimeObservation(2, false, { day: 3, isDay: true }),
    true
  )
  assert.equal(
    shouldEmitTimeObservation(2, false, { day: null, isDay: null }),
    false
  )
})

test('envelope preserves target-local session and monotonic sequence fields', () => {
  assert.deepEqual(
    makeEnvelope('session-1', 3, 'observation', { kind: 'health' }),
    {
      type: 'observation',
      session_id: 'session-1',
      seq: 3,
      kind: 'health'
    }
  )
})

test('observe correlation is optional, exact, ASCII and single-use in its session', () => {
  const parse = parseCommand
  assert.deepEqual(parse({ type: 'observe' }), { type: 'observe' })
  const command = { type: 'observe', request_id: 'MOVE-1:stop.probe' }
  assert.deepEqual(parse(command), command)
  for (const request_id of [null, '', 'bad\n', ' 日本', '.bad', 'a'.repeat(129)]) {
    assert.throws(() => parse({ type: 'observe', request_id }), /request_id/)
  }
  assert.throws(() => parse({ ...command, action_id: 'x' }), /fields/)
  const seen = new Set()
  assert.equal(admitProbeRequestId(seen, command.request_id), true)
  assert.equal(admitProbeRequestId(seen, command.request_id), false)
  assert.equal(admitProbeRequestId(new Set(), command.request_id), true)
  assert.deepEqual(makeProbePayload({ position: {} }, command.request_id), {
    kind: 'probe', snapshot: { position: {} }, request_id: command.request_id
  })
})

test('timed directional control is strictly bounded and unwinds by design', () => {
  const start = { type: 'effect', effect: 'set_control', action_id: 'move:start',
    control: 'forward', state: true, pulse_ms: 200 }
  assert.deepEqual(parseCommand(start), start)
  assert.throws(() => parseCommand({ ...start, pulse_ms: 201 }), /200 ms/)
  assert.throws(() => parseCommand({ ...start, control: 'jump' }), /directional/)
  assert.throws(() => parseCommand({ ...start, state: false }), /directional/)
})

test('witnessed effects keep strict primitive validation', () => {
  const command = { type: 'effect', effect: 'consume_held', action_id: 'eat', witness: 'request:before' }
  assert.deepEqual(parseCommand(command), command)
  assert.throws(() => parseCommand({ ...command, witness: 'bad\nvalue' }))
  assert.throws(() => parseCommand({ ...command, injected: true }))
})

test('approach distance is restricted to a witnessed timed direction', () => {
  const move = { type: 'effect', effect: 'set_control', action_id: 'm', control: 'forward',
    state: true, pulse_ms: 200, witness: 'before', remaining: 0.7 }
  assert.deepEqual(parseCommand(move), move)
  for (const remaining of [null, -1, '0.7', NaN, Infinity]) {
    assert.throws(() => parseCommand({ ...move, remaining }))
  }
  const { witness, ...plain } = move
  assert.throws(() => parseCommand(plain))
})

test('departing entity closes the binding before registry deletion or numeric reuse', () => {
  const bot = {
    entity: { id: 1, position: { x: 0, y: 64, z: 0 } },
    entities: { 7: { id: 7, type: 'hostile', name: 'zombie', position: { x: 0, y: 64, z: 1 } } },
    health: 20, food: 20, foodSaturation: 10, inventory: { items: () => [] }
  }
  assert.equal(snapshotFromBot(bot).nearby_entities.length, 1)
  assert.equal(snapshotFromBot(bot, 7).nearby_entities.length, 0)
  assert.equal(snapshotFromBot(bot, 7).nearby_entities_coverage.candidate_count, 0)
  bot.entities[7] = { ...bot.entities[7] }
  assert.equal(snapshotFromBot(bot).nearby_entities.length, 1)
})

test('witnessed NPC binding requires a valid, scoped observation generation', () => {
  const raw = { type: 'effect', effect: 'attack_entity', entity_id: 7, action_id: 'requested', witness: 'probe' }
  assert.throws(() => parseCommand(raw))
  for (const since of [null, -1, '1', 1.5, true]) {
    assert.throws(() => parseCommand({ ...raw, seen_since: since }))
  }
  assert.equal(parseCommand({ ...raw, seen_since: 3 }).seen_since, 3)
  assert.throws(() => parseCommand({ type: 'effect', effect: 'consume_held', action_id: 'a', witness: 'w', seen_since: 1 }))
})


test('life view must be explicitly negotiated on the pinned isolated adapter', () => {
  const opts = ['--port', '25579', '--version', '1.21.8', '--life-view', 'v1']
  assert.equal(parseArgs(opts).life_view, 'v1')
  assert.throws(() => parseArgs(['--life-view', 'v1']))
  assert.throws(() => parseArgs([...opts, '--host', 'example.invalid']))
  assert.throws(() => parseArgs([...opts, '--life-view', 'v1']))
})

test('C1 clock emits the first qualified sample and coarse boundary crossings only', () => {
  const sample = tick => ({ day: 0, timeOfDay: tick, isDay: tick < 13000 })
  assert.equal(shouldEmitTimeObservation(0, true, sample(11780), null), true)
  assert.equal(shouldEmitTimeObservation(0, true, sample(11799), 11780), false)
  assert.equal(shouldEmitTimeObservation(0, true, sample(11800), 11780), true)
  assert.equal(shouldEmitTimeObservation(0, true, sample(11800)), false)
  assert.equal(shouldEmitTimeObservation(0, true, sample(13000), 12999), true)
  assert.equal(shouldEmitTimeObservation(0, false, sample(24000), 13000), false)
})

test('independent isolated permissions never arm a different optional Skill effect', () => {
  const effects = { look: 'look_at_observed', release: 'drop_dirt', equipment: 'equip_head' }
  const names = Object.keys(effects)
  for (let mask = 0; mask < 8; mask++) {
    const capabilities = Object.fromEntries(names.map((name, n) => [name, !!(mask & (1 << n))]))
    for (const [permission, effect] of Object.entries(effects)) {
      const row = { type: 'effect', effect, action_id: `r:${effect}`, witness: 'r:before' }
      if (capabilities[permission]) {
        assert.deepEqual(parseCommand(row, undefined, undefined, capabilities), row)
      } else {
        assert.throws(() => parseCommand(row, undefined, undefined, capabilities))
      }
    }
    const cancel = { type: 'cancel_equipment', action_id: 'r:equip_head', witness: 'r:before' }
    if (capabilities.equipment) {
      assert.deepEqual(parseCommand(cancel, undefined, undefined, capabilities), cancel)
    } else {
      assert.throws(() => parseCommand(cancel, undefined, undefined, capabilities))
    }
    assert.throws(() => parseCommand({ ...cancel, action_id: 'r:drop_dirt' }, undefined, undefined, capabilities))
  }
})
