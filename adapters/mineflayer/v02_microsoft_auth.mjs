// Explicit local authenticated transport admission. No credentials or Java
// UUIDs cross the Relay JSONL/config boundary. Offline launches never call it.
import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { acquireCacheLease, privateCache, readReceipt, profileIdentity, confirmIsolatedServer, loadAuthLibraries } from './account/local_auth.mjs'

const REQUIRED='MICROSOFT_AUTH_REQUIRED'
const PROFILE='MICROSOFT_PROFILE_MISMATCH'
const TARGET='MICROSOFT_TARGET_UNVERIFIED'
const CACHE='MICROSOFT_AUTH_CACHE_UNSAFE'
const BODY='MICROSOFT_BODY_UNVERIFIED'
const UNKNOWN='MICROSOFT_ADAPTER_ERROR'
const STOPPED='MICROSOFT_AUTH_STOPPED'
const CACHE_BUSY='MICROSOFT_AUTH_CACHE_BUSY'
const CODES=new Set([REQUIRED,PROFILE,TARGET,CACHE,BODY,UNKNOWN,STOPPED,CACHE_BUSY])

function fail(code){throw Error(code)}
export function microsoftDiagnostic(error,port){
  const message=error?.message
  return CODES.has(message) || message===`connect ECONNREFUSED 127.0.0.1:${port}` ? message : UNKNOWN
}

export function silenceMicrosoftDiagnostics(){
  // A default Prismarine auth callback/debug tracer can expose secrets or
  // break JSONL. Only this explicitly authenticated process is affected.
  delete process.env.DEBUG
  delete process.env.DEBUG_COLORS
  for(const key of ['log','info','warn','error','debug'])console[key]=()=>{}
}

function ownedLocalDirectory(directory){
  const info=fs.lstatSync(directory)
  if(!info.isDirectory()||info.uid!==process.getuid()||(info.mode&0o022)!==0||
    fs.realpathSync(directory)!==directory)fail(TARGET)
}
const dashed=id=>id.replace(/^(........)(....)(....)(....)(............)$/,'$1-$2-$3-$4-$5')

function qualifiedPlayerdata(directory,properties,binding){
  const world=properties.get('level-name')??'world'
  if(!/^[A-Za-z0-9_.-]{1,64}$/.test(world)||['.','..'].includes(world))fail(TARGET)
  for(const suffix of ['', '_nether', '_the_end']){
    const level=path.join(directory,world+suffix)
    try {
      const st=fs.lstatSync(level)
      if(!st.isDirectory()||fs.realpathSync(level)!==level)fail(TARGET)
    } catch(error){if(error.code!=='ENOENT')throw error}
  }
  const players=path.join(directory,world,'playerdata')
  let entries
  try {
    if(!fs.lstatSync(players).isDirectory()||fs.realpathSync(players)!==players)fail(TARGET)
    entries=fs.readdirSync(players,{withFileTypes:true})
  } catch(error) {if(error.code==='ENOENT')return;throw error}
  const id=dashed(binding.uuid)
  // Do not accidentally accept an old offline-player save (or another
  // authenticated owner). Existing dedicated same-profile data is allowed.
  for(const entry of entries){
    if(!entry.isFile()||![id+'.dat',id+'.dat_old'].includes(entry.name))fail(TARGET)
  }
}

export function listenerBelongsToPaper(pid,port,directory,procRoot='/proc'){
  const processDir=path.join(procRoot,String(pid))
  if(fs.statSync(processDir).uid!==process.getuid()||
      fs.readlinkSync(path.join(processDir,'cwd'))!==directory||
      path.basename(fs.readlinkSync(path.join(processDir,'exe')))!=='java')return false
  const hex=port.toString(16).toUpperCase().padStart(4,'0')
  const local='0100007F:'+hex
  let listeners=[]
  for(const table of ['tcp','tcp6']){
    let content
    try {content=fs.readFileSync(path.join(procRoot,'net',table),'ascii')}
    catch(error){if(table==='tcp6'&&error.code==='ENOENT')continue;throw error}
    for(const line of content.split('\n')){
      const row=line.trim().split(/\s+/)
      if(row.length>=10 && row[1].endsWith(':'+hex) && row[3]==='0A')
        listeners.push({table,address:row[1],inode:row[9]})
    }
  }
  if(listeners.length!==1 || listeners[0].table!=='tcp' || listeners[0].address!==local)return false
  const inode=listeners[0].inode
  for(const entry of fs.readdirSync(path.join(processDir,'fd'))){
    let handle
    try{handle=fs.readlinkSync(path.join(processDir,'fd',entry))}
    catch(error){if(error.code==='ENOENT')continue;throw error}
    if(handle===`socket:[${inode}]`)return true
  }
  return false
}

export function verifyMicrosoftTarget(config,binding, env, ownsListener=listenerBelongsToPaper){
  try {
    const file=env.RELAY_MINECRAFT_AUTH_SERVER_PROPERTIES
    const rawPid=env.RELAY_MINECRAFT_AUTH_SERVER_PID
    if(config.auth!=='microsoft'||config.host!=='127.0.0.1'||config.version!=='1.21.8'||
      !Number.isInteger(config.port)||config.port<1024||config.port>65535||config.port===25565||
      typeof file!=='string'||!path.isAbsolute(file)||path.basename(file)!=='server.properties'||
      typeof rawPid!=='string'||!/^\d+$/.test(rawPid)||!Number.isSafeInteger(Number(rawPid))||Number(rawPid)<3)
      fail(TARGET)
    const dir=path.dirname(file)
    ownedLocalDirectory(dir)
    if(fs.realpathSync(file)!==file||!fs.lstatSync(file).isFile())fail(TARGET)
    const props=confirmIsolatedServer(file,config.port,binding,{strict:true})
    qualifiedPlayerdata(dir,props,binding)
    if(!ownsListener(Number(rawPid),config.port,dir))fail(TARGET)
  } catch {fail(TARGET)}
}

// Exposed for CPU tests without a real account or game socket.
export function microsoftConnection(config,binding,cache,checkTarget,openSocket=p=>net.connect(p,'127.0.0.1')){
  let active=true,encrypted=false,opened=false
  return Object.freeze({
    options: {
      auth:'microsoft',profilesFolder:cache,hideErrors:true,logErrors:false,
      onMsaCode () { throw new URIError(REQUIRED) },
      connect(client){
        if(!active||opened)fail(STOPPED)
        try {
          if(typeof client.session?.accessToken!=='string'||!client.session.accessToken)fail(PROFILE)
          profileIdentity(client.session.selectedProfile, config.username, binding)
        } catch {fail(PROFILE)}
        checkTarget()
        opened=true
        client.once('encryption_begin',()=>{encrypted=true})
        client.setSocket(openSocket(config.port))
      }
    },
    admits(bot){
      if(!active||!opened||!encrypted||!bot?._client?.cipher||!bot.entity)return false
      try {
        profileIdentity({name:bot.username,id:bot._client.uuid},config.username,binding)
        // The authenticated actor identity is local-only; do not replace
        // the existing incarnation/sequence fences with a game UUID.
        // 4.39.0 does not guarantee a UUID on its locally synthesized self
        // entity at login. Validate optional player-list/entity UUIDs when
        // present, rather than treating absence as an invented identity.
        for(const id of [bot.player?.uuid,bot.entity.uuid])
          if(id!==undefined&&id!==null)profileIdentity({name:bot.username,id},config.username,binding)
        return true
      } catch {return false}
    },
    stop(){active=false}
  })
}

export function prepareMicrosoft(config, env=process.env){
  let release,cache,binding
  try {
    process.umask(0o077)
    // Existing locally verified profile only. No password prompt and no
    // alternative credential store even if authorization has expired.
    cache=privateCache(os.homedir(),config.username)
    if(!fs.existsSync(path.join(cache,'verified-java-profile.json')))fail(REQUIRED)
    release=acquireCacheLease(cache)
    binding=readReceipt(cache,config.username)
    loadAuthLibraries() // Verify exact versions before any device or game traffic.
  } catch(error){
    release?.()
    const message=error?.message
    fail(message===REQUIRED||message==='PROFILE_NOT_VERIFIED'?REQUIRED:message==='CACHE_BUSY'?CACHE_BUSY:CACHE)
  }
  try{
    const check=()=>verifyMicrosoftTarget(config,binding,env)
    check() // Before Microsoft traffic, not merely after a socket opens.
    const connection=microsoftConnection(config,binding,cache,check)
    return {connection,release}
  }catch(error){release();throw error}
}
export const MICROSOFT_BODY_UNVERIFIED=BODY
