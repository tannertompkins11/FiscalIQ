import {useEffect,useLayoutEffect,useRef,useState,type ReactNode} from "react"
import {useNarrow} from "./ui"

export type Node = {type:string,id:string,label:string,depth:number}
export type Basis = "reviewed"|"documented"|"inferred"
/** `doubtful` marks a link that at least one record speaks against. `figure` is short text for the map. */
export type Link = {key:string,from:string,to:string,basis:Basis,doubtful:boolean,figure:string,says:string}
/** Contracts, lobbying and PAC giving are different money. Each keeps its own lane, so no line can run one into another. */
export type Lane = {id:string,title:string,holds:string[],stops:string,missing?:string}
export const nodeKey=(type:string,id:string)=>type+"|"+id

export const basisText:Record<Basis,string>={reviewed:"Approved by a reviewer",documented:"Stated in a source record",inferred:"Partly assumed"}
const tone=(l:Pick<Link,"basis"|"doubtful">)=>l.doubtful?"disputed":l.basis
const word:Record<string,string>={reviewed:"approved",documented:"",inferred:"assumed",disputed:"disputed"}
export const BasisTag=({link,text}:{link:Pick<Link,"basis"|"doubtful">,text?:string})=><span className={`basis ${tone(link)}`}><i aria-hidden="true"/>{text??(link.doubtful?"Disputed: some records do not fit":basisText[link.basis])}</span>

const W=180,H=54,ROOT=136,GAP=110,ROW=70,TOP=40,STOP=164,SIDE=96
/** Break a label into at most two lines. The full label stays in the title, the list and the inspector. */
function wrap(text:string,max:number,lines=2){
  const out:string[]=[""]
  for(const w of text.split(/\s+/).flatMap(w=>w.length>max?w.match(new RegExp(`.{1,${max}}`,"g"))!:[w])){
    const line=out[out.length-1]
    if(!line)out[out.length-1]=w
    else if(line.length+w.length+1<=max)out[out.length-1]+=" "+w
    else out.push(w)
  }
  return out.length<=lines?out:[...out.slice(0,lines-1),out[lines-1].slice(0,max-1)+"…"]
}

export type TrailProps = {nodes:Node[],links:Link[],lanes:Lane[],typeName:Record<string,string>,picked:string|null,onLink:(key:string)=>void,onNode:(n:Node)=>void,opened:string[],nodeAct:string,legend:Record<string,string>,children:ReactNode}

export function Trail(p:TrailProps){
  const narrow=useNarrow(760),[choice,choose]=useState<"map"|"list"|null>(null),view=choice??(narrow?"list":"map")
  return <div className="trail" id="trail" tabIndex={-1}><div className="trail-body"><div className="trail-head">
      <ul className="legend" aria-label="What the lines mean">{Object.entries(p.legend).map(([k,v])=><li key={k} className={`basis ${k}`}><i aria-hidden="true"/>{v}</li>)}</ul>
      <div className="switch" role="group" aria-label="Show connections as">{(["map","list"] as const).map(v=><button key={v} aria-pressed={view===v} onClick={()=>choose(v)}>{v==="map"?"Map":"List"}</button>)}</div></div>
    {view==="map"?<TrailMap {...p}/>:<TrailList {...p}/>}</div>
    <div className="inspector">{p.children}</div></div>
}

function laneOf(nodes:Node[],links:Link[],lanes:Lane[]){
  const lane=new Map<string,number>(),byKey=new Map(nodes.map(n=>[nodeKey(n.type,n.id),n]))
  for(const n of [...nodes].sort((a,b)=>a.depth-b.depth)){
    const k=nodeKey(n.type,n.id)
    if(n.depth===0)continue
    if(n.depth===1){lane.set(k,Math.max(0,lanes.findIndex(l=>l.holds.includes(n.type))));continue}
    const parents=links.flatMap(l=>l.from===k?[l.to]:l.to===k?[l.from]:[]).filter(o=>(byKey.get(o)?.depth??99)<n.depth&&lane.has(o))
    lane.set(k,lane.get(parents[0])??0)
  }
  return lane
}

function TrailMap({nodes,links,lanes,typeName,picked,onLink,onNode,opened,nodeAct}:TrailProps){
  const box=useRef<HTMLDivElement>(null),[room,setRoom]=useState(900)
  // Measured before the first paint, so the map never draws at one width and then jumps to another.
  useLayoutEffect(()=>{const el=box.current;if(!el)return;setRoom(el.clientWidth);const o=new ResizeObserver(([e])=>setRoom(e.contentRect.width));o.observe(el);return ()=>o.disconnect()},[])
  const lane=laneOf(nodes,links,lanes),root=nodes.find(n=>n.depth===0)!,rootKey=nodeKey(root.type,root.id)
  const depth=Math.max(1,...nodes.map(n=>n.depth)),x=(d:number)=>d===0?0:ROOT+GAP+(d-1)*(W+GAP)
  // Lines between boxes of the last column run outside it, so the stops move out of their way.
  const deepest=new Set(nodes.filter(n=>n.depth===depth).map(n=>nodeKey(n.type,n.id))),aside=links.some(l=>deepest.has(l.from)&&deepest.has(l.to))
  const ends=x(depth)+W+(aside?SIDE:0),beside=room>=ends+28+STOP,width=beside?ends+28+STOP:Math.max(ends+16,room)
  const place=new Map<string,[number,number]>(),order=new Map<string,number>()
  let y=0
  const bands=lanes.map((l,li)=>{
    const columns:Node[][]=Array.from({length:depth},()=>[])
    for(const n of nodes)if(n.depth>0&&lane.get(nodeKey(n.type,n.id))===li)columns[n.depth-1].push(n)
    // Sort each column by where its neighbors on the left sit, so lines cross less.
    columns.forEach((c,ci)=>{
      const pull=new Map(c.map(n=>{const k=nodeKey(n.type,n.id),left=links.flatMap(e=>e.from===k?[e.to]:e.to===k?[e.from]:[]).filter(o=>order.has(o)&&nodes.find(m=>nodeKey(m.type,m.id)===o)!.depth<=ci).map(o=>order.get(o)!)
        return [n,left.length?left.reduce((a,b)=>a+b,0)/left.length:0]}))
      c.sort((a,b)=>pull.get(a)!-pull.get(b)!||a.type.localeCompare(b.type)||a.label.localeCompare(b.label))
      c.forEach((n,i)=>order.set(nodeKey(n.type,n.id),(i+.5)/c.length))
    })
    const tall=Math.max(1,...columns.map(c=>c.length))*ROW,top=y,below=beside?[]:wrap("Evidence stops here. "+l.stops,Math.floor((Math.min(room,width)-ROOT-GAP)/6.3),4),note=beside?0:below.length*16+14
    columns.forEach((c,ci)=>c.forEach((n,i)=>place.set(nodeKey(n.type,n.id),[x(ci+1),top+TOP+(tall-c.length*ROW)/2+i*ROW+(ROW-H)/2])))
    y+=TOP+tall+note+14
    const last=columns.some(c=>c.length)?1:0
    return {...l,top,tall,below,empty:last===0}
  })
  const height=y
  // Following a box can open a column past the right edge. Bring it into view.
  useEffect(()=>{if(depth>2&&box.current)box.current.scrollLeft=box.current.scrollWidth},[depth])
  place.set(rootKey,[0,Math.max(TOP,Math.min(height/2-H/2,264))]) // A long trail must not push the start out of view.
  // Several lines into one box enter at different heights, so their figures stay apart.
  const entering=new Map<string,string[]>()
  for(const l of links){const a=place.get(l.from),b=place.get(l.to);if(a&&b){const end=a[0]<=b[0]?l.to:l.from;entering.set(end,[...entering.get(end)??[],l.key])}}
  const turns=new Map<string,number>()
  const act=(f:()=>void)=>({role:"button",tabIndex:0,onClick:f,onKeyDown:(e:React.KeyboardEvent)=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();f()}}})
  return <div className="map" ref={box}><svg className="graph" width={width} height={height} role="group" aria-label={`Connections of ${root.label}, in ${lanes.length} separate trails`}>
    <defs>{["reviewed","documented","inferred","disputed"].map(t=><marker key={t} id={`head-${t}`} className={`head ${t}`} viewBox="0 0 8 8" refX="7.5" refY="4" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto-start-reverse"><path d="M0 0L8 4L0 8Z"/></marker>)}</defs>
    {bands.map((b,i)=><g key={b.id} className="lane">{i>0&&<line x1={ROOT+GAP} x2={width} y1={b.top} y2={b.top}/>}<text className="lane-title" x={ROOT+GAP} y={b.top+24}>{b.title}</text>
      {b.empty&&<text className="lane-missing" x={ROOT+GAP} y={b.top+TOP+b.tall/2+4}>{b.missing??"Nothing approved for this trail."}</text>}
      {beside?<g className="stop"><path d={`M${ends+12} ${b.top+TOP+4}V${b.top+TOP+b.tall-4}`}/><text x={ends+28} y={b.top+TOP+b.tall/2-24} className="stop-title">Evidence stops here</text>
          {wrap(b.stops,27,5).map((t,n)=><text key={n} x={ends+28} y={b.top+TOP+b.tall/2-7+n*15}>{t}</text>)}</g>
        :<path className="stop-mark" d={`M${ends+10} ${b.top+TOP+4}V${b.top+TOP+b.tall-4}`}/>}</g>)}
    {links.map(l=>{
      const a=place.get(l.from),b=place.get(l.to);if(!a||!b)return null
      const t=tone(l),forward=a[0]<=b[0],same=a[0]===b[0],start=forward?a:b,end=forward?b:a,sk=forward?l.from:l.to,ek=forward?l.to:l.from
      const into=entering.get(ek)!,off=(into.indexOf(l.key)-(into.length-1)/2)*Math.min(18,40/into.length)
      const w=(k:string)=>k===rootKey?ROOT:W
      if(!turns.has(sk))turns.set(sk,turns.size)
      const x1=start[0]+w(sk),y1=start[1]+H/2,x2=same?end[0]+W:end[0],y2=end[1]+H/2+off,bend=same?x1+22+turns.get(sk)!%4*6:x1+12+turns.get(sk)!%4*5
      const d=`M${x1} ${y1}H${bend}V${y2}H${x2}`,note=[l.figure,word[t]].filter(Boolean),tx=same?bend+6:x2-10
      return <g key={l.key} className={`edge ${l.basis} ${t} ${picked===l.key?"picked":""}`} {...act(()=>onLink(l.key))} aria-pressed={picked===l.key} aria-label={`${l.says}, ${note.join(", ")}`}>
        <title>{`${l.says}. ${note.join(", ")}`}</title><path d={d} className="hit"/><path d={d} className="line" {...(forward?{markerEnd:`url(#head-${t})`}:{markerStart:`url(#head-${t})`})}/>
        <text x={tx} y={same?(y1+y2)/2:y2-8} textAnchor={same?"start":"end"}>{note[0]}</text>{note[1]&&into.length===1&&<text x={tx} y={same?(y1+y2)/2+14:y2+15} textAnchor={same?"start":"end"}>{note[1]}</text>}</g>})}
    {!beside&&bands.map(b=><text key={b.id} className="stop-line">{b.below.map((t,i)=><tspan key={i} x={ROOT+GAP} y={b.top+TOP+b.tall+18+i*16}>{i?t:<><tspan className="stop-title">Evidence stops here.</tspan>{t.replace("Evidence stops here.","")}</>}</tspan>)}</text>)}
    {nodes.map(n=>{const k=nodeKey(n.type,n.id),at=place.get(k);if(!at)return null
      const start=n.depth===0,wide=start?ROOT:W,text=wrap(n.label,start?17:22)
      return <g key={k} transform={`translate(${at[0]} ${at[1]})`} className={`node ${start?"start":""} ${opened.includes(k)?"open":""}`} {...act(()=>onNode(n))} aria-label={`${typeName[n.type]??n.type} ${n.label}. ${nodeAct}`}>
        <title>{n.label+", "+n.id}</title><rect width={wide} height={H}/><text x="10" y={text.length>1?16:20} className="type">{typeName[n.type]??n.type}</text>{text.map((t,i)=><text key={i} x="10" y={(text.length>1?31:39)+i*15}>{t}</text>)}</g>})}
  </svg></div>
}

/** The same connections as text, in the same three trails. The default on small screens. */
function TrailList({nodes,links,lanes,typeName,legend,picked,onLink,onNode,opened,nodeAct}:TrailProps){
  const lane=laneOf(nodes,links,lanes),by=new Map(nodes.map(n=>[nodeKey(n.type,n.id),n])),deep=(k:string)=>by.get(k)?.depth??0
  // A link between two trails belongs to the one it starts from, so a guess never sits under records it did not come from.
  const home=(l:Link)=>lane.get(deep(l.to)>deep(l.from)?l.to:l.from)??lane.get(l.from)??0
  return <div className="trail-list">{lanes.map((g,i)=>{
    const mine=links.filter(l=>home(l)===i).sort((a,b)=>Math.max(deep(a.from),deep(a.to))-Math.max(deep(b.from),deep(b.to)))
    return <section key={g.id} aria-label={g.title}><h3>{g.title}</h3>{mine.length===0?<p className="quiet">{g.missing??"Nothing approved for this trail."}</p>:<ol>{mine.map(l=>{
      const far=by.get(deep(l.to)>=deep(l.from)?l.to:l.from)!
      return <li key={l.key} className={`step ${tone(l)} ${picked===l.key?"picked":""}`} style={{"--deep":Math.max(0,far.depth-1)} as React.CSSProperties}>
        <button className="step-link" aria-pressed={picked===l.key} onClick={()=>onLink(l.key)}><span>{l.says}</span><span className="step-facts"><BasisTag link={l} text={legend[tone(l)]}/><b>{l.figure}</b></span></button>
        {!opened.includes(nodeKey(far.type,far.id))&&nodeAct.startsWith("Follow")&&<button className="link" aria-label={`Follow connections of ${typeName[far.type]??far.type} ${far.label}`} onClick={()=>onNode(far)}>Follow</button>}</li>})}</ol>}
      <p className="stops"><b>Evidence stops here.</b> {g.stops}</p></section>})}</div>
}
