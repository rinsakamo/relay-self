// Account preparation and a disposable, read-only join probe. This is not
// the Relay bridge, nor a new authority/identity for a saved Self.
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import net from 'node:net'
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'

const VERSION = '1.21.8'
const HOST = '127.0.0.1'
const RECEIPT = 'verified-java-profile.json'
const LOCK = '.relay-auth.lock'
const REQUIRE_AUTH = 'AUTH_REQUIRED_IN_LOCAL_TERMINAL'
const PROFILE_ERROR = 'JAVA_PROFILE_MISMATCH'
const SAFE_ERRORS = new Set([
  REQUIRE_AUTH, PROFILE_ERROR, 'INVALID_JAVA_NAME', 'INVALID_COMMAND',
  'INVALID_ISOLATED_PORT', 'PRIVATE_CACHE_REQUIRED', 'CACHE_BUSY',
  'PROFILE_NOT_VERIFIED', 'INVALID_PROFILE_RECEIPT', 'UNEXPECTED_DEVICE_CODE',
  'ISOLATED_SERVER_NOT_CONFIRMED', 'PROBE_NOT_AUTHENTICATED', 'PROBE_TIMEOUT',
  'PROBE_DISCONNECTED', 'PROBE_FAILED', 'PINNED_DEPENDENCIES_REQUIRED'
])

function stop (reason) { return new Error(reason) }

export function validName (name) {
  if (typeof name !== 'string' || !/^[A-Za-z0-9_]{3,16}$/.test(name)) throw stop('INVALID_JAVA_NAME')
  return name
}

export function profileIdentity (profile, name, known = null) {
  validName(name)
  const id = typeof profile?.id === 'string' ? profile.id.replaceAll('-', '').toLowerCase() : ''
  if (profile?.name !== name || !/^[0-9a-f]{32}$/.test(id) || /^0+$/.test(id) ||
      (known && (known.name !== name || known.uuid !== id))) throw stop(PROFILE_ERROR)
  return Object.freeze({ name, uuid: id })
}

function requireSafeDir (target, privateOnly) {
  const st = fs.lstatSync(target)
  if (!st.isDirectory() || st.isSymbolicLink() || st.uid !== process.getuid() ||
      (st.mode & (privateOnly ? 0o077 : 0o022)) !== 0) throw stop('PRIVATE_CACHE_REQUIRED')
}

function requirePrivateFile (file) {
  const st = fs.lstatSync(file)
  if (!st.isFile() || st.isSymbolicLink() || st.uid !== process.getuid() ||
      st.nlink !== 1 || (st.mode & 0o077) !== 0) throw stop('PRIVATE_CACHE_REQUIRED')
}

export function privateCache (home, name) {
  validName(name)
  if (process.platform !== 'linux' || !path.isAbsolute(home) ||
      home.startsWith('/mnt/') || fs.realpathSync(home) !== home) throw stop('PRIVATE_CACHE_REQUIRED')
  requireSafeDir(home, false)
  let dir = home
  const segments = ['.local', 'state', 'relay-self', 'minecraft-auth', name]
  for (const [index, segment] of segments.entries()) {
    dir = path.join(dir, segment)
    try { fs.mkdirSync(dir, { mode:0o700 }) } catch (err) { if (err.code !== 'EEXIST') throw stop('PRIVATE_CACHE_REQUIRED') }
    requireSafeDir(dir, index >= 3)
  }
  for (const file of fs.readdirSync(dir)) requirePrivateFile(path.join(dir, file))
  return dir
}

// Same dedicated lease for owner setup, one-shot qualification and the
// Native child. Release only the original inode and never somebody's new lock.
export function acquireCacheLease (dir) {
  const lock = path.join(dir, LOCK)
  let fd
  try { fd = fs.openSync(lock, 'wx', 0o600) } catch { throw stop('CACHE_BUSY') }
  const mine = fs.fstatSync(fd)
  let released=false
  return () => {
    if(released)return
    released=true
    try {
      const current=fs.lstatSync(lock)
      if(current.dev===mine.dev && current.ino===mine.ino)fs.unlinkSync(lock)
    } catch(error) { if(error.code!=='ENOENT')throw error }
    finally {fs.closeSync(fd)}
  }
}

export async function lockedCache (dir, fn) {
  const release=acquireCacheLease(dir)
  try {
    const result=await fn()
    for(const file of fs.readdirSync(dir))requirePrivateFile(path.join(dir,file))
    return result
  } finally {release()}
}

export function readReceipt (dir, name, optional = false) {
  const file = path.join(dir, RECEIPT)
  if (!fs.existsSync(file)) {
    if (optional) return null
    throw stop('PROFILE_NOT_VERIFIED')
  }
  requirePrivateFile(file)
  try {
    const value = JSON.parse(fs.readFileSync(file,'utf8'))
    const identity = profileIdentity({ name:value.name, id:value.uuid },name)
    if (Object.keys(value).sort().join(',') !== 'name,schema,uuid' || value.schema !== 1) throw Error()
    return identity
  } catch { throw stop('INVALID_PROFILE_RECEIPT') }
}

export function recordReceipt (dir, identity) {
  const previous = readReceipt(dir, identity.name, true)
  if (previous) {
    profileIdentity({ name:identity.name, id:identity.uuid },identity.name, previous)
    return
  }
  fs.writeFileSync(path.join(dir,RECEIPT),JSON.stringify({ schema:1,...identity })+'\n',{ flag:'wx', mode:0o600 })
}

// A device code is shown only on the owner's own interactive terminal;
// never print provider response objects, tokens, complete verification URLs,
// passwords or device secrets. Return only a validated temporary user code.
export function deviceUserCode (data) {
  const code = data?.user_code
  let uri
  try { uri = new URL(data?.verification_uri) } catch { throw stop('UNEXPECTED_DEVICE_CODE') }
  if (uri.protocol !== 'https:' || !['www.microsoft.com','microsoft.com'].includes(uri.hostname) ||
      uri.pathname !== '/link' || uri.username || uri.password || uri.port ||
      typeof code !== 'string' || !/^[A-Z0-9-]{4,16}$/i.test(code)) throw stop('UNEXPECTED_DEVICE_CODE')
  return code
}

export function loadAuthLibraries () {
  const require = createRequire(import.meta.url)
  const mineflayerPath = require.resolve('mineflayer/package.json')
  const mineflayerRequire = createRequire(mineflayerPath)
  const protocolPath = mineflayerRequire.resolve('minecraft-protocol/package.json')
  const protocolRequire = createRequire(protocolPath)
  if (require(mineflayerPath).version !== '4.39.0' || require(protocolPath).version !== '1.68.0' ||
      protocolRequire('prismarine-auth/package.json').version !== '3.1.1') throw stop('PINNED_DEPENDENCIES_REQUIRED')
  const {Authflow,Titles} = protocolRequire('prismarine-auth')
  return {Authflow,Titles,mineflayer:require('mineflayer')}
}

export async function verifyProfile (name, dir, showCode, {Authflow,Titles}) {
  const old = readReceipt(dir,name,true)
  let requestShown = false
  // Same upstream Microsoft options as pinned minecraft-protocol's
  // microsoftAuth.js; no password, personal login ID or alternate server.
  const flow = new Authflow(name,dir,{
    flow:'live',authTitle:Titles.MinecraftNintendoSwitch,deviceType:'Nintendo'
  }, data => {
    if (requestShown) throw new URIError('UNEXPECTED_DEVICE_CODE')
    requestShown = true
    showCode(deviceUserCode(data))
  })
  const result = await flow.getMinecraftJavaToken({fetchProfile:true})
  if (typeof result?.token !== 'string' || !result.token) throw stop(PROFILE_ERROR)
  const binding = profileIdentity(result.profile,name,old)
  recordReceipt(dir,binding)
  return binding
}

export function validatePort (port) {
  if (typeof port !== 'string' || !/^\d{4,5}$/.test(port) || Number(port)<1024 ||
      Number(port)>65535 || Number(port)===25565) throw stop('INVALID_ISOLATED_PORT')
  return Number(port)
}

export function confirmIsolatedServer (properties, port, binding, {strict=false}={}) {
  // User/runner supplies only the explicit disposable server's properties.
  // Encryption and actual server profile are still checked on the connection.
  if (!path.isAbsolute(properties) || path.basename(properties)!=='server.properties') throw stop('ISOLATED_SERVER_NOT_CONFIRMED')
  const keys = new Map([
    ['server-ip',HOST], ['server-port',String(port)], ['online-mode','true'],
    ['white-list','true']
  ])
  if(strict) for(const [key,value] of [
    ['enforce-whitelist','true'],['enforce-secure-profile','true'],['max-players','1']
  ]) keys.set(key,value)
  const found = new Set()
  const values=new Map()
  try {
    const source = fs.readFileSync(properties,'utf8')
    for (const raw of source.split(/\r?\n/)) {
      const line = raw.trim()
      if (!line || /^[#!]/.test(line)) continue
      const match = /^([^=]+)=(.*)$/.exec(line)
      if(!match){if(strict)throw Error();continue}
      const key = match[1].trim()
      const value=match[2].trim()
      if(strict&&(!/^[A-Za-z0-9_.-]+$/.test(key)||values.has(key)||value.endsWith('\\')))throw Error()
      values.set(key,value)
      if (!keys.has(key)) continue
      if (found.has(key) || match[2].trim()!==keys.get(key)) throw Error()
      found.add(key)
    }
    if (found.size!==keys.size) throw Error()
    if(strict&&['enable-rcon','enable-query','enable-jmx-monitoring','management-server-enabled']
      .some(key=>(values.get(key)??'false')!=='false'))throw Error()
    if(strict){
      const whitelist=path.join(path.dirname(properties),'whitelist.json')
      if(fs.realpathSync(properties)!==properties||fs.realpathSync(whitelist)!==whitelist||!fs.lstatSync(whitelist).isFile())throw Error()
    }
    const allowed = JSON.parse(fs.readFileSync(path.join(path.dirname(properties),'whitelist.json'),'utf8'))
    if (!Array.isArray(allowed) || allowed.length!==1) throw Error()
    profileIdentity({name:allowed[0].name,id:allowed[0].uuid},binding.name,binding)
  } catch { throw stop('ISOLATED_SERVER_NOT_CONFIRMED') }
  return values
}

// Exactly one ordinary Mineflayer login to the explicit local disposable
// server, no Relay runtime/LLM/save/Skill. Fail before opening a game socket
// if the cached authenticated Java identity differs from the receipt.
export async function probeLocalJoin (name, dir, binding, port, mineflayer,{
  openSocket = p => net.connect(p,HOST), timeoutMs=40000
}={}) {
  return new Promise((resolve,reject)=>{
    let bot, socket, encrypted=false, qualified=false, settled=false
    let reason='PROBE_DISCONNECTED'
    const finish = ok => {
      if (settled) return
      settled=true
      clearTimeout(timer)
      if (!ok) { socket?.destroy(); reject(stop(reason)); return }
      resolve(binding)
    }
    const cancel = why => {
      if (settled) return
      reason=why
      qualified=false
      try { bot?.end('local qualification ended') } catch {}
      finish(false)
    }
    const timer = setTimeout(()=>cancel('PROBE_TIMEOUT'),timeoutMs)
    try {
      bot = mineflayer.createBot({
        version:VERSION,host:HOST,port,username:name,auth:'microsoft',
        profilesFolder:dir,logErrors:false,hideErrors:true,respawn:false,
        onMsaCode () { throw new URIError(REQUIRE_AUTH) },
        connect (client) {
          if (settled) throw stop('PROBE_TIMEOUT')
          if (typeof client.session?.accessToken!=='string' || !client.session.accessToken) throw stop(PROFILE_ERROR)
          profileIdentity(client.session.selectedProfile,name,binding)
          // The pinned default TCP connector also uses client.setSocket().
          // No DNS/SRV, no external game destination, no offline fallback.
          client.once('encryption_begin',()=>{encrypted=true})
          socket=openSocket(port)
          client.setSocket(socket)
        }
      })
      bot.once('spawn',()=>{
        try {
          profileIdentity({name:bot.username,id:bot._client.uuid},name,binding)
          if (!encrypted || !bot._client.cipher || !bot.entity) throw stop('PROBE_NOT_AUTHENTICATED')
          qualified=true
          bot.end('local qualification complete')
        } catch { cancel('PROBE_NOT_AUTHENTICATED') }
      })
      bot.on('error',error=>{
        const message=error?.message
        cancel([REQUIRE_AUTH,PROFILE_ERROR].includes(message)?message:'PROBE_FAILED')
      })
      bot.once('kicked',()=>cancel('PROBE_DISCONNECTED'))
      bot.once('end',()=>finish(qualified))
    } catch { cancel('PROBE_FAILED') }
  })
}

export function parseCommand (args) {
  if (args[0]==='profile' && args.length===2) return {mode:'profile',name:validName(args[1])}
  if (args[0]==='probe' && args.length===4) return {
    mode:'probe',name:validName(args[1]),port:validatePort(args[2]),properties:args[3]
  }
  throw stop('INVALID_COMMAND')
}

async function main (args) {
  // Run manually in the user's WSL terminal. Never use a recorded/agent
  // shell for device-code authentication. Auth libraries' diagnostics can
  // include account data, so suppress them and disable debug before loading.
  if (!process.stdin.isTTY || !process.stdout.isTTY || !process.stderr.isTTY) throw stop(REQUIRE_AUTH)
  process.umask(0o077)
  delete process.env.DEBUG
  delete process.env.DEBUG_COLORS
  for (const key of ['log','info','warn','error','debug']) console[key]=()=>{}
  const command=parseCommand(args)
  const dir=privateCache(os.homedir(),command.name)
  const libs=loadAuthLibraries()
  const status=await lockedCache(dir,async()=>{
    if (command.mode==='profile') {
      await verifyProfile(command.name,dir,code=>{
        // This is the only temporary code output, directly to the physical
        // terminal associated with the owning user, not stdout or evidence.
        const fd=fs.openSync('/dev/tty','w')
        try {
          fs.writeSync(fd,'\nOpen https://www.microsoft.com/link in your own browser and sign in to the intended Minecraft account.\nTemporary code (do not share or paste into chat): '+code+'\n')
        } finally {fs.closeSync(fd)}
      },libs)
      return 'PROFILE_VERIFIED'
    } else {
      const binding=readReceipt(dir,command.name)
      confirmIsolatedServer(command.properties,command.port,binding)
      await probeLocalJoin(command.name,dir,binding,command.port,libs.mineflayer)
      return 'AUTHENTICATED_LOCAL_JOIN_AND_END'
    }
  })
  process.stdout.write(status+' '+command.name+'\n')
}
if (process.argv[1] && pathToFileURL(process.argv[1]).href===import.meta.url) {
  main(process.argv.slice(2)).catch(error=>{
    const code=SAFE_ERRORS.has(error?.message)?error.message:'AUTH_PREPARATION_FAILED'
    process.stderr.write(code+'\n')
    process.exitCode=1
  })
}
