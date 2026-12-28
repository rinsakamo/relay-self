// A bounded aquatic escape, not a land grant or a general underwater planner.
// No flow, lava, waterlogged blocks, unknown columns, blind dives or teleport.
import { terrain } from './v02_route.mjs'
const motion=['forward','left','right','back','jump','sneak','sprint']
export const SWIM_EFFECT='swim_escape'
const AIR=new Set(['air','cave_air'])
const radius=.325
const valid=p=>[p?.x,p?.y,p?.z].every(Number.isFinite)
function cell(bot,columns,p){
  if(!columns.level()||!columns.has(p))return null
  const b=bot.blockAt(p,false)
  if(!b||!valid(b.position)||b.position.x!==p.x||b.position.y!==p.y||b.position.z!==p.z||
      !Array.isArray(b.shapes)||!Number.isSafeInteger(b.stateId))return null
  if(bot.registry?.blocksByStateId?.[b.stateId]?.name!==b.name || b.missingStateShape)return null
  if(AIR.has(b.name)&&b.shapes.length===0)return 'air'
  if(b.name==='water'&&b.shapes.length===0&&[0,'0'].includes(b.getProperties?.().level))return 'water'
  return b.shapes.length?'solid':'blocked'
}
function volumeReason(bot,columns,p,minY,maxY,dx=0,dz=0){
  const v=bot.entity.velocity
  if(!valid(v)||Math.abs(v.x)>.15||Math.abs(v.z)>.15||Math.abs(v.y)>.5)return 'STANCE'
  // Include residual horizontal velocity and the requested short sweep.
  for(let x=Math.floor(Math.min(p.x,p.x+dx,p.x+v.x*5)-radius);x<=Math.floor(Math.max(p.x,p.x+dx,p.x+v.x*5)+radius);x++)
    for(let z=Math.floor(Math.min(p.z,p.z+dz,p.z+v.z*5)-radius);z<=Math.floor(Math.max(p.z,p.z+dz,p.z+v.z*5)+radius);z++)
      for(let y=Math.floor(minY);y<=Math.floor(maxY);y++){
        const k=cell(bot,columns,p.floored().offset(x-Math.floor(p.x),y-Math.floor(p.y),z-Math.floor(p.z)))
        if(k!=='water'&&k!=='air')return k===null?'UNKNOWN':k==='solid'?'OBSTRUCTED':'UNQUALIFIED'
      }
  // Current received registry, unknown/overlapping bodies fail closed.
  const entities=bot.entities
  if(!entities||typeof entities!=='object')return 'UNKNOWN'
  let count=0
  for(const e of Object.values(entities)){
    if(++count>256)return 'UNKNOWN'
    if(e===bot.entity)continue
    if(!valid(e?.position))return 'UNKNOWN'
    const w=Number.isFinite(e.width)&&e.width>0?e.width/2:1
    const h=Number.isFinite(e.height)&&e.height>0?e.height:3
    if(e.position.y+h>=minY&&e.position.y<=maxY&&
      e.position.x+w>=Math.min(p.x,p.x+dx)-radius&&e.position.x-w<=Math.max(p.x,p.x+dx)+radius&&
      e.position.z+w>=Math.min(p.z,p.z+dz)-radius&&e.position.z-w<=Math.max(p.z,p.z+dz)+radius)return 'OBSTRUCTED'
  }
  return 'CLEAR'
}
function volume(...args){return volumeReason(...args)==='CLEAR'}
function footingReason(bot,columns,p){
  const map=terrain(bot,at=>columns.has(at),true)
  const standing=map.standing(p)
  const rows=[cell(bot,columns,p),cell(bot,columns,p.offset(0,1,0))]
  if(standing&&rows.every(k=>k==='air'))return 'CLEAR'
  if(rows.includes(null)||map.incomplete())return 'UNKNOWN'
  return rows.includes('solid')?'OBSTRUCTED':'UNQUALIFIED'
}
function footing(...args){return footingReason(...args)==='CLEAR'}
function vectors(yaw){
  const s=Math.sin(yaw),c=Math.cos(yaw)
  return [['forward',-s,-c],['left',-c,s],['right',c,-s],['back',s,c]]
}
function readSwimView(bot,columns){
  const e=bot.entity,p=e?.position
  if(!valid(p)||!Number.isFinite(e.height)||e.height<1.5||e.height>2)return null
  const head=p.offset(0,1.62,0).floored()
  const headCell=cell(bot,columns,head)
  const footCell=cell(bot,columns,p.floored())
  const submerged=headCell==='water'?true:headCell==='air'?false:null
  const inWater=typeof e.isInWater==='boolean'&&(footCell==='air'||footCell==='water')?e.isInWater:null
  let plan=null, reason=headCell===null||footCell===null?'UNKNOWN':
    headCell==='solid'||footCell==='solid'?'OBSTRUCTED':
    headCell==='blocked'||footCell==='blocked'?'UNQUALIFIED':
    inWater===null||submerged===null?'UNKNOWN':'INAPPLICABLE'
  if(inWater===true&&submerged===true){
    // Known continuous source-water column and breathing space, local bound.
    reason='BOUNDED'
    for(let n=1;n<=6;n++){
      const top=head.offset(0,n,0),k=cell(bot,columns,top)
      if(k==='water')continue
      const clearance=k==='air'?cell(bot,columns,top.offset(0,1,0)):k
      reason=k===null||clearance===null?'UNKNOWN':k==='solid'||clearance==='solid'?'OBSTRUCTED':k!=='air'||clearance!=='air'?'UNQUALIFIED':volumeReason(bot,columns,p,p.y,top.y+1.8)
      if(reason==='CLEAR')plan={kind:'surface',aimY:top.y}
      break
    }
  }else if(inWater===true&&submerged===false&&Number.isFinite(e.yaw)){
    // No qualifying adjacent shore is not proof that no shoreline exists.
    reason='UNQUALIFIED'
    for(const [control,dx,dz] of vectors(e.yaw)){
      // Only directly reachable dry adjacent shore, never a guessed route.
      if(Math.max(Math.abs(dx),Math.abs(dz))<.98)continue
      const q=p.offset(dx*1.0,0,dz*1.0).floored()
      if(q.x===Math.floor(p.x)&&q.z===Math.floor(p.z))continue
      const reserve=q.offset(Math.round(dx),0,Math.round(dz))
      const checks=[footingReason(bot,columns,q),footingReason(bot,columns,reserve)]
      if(checks.every(k=>k==='CLEAR'))checks.push(volumeReason(bot,columns,p,p.y,p.y+1.8,dx*1.2,dz*1.2))
      if(checks.every(k=>k==='CLEAR')){
        plan={kind:'shore',control,dx,dz,cell:q};break
      }
      if(checks.includes('UNKNOWN'))reason='UNKNOWN'
      else if(reason!=='UNKNOWN'&&checks.includes('STANCE'))reason='STANCE'
    }
  }
  if(inWater===true&&submerged===false&&!Number.isFinite(e.yaw))reason='STANCE'
  return {submerged,in_water:inWater,escape:plan?.kind??null,escape_status:plan?'CLEAR':reason,plan}
}
// An ordinary horizontal MOVE is different from an emergency ascent.
// These positive, local checks do not infer a destination or a dry route
// from the water state. Only source water and dry, fully supported exits.
export function waterLane(bot,columns,p,direction,reach,allowDry=false) {
  const e=bot.entity,v=e?.velocity,dx=direction.dx*reach,dz=direction.dz*reach
  if(!valid(p)||!valid(v)||!Number.isFinite(reach)||reach<0||reach>2||
     Math.hypot(v.x,v.z)>.22||Math.abs(v.y)>.5)return {status:'UNKNOWN',cause:'STANCE'}
  const head=p.offset(0,1.62,0).floored()
  const headKind=cell(bot,columns,head)
  if((!allowDry&&e.isInWater!==true)||headKind!=='air')return {status:'UNKNOWN',cause:headKind===null?'TERRAIN_UNKNOWN':'STANCE'}
  const xs=[p.x,p.x+dx,p.x+v.x*5,p.x+dx+v.x*5], zs=[p.z,p.z+dz,p.z+v.z*5,p.z+dz+v.z*5]
  const bounds=[Math.min(...xs)-radius,Math.max(...xs)+radius,Math.min(...zs)-radius,Math.max(...zs)+radius]
  const cells=[], map=terrain(bot,at=>columns.has(at),true), origin=p.floored()
  const fail=k=>({status:k===null?'UNKNOWN':'BLOCKED',cause:k===null?'TERRAIN_UNKNOWN':'FOOT_CLEARANCE'})
  for(let x=Math.floor(bounds[0]);x<=Math.floor(bounds[1]);x++)for(let z=Math.floor(bounds[2]);z<=Math.floor(bounds[3]);z++){
    const q=origin.offset(x-origin.x,0,z-origin.z)
    const foot=cell(bot,columns,q),below=cell(bot,columns,q.offset(0,-1,0))
    if(foot!=='water'&&foot!=='air')return fail(foot)
    // An air cell is either above the same observed water or fully
    // supported dry terrain. Open air beyond a shore is not authorization.
    if(foot==='air'&&below!=='water'&&!map.standing(q))
      return below===null||map.incomplete()?fail(null):{status:'BLOCKED',cause:'SUPPORT'}
    for(let y=origin.y+1;y<=Math.floor(p.y+2.1);y++){
      const k=cell(bot,columns,q.offset(0,y-origin.y,0))
      if(k!=='air'&&k!=='water')return fail(k)
      if(y>=head.y&&k!=='air')return fail(k)
    }
    cells.push({cell:q})
  }
  return {status:'CLEAR',envelope:{cells,bounds,bottom:origin.y-1,top:Math.floor(p.y+2.1),
    entityBottom:p.y-.1,entityTop:p.y+2.1}}
}

export function swimView(bot,columns){
  try{return readSwimView(bot,columns)}catch{return null}
}
export function swimWire(bot,columns){
  const view=swimView(bot,columns)
  return view?{submerged:view.submerged,in_water:view.in_water,grounded:typeof bot.entity.onGround==="boolean"?bot.entity.onGround:null,escape:view.escape,escape_status:view.escape_status}:null
}
// A physicsTick callback owns all writes, is removed in every terminal path,
// and never issues a delayed write after the exact body is retired.
export async function swimEscape(bot,columns,target,current,markDispatched,markReleased){
  const first=swimView(bot,columns)
  if(!current()||first?.escape!==target||motion.some(c=>bot.getControlState(c)!==false))return false
  const plan=first.plan,start=bot.entity.position.clone(),yaw=bot.entity.yaw
  let began=false,success=false
  try{
    await new Promise((resolve,reject)=>{
      let ticks=0,done=false
      const end=error=>{
        if(done)return
        done=true
        clearTimeout(timeout)
        bot.removeListener('physicsTick',tick)
        if(error)reject(error);else resolve()
      }
      const tick=()=>{
        try{
          if(!current())return end()
          const p=bot.entity.position
          if(!valid(p)||Math.abs(p.y-start.y)>7||Math.hypot(p.x-start.x,p.z-start.z)>2)return end()
          const view=swimView(bot,columns)
          if(target==='surface'&&view?.submerged===false){success=true;return end()}
          if(target==='shore'&&view?.in_water===false&&view.submerged===false&&bot.entity.onGround===true&&
             Math.floor(p.x)===plan.cell.x&&Math.floor(p.z)===plan.cell.z&&Math.floor(p.y)===plan.cell.y&&
             footing(bot,columns,plan.cell)&&footing(bot,columns,plan.cell.offset(Math.round(plan.dx),0,Math.round(plan.dz)))){success=true;return end()}
          if(target==='surface'){
            if(view?.escape!=='surface'||view.plan.aimY!==plan.aimY)return end()
          }else{
            if(view?.in_water==null||view.submerged!==false||Math.abs(bot.entity.yaw-yaw)>.03||
               !footing(bot,columns,plan.cell)||!footing(bot,columns,plan.cell.offset(Math.round(plan.dx),0,Math.round(plan.dz)))||
               !volume(bot,columns,p,p.y,p.y+1.8,plan.dx*.7,plan.dz*.7))return end()
            if(view.in_water===false){
              // Once airborne over the dry bank, stop swimming thrust and
              // land on the verified support. No forced dry jump or new route.
              const remaining=(plan.cell.x+.5-p.x)*plan.dx+(plan.cell.z+.5-p.z)*plan.dz
              if(!began)return end()
              bot.setControlState('jump',false)
              bot.jumpQueued=false
              bot.setControlState(plan.control,remaining>.30)
              if(++ticks>90)return end()
              return
            }
          }
          if(++ticks>90)return end()
          if(!began){markDispatched();began=true}
          bot.setControlState('jump',true)
          if(target==='shore')bot.setControlState(plan.control,true)
        }catch(e){end(e)}
      }
      const timeout=setTimeout(()=>end(),5000)
      bot.on('physicsTick',tick)
      tick()
    })
  }finally{
    if(began){
      // An epoch transition is fenced by bridge shutdown/death; never write
      // old command controls onto a replacement actor.
      if(current()){
        bot.clearControlStates()
        bot.jumpQueued=false
        if(motion.every(c=>bot.getControlState(c)===false))markReleased()
      }
    }
  }
  return success
}
