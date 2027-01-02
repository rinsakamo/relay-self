import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { EventEmitter } from 'node:events'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { parseArgs } from './protocol.mjs'
import { microsoftConnection, verifyMicrosoftTarget, listenerBelongsToPaper, microsoftDiagnostic } from './v02_microsoft_auth.mjs'
import { privateCache, recordReceipt } from './account/local_auth.mjs'

const name='SyntheticRelay'
const uuid='0123456789abcdef0123456789abcdef'
const other='fedcba9876543210fedcba9876543210'
const binding=Object.freeze({name,uuid})
const config={host:'127.0.0.1',port:25587,username:name,version:'1.21.8',auth:'microsoft'}
const dashed=id=>id.replace(/^(........)(....)(....)(....)(............)$/,'$1-$2-$3-$4-$5')
const temp=()=>fs.mkdtempSync(path.join(os.tmpdir(),'relay-native-auth-fixture-'))
const remove=p=>fs.rmSync(p,{recursive:true,force:true})

test('default offline wire stays byte-compatible; explicit Microsoft accepts only isolated Java profile',()=>{
  assert.equal(JSON.stringify(parseArgs([])),'{"host":"127.0.0.1","port":25565,"username":"RelaySelf","version":null}')
  const args=['--host',config.host,'--port',String(config.port),'--username',name,'--version',config.version,'--auth','microsoft']
  assert.deepEqual(parseArgs(args),config)
  for(const bad of [
    [...args,'--auth','microsoft'],
    [...args,'--host','external.example'],
    [...args,'--port','25565'],
    [...args,'--port','80'],
    [...args,'--username','login@example.com'],
    [...args,'--version','1.21.4'],
    [...args,'--life-view','paper_home_return_v1'],
    [...args,'--password','secret'],[...args,'--profiles-folder','/tmp/cache']
  ])assert.throws(()=>parseArgs(bad))
})

test('cache profile verified before socket, one connect, encrypted matching spawned identity only',()=>{
  let opens=0,checks=0
  const run=()=>microsoftConnection(config,binding,'/fictional-cache',()=>checks++,port=>{
    assert.equal(port,config.port);opens++;return {}
  })
  const mock=(sessionId=uuid,username=name)=>{
    const client=new EventEmitter()
    client.session={accessToken:'SYNTHETIC_NOT_A_REAL_TOKEN',selectedProfile:{name:username,id:sessionId}}
    client.setSocket=()=>{}
    return client
  }
  let transport=run()
  assert.equal(transport.options.auth,'microsoft')
  assert.equal(transport.options.profilesFolder,'/fictional-cache')
  assert.ok(!('password' in transport.options))
  assert.throws(()=>transport.options.onMsaCode({user_code:'SYNTHETIC'}),/MICROSOFT_AUTH_REQUIRED/)
  assert.throws(()=>transport.options.connect(mock(other)),/MICROSOFT_PROFILE_MISMATCH/)
  assert.equal(opens,0);assert.equal(checks,0)
  transport.stop()
  assert.throws(()=>transport.options.connect(mock()),/MICROSOFT_AUTH_STOPPED/)
  assert.equal(opens,0)
  transport=run()
  const client=mock()
  transport.options.connect(client)
  assert.equal(opens,1);assert.equal(checks,1)
  assert.throws(()=>transport.options.connect(mock()),/MICROSOFT_AUTH_STOPPED/)
  const bot={username:name,_client:client,entity:{id:1}}
  client.uuid=dashed(uuid)
  assert.equal(transport.admits(bot),false)
  client.emit('encryption_begin')
  assert.equal(transport.admits(bot),false)
  client.cipher={}
  // Self entity's optional UUID may be absent in actual 4.39.0.
  assert.equal(transport.admits(bot),true)
  assert.equal(transport.admits({...bot,player:{uuid:dashed(other)}}),false)
  assert.equal(transport.admits({...bot,entity:{id:1,uuid:dashed(other)}}),false)
  assert.equal(transport.admits({...bot,username:'Wrong'}),false)
  client.uuid=dashed(other)
  assert.equal(transport.admits(bot),false)
  client.uuid=dashed(uuid)
  transport.stop()
  assert.equal(transport.admits(bot),false)
  assert.equal(microsoftDiagnostic(Error('token=synthetic; uuid='+uuid),config.port),'MICROSOFT_ADAPTER_ERROR')
  assert.equal(microsoftDiagnostic(Error('MICROSOFT_AUTH_REQUIRED'),config.port),'MICROSOFT_AUTH_REQUIRED')
})

function serverFixture(){
  const dir=temp()
  const file=path.join(dir,'server.properties')
  const good='server-ip=127.0.0.1\nserver-port=25587\nonline-mode=true\nwhite-list=true\nenforce-whitelist=true\nenforce-secure-profile=true\nmax-players=1\nlevel-name=world\nenable-rcon=false\n'
  fs.writeFileSync(file,good)
  const list=path.join(dir,'whitelist.json')
  fs.writeFileSync(list,JSON.stringify([{name,uuid:dashed(uuid)}]))
  const env={RELAY_MINECRAFT_AUTH_SERVER_PROPERTIES:file,RELAY_MINECRAFT_AUTH_SERVER_PID:'4242'}
  return {dir,file,list,env,good}
}

test('Microsoft target rejects mismatched owner, offline, multiple players, insecure listener and old body data',()=>{
  const {dir,file,list,env,good}=serverFixture()
  const owns=(pid,port,cwd)=>pid===4242&&port===config.port&&cwd===dir
  try {
    verifyMicrosoftTarget(config,binding,env,owns)
    assert.throws(()=>verifyMicrosoftTarget(config,binding,env,()=>false),/MICROSOFT_TARGET_UNVERIFIED/)
    assert.throws(()=>verifyMicrosoftTarget(config,binding,{},owns),/MICROSOFT_TARGET_UNVERIFIED/)
    for(const bad of [
      good.replace('online-mode=true','online-mode=false'),
      good.replace('enforce-secure-profile=true','enforce-secure-profile=false'),
      good.replace('max-players=1','max-players=2'),
      good.replace('enable-rcon=false','enable-rcon=true'),
      good+'online-mode=false\n'
    ]){
      fs.writeFileSync(file,bad)
      assert.throws(()=>verifyMicrosoftTarget(config,binding,env,owns),/MICROSOFT_TARGET_UNVERIFIED/)
    }
    fs.writeFileSync(file,good)
    fs.writeFileSync(list,JSON.stringify([{name,uuid:dashed(other)}]))
    assert.throws(()=>verifyMicrosoftTarget(config,binding,env,owns))
    fs.writeFileSync(list,JSON.stringify([{name,uuid:dashed(uuid)}]))
    const data=path.join(dir,'world','playerdata')
    fs.mkdirSync(data,{recursive:true})
    fs.writeFileSync(path.join(data,dashed(other)+'.dat'),'OLD_OFFLINE_BODY')
    assert.throws(()=>verifyMicrosoftTarget(config,binding,env,owns))
    fs.unlinkSync(path.join(data,dashed(other)+'.dat'))
    fs.writeFileSync(path.join(data,dashed(uuid)+'.dat'),'SAME_VERIFIED_BODY')
    verifyMicrosoftTarget(config,binding,env,owns)
  }finally{remove(dir)}
})

test('listener must be exact IPv4 inode owned by specified Java cwd and no extra listener',()=>{
  const proc=temp(),paper=temp()
  try{
    fs.mkdirSync(path.join(proc,'net'))
    const procDir=path.join(proc,'4242')
    fs.mkdirSync(path.join(procDir,'fd'),{recursive:true})
    fs.symlinkSync(paper,path.join(procDir,'cwd'))
    fs.symlinkSync('/usr/bin/java',path.join(procDir,'exe'))
    fs.symlinkSync('socket:[12345]',path.join(procDir,'fd','7'))
    const file=path.join(proc,'net','tcp')
    const port=config.port.toString(16).toUpperCase().padStart(4,'0')
    const row=ip=>`0: ${ip}:${port} 00000000:0000 0A 00000000:00000000 00:00000000 00000000 1000 0 12345\n`
    fs.writeFileSync(file,'HEADER\n'+row('0100007F'))
    assert.ok(listenerBelongsToPaper(4242,config.port,paper,proc))
    assert.equal(listenerBelongsToPaper(4242,config.port,'/different',proc),false)
    fs.writeFileSync(file,row('00000000'))
    assert.equal(listenerBelongsToPaper(4242,config.port,paper,proc),false)
    fs.writeFileSync(file,row('0100007F')+row('00000000'))
    assert.equal(listenerBelongsToPaper(4242,config.port,paper,proc),false)
  }finally{remove(proc);remove(paper)}
})

test('actual Native entry absent private verified account or unverified Paper holds before game socket',()=>{
  const home=temp()
  const bridge=fileURLToPath(new URL('./bridge.mjs',import.meta.url))
  const args=[bridge,'--host','127.0.0.1','--port','25587','--username',name,'--version','1.21.8','--auth','microsoft']
  const env={...process.env,HOME:home,RELAY_MINECRAFT_AUTH_SERVER_PROPERTIES:'',RELAY_MINECRAFT_AUTH_SERVER_PID:'',DEBUG:'prismarine-auth'}
  const exec=()=>{
    const r=spawnSync(process.execPath,args,{encoding:'utf8',env,timeout:10000})
    assert.equal(r.status,2)
    const messages=r.stdout.trim().split('\n').map(JSON.parse)
    assert.deepEqual(messages.map(x=>x.type),['adapter_started','adapter_error'])
    assert.deepEqual(messages[0].config,config)
    assert.equal(messages[1].message,r.stderr.trim())
    return messages[1].message
  }
  try{
    assert.equal(exec(),'MICROSOFT_AUTH_REQUIRED')
    const cache=privateCache(home,name)
    recordReceipt(cache,binding)
    assert.equal(exec(),'MICROSOFT_TARGET_UNVERIFIED')
    assert.deepEqual(fs.readdirSync(cache),['verified-java-profile.json'])
  }finally{remove(home)}
})
