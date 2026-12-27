import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { decodeMenuReceipt, decodeMenuClosed, menuChannel, extendedMenuChannel, menuCursor, menuPlacement, menuReadback, witnessedChestTransfer, witnessedWorkbenchCraft } from './v02_menu_receipt.mjs'
const require=createRequire(import.meta.url)
const windows=require('prismarine-windows')('1.21.8')
const registry=require('prismarine-registry')('1.21.8')
const rows=JSON.parse(readFileSync(new URL('./v02_menu_receipt_fixture.json',import.meta.url),'utf8'))
const wire=(kind=0,edits={})=>{
  const value=Buffer.from(rows[kind],'hex')
  if(edits.ticket!=null)value.writeUInt32BE(edits.ticket,1)
  if(edits.actor!=null)value.writeInt32BE(edits.actor,5)
  if(edits.menu!=null)value.writeInt32BE(edits.menu,25)
  if(edits.gen!=null)value.writeBigUInt64BE(BigInt(edits.gen),29)
  if(edits.state!=null)value.writeInt32BE(edits.state,37)
  return value
}
const id1='00000000-0000-0000-0000-000000000001'
const id2='00000000-0000-0000-0000-000000000002'
const chosen={kind:'chest',level:'minecraft:overworld',cell:[1,64,2]}
const plain=s=>s.count?{type:s.id,count:s.count,metadata:0,nbt:null,components:[],removedComponents:[],stackSize:64}:null
function fixture(kind=0,early=false) {
  const actual=decodeMenuReceipt(wire(kind))
  const writes=[]
  const client=Object.assign(new EventEmitter(),{uuid:id1,state:'play',write:(name,body)=>writes.push({name,body})})
  const bot=Object.assign(new EventEmitter(),{_client:client,entity:{id:4},registry,currentWindow:null})
  let scope=1,level='minecraft:overworld'
  const readback=menuReadback(bot,()=>scope,()=>level,{timeout:30})
  bot.emit('inject_allowed')
  function open(buffered=false){
    if(buffered)client.emit('window_items',{windowId:7,stateId:5,items:Array(actual.shape.size).fill({})})
    bot.currentWindow=windows.createWindow(7,actual.shape.type,'fixture')
    bot.currentWindow.slots=actual.slots.map(plain)
    client.emit('open_window',{windowId:7})
    if(!buffered)client.emit('window_items',{windowId:7,stateId:5})
  }
  open(early)
  const receive=bytes=>client.emit('custom_payload',{channel:menuChannel,data:bytes})
  return {readback,bot,client,writes,receive,open,scope:v=>scope=v,level:v=>level=v}
}
test('real Java-encoded source/menu/slot contract for three pinned layouts and adjusted merchant quote',()=>{
  const [chest,table,merchant]=rows.map(s=>decodeMenuReceipt(Buffer.from(s,'hex')))
  assert.deepEqual(chest.target,chosen)
  assert.equal(table.target.kind,'table');assert.equal(table.slots.length,46)
  assert.equal(merchant.target.entity_id,9);assert.equal(merchant.target.uuid,id2.replaceAll('-',''))
  assert.deepEqual(merchant.quotes,[{index:0,uses:1,out_of_stock:false,costA:{id:11,count:2,plain:true},
    costB:{id:-1,count:0,plain:true},result:{id:13,count:3,plain:true}}])
  for(const info of [chest,table,merchant]){
    const w=windows.createWindow(7,info.shape.type,'test')
    assert.equal(w.slots.length,info.slots.length)
    assert.equal(w.inventoryStart,info.shape.top)
  }
  assert.equal(decodeMenuReceipt(wire().subarray(0,-1)),null)
  assert.equal(decodeMenuReceipt(wire(0,{menu:0})),null)
  assert.equal(decodeMenuReceipt(wire(0,{state:32768})),null)
})
test('fresh same-target numeric menu receipt binds; forged source or foreign actor fails',async()=>{
  const f=fixture()
  let pending=f.readback.probe(chosen);f.receive(wire())
  const first=await pending;assert.ok(first);assert.equal(first.local_generation,1)
  assert.equal(f.readback.read(),first);assert.equal(f.writes.filter(x=>x.body.channel===menuChannel).length,1)
  pending=f.readback.probe({...chosen,cell:[2,64,2]});f.receive(wire(0,{ticket:2}))
  assert.equal(await pending,null)
  pending=f.readback.probe(chosen);f.receive(wire(0,{ticket:3,actor:8}))
  assert.equal(await pending,null)
  pending=f.readback.probe(chosen);f.receive(wire(0,{ticket:4,state:6}))
  assert.equal(await pending,null)
})
test('numeric window reuse cannot revive prior generation; observation/local prediction invalidates',async()=>{
  const f=fixture()
  let pending=f.readback.probe(chosen);f.receive(wire());assert.ok(await pending)
  f.bot.currentWindow=null;f.client.emit('close_window',{windowId:7});f.open()
  pending=f.readback.probe(chosen);f.receive(wire(0,{ticket:2}));assert.equal(await pending,null)
  pending=f.readback.probe(chosen);f.receive(wire(0,{ticket:3,gen:3}));assert.ok(await pending)
  f.bot.currentWindow.slots[0].count=2;assert.equal(f.readback.read(),null)
  f.bot.currentWindow.slots[0].count=3;f.client.emit('set_slot',{windowId:7,stateId:6})
  assert.equal(f.readback.read(),null)
  pending=f.readback.probe(chosen);f.receive(wire(0,{ticket:4,gen:3,state:6}));assert.ok(await pending)
  f.scope(2);assert.equal(f.readback.read(),null)
})
test('selected source is frozen during asynchronous read and wrong ticket times out',async()=>{
  const f=fixture()
  let target={...chosen,cell:[...chosen.cell]}
  let pending=f.readback.probe(target);target.cell[0]=8;f.receive(wire());assert.ok(await pending)
  pending=f.readback.probe(chosen);f.receive(wire(0,{ticket:999}));assert.equal(await pending,null)
})
test('table and merchant holder receipts require exact concrete selected target',async()=>{
  const table=fixture(1)
  let pending=table.readback.probe({...chosen,kind:'table'});table.receive(wire(1));assert.ok(await pending)
  const merchant=fixture(2)
  let target={kind:'merchant',level:chosen.level,entity_id:9,uuid:id2}
  pending=merchant.readback.probe(target);merchant.receive(wire(2));assert.ok(await pending)
  pending=merchant.readback.probe({...target,uuid:id1});merchant.receive(wire(2,{ticket:2}));assert.equal(await pending,null)
})
function receipt(kind=0) {const r=decodeMenuReceipt(wire(kind));return {...r,scope:1,local_generation:1}}
const empty={id:-1,count:0,plain:true}, item=(id,count)=>({id,count,plain:true})
function next(before,slots,edits={}) {return {...before,ticket:before.ticket+1,state:before.state+1,slots,...edits}}
test('same menu exact both-sided whole stack transfer proof, not ACK or partial/foreign',()=>{
  const before=receipt(), slots=[...before.slots];slots[0]=empty;slots[27]=item(13,3)
  assert.deepEqual(witnessedChestTransfer(before,next(before,slots),0),{item_id:13,count:3,direction:'withdraw'})
  assert.equal(witnessedChestTransfer(before,next(before,slots,{generation:3}),0),null)
  assert.equal(witnessedChestTransfer(before,next(before,slots,{scope:2}),0),null)
  assert.equal(witnessedChestTransfer(before,next(before,before.slots),0),null)
  assert.equal(witnessedChestTransfer(before,next(before,slots.map((s,i)=>i===27?item(13,2):s)),0),null)
  assert.equal(witnessedChestTransfer(before,next(before,slots.map((s,i)=>i===28?item(99,1):s)),0),null)
  const deposited=[...before.slots];deposited[0]=empty;deposited[27]=item(13,3)
  const prior=next(before,deposited)
  assert.deepEqual(witnessedChestTransfer(prior,next(prior,before.slots),27),{item_id:13,count:3,direction:'deposit'})
})
test('registered 3x3 one-result proof requires full recipe grid and real received output',()=>{
  const r=receipt(1),a=r.slots.map(()=>empty)
  // The actual verified server result, not a fabricated recipe prediction.
  a[0]=item(13,1);for(const i of [1,2,3])a[i]=item(11,1)
  const before={...r,slots:a},b=a.map(()=>empty);b[10]=item(13,1)
  const recipe={inputs:[1,2,3].map(slot=>({slot,id:11,count:1})),output_id:13,produced:1}
  assert.deepEqual(witnessedWorkbenchCraft(before,next(before,b),recipe),{item_id:13,count:1})
  assert.equal(witnessedWorkbenchCraft(before,next(before,b.map((s,i)=>i===10?empty:s)),recipe),null)
  assert.equal(witnessedWorkbenchCraft(before,next(before,b,{generation:3}),recipe),null)
  assert.equal(witnessedWorkbenchCraft(before,next(before,b.map((s,i)=>i===2?item(11,1):s)),recipe),null)
})

test('pinned merchant initial window_items before open_window can bind without old-state reuse',async()=>{
  const f=fixture(2,true)
  const target={kind:'merchant',level:chosen.level,entity_id:9,uuid:id2}
  let pending=f.readback.probe(target);f.receive(wire(2));assert.ok(await pending)
  f.bot.currentWindow=null;f.client.emit('close_window',{windowId:7})
  f.client.emit('window_items',{windowId:7,stateId:5,items:Array(39).fill({})})
  f.client.emit('respawn',{})
  f.bot.currentWindow=windows.createWindow(7,'minecraft:merchant','fixture')
  f.client.emit('open_window',{windowId:7})
  assert.equal(await f.readback.probe(target),null)
})
test('actual server-confirmed closure required after UI local close; wrong generation and reopening invalid',async()=>{
  const f=fixture()
  let pending=f.readback.probe(chosen);f.receive(wire());const prior=await pending;assert.ok(prior)
  f.bot.currentWindow=null;f.client.emit('close_window',{windowId:7})
  pending=f.readback.probeClosed(prior)
  const wrong=Buffer.from(rows[3],'hex');wrong.writeBigUInt64BE(3n,29)
  f.receive(wrong);assert.equal(await pending,null)
  const receipt=Buffer.from(rows[3],'hex');receipt.writeUInt32BE(3,1)
  pending=f.readback.probeClosed(prior);f.receive(receipt)
  assert.equal((await pending)?.generation,2)
  assert.equal(decodeMenuClosed(receipt)?.window,7)
  pending=f.readback.probeClosed(prior);f.open();f.receive(receipt);assert.equal(await pending,null)
})

test('real extended Java cursor receipt correlates with current menu and actual cursor packet without changing public JSON',async()=>{
  const rows=JSON.parse(readFileSync(new URL('./v02_menu_extended_fixture.json',import.meta.url),'utf8'))
  const value=Buffer.from(rows[1],'hex'),receipt=decodeMenuReceipt(value)
  assert.equal(receipt.cursor_empty,false)
  assert.deepEqual(receipt[menuCursor],{id:11,count:2,plain:true})
  assert.equal(Object.getOwnPropertySymbols(JSON.parse(JSON.stringify(receipt))).length,0)
  const client=Object.assign(new EventEmitter(),{uuid:id1,state:'play',write:()=>{}})
  const bot=Object.assign(new EventEmitter(),{_client:client,entity:{id:4},registry,currentWindow:null})
  const rb=menuReadback(bot,()=>1,()=>chosen.level,{timeout:30,extended:true})
  bot.emit('inject_allowed')
  bot.currentWindow=windows.createWindow(7,receipt.shape.type,'fixture')
  bot.currentWindow.slots=receipt.slots.map(plain)
  client.emit('open_window',{windowId:7})
  client.emit('window_items',{windowId:7,stateId:6})
  const Item=require('prismarine-item')(registry)
  client.emit('set_cursor_item',{contents:Item.toNotch(new Item(11,2,0))})
  const next=Buffer.from(value);next.writeUInt32BE(1,1)
  let pending=rb.probe({...chosen,kind:'table'})
  client.emit('custom_payload',{channel:extendedMenuChannel,data:next})
  assert.equal((await pending)[menuCursor].count,2)
  assert.ok(rb.read())
  client.emit('set_cursor_item',{contents:Item.toNotch(new Item(11,1,0))})
  assert.equal(rb.read(),null)
  next.writeUInt32BE(2,1)
  pending=rb.probe({...chosen,kind:'table'})
  client.emit('custom_payload',{channel:extendedMenuChannel,data:next})
  assert.equal(await pending,null)
})
test('extended nonempty cursor packets serialize on pinned server protocol without item components',()=>{
  const mc=require('minecraft-protocol')
  const serializer=mc.createSerializer({state:mc.states.PLAY,isServer:false,version:'1.21.8'})
  for(const cursorItem of [null,{itemId:registry.itemsByName.wheat.id,itemCount:8,components:[],removeComponents:[]}])
    assert.ok(serializer.createPacketBuffer({name:'window_click',params:{windowId:7,stateId:6,slot:5,mouseButton:1,
      mode:0,changedSlots:[],cursorItem}}).length>8)
})

test('actual Java furnace role/output bytes and pinned window layout, reject malformed proof',()=>{
  const bytes=Buffer.from(readFileSync(new URL('./v02_furnace_receipt_fixture.hex',import.meta.url),'utf8').trim(),'hex')
  const r=decodeMenuReceipt(bytes)
  assert.equal(r.shape.kind,'furnace'); assert.equal(r.shape.top,3);assert.equal(r.shape.size,39)
  const w=windows.createWindow(7,r.shape.type,'fixture')
  assert.equal(w.inventoryStart,3);assert.equal(w.slots.length,39)
  assert.deepEqual(r.furnace_roles.slice(0,3),[
    {slot:3,input:true,fuel:false,output_id:12,output_count:1},
    {slot:4,input:false,fuel:true},{slot:5,input:false,fuel:false}
  ])
  assert.equal(decodeMenuReceipt(bytes.subarray(0,-1)),null)
  const bad=Buffer.from(bytes);bad[bad.length-36*9]=4;assert.equal(decodeMenuReceipt(bad),null)
  const empty=Buffer.from(bytes);empty[empty.length-34*9]=2;assert.equal(decodeMenuReceipt(empty),null)
})


test('Java durable placement receipt survives a fresh current menu; legacy and damaged bytes cannot supply marker',()=>{
  const data=Buffer.from(readFileSync(new URL('./v02_stash_placement_fixture.hex',import.meta.url),'utf8').trim(),'hex')
  const receipt=decodeMenuReceipt(data)
  assert.deepEqual(receipt[menuPlacement],{world:id2.replaceAll('-',''),marker:'00000000000000000000000000000003'})
  assert.equal(JSON.stringify(receipt).includes('marker'),false)
  assert.equal(decodeMenuReceipt(wire())[menuPlacement],undefined)
  assert.equal(decodeMenuReceipt(data.subarray(0,-1)),null)
  const invisible=Buffer.from(data);invisible.fill(0,invisible.length-16)
  assert.equal(decodeMenuReceipt(invisible),null)
  // Extended v3 still works with precisely the former body.
  const old=Buffer.from(data.subarray(0,-32));old[0]=3
  assert.equal(decodeMenuReceipt(old)[menuPlacement],undefined)
})
