// Optional local observation surface. No game input, new bot, LLM, or encoder.
import { EventEmitter } from 'node:events'
import { createServer } from 'node:http'
import { createRequire } from 'node:module'
import { dirname, join } from 'node:path'
import { DISPLAY_VERSION, viewerProjection } from './viewer_projection.mjs'

const VIEWER_VERSION = '1.33.0'
const HOST = '127.0.0.1'
const VIEW_RADIUS = 3
const CAMERA_INTERVAL_MS = 100
const BOT_EVENTS = ['entitySpawn', 'entityMoved', 'entityGone', 'chunkColumnLoad', 'blockUpdate']
const VIEW_EVENTS = new Set(['entity', 'loadChunk', 'unloadChunk', 'blockUpdate'])

export function previewConfig (env, game) {
  const raw = env.RELAY_MINECRAFT_VIEWER_PORT
  if (raw === undefined || raw === '') return null // Existing bridge does not load viewer packages.
  const port = Number(raw)
  if (!/^\d{4,5}$/.test(raw) || !Number.isInteger(port) || port < 1024 || port > 65535 ||
      port === game.port || game.host !== HOST || game.port === 25565 || game.version !== '1.21.8') {
    throw new Error('viewer requires a distinct loopback DEV port and local Minecraft 1.21.8')
  }
  return Object.freeze({ port, viewDistance: VIEW_RADIUS })
}

export function localRequest (req, port) {
  const hosts = new Set([`${HOST}:${port}`, `localhost:${port}`])
  const origin = req.headers.origin
  return req.socket.remoteAddress === HOST && hosts.has(req.headers.host) &&
    (origin === undefined || origin === `http://${req.headers.host}`) &&
    req.headers['sec-fetch-site'] !== 'cross-site'
}

function loadLibraries () {
  const require = createRequire(import.meta.url)
  const packagePath = require.resolve('prismarine-viewer/package.json')
  if (require(packagePath).version !== VIEWER_VERSION) throw new Error('unexpected viewer package version')
  const viewerRequire = createRequire(packagePath)
  // Deliberately do not import the public mineflayer() helper: it listens on
  // every interface, accepts pointer input and logs to the bridge stdout.
  const { WorldView } = require(join(dirname(packagePath), 'viewer/lib/worldView.js'))
  const express = viewerRequire('express')
  const { Server } = viewerRequire('socket.io')
  return { WorldView, express, Server, publicDir: join(dirname(packagePath), 'public'), viewerRequire }
}

function html () {
  return '<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">' +
    '<title>ReLM | Minecraft local view</title><style>html,body{margin:0;height:100%;overflow:hidden;background:#141922}' +
    'canvas{display:block;width:100%;height:100%}#label{position:fixed;top:12px;left:12px;background:#141922d9;color:white;' +
    'border-left:4px solid #e54c55;padding:9px 13px;font:13px system-ui;z-index:2;pointer-events:none}' +
    '</style><body><div id="label">ReLM • Minecraft / 一人称・閲覧専用<br>LOCAL ONLY • 1.21.4 表示モデル<br><span id="status">接続待ち</span></div>' +
    '<script src="/index.js"></script><script src="/preview-status.js"></script></body></html>'
}

function camera (bot) {
  const e = bot.entity
  if (!e || !e.position || ![e.position.x, e.position.y, e.position.z, e.yaw, e.pitch].every(Number.isFinite)) return null
  return { pos: { x: e.position.x, y: e.position.y, z: e.position.z }, yaw: e.yaw, pitch: e.pitch }
}

export function createLocalViewer (bot, options, { log, libraries = loadLibraries(), now = () => performance.now() }) {
  const { WorldView, express, Server, publicDir, viewerRequire } = libraries
  const projection = viewerProjection(viewerRequire, bot.version)
  const app = express()
  app.disable('x-powered-by')
  app.use((req, res, next) => {
    if (!localRequest(req, options.port) || !['GET', 'HEAD'].includes(req.method)) return res.sendStatus(403)
    res.setHeader('X-Content-Type-Options', 'nosniff')
    res.setHeader('Cross-Origin-Resource-Policy', 'same-origin')
    res.setHeader('Content-Security-Policy',
      "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; " +
      "worker-src 'self' blob:; frame-ancestors 'none'; connect-src 'self' " +
      `ws://${HOST}:${options.port} ws://localhost:${options.port}`)
    next()
  })
  app.get('/', (_req, res) => res.type('html').send(html()))
  app.get('/preview-status.js', (_req, res) => res.type('js').send(
    'const statusLabel=document.getElementById("status");' +
    'async function pulse(){try{const r=await fetch("/preview-status",{cache:"no-store"});' +
    'if(!r.ok)throw Error();const s=await r.json();' +
    'statusLabel.textContent=s.connected?"接続中":s.live?"再接続待ち（ページを更新）":"身体の再認証待ち";' +
    '}catch{statusLabel.textContent="接続終了（表示は停止済み）";}setTimeout(pulse,1000);}pulse();'))
  app.get('/preview-status', (_req,res) => {
    res.setHeader('Cache-Control','no-store')
    res.json({live:current(),connected:current() && client!==null})
  })
  app.use(express.static(publicDir, { dotfiles: 'deny', index: false }))
  const server = createServer(app)
  const io = new Server(server, {
    allowRequest: (req, accept) => accept(null, localRequest(req, options.port)),
    serveClient: false,
    maxHttpBufferSize: 4096
  })
  // The published Native spawn identifies a single display incarnation.
  // Reference checks below are passive: they never invoke body qualification,
  // mutate the game, or admit another actor when a lifecycle event is lost.
  let admitted = null
  let closed = false
  let client = null
  function current () {
    if (closed || admitted === null) return false
    if (admitted.entity !== bot.entity || admitted.world !== bot.world ||
        admitted.dimension !== bot.game?.dimension || (bot.health !== undefined && !(bot.health > 0))) {
      admitted = null // A lost display incarnation requires a new admitted spawn.
      return false
    }
    return true
  }

  function retire () {
    admitted = null
    if (client !== null) client.dispose()
  }
  function close () {
    if (closed) return
    closed = true
    retire()
    try { io.close() } catch { /* optional observation shutdown */ }
    server.closeAllConnections?.()
    if (server.listening) server.close()
  }

  io.on('connection', socket => {
    // One local browser/OBS source at a time: each additional viewer would
    // independently serialize chunks. No world data before admitted spawn.
    if (!current() || client !== null || camera(bot) === null) {
      socket.disconnect(true)
      return
    }
    let active = true
    let attached = false
    let busy = false
    let pending = null
    let last = -Infinity
    let view = null
    const feeds = []
    const relayBot = new EventEmitter()
    Object.defineProperties(relayBot, {
      username: { value: 'RelayLocalPreview' },
      entity: { get: () => bot.entity },
      entities: { get: () => bot.entities }
    })
    // The upstream WorldView accepts a mouseClick event when connected to a
    // socket. Supply an outbound-only interface instead: no inbound event
    // is registered, not even a raycast, and no bot methods are exposed.
    const output = {
      on () { return this },
      emit (name, data) {
        if (active && !current()) { dispose(); return }
        if (active && VIEW_EVENTS.has(name)) {
          try {
            if (name === 'entity' && data.id === bot.entity?.id) return
            const packet = name === 'blockUpdate'
              ? { ...data, stateId: projection.state(data.stateId) }
              : data
            socket.emit(name, packet)
          } catch { fail() }
        }
      }
    }
    const world = {
      async getColumnAt (pos) {
        if (!active || !current()) return null
        try {
          const column = await bot.world.getColumnAt(pos)
          if (!column || !active || !current()) return null
          const chunk = projection.column(column.toJson())
          return { toJson: () => chunk }
        } catch { return null }
      }
    }
    const dispose = () => {
      if (!active) return
      active = false
      pending = null
      for (const [name, fn] of feeds) bot.removeListener(name, fn)
      if (attached) {
        try { view.removeListenersFromBot(relayBot) } catch { /* only view cleanup */ }
      }
      if (client?.dispose === dispose) client = null
      if (socket.connected) socket.disconnect(true)
    }
    client = { dispose }
    socket.once('disconnect', dispose)
    const fail = () => { log('viewer client retired'); dispose() }
    async function pump () {
      if (busy || !active) return
      busy = true
      try {
        while (active && pending !== null) {
          const pos = pending
          pending = null
          await view.updatePosition(pos)
        }
      } catch { fail() } finally { busy = false }
    }
    const tick = () => {
      if (!active) return
      if (!current()) { dispose(); return }
      if (now() - last < CAMERA_INTERVAL_MS) return
      const packet = camera(bot)
      if (packet === null) { dispose(); return }
      last = now()
      socket.emit('position', packet) // yaw + pitch selects first-person camera.
      pending = packet.pos
      void pump()
    }
    try {
      const initial = camera(bot)
      view = new WorldView(world, options.viewDistance, initial.pos, output)
      socket.emit('version', DISPLAY_VERSION)
      socket.emit('position', initial) // Show stationary initial gaze too.
      attached = true
      view.listenToBot(relayBot)
      for (const name of BOT_EVENTS) {
        const fn = (...args) => {
          if (!active) return
          try {
            // WorldView's event listeners are observation-only. Filter null
            // old block updates; its pinned implementation requires both.
            if (name !== 'blockUpdate' || (args[0] && args[1])) relayBot.emit(name, ...args)
          } catch { fail() }
        }
        feeds.push([name, fn])
        bot.on(name, fn)
      }
      // Physics events also track gaze while the position stays unchanged.
      feeds.push(['physicsTick', tick])
      bot.on('physicsTick', tick)
      busy = true
      Promise.resolve(view.init(initial.pos)).catch(fail).finally(() => {
        busy = false
        void pump()
      })
    } catch { fail() }
  })
  server.on('error', error => { log(`viewer unavailable: ${error.code || error.name}`); close() })
  server.listen(options.port, HOST, () => log(`viewer ready: http://${HOST}:${options.port}/`))
  return Object.freeze({
    spawn () {
      if (closed) return
      retire()
      if (camera(bot) !== null && bot.world) {
        admitted = { entity: bot.entity, world: bot.world, dimension: bot.game?.dimension }
      }
    },
    retire,
    close,
    server // Tests can prove address and release, never a physical grant.
  })
}

export function previewLifecycle (bot, game, env = process.env, {
  log = message => process.stderr.write(`[local-preview] ${message}\n`),
  create = createLocalViewer
} = {}) {
  let options
  try { options = previewConfig(env, game) } catch (error) { log(error.message) }
  let viewer
  let retired = false
  return Object.freeze({
    spawn () {
      if (!options || retired) return
      try {
        viewer ??= create(bot, options, { log })
        viewer.spawn()
      } catch (error) {
        retired = true
        log(`viewer unavailable: ${error.code || error.name}`)
      }
    },
    retire () {
      try { viewer?.retire() } catch { log('viewer retirement failed') }
    },
    close () {
      retired = true
      try { viewer?.close() } catch { log('viewer close failed') }
    }
  })
}
