// Bounded actual observed body trajectory. History is neither a route grant
// nor a safety/place classification. Readers must independently prove each edge.
const MAX_POINTS=128
export const poseDistance=(a,b)=>Math.hypot(a.x-b.x,a.y-b.y,a.z-b.z)
const valid=p=>[p?.x,p?.y,p?.z].every(Number.isFinite)
// The body already accepts positional values exposing offset/floored. History
// must not impose the additional Vec3-specific clone method on observers.
const usable=p=>valid(p)&&typeof p.offset==='function'&&typeof p.floored==='function'
const copy=p=>p.offset(0,0,0)
export function observedRouteHistory({cellwise=false}={}){
  const records=new WeakMap()
  const clear=bot=>records.delete(bot)
  function scope(bot,columns){
    const level=columns.level(),epoch=columns.epoch?.()
    return bot.entity&&level&&Number.isSafeInteger(epoch)?{actor:bot.entity,world:bot.world,level,epoch}:null
  }
  function get(bot,columns){
    const h=records.get(bot),s=scope(bot,columns)
    if(h&&(!s||h.actor!==s.actor||h.world!==s.world||h.level!==s.level||h.epoch!==s.epoch)){
      clear(bot);return null
    }
    return h??null
  }
  function anchor(bot,columns,p){
    const s=scope(bot,columns)
    if(!s||!usable(p)){clear(bot);return}
    records.set(bot,{...s,points:[copy(p)],last:copy(p),returning:false})
  }
  function observe(bot,columns,p,{start=false}={}){
    if(!usable(p)){clear(bot);return}
    let h=get(bot,columns)
    if(!h){if(start)anchor(bot,columns,p);return}
    if(poseDistance(p,h.last)>.65){
      clear(bot);if(start)anchor(bot,columns,p);return
    }
    h.last=copy(p)
    if(cellwise){
      const a=h.points.at(-1).floored(), b=p.floored()
      const equal=(x,y)=>x.x===y.x&&x.y===y.y&&x.z===y.z
      if(equal(a,b))return
      if(a.y!==b.y||Math.abs(a.x-b.x)+Math.abs(a.z-b.z)!==1){
        clear(bot);if(start)anchor(bot,columns,p);return
      }
      if(h.points.length>1&&equal(b,h.points.at(-2).floored())){h.points.pop();return}
      if(h.points.length>=MAX_POINTS){clear(bot);if(start)anchor(bot,columns,p);return}
      h.points.push(copy(p));return
    }
    while(h.points.length>1&&poseDistance(p,h.points.at(-2))<=.28)h.points.pop()
    if(h.returning)return
    if(poseDistance(p,h.points.at(-1))>=.5){
      if(h.points.length>=MAX_POINTS){clear(bot);if(start)anchor(bot,columns,p);return}
      h.points.push(copy(p))
    }
  }
  return {clear,get,anchor,observe}
}

// Exact earlier destination on the same witnessed flat path. Only the
// immediately preceding distinct adjacent cell is a route hint. No skipping
// unknown corners, changing the goal, or certifying the reverse edge.
export function precedingFlatCell(history,current,target){
  if(!history||!usable(current)||!valid(target)||poseDistance(current,history.last)>.65)return null
  const from=current.floored()
  const points=[...history.points,current].map(p=>p.floored())
  const equal=(a,b)=>a.x===b.x&&a.y===b.y&&a.z===b.z
  let goal=-1
  for(let i=points.length-2;i>=0;i--)if(equal(points[i],target)){goal=i;break}
  if(goal<0||equal(from,target))return null
  let to=null,previous=from
  for(let i=points.length-2;i>=goal;i--){
    const cell=points[i]
    if(equal(cell,previous))continue
    if(cell.y!==previous.y||Math.abs(cell.x-previous.x)+Math.abs(cell.z-previous.z)!==1)return null
    to??=cell;previous=cell
  }
  return to
}
