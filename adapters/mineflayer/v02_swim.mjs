// A bounded local aquatic escape, not a land grant or a general underwater planner.
// No flow, lava, waterlogged blocks, unknown columns, blind dives or teleport.
import { terrain } from './v02_route.mjs'
import { observedRouteHistory, poseDistance as length } from './v02_route_history.mjs'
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
function volumeReason(bot,columns,p,minY,maxY,dx=0,dz=0,allowSupport=false){
  const v=bot.entity.velocity
  if(!valid(v)||Math.abs(v.x)>.15||Math.abs(v.z)>.15||Math.abs(v.y)>.5)return 'STANCE'
  // Include residual horizontal velocity and the requested short sweep.
  const minX=Math.min(p.x,p.x+dx,p.x+v.x*5,p.x+dx+v.x*5)-radius
  const maxX=Math.max(p.x,p.x+dx,p.x+v.x*5,p.x+dx+v.x*5)+radius
  const minZ=Math.min(p.z,p.z+dz,p.z+v.z*5,p.z+dz+v.z*5)-radius
  const maxZ=Math.max(p.z,p.z+dz,p.z+v.z*5,p.z+dz+v.z*5)+radius
  // A horizontal swim may rest on a known level bottom. Its downward
  // stopping margin isn't occupied volume when the *entire* swept footprint
  // has a stable, registered full-cube support face at or below the feet.
  // A hole, partial shape, unsafe block, or unread cell leaves the original
  // downward clearance requirement intact. Never waive a solid at foot Y.
  if(allowSupport&&minY<Math.floor(p.y)){
    const supportY=Math.floor(p.y)-1, map=terrain(bot,q=>columns.level()&&columns.has(q))
    let supported=true
    for(let x=Math.floor(minX);x<=Math.floor(maxX)&&supported;x++)
      for(let z=Math.floor(minZ);z<=Math.floor(maxZ);z++){
        const support=map.cell(p.floored().offset(x-Math.floor(p.x),-1,z-Math.floor(p.z)))
        if(!support||support==='blocked'||support==='air'){supported=false;break}
      }
    if(supported)minY=Math.max(minY,supportY+1)
  }
  for(let x=Math.floor(minX);x<=Math.floor(maxX);x++)
    for(let z=Math.floor(minZ);z<=Math.floor(maxZ);z++)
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
      e.position.x+w>=minX&&e.position.x-w<=maxX&&
      e.position.z+w>=minZ&&e.position.z-w<=maxZ)return 'OBSTRUCTED'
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
// A surface request authorizes only one locally qualified physical segment.
// A full surface need not be known: a positive short upward volume can
// advance the same breathing reflex, but never claims that air was reached.
function ascentPlan(bot,columns,p,allowBlockedPrefix=false){
  const head=p.offset(0,1.62,0).floored()
  let reason='BOUNDED'
  for(let n=1;n<=6;n++){
    const top=head.offset(0,n,0),k=cell(bot,columns,top)
    if(k==='water')continue
    const clearance=k==='air'?cell(bot,columns,top.offset(0,1,0)):k
    reason=k===null||clearance===null?'UNKNOWN':k==='solid'||clearance==='solid'?'OBSTRUCTED':k!=='air'||clearance!=='air'?'UNQUALIFIED':volumeReason(bot,columns,p,p.y,top.y+1.8)
    if(reason==='CLEAR')return {reason,plan:{kind:'surface',mode:'air',aimY:top.y}}
    break
  }
  // Include stopping room for residual upward momentum. Unobserved cells
  // farther away are not a reason to reject this positively known segment.
  // A known obstruction is different: prefer a qualified lateral escape.
  if(reason==='BOUNDED'||reason==='UNKNOWN'||allowBlockedPrefix&&reason==='OBSTRUCTED')for(const rise of [2,1]){
    const aimY=p.y+rise
    const prefix=volumeReason(bot,columns,p,p.y,aimY+2.3)
    if(prefix==='CLEAR')return {reason:'CLEAR',plan:{kind:'surface',mode:'rise',aimY}}
    // BOUNDED describes the column scan, not failed swept clearance.
    // Preserve a witnessed obstruction so a collision at the body's edge
    // can qualify the already checked lateral alternative.
    if(reason!=='OBSTRUCTED')reason=prefix
  }
  return {reason,plan:null}
}
function sideVolume(bot,columns,p,dx,dz,ux,uz){
  // Check the endpoint plus stopping room, even before the first thrust.
  const vy=bot.entity.velocity?.y
  if(!Number.isFinite(vy))return 'STANCE'
  return volumeReason(bot,columns,p,p.y+Math.min(-.5,vy),
    p.y+Math.max(1.8,bot.entity.height)+Math.max(0,vy),dx+ux*.4,dz+uz*.4,true)
}
function sourceColumn(bot,columns,p){
  return cell(bot,columns,p.floored())==='water' && cell(bot,columns,p.offset(0,1.62,0).floored())==='water'
}
function lateralPlan(bot,columns,p){
  if(!Number.isFinite(bot.entity.yaw))return null
  for(const [control,dx,dz] of vectors(bot.entity.yaw)){
    const q=p.offset(dx*1.5,0,dz*1.5)
    // Only a directly adjacent, fully observed water column that offers
    // positive upward progress is a useful lateral destination.
    if(!sourceColumn(bot,columns,q))continue
    if(sideVolume(bot,columns,p,dx*1.5,dz*1.5,dx,dz)!=='CLEAR')continue
    if(!ascentPlan(bot,columns,q).plan)continue
    return {kind:'surface',mode:'side',control,dx,dz,x:q.x,z:q.z}
  }
  return null
}
// Only an actually observed continuous excursion from breathable air. No
// target coordinates, routes from other bodies, or remembered world map.
const swimHistory=observedRouteHistory()
export const clearSwimHistory=swimHistory.clear
const history=swimHistory.get
function observeExcursion(bot,columns,view){
  const p=bot.entity?.position
  if(!valid(p)||!columns.level()||typeof columns.epoch!=='function'||view?.submerged==null||view?.in_water==null){
    clearSwimHistory(bot);return
  }
  if(view.submerged===false){swimHistory.anchor(bot,columns,p);return}
  if(view.in_water!==true){clearSwimHistory(bot);return}
  swimHistory.observe(bot,columns,p)
}
function reverseSweep(bot,columns,p,q){
  const dy=q.y-p.y,dx=q.x-p.x,dz=q.z-p.z
  // Native lacks a certified downward thrust. A deeper historical point
  // is not proof it can now be reached (or returned from).
  if(dy<-.35||length(p,q)>1.85)return 'UNQUALIFIED'
  const v=bot.entity.velocity
  if(!valid(v))return 'UNKNOWN'
  const horizontal=Math.hypot(dx,dz)>.015, controls=returnControls(bot,p,q)
  if(!Number.isFinite(bot.entity.yaw)||!Object.values(controls).some(Boolean))return 'STANCE'
  const maxY=Math.max(p.y,q.y)+Math.max(controls.jump?2.3:1.8,bot.entity.height)+Math.max(0,v.y)
  const minY=Math.min(p.y,q.y)-.35
  const ideal=volumeReason(bot,columns,p,minY,maxY,dx,dz,horizontal)
  if(ideal!=='CLEAR')return ideal
  // Check the quantized control vector's stopping envelope as well,
  // not only the ideal path from current pose toward the breadcrumb.
  if(horizontal){
    let x=0,z=0
    for(const [control,ux,uz] of vectors(bot.entity.yaw))if(controls[control]){x+=ux;z+=uz}
    const n=Math.hypot(x,z),reach=Math.min(.65,Math.hypot(dx,dz)+.25)
    if(n>0)return volumeReason(bot,columns,p,minY,maxY,x*reach/n,z*reach/n,true)
  }
  return ideal
}
function reversePlan(bot,columns,p){
  const h=history(bot,columns)
  if(!h||!h.points.length)return {status:'NONE',distance:null,plan:null}
  if(length(p,h.last)>.65)return {status:'UNKNOWN',distance:null,plan:null}
  let distance=length(p,h.points.at(-1))
  for(let i=1;i<h.points.length;i++)distance+=length(h.points[i],h.points[i-1])
  const estimate=Math.ceil(distance)
  if(estimate>128)return {status:'UNKNOWN',distance:null,plan:null}
  if(distance<.015)return {status:'UNKNOWN',distance:estimate,plan:null}
  let chosen=null,reason='UNKNOWN'
  // Retain contiguous witnessed waypoints, never skip a corner based on
  // old visibility. A straight shortcut requires fresh swept proof.
  for(let i=h.points.length-1;i>=0;i--){
    const q=h.points[i],d=length(p,q)
    if(d<(i===0?.015:.3))continue
    if(d>1.85)break
    const result=reverseSweep(bot,columns,p,q)
    if(result!=='CLEAR'){reason=result;break}
    chosen={kind:'surface',mode:'return',point:q.offset(0,0,0),index:i}
  }
  return {status:chosen?'QUALIFIED':reason==='OBSTRUCTED'||reason==='UNQUALIFIED'?'BLOCKED':'UNKNOWN',
    distance:estimate,plan:chosen}
}
function returnControls(bot,p,q){
  const dx=q.x-p.x,dz=q.z-p.z
  const [forward,left]=vectors(bot.entity.yaw)
  const f=forward[1]*dx+forward[2]*dz,l=left[1]*dx+left[2]*dz
  // Select nearest of eight ordinary control directions without yaw writes.
  const horizontal=Math.hypot(dx,dz)>.015
  const axial=Math.tan(Math.PI/8)
  const useF=horizontal&&Math.abs(f)>=axial*Math.abs(l)
  const useL=horizontal&&Math.abs(l)>=axial*Math.abs(f)
  return {forward:useF&&f>0,back:useF&&f<0,left:useL&&l>0,right:useL&&l<0,jump:q.y-p.y>.18}
}
function readSwimView(bot,columns){
  const e=bot.entity,p=e?.position
  if(!valid(p)||!Number.isFinite(e.height)||e.height<1.5||e.height>2)return null
  const head=p.offset(0,1.62,0).floored()
  const headCell=cell(bot,columns,head)
  const footCell=cell(bot,columns,p.floored())
  const submerged=headCell==='water'?true:headCell==='air'?false:null
  const inWater=typeof e.isInWater==='boolean'&&(footCell==='air'||footCell==='water')?e.isInWater:null
  let plan=null, retrace={status:'NONE',distance:null,plan:null}, reason=headCell===null||footCell===null?'UNKNOWN':
    headCell==='solid'||footCell==='solid'?'OBSTRUCTED':
    headCell==='blocked'||footCell==='blocked'?'UNQUALIFIED':
    inWater===null||submerged===null?'UNKNOWN':'INAPPLICABLE'
  if(inWater===true&&submerged===true){
    const up=ascentPlan(bot,columns,p)
    reason=up.reason
    retrace=reversePlan(bot,columns,p)
    plan=(up.plan?.mode==='air'?up.plan:null)??(reason==='OBSTRUCTED'?lateralPlan(bot,columns,p):null)??retrace.plan??up.plan??(reason==='OBSTRUCTED'?ascentPlan(bot,columns,p,true).plan:null)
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
  return {submerged,in_water:inWater,escape:plan?.kind??null,escape_status:plan?'CLEAR':reason,plan,return_status:retrace.status,return_distance:retrace.distance}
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
  let view=swimView(bot,columns)
  observeExcursion(bot,columns,view)
  if(view?.submerged===true)view=swimView(bot,columns)
  return view?{submerged:view.submerged,in_water:view.in_water,grounded:typeof bot.entity.onGround==="boolean"?bot.entity.onGround:null,escape:view.escape,escape_status:view.escape_status,...(view.submerged===true?{return_status:view.return_status,return_distance:view.return_distance}:{})}:null
}
// A physicsTick callback owns all writes, is removed in every terminal path,
// and never issues a delayed write after the exact body is retired.
export async function swimEscape(bot,columns,target,current,markDispatched,markReleased){
  const first=swimView(bot,columns)
  if(!current()||first?.escape!==target||motion.some(c=>bot.getControlState(c)!==false))return false
  const plan=first.plan,start=bot.entity.position.clone(),yaw=bot.entity.yaw
  let began=false,success=false
  const h=plan.mode==='return'?history(bot,columns):null
  if(h)h.returning=true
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
            if(view?.in_water!==true||view.submerged!==true)return end()
            if(plan.mode==='air'){
              if(view.escape!=='surface'||view.plan.mode!=='air'||view.plan.aimY!==plan.aimY)return end()
            }else if(plan.mode==='rise'){
              // End this segment at its fixed progress bound, independently
              // of later air discovery. A subsequent fresh body observation
              // may authorize another SWIM, without extending this writer.
              if(p.y>=plan.aimY)return end()
              if(volumeReason(bot,columns,p,p.y,plan.aimY+2.3)!=='CLEAR')return end()
            }else if(plan.mode==='return'){
              if(history(bot,columns)!==h||!h)return end()
              const q=plan.point
              if(length(p,q)<=(plan.index===0?.015:.28)){h.points.length=Math.min(h.points.length,plan.index+1);return end()}
              if(reverseSweep(bot,columns,p,q)!=='CLEAR')return end()
            }else if(plan.mode==='side'){
              const dx=plan.x-p.x,dz=plan.z-p.z
              const remaining=dx*plan.dx+dz*plan.dz
              if(remaining<=.12||Math.abs(bot.entity.yaw-yaw)>.03||
                 Math.abs(dx*plan.dz-dz*plan.dx)>.25||Math.abs(p.y-start.y)>1||
                 sideVolume(bot,columns,p,dx,dz,plan.dx,plan.dz)!=='CLEAR')return end()
              const q=p.offset(dx,0,dz)
              if(!sourceColumn(bot,columns,q)||!ascentPlan(bot,columns,q).plan)return end()
            }else return end()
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
          if(plan.mode==='return'){
            for(const [control,value] of Object.entries(returnControls(bot,p,plan.point)))bot.setControlState(control,value)
          }else{
            bot.setControlState('jump',plan.mode!=='side')
            if(target==='shore'||plan.mode==='side')bot.setControlState(plan.control,true)
          }
        }catch(e){end(e)}
      }
      const timeout=setTimeout(()=>end(),5000)
      bot.on('physicsTick',tick)
      tick()
    })
  }finally{
    if(h&&history(bot,columns)===h)h.returning=false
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
