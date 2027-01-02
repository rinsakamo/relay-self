import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { EventEmitter } from 'node:events'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import {
  validName,profileIdentity,privateCache,lockedCache,readReceipt,recordReceipt,
  parseCommand,deviceUserCode,verifyProfile,confirmIsolatedServer,
  probeLocalJoin,loadAuthLibraries
} from './local_auth.mjs'

const expected={name:'SyntheticRelay',uuid:'0123456789abcdef0123456789abcdef'}
const other='fedcba9876543210fedcba9876543210'
const rawId=id=>id.replace(/^(........)(....)(....)(....)(............)$/,'$1-$2-$3-$4-$5')
const home=()=>fs.mkdtempSync(path.join(os.tmpdir(),'relay-auth-test-'))
const clean=p=>fs.rmSync(p,{recursive:true,force:true})

test('valid Java profile alias and one explicit command; distinct loopback port required',()=>{
  assert.equal(validName('ReLM'),'ReLM')
  for (const value of ['', 'ab','a/b','../x','a@example.com','12345678901234567','name space']) assert.throws(()=>validName(value))
  assert.deepEqual(parseCommand(['profile','ReLM']),{mode:'profile',name:'ReLM'})
  assert.throws(()=>parseCommand(['profile','ReLM','extra']))
  for (const port of ['25565','80','65536','8877x','0']) assert.throws(()=>parseCommand(['probe','ReLM',port,'/tmp/server.properties']))
  assert.deepEqual(parseCommand(['probe','ReLM','25587','/tmp/server.properties']),{mode:'probe',name:'ReLM',port:25587,properties:'/tmp/server.properties'})
  assert.deepEqual(profileIdentity({name:expected.name,id:rawId(expected.uuid)},expected.name),expected)
  assert.throws(()=>profileIdentity({name:'Other',id:expected.uuid},expected.name))
  assert.throws(()=>profileIdentity({name:expected.name,id:other},expected.name,expected))
})

test('owner-only cache and receipt, no overwrite by same name different account, no concurrent writer',async()=>{
  const tmp=home()
  try{
    const dir=privateCache(tmp,expected.name)
    assert.equal(fs.statSync(dir).mode&0o777,0o700)
    assert.equal(readReceipt(dir,expected.name,true),null)
    assert.throws(()=>readReceipt(dir,expected.name),/PROFILE_NOT_VERIFIED/)
    await lockedCache(dir,async()=>{
      recordReceipt(dir,expected)
      assert.deepEqual(readReceipt(dir,expected.name),expected)
      assert.throws(()=>recordReceipt(dir,{name:expected.name,uuid:other}),/JAVA_PROFILE_MISMATCH/)
      await assert.rejects(lockedCache(dir,async()=>{}),/CACHE_BUSY/)
    })
    assert.equal(fs.existsSync(path.join(dir,'.relay-auth.lock')),false)
    assert.equal(fs.statSync(path.join(dir,'verified-java-profile.json')).mode&0o777,0o600)
    const link=path.join(dir,'untrusted')
    fs.symlinkSync('/tmp',link)
    assert.throws(()=>privateCache(tmp,expected.name),/PRIVATE_CACHE_REQUIRED/)
  }finally{clean(tmp)}
  const bad=home()
  try{
    fs.mkdirSync(path.join(bad,'elsewhere'),{mode:0o700})
    fs.symlinkSync(path.join(bad,'elsewhere'),path.join(bad,'.local'))
    assert.throws(()=>privateCache(bad,expected.name),/PRIVATE_CACHE_REQUIRED/)
  }finally{clean(bad)}
})

test('profile handoff is bounded, official code only, a verified receipt excludes tokens',async()=>{
  const tmp=home()
  try{
    const dir=privateCache(tmp,expected.name)
    const displayed=[]
    class FakeAuth{
      constructor(name,folder,options,cb){
        assert.equal(name,expected.name);assert.equal(folder,dir)
        assert.deepEqual(options,{flow:'live',authTitle:'fixture-title',deviceType:'Nintendo'})
        this.cb=cb
      }
      async getMinecraftJavaToken(options){
        assert.deepEqual(options,{fetchProfile:true})
        this.cb({verification_uri:'https://www.microsoft.com/link',user_code:'TEST-ONLY',device_code:'DO_NOT_PRINT'})
        return {token:'TEST_TOKEN_NOT_SAVED_IN_RECEIPT',profile:{name:expected.name,id:expected.uuid},other:'PRIVATE'}
      }
    }
    const result=await lockedCache(dir,()=>verifyProfile(expected.name,dir,code=>displayed.push(code),{
      Authflow:FakeAuth,Titles:{MinecraftNintendoSwitch:'fixture-title'}
    }))
    assert.deepEqual(result,expected)
    assert.deepEqual(displayed,['TEST-ONLY'])
    assert.deepEqual(JSON.parse(fs.readFileSync(path.join(dir,'verified-java-profile.json'),'utf8')),{schema:1,...expected})
    assert.throws(()=>deviceUserCode({verification_uri:'https://phishing.invalid/link',user_code:'TEST-ONLY'}),/UNEXPECTED_DEVICE_CODE/)
    assert.throws(()=>deviceUserCode({verification_uri:'http://www.microsoft.com/link',user_code:'TEST-ONLY'}),/UNEXPECTED_DEVICE_CODE/)
    assert.throws(()=>deviceUserCode({verification_uri:'https://www.microsoft.com/link',user_code:'TEST\nSECRET'}),/UNEXPECTED_DEVICE_CODE/)
    class WrongProfile extends FakeAuth{
      async getMinecraftJavaToken(){return {token:'synthetic',profile:{name:expected.name,id:other}}}
    }
    await assert.rejects(lockedCache(dir,()=>verifyProfile(expected.name,dir,()=>assert.fail('unexpected code'),{
      Authflow:WrongProfile,Titles:{MinecraftNintendoSwitch:'fixture-title'}
    })),/JAVA_PROFILE_MISMATCH/)
    assert.deepEqual(readReceipt(dir,expected.name),expected)
  }finally{clean(tmp)}
})

test('probe config must be a single allowed verified profile, online mode, explicit local bind',()=>{
  const tmp=home(), properties=path.join(tmp,'server.properties')
  const good='server-ip=127.0.0.1\nserver-port=25587\nonline-mode=true\nwhite-list=true\n'
  try{
    fs.writeFileSync(properties,good)
    fs.writeFileSync(path.join(tmp,'whitelist.json'),JSON.stringify([{name:expected.name,uuid:rawId(expected.uuid)}]))
    assert.doesNotThrow(()=>confirmIsolatedServer(properties,25587,expected))
    for(const bad of [good.replace('online-mode=true','online-mode=false'),good.replace('127.0.0.1','0.0.0.0'),good+'online-mode=false\n',good.replace('white-list=true','white-list=false')]){
      fs.writeFileSync(properties,bad)
      assert.throws(()=>confirmIsolatedServer(properties,25587,expected),/ISOLATED_SERVER_NOT_CONFIRMED/)
    }
    fs.writeFileSync(properties,good)
    fs.writeFileSync(path.join(tmp,'whitelist.json'),JSON.stringify([{name:expected.name,uuid:rawId(other)}]))
    assert.throws(()=>confirmIsolatedServer(properties,25587,expected))
  }finally{clean(tmp)}
})

function fakeMineflayer ({sessionId=expected.uuid,serverId=expected.uuid,encrypt=true,spawn=true}={}){
  return {
    createBot(options){
      assert.equal(options.auth,'microsoft')
      assert.equal(options.host,'127.0.0.1')
      assert.equal(options.port,25587)
      assert.equal(options.version,'1.21.8')
      assert.equal(options.username,expected.name)
      assert.ok(!('password' in options))
      assert.throws(()=>options.onMsaCode(),/AUTH_REQUIRED_IN_LOCAL_TERMINAL/)
      const bot=new EventEmitter()
      const client=new EventEmitter()
      bot._client=client
      client.session={accessToken:'synthetic-token',selectedProfile:{name:expected.name,id:sessionId}}
      client.setSocket=()=>{}
      bot.end=()=>bot.emit('end')
      setImmediate(()=>{
        try{options.connect(client)}catch(error){bot.emit('error',error);return}
        if(encrypt){client.emit('encryption_begin');client.cipher={}}
        client.uuid=rawId(serverId)
        bot.username=expected.name
        bot.entity={}
        if(spawn)bot.emit('spawn')
        else bot.emit('end')
      })
      return bot
    }
  }
}
test('one socket only after matching cached profile; PASS only with encryption, server identity and terminal',async()=>{
  let opens=0
  const openSocket=port=>{assert.equal(port,25587);opens++;return {destroy(){}}}
  const run=overrides=>probeLocalJoin(expected.name,'/fixture',expected,25587,fakeMineflayer(overrides),{openSocket,timeoutMs:500})
  assert.deepEqual(await run(),expected)
  assert.equal(opens,1)
  await assert.rejects(run({sessionId:other}),/JAVA_PROFILE_MISMATCH/)
  assert.equal(opens,1)
  await assert.rejects(run({encrypt:false}),/PROBE_NOT_AUTHENTICATED/)
  await assert.rejects(run({serverId:other}),/PROBE_NOT_AUTHENTICATED/)
  await assert.rejects(run({spawn:false}),/PROBE_DISCONNECTED/)
  assert.equal(opens,4)
})

test('actual CLI refuses noninteractive input before cache or account access',()=>{
  const file=fileURLToPath(new URL('./local_auth.mjs',import.meta.url))
  const r=spawnSync(process.execPath,[file,'profile',expected.name],{encoding:'utf8'})
  assert.equal(r.status,1)
  assert.equal(r.stdout,'')
  assert.match(r.stderr,/AUTH_REQUIRED_IN_LOCAL_TERMINAL/)
})

test('load exact already locked auth libraries without authenticating',()=>{
  const libs=loadAuthLibraries()
  assert.equal(typeof libs.Authflow,'function')
  assert.equal(typeof libs.mineflayer.createBot,'function')
  assert.ok(libs.Titles.MinecraftNintendoSwitch)
})
