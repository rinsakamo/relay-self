import { test } from 'node:test'
import assert from 'node:assert/strict'
import { EventEmitter, once } from 'node:events'
import { createRequire } from 'node:module'
import { request } from 'node:http'
import { dirname, join } from 'node:path'
import { promisify } from 'node:util'
import { execFile } from 'node:child_process'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { createServer as reserve } from 'node:net'
import { createLocalViewer, localRequest, previewConfig, previewLifecycle } from './local_viewer.mjs'
import { viewerProjection, DISPLAY_VERSION } from './viewer_projection.mjs'

const game = { host: '127.0.0.1', port: 25577, version: '1.21.8' }

test('viewer is opt-in, isolated, no public listener choice and no default dependency load', () => {
  assert.equal(previewConfig({}, game), null)
  assert.equal(previewConfig({ RELAY_MINECRAFT_VIEWER_PORT: '8877' }, game).port, 8877)
  for (const value of ['0','25577','80','8877:0.0.0.0','8877x','99999']) {
    assert.throws(() => previewConfig({ RELAY_MINECRAFT_VIEWER_PORT: value }, game))
  }
  assert.throws(() => previewConfig({ RELAY_MINECRAFT_VIEWER_PORT: '8877' }, {...game, host:'example.com'}))
  assert.throws(() => previewConfig({ RELAY_MINECRAFT_VIEWER_PORT: '8877' }, {...game, port:25565}))
  const errors = []
  let calls = 0
  const create = () => { calls++; throw new Error('fixture failed') }
  const dormant = previewLifecycle({}, game, {}, { create, log: message => errors.push(message) })
  dormant.spawn(); dormant.close()
  assert.equal(calls, 0)
  const optional = previewLifecycle({},game,{RELAY_MINECRAFT_VIEWER_PORT:'8877'}, {create, log: message => errors.push(message)})
  optional.spawn(); optional.spawn(); optional.retire(); optional.close()
  assert.equal(calls,1)
  assert.equal(errors.length,1)
})

test('only literal local Host and same-origin request can enter preview', () => {
  const req = {socket:{remoteAddress:'127.0.0.1'},headers:{host:'127.0.0.1:8877'}}
  assert.equal(localRequest(req,8877),true)
  assert.equal(localRequest({...req,headers:{...req.headers,origin:'https://example.com'}},8877),false)
  assert.equal(localRequest({...req,headers:{host:'attacker.example:8877'}},8877),false)
  assert.equal(localRequest({...req,socket:{remoteAddress:'192.168.1.99'}},8877),false)
})

const require = createRequire(import.meta.url)
let real
try {
  const deps = createRequire(require.resolve('prismarine-viewer/package.json'))
  real = { io:deps('socket.io-client').io, Vec3:deps('vec3').Vec3,
    Chunk:deps('prismarine-chunk')('1.21.8'), DisplayChunk:deps('prismarine-chunk')(DISPLAY_VERSION), deps }
} catch { real = null }

const delay = ms => new Promise(resolve => setTimeout(resolve,ms))
async function freePort () {
  const s = reserve()
  s.listen(0,'127.0.0.1')
  await once(s,'listening')
  const port = s.address().port
  await new Promise(resolve=>s.close(resolve))
  return port
}
function get (port, path='/', headers={}) {
  return new Promise((resolve,reject)=>{
    const req = request({hostname:'127.0.0.1',port,path,headers},res=>{
      const data=[]
      res.on('data', part=>data.push(part))
      res.on('end',()=>resolve({status:res.statusCode, data:Buffer.concat(data).toString()}))
    })
    req.on('error',reject);req.end()
  })
}
const next = (socket,event) => new Promise(resolve=>socket.once(event, resolve))

test('projection maps differing state IDs, exact properties and direct palettes without changing Native chunk',
  {skip:!real}, () => {
    const { Chunk, DisplayChunk, Vec3, deps } = real
    const mc = deps('minecraft-data')
    const a = mc('1.21.8'), b = mc(DISPLAY_VERSION)
    const projection = viewerProjection(deps,'1.21.8')
    assert.notEqual(a.blocksByName.crafting_table.defaultState,b.blocksByName.crafting_table.defaultState)
    assert.equal(projection.state(a.blocksByName.crafting_table.defaultState),b.blocksByName.crafting_table.defaultState)
    const block = deps('prismarine-block')
    const src = block('1.21.8').fromProperties('furnace',{facing:'east',lit:true})
    const target = block(DISPLAY_VERSION).fromStateId(projection.state(src.stateId))
    assert.equal(target.name,'furnace')
    assert.deepEqual(src.getProperties(),target.getProperties())
    assert.equal(projection.state(a.blocksByName.firefly_bush.defaultState),b.blocksByName.magenta_concrete.defaultState)
    const chunk = new Chunk()
    const positions=[]
    // Trigger an actual direct/global palette.
    for(let i=0;i<400;i++){
      const pos=new Vec3(i%16,64+Math.floor(i/256),Math.floor(i/16)%16)
      const state=a.blocksByStateId[3000+i] ? 3000+i : 1
      chunk.setBlockStateId(pos,state)
      positions.push([pos,state])
    }
    assert.equal(JSON.parse(JSON.parse(JSON.parse(chunk.toJson()).sections[8]).data).type,'direct')
    const original=chunk.toJson()
    const view=DisplayChunk.fromJson(projection.column(original))
    for(const [pos,state] of positions) assert.equal(view.getBlockStateId(pos),projection.state(state))
    assert.equal(chunk.toJson(),original)
    assert.deepEqual(JSON.parse(projection.column(original)).blockEntities,{})
  })

test('pinned renderer geometry accepts the projected native chunk', {skip:!real}, () => {
  const { Chunk, Vec3, deps } = real
  const pkg = dirname(require.resolve('prismarine-viewer/package.json'))
  const {World} = deps(join(pkg,'viewer/lib/world.js'))
  const {getSectionGeometry} = deps(join(pkg,'viewer/lib/models.js'))
  const atlas = deps(join(pkg,'public/blocksStates',DISPLAY_VERSION+'.json'))
  const mc = deps('minecraft-data')('1.21.8')
  const chunk=new Chunk()
  for(let x=0;x<16;x++) for(let z=0;z<16;z++) {
    chunk.setBlockStateId(new Vec3(x,63,z),mc.blocksByName.grass_block.defaultState)
  }
  chunk.setBlockStateId(new Vec3(8,64,8),mc.blocksByName.crafting_table.defaultState)
  const native=chunk.toJson()
  const world=new World(DISPLAY_VERSION)
  world.addColumn(0,0,viewerProjection(deps,'1.21.8').column(native))
  assert.equal(world.getBlock(new Vec3(8,64,8)).name,'crafting_table')
  const mesh=getSectionGeometry(0,64,0,world,atlas)
  assert.ok(mesh.positions.length>0 && mesh.indices.length>0)
  assert.ok(Array.from(mesh.positions).every(Number.isFinite))
  assert.equal(chunk.toJson(),native)
})

test('pinned real viewer loopback HTTP/socket: first-person and chunks, no input, lifetime fenced',
  { skip: !real, timeout: 20000 }, async () => {
    const { io, Vec3, Chunk, DisplayChunk, deps } = real
    const bot = new EventEmitter()
    bot.username = 'SyntheticViewerTest'
    bot.version = '1.21.8'
    bot.entity = {position:new Vec3(0,64,0),yaw:0.1,pitch:0.2}
    bot.entities = {}
    let raycasts=0;let reads=0
    const chunk = new Chunk()
    const a = deps('minecraft-data')('1.21.8'), b = deps('minecraft-data')(DISPLAY_VERSION)
    const pos1 = new Vec3(1,64,1)
    chunk.setBlockStateId(pos1,a.blocksByName.crafting_table.defaultState)
    bot.world = {async getColumnAt(pos) {
      reads++
      return (pos.x===0 && pos.z===0) ? chunk : null
    },raycast(){raycasts++;throw new Error('not observation')}}
    const port = await freePort()
    const logs = []
    const viewer = createLocalViewer(bot,{port,viewDistance:3},{log: message=>logs.push(message)})
    const url = `http://127.0.0.1:${port}`
    let socket
    try {
      await once(viewer.server,'listening')
      assert.deepEqual(viewer.server.address().address,'127.0.0.1')
      assert.equal((await get(port)).status,200)
      assert.match((await get(port)).data,/一人称・閲覧専用/)
      assert.equal((await get(port,'/index.js')).status,200)
      assert.equal((await get(port,'/preview-status.js')).status,200)
      assert.deepEqual(JSON.parse((await get(port,'/preview-status')).data),{live:false,connected:false})
      assert.equal((await get(port,'/',{Host:'wrong.invalid'})).status,403)
      assert.equal((await get(port,'/',{Origin:'https://wrong.invalid'})).status,403)
      viewer.spawn()
      socket = io(url,{transports:['websocket'],reconnection:false,forceNew:true,autoConnect:false})
      const pos = next(socket,'position'), version = next(socket,'version'), seenChunk = next(socket,'loadChunk')
      socket.connect()
      assert.equal(await version,DISPLAY_VERSION)
      assert.deepEqual(JSON.parse((await get(port,'/preview-status')).data),{live:true,connected:true})
      assert.deepEqual(await pos,{pos:{x:0,y:64,z:0},yaw:0.1,pitch:0.2})
      const frame=await seenChunk
      assert.equal(frame.x,0);assert.equal(frame.z,0);assert.equal(typeof frame.chunk,'string')
      assert.equal(DisplayChunk.fromJson(frame.chunk).getBlockStateId(pos1),b.blocksByName.crafting_table.defaultState)
      const update = next(socket,'blockUpdate')
      bot.emit('blockUpdate',{position:pos1,stateId:a.blocksByName.crafting_table.defaultState},
        {position:pos1,stateId:a.blocksByName.furnace.defaultState})
      assert.equal((await update).stateId,b.blocksByName.furnace.defaultState)
      socket.emit('mouseClick',{origin:{x:0,y:0,z:0},direction:{x:0,y:1,z:0},button:0})
      socket.emit('command',{action:'MOVE'})
      await delay(150)
      assert.equal(raycasts,0)
      bot.entity.yaw=1.5;bot.entity.pitch=-0.5
      const change=next(socket,'position')
      bot.emit('physicsTick')
      const packet=await change
      assert.equal(packet.yaw,1.5);assert.equal(packet.pitch,-0.5)
      assert.ok(reads>0)
      const disconnected=next(socket,'disconnect')
      viewer.retire()
      await disconnected
      assert.deepEqual(JSON.parse((await get(port,'/preview-status')).data),{live:false,connected:false})
      for(const e of ['physicsTick','entitySpawn','entityMoved','entityGone','blockUpdate','chunkColumnLoad'])
        assert.equal(bot.listenerCount(e),0)
      assert.equal(viewer.server.listening,true)
    } finally {
      socket?.disconnect()
      viewer.close()
    }
    await delay(100)
    assert.equal(viewer.server.listening,false)
    await assert.rejects(get(port))
  })

test('stale display incarnation cannot stream the replacement body before a new admitted spawn',
  {skip: !real, timeout: 15000}, async () => {
    const {io, Vec3, Chunk} = real
    const bot = new EventEmitter()
    bot.version = '1.21.8'
    bot.entity = {id: 1, position: new Vec3(8,64,8), yaw:0, pitch:0}
    bot.entities = {}
    bot.health = 20
    bot.game = {dimension:'overworld'}
    bot.world = {getColumnAt: async () => new Chunk()}
    const port = await freePort()
    const v = createLocalViewer(bot,{port,viewDistance:3},{log:()=>{}})
    let socket
    try {
      await once(v.server,'listening')
      v.spawn()
      socket=io(`http://127.0.0.1:${port}`,{transports:['websocket'],reconnection:false,autoConnect:false})
      const first=next(socket,'position')
      socket.connect()
      assert.equal((await first).pos.x,8)
      // Mimic a replacement before the ordinary death/respawn notification.
      const oldEntity=bot.entity
      const replacement={...oldEntity,position:new Vec3(99,64,99)}
      bot.entity=replacement
      const gone=next(socket,'disconnect')
      let staleFrames=0
      socket.on('position',()=>staleFrames++)
      bot.emit('physicsTick')
      await gone
      assert.equal(staleFrames,0)
      assert.deepEqual(JSON.parse((await get(port,'/preview-status')).data),{live:false,connected:false})
      bot.entity=oldEntity
      assert.deepEqual(JSON.parse((await get(port,'/preview-status')).data),{live:false,connected:false})
      bot.entity=replacement
      v.spawn() // A separate admitted spawn, never implicit on a new entity.
      socket=io(`http://127.0.0.1:${port}`,{transports:['websocket'],reconnection:false,autoConnect:false})
      const restored=next(socket,'position')
      socket.connect()
      assert.equal((await restored).pos.x,99)
    } finally {socket?.disconnect(); v.close()}
    await delay(100)
    assert.equal(v.server.listening,false)
  })

test('actual Microsoft Native startup without verified profile never opens the opt-in viewer', async () => {
  const home = await mkdtemp(join(tmpdir(),'viewer-auth-hold-'))
  const port = await freePort()
  const executable = process.execPath
  const bridge = new URL('../bridge.mjs', import.meta.url)
  try {
    let err
    try {
      await promisify(execFile)(executable,[bridge.pathname,'--host','127.0.0.1','--port','25587',
        '--version','1.21.8','--username','SyntheticRelay','--auth','microsoft'],
        {env:{...process.env,HOME:home,RELAY_MINECRAFT_VIEWER_PORT:String(port)},timeout:12000})
    } catch(error) { err = error }
    assert.equal(err?.code,2)
    assert.match(err.stdout,/MICROSOFT_AUTH_REQUIRED/)
    assert.doesNotMatch(err.stdout,/"kind":"spawn"/)
    assert.doesNotMatch(err.stderr,/local-preview/)
    await assert.rejects(get(port))
  } finally { await rm(home,{recursive:true,force:true}) }
})
