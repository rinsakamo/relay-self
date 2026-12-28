import test from 'node:test'
import assert from 'node:assert/strict'
import { nativeMenu, admitMenuCommand } from './v02_menu_physical.mjs'
import { nativePlacedChest, serverPlacedChest } from './v02_placed_chest.mjs'
import { EventEmitter } from 'node:events'
import { menuPlacement } from './v02_menu_receipt.mjs'
class P {
  constructor(x,y,z){Object.assign(this,{x,y,z})}
  scaled(k){return new P(this.x*k,this.y*k,this.z*k)}
  offset(x,y,z){return new P(this.x+x,this.y+y,this.z+z)}
  floored(){return new P(Math.floor(this.x),Math.floor(this.y),Math.floor(this.z))}
  equals(o){return this.x===o.x&&this.y===o.y&&this.z===o.z}
  distanceTo(o){return Math.hypot(this.x-o.x,this.y-o.y,this.z-o.z)}
}
const empty=()=>({id:-1,count:0,plain:true})
function harness(ackOnly=false,{food=false,owned=false,provenance=false,persisted=false,extended=food}={}){
  let r=null,ticket=0,stage=0,invalidateOnProbe=false,marked=persisted;const writes=[]
  const receipt=()=>{const slots=Array.from({length:63},empty);slots[stage===0?0:27]={id:13,count:3,plain:true};return {ticket:++ticket,actor:10,identity:'a'.repeat(32),scope:'body',local_generation:1,generation:2,window:7,state:5+stage,shape:{kind:'chest',top:27,size:63},target:{kind:'chest',level:'minecraft:overworld',cell:[1,64,0]},cursor_empty:true,slots,...(marked?{[menuPlacement]:{world:"1".repeat(32),marker:"2".repeat(32)}}:{})}}
  const readback={read:()=>r,probe:async()=>{if(invalidateOnProbe){invalidateOnProbe=false;bot._client.emit('block_change',{location:new P(1,64,0),type:1})}r=receipt();return r},probeClosed:async before=>({...before,ticket:++ticket}),invalidate:()=>{r=null}}
  const bot=Object.assign(new EventEmitter(),{getControlState:()=>false,heldItem:null,entity:{id:10,position:new P(0,64,0)},world:{},health:20,game:{gameMode:'survival'},currentWindow:null,registry:{items:{13:{name:food?'apple':'cobblestone',stackSize:64}},itemsByName:{apple:{id:13},cobblestone:{id:13}}},_client:Object.assign(new EventEmitter(),{state:'play',write:(name,packet)=>{writes.push({name,packet});if(!ackOnly)stage=1}}),blockAt:p=>p.equals(new P(1,64,0))?{name:'chest',position:p,stateId:1,getProperties:()=>({type:'single'})}:null,openBlock:async()=>{bot.currentWindow={id:7}},closeWindow:async()=>{bot.currentWindow=null;r=null}})
  const columns={level:()=> 'minecraft:overworld',epoch:()=>1,has:()=>true}
  const stash=provenance?nativePlacedChest(bot,columns,()=> 'body'):null
  bot.emit('inject_allowed')
  if(stash)assert.equal(stash.recordPlacement({level:'minecraft:overworld',epoch:1,x:1,y:64,z:0,material:'chest'},'body'),true)
  const menu=nativeMenu(bot,columns,()=> 'body',readback,extended,receipt=>persisted?serverPlacedChest(bot,columns,()=> "body",receipt):stash?stash.matchesHolder(receipt):owned)
  const run=async(effect,target,seq)=>{const witness={id:`r${seq}:before`,menu:menu.read()};let dispatch=0
    const command={effect,target,witness:witness.id,action_id:`r${seq}:${effect}`}
    assert.equal(admitMenuCommand(command,true),true);assert.equal(admitMenuCommand(command,false),false)
    await menu.perform(command,witness,()=>true,()=>dispatch++)
    assert.equal(dispatch,1)
    return menu.read([],`r${seq}:after:0`).proof
  }
  return {menu,writes,run,stale:()=>{r=null;stage=1},revoke:()=>{owned=false},invalidateBeforeWrite:()=>{invalidateOnProbe=true},replacePlacement:()=>{marked=false}}
}
test('exact opened holder and one raw state-bound quick move; then close receipt',async()=>{
  const f=harness(false,{owned:true,extended:true}),target=f.menu.read().offers[0];assert.equal(target,'open:chest:minecraft:overworld@1:1:64:0')
  assert.equal((await f.run('menu_open',target,1)).after.window,7)
  const move=f.menu.read().offers.find(x=>x.startsWith('withdraw:'))
  const proof=await f.run('menu_withdraw',move,2)
  assert.equal(proof.after.slots[27].count,3)
  assert.deepEqual(f.writes,[{name:'window_click',packet:{windowId:7,stateId:5,slot:0,mouseButton:0,mode:1,changedSlots:[],cursorItem:{itemCount:0,components:[],removeComponents:[]}}}])
  assert.ok((await f.run('menu_close',f.menu.read().offers[0],3)).closed)
})
test('raw ACK/order without observed both sides fails and cannot fabricate effect',async()=>{
  const f=harness(true,{owned:true,extended:true});await f.run('menu_open',f.menu.read().offers[0],1)
  await assert.rejects(()=>f.run('menu_withdraw',f.menu.read().offers[1],2),/unconfirmed/)
  assert.equal(f.writes.length,1);assert.equal(f.menu.read([],'r2:after:0').proof,null)
})


test('invalidated old inventory cannot suggest transfers but may attempt a freshly witnessed close',async()=>{
  const f=harness();await f.run('menu_open',f.menu.read().offers[0],1);f.stale()
  assert.deepEqual(f.menu.read().offers,['close:1:2:7'])
  assert.ok((await f.run('menu_close','close:1:2:7',2)).closed)
  assert.deepEqual(f.writes,[])
})

import {createRequire} from 'node:module'
import {menuCursor} from './v02_menu_receipt.mjs'
const require=createRequire(import.meta.url)
function gridHarness(recipe,failureAt=0,alternateTorch=false){
  const registry=require('prismarine-registry')('1.21.8')
  const id=name=>registry.itemsByName[name].id
  let cursor=empty(),r=null,ticket=0,state=1
  const slots=Array.from({length:46},empty),writes=[]
  const qty=(id,count)=>count?{id,count,plain:true}:empty()
  if(recipe==='furnace')slots[10]=qty(id('cobblestone'),8)
  else if(recipe==='torch'){slots[10]=qty(id('coal'),1);slots[11]=qty(id('stick'),1);if(alternateTorch)slots[12]=qty(id('charcoal'),1)}
  else if(recipe==='bread')slots[10]=qty(id('wheat'),8)
  else{slots[10]=qty(id('birch_planks'),recipe==='chest'?8:4);slots[11]=qty(id('stick'),8)}
  const fields=recipe==='furnace'?[1,2,3,4,6,7,8,9].map(slot=>[slot,id('cobblestone')]):
    recipe==='torch'?[[1,id(alternateTorch?'charcoal':'coal')],[4,id('stick')]]:
    recipe==='bread'?[[1,id('wheat')],[2,id('wheat')],[3,id('wheat')]]:
    recipe==='chest'?[1,2,3,4,6,7,8,9].map(slot=>[slot,id('birch_planks')]):
    [[1,id('birch_planks')],[2,id('birch_planks')],...(recipe==='wooden_pickaxe'?[[3,id('birch_planks')]]:[]),[5,id('stick')],[8,id('stick')]]
  const produced=recipe==='torch'?4:1
  const complete=()=>fields.every(([i,x])=>slots[i].id===x&&slots[i].count===1)
  const receipt=()=>({ticket:++ticket,actor:10,identity:'a'.repeat(32),scope:'body',local_generation:1,
    generation:2,window:7,state,shape:{kind:'table'},target:{kind:'table',level:'minecraft:overworld',cell:[1,64,0]},
    cursor_empty:cursor.count===0,[menuCursor]:{...cursor},slots:slots.map(s=>({...s}))})
  const readback={read:()=>r,probe:async()=>{r=receipt();return r},invalidate:()=>{r=null}}
  const bot={getControlState:()=>false,heldItem:null,entity:{position:new P(0,64,0)},game:{gameMode:'survival'},
    currentWindow:null,registry,_client:{state:'play',write:(name,p)=>{
      assert.equal(name,'window_click');assert.equal(p.windowId,7);assert.equal(p.stateId,state);writes.push(p)
      if(failureAt===writes.length)return
      if(p.mode===1){
        assert.equal(p.slot,0);assert.ok(complete());assert.equal(cursor.count,0)
        for(const [i]of fields)slots[i]=empty()
        slots[0]=empty();slots[20]=qty(id(recipe),produced)
      }else{
        assert.equal(p.mode,0)
        if(p.mouseButton===0){const old=slots[p.slot];slots[p.slot]=cursor;cursor=old}
        else{assert.equal(p.mouseButton,1);assert.ok(cursor.count>0);assert.equal(slots[p.slot].count,0)
          slots[p.slot]=qty(cursor.id,1);cursor=qty(cursor.id,cursor.count-1)}
        slots[0]=complete()?qty(id(recipe),produced):empty()
      }
      state++
    }},blockAt:p=>p.equals(new P(1,64,0))?{name:'crafting_table',position:p}:null,
    openBlock:async()=>{bot.currentWindow={id:7}}}
  const menu=nativeMenu(bot,{level:()=> 'minecraft:overworld',epoch:()=>1,has:()=>true},()=> 'body',readback,true)
  let dispatched=0
  const run=async(effect,target,seq)=>{
    const witness={id:`r${seq}:before`,menu:menu.read()}
    const command={effect,target,witness:witness.id,action_id:`r${seq}:${effect}`}
    return menu.perform(command,witness,()=>true,()=>dispatched++)
  }
  return {menu,run,writes,id,dispatched:()=>dispatched}
}
for(const recipe of ['bread','wooden_hoe','wooden_pickaxe','chest','furnace','torch'])test('empty-grid one-result '+recipe+' exact server cursor, materials, and output evidence',async()=>{
  const f=gridHarness(recipe)
  await f.run('menu_open',f.menu.read().offers[0],1)
  const view=f.menu.read(),target=view.offers.find(x=>x.endsWith(':'+recipe))
  assert.ok(target)
  assert.equal(view.stock_ids[recipe],f.id(recipe))
  await f.run('menu_craft',target,2)
  const proof=f.menu.read([],'r2:after:0').proof
  assert.equal(f.dispatched(),2) // exactly one dispatch marker each operation
  assert.equal(proof.recipe.loaded,true)
  assert.equal(proof.recipe.output_id,f.id(recipe))
  assert.ok(proof.before.slots.slice(0,10).every(x=>!x.count))
  assert.ok(proof.after.slots.slice(0,10).every(x=>!x.count))
  assert.equal(proof.after.slots[20].id,f.id(recipe))
  assert.equal(f.writes.at(-1).mode,1)
  assert.equal(f.writes.filter(x=>x.mode===1).length,1)
  assert.equal(JSON.stringify(proof.before).includes('server cursor'),false)
})
test('a partially loaded grid stops on unconfirmed click, never consumes output or claims no-effect',async()=>{
  const f=gridHarness('wooden_hoe',3)
  await f.run('menu_open',f.menu.read().offers[0],1)
  await assert.rejects(()=>f.run('menu_craft',f.menu.read().offers.find(x=>x.endsWith(':wooden_hoe')),2),/unconfirmed/)
  assert.equal(f.dispatched(),2)
  assert.equal(f.writes.length,3)
  assert.equal(f.writes.some(x=>x.mode===1),false)
  assert.equal(f.menu.read([],'r2:after:0').proof,null)
})

test('food transfer requires fresh positive own current holder, not merely menu access',async()=>{
  const unknown=harness(false,{food:true}); await unknown.run('menu_open',unknown.menu.read().offers[0],1)
  assert.equal(unknown.menu.read().owned_container,false)
  assert.ok(!unknown.menu.read().offers.some(x=>x.startsWith('withdraw:')))
  const owned=harness(false,{food:true,owned:true}); await owned.run('menu_open',owned.menu.read().offers[0],1)
  assert.equal(owned.menu.read().owned_container,true)
  const target=owned.menu.read().offers.find(x=>x.startsWith('withdraw:'))
  assert.ok(target); assert.ok((await owned.run('menu_withdraw',target,2)).after)
  owned.stale(); assert.equal(owned.menu.read().owned_container,false)
})

test('same placed chest provenance reaches actual redacted server-slot readback and transfer, but replacement during fresh probe prevents write',async()=>{
  const accepted=harness(false,{food:true,provenance:true})
  await accepted.run('menu_open',accepted.menu.read().offers[0],1)
  const view=accepted.menu.read()
  assert.equal(view.owned_container,true)
  const target=view.offers.find(x=>x.startsWith('withdraw:'))
  assert.ok(target)
  assert.ok((await accepted.run('menu_withdraw',target,2)).after)
  assert.equal(accepted.writes.length,1)
  const replaced=harness(false,{food:true,provenance:true})
  await replaced.run('menu_open',replaced.menu.read().offers[0],1)
  const selected=replaced.menu.read().offers.find(x=>x.startsWith('withdraw:'))
  assert.ok(selected)
  replaced.invalidateBeforeWrite()
  await assert.rejects(()=>replaced.run('menu_withdraw',selected,2),/menu_owner_unconfirmed/)
  assert.equal(replaced.writes.length,0)
  assert.equal(replaced.menu.read().owned_container,false)
})

function furnaceHarness({failMid=false,swap=false}={}){
  const registry=require('prismarine-registry')('1.21.8'), id=n=>registry.itemsByName[n].id
  const qty=(id,count)=>count?{id,count,plain:true}:empty()
  let r=null,cursor=empty(),ticket=0,state=1,dispatched=0
  const slots=Array.from({length:39},empty),writes=[]
  slots[2]=qty(id('cooked_beef'),2);slots[3]=qty(id('beef'),2);slots[4]=qty(id('coal'),3)
  const receipt=()=>({ticket:++ticket,actor:10,identity:'a'.repeat(32),scope:'body',local_generation:1,generation:2,window:7,state,
    target:{kind:'furnace',level:'minecraft:overworld',cell:[1,64,0]},shape:{kind:'furnace',type:'minecraft:furnace',top:3,size:39},
    cursor_empty:!cursor.count,[menuCursor]:{...cursor},slots:slots.map(x=>({...x})),
    furnace_roles:Array.from({length:36},(_,i)=>({slot:i+3,input:i===0&&slots[3].count>0,fuel:i===1&&slots[4].count>0,...(i===0&&slots[3].count>0?{output_id:id("cooked_beef"),output_count:1}:{})}))})
  const readback={read:()=>r,probe:async()=>r=receipt(),invalidate:()=>r=null}
  const bot={registry,getControlState:()=>false,heldItem:null,entity:{position:new P(0,64,0)},game:{gameMode:'survival'},currentWindow:null,
    blockAt:p=>p.equals(new P(1,64,0))?{name:'furnace',position:p}:null,openBlock:async()=>{bot.currentWindow={id:7}},
    _client:{state:'play',write:(name,p)=>{
      assert.equal(name,'window_click');assert.equal(p.windowId,7);assert.equal(p.stateId,state);writes.push(p)
      if(failMid&&writes.length===1)return
      if(p.mode===1){assert.equal(p.slot,2);slots[5]=slots[2];slots[2]=empty()}
      else{const before=slots[p.slot];slots[p.slot]=cursor;cursor=before}
      state++
      if(swap&&writes.length===1)bot.currentWindow={id:8}
    }}}
  const m=nativeMenu(bot,{level:()=> 'minecraft:overworld',epoch:()=>1,has:()=>true},()=> 'body',readback,true)
  const run=(effect,target,seq)=>{const witness={id:`r${seq}:before`,menu:m.read()};return m.perform({effect,target,witness:witness.id,action_id:`r${seq}:${effect}`},witness,()=>true,()=>dispatched++)}
  return {m,run,writes,slots,dispatched:()=>dispatched}
}
test('generic furnace receipt permits distinct roles and exact full-stack input/fuel/output effects',async()=>{
  const f=furnaceHarness()
  await f.run('menu_open',f.m.read().offers[0],1)
  const choices=f.m.read().offers
  assert.ok(choices.some(x=>x.endsWith(':beef:input')))
  assert.ok(choices.some(x=>x.endsWith(':coal:fuel')))
  assert.ok(!choices.some(x=>x.endsWith(':coal:input')))
  await f.run('menu_deposit',choices.find(x=>x.endsWith(':beef:input')),2)
  assert.equal(f.m.read([],'r2:after:0').proof?.after.slots[0].count,2)
  await f.run('menu_deposit',f.m.read().offers.find(x=>x.endsWith(':coal:fuel')),3)
  assert.equal(f.m.read([],'r3:after:0').proof?.after.slots[1].count,3)
  await f.run('menu_withdraw',f.m.read().offers.find(x=>x.endsWith(':cooked_beef')),4)
  assert.equal(f.m.read([],'r4:after:0').proof?.after.slots[5].count,2)
  assert.equal(f.dispatched(),4)
})
for(const fault of ['swap','failMid'])test('furnace partial write '+fault+' cannot send another role click or claim success',async()=>{
  const f=furnaceHarness({[fault]:true});await f.run('menu_open',f.m.read().offers[0],1)
  await assert.rejects(()=>f.run('menu_deposit',f.m.read().offers.find(x=>x.endsWith(':beef:input')),2),/unconfirmed/)
  assert.equal(f.writes.length,1);assert.equal(f.dispatched(),2);assert.equal(f.m.read([],'r2:after:0').proof,null)
})

test('extended OPEN includes only qualified current observed block states', async()=>{
  const f=harness(false,{food:true})
  const first=f.menu.read(), target=first.offers[0]
  assert.deepEqual(first.open_states,{[target]:1})
  await f.run('menu_open',target,1)
  assert.equal(f.menu.read().open_states,undefined)
})


test('fresh session without a local placement lease can reuse server-marked stash, but missing replacement proof stops before write',async()=>{
  for(const replaced of [false,true]) {
    const f=harness(false,{food:true,persisted:true})
    await f.run('menu_open',f.menu.read().offers[0],1)
    assert.equal(f.menu.read().owned_container,true)
    const target=f.menu.read().offers.find(x=>x.startsWith('withdraw:'))
    if(replaced) {
      f.replacePlacement()
      await assert.rejects(()=>f.run('menu_withdraw',target,2),/menu_state_changed/)
      assert.equal(f.writes.length,0)
    } else {
      assert.ok((await f.run('menu_withdraw',target,2)).after)
      assert.equal(f.writes.length,1)
    }
  }
})

test('distinct 3x3 material recipes remain selectable and bind exact selected consumption',async()=>{
  const f=gridHarness('torch',0,true)
  await f.run('menu_open',f.menu.read().offers[0],1)
  const v=f.menu.read(),recipes=v.recipe_offers.filter(r=>r.name==='torch')
  assert.equal(recipes.length,2)
  const chosen=recipes.find(r=>r.inputs.some(x=>x.id===f.id('charcoal')))
  const target=v.offers.find(t=>t.endsWith('torch~'+chosen.variant))
  assert.ok(target)
  await f.run('menu_craft',target,2)
  const p=f.menu.read([],'r2:after:0').proof
  assert.deepEqual(p.recipe,chosen)
  assert.equal(p.after.slots[10].id,f.id('coal'))
  assert.equal(p.after.slots[12].count,0)
  assert.equal(p.after.slots[20].count,4)
})
