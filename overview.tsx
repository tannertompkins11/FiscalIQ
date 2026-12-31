import {useEffect,useRef,useState,type ReactNode} from "react"
import {cents,money} from "./casefile"
import {change,comparable,inUnit,label,ranks,reportedOnly,scale,share,shareable,size,unitFor,type Amount,type Key,type Row,type Unit} from "./figures"
import {jump} from "./ui"

export const keys:Key[]=["obligations","lobbying","contributions"]
type Totals = Record<Key,Amount>
const compact=new Intl.NumberFormat("en-US",{style:"currency",currency:"USD",notation:"compact",maximumFractionDigits:2})
const minus=(s:string)=>s.replace("-","−")
/** Whole dollars when there are no cents, so an exact figure is not longer than it needs to be. */
export const exact=(v:string)=>minus(money(v)).replace(/\.00$/,"")
export const brief=(v:string)=>minus(compact.format(Number(v)))
const signed=(v:string,f:(v:string)=>string)=>(cents(v)>0n?"+":"")+f(v)

/** `loose` counts the organizations that make a change in the total unsafe. It is null until coverage is known. */
export function MetricStrip({totals,before,metric,year,first,definitions,partial,loose,coverageFailed,onPick}:
  {totals:Totals|undefined,before:Totals|undefined,metric:Key,year:number,first:boolean,definitions:Record<Key,string>,coverageFailed?:boolean,partial:Record<Key,number>,loose:Record<Key,number>|null,onPick:(k:Key)=>void}){
  return <section className="strip" aria-label="Measures">{keys.map(k=>{
    const now=totals?.[k],c=totals&&before?change(totals[k],before[k]):null
    return <button key={k} aria-pressed={metric===k} onClick={()=>onPick(k)}>
      <span className="name">{label[k]}</span>
      <strong>{now===undefined?"…":now===null?"No data":brief(now)}</strong>
      <span className="exact">{now?exact(now):now===null?"Nothing reported":"\u00a0"}</span>
      <span className="delta">{now===undefined?"\u00a0":first?"No earlier year loaded":!c?"No comparison available":coverageFailed?"Coverage unavailable":!loose?"Checking coverage":loose[k]>0?`Not comparable with ${year-1}`:<>{signed(c.delta,brief)}{c.percent&&` (${c.percent})`} from {year-1}</>}</span>
      <span className="means">{definitions[k]}{partial[k]>0&&<b className="caution">{partial[k]} {partial[k]===1?"organization has":"organizations have"} partial coverage</b>}</span>
    </button>})}</section>
}

type Order = "amount"|"name"|"sector"|"change"
const orders:Record<Order,string>={amount:"Amount",name:"Organization",sector:"Sector",change:"Change"}

/** Every organization on one scale. The tick on each bar is the year before, on the same scale. */
export function Ledger({rows,metric,total,year,first,picked,onPick}:{rows:Row[],metric:Key,total:Amount,year:number,first:boolean,picked:string,onPick:(id:string)=>void}){
  const [order,setOrder]=useState<{by:Order,up:boolean}>({by:"amount",up:false})
  const unit=unitFor(rows.map(r=>r.now[metric])),place=ranks(rows,metric),parts=shareable(rows,metric,total)
  const moved=(r:Row)=>comparable(r,metric)?change(r.now[metric],r.before[metric]):null
  const value=(r:Row)=>order.by==="change"?moved(r)?.delta??null:r.now[metric]
  const list=[...rows].sort((a,b)=>{
    if(order.by==="name"||order.by==="sector"){const c=order.by==="name"?a.name.localeCompare(b.name):a.sector.localeCompare(b.sector)||a.name.localeCompare(b.name);return order.up?c:-c}
    const x=value(a),y=value(b)
    if(x===null||y===null)return x===y?a.name.localeCompare(b.name):x===null?1:-1 // Missing amounts stay last in both directions.
    const d=cents(x)-cents(y)
    return d===0n?a.name.localeCompare(b.name):(d>0n)===order.up?1:-1
  })
  const s=scale(rows.flatMap(r=>[size(r.now[metric]),...(comparable(r,metric)?[size(r.before[metric])]:[])]))
  const sort=(by:Order)=>setOrder(o=>({by,up:o.by===by?!o.up:by==="name"||by==="sector"}))
  const Head=({by,children,num}:{by:Order,children:ReactNode,num?:boolean})=><th role="columnheader" scope="col" className={num?"num":""} aria-sort={order.by===by?order.up?"ascending":"descending":"none"}>
    <button onClick={()=>sort(by)}>{children}<i aria-hidden="true">{order.by===by?order.up?"▲":"▼":""}</i></button></th>
  return <div className="ledger">
    <div className="ledger-order"><div><label htmlFor="ledger-order">Order by</label><select id="ledger-order" value={order.by} onChange={e=>setOrder({by:e.target.value as Order,up:e.target.value==="name"||e.target.value==="sector"})}>{Object.entries(orders).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></div><span>{unit.name}</span></div>
    <table role="table" aria-label={`${label[metric]} by organization, ${year}`}><thead role="rowgroup"><tr role="row">
      <th role="columnheader" scope="col" className="num">Rank</th><Head by="name">Organization</Head><Head by="sector">Sector</Head>
      <th role="columnheader" scope="col" className="track-head">Relative size{!first&&<span><i className="tick-key" aria-hidden="true"/>{year-1}</span>}</th>
      <Head by="amount" num>{unit.name}</Head><Head by="change" num>Change</Head><th role="columnheader" scope="col" className="num">%</th>{parts&&<th role="columnheader" scope="col" className="num share">Share</th>}</tr></thead>
      <tbody role="rowgroup">{list.map(r=>{
        const v=r.now[metric],m=moved(r),prior=comparable(r,metric)?r.before[metric]:null,on=r.id===picked
        return <tr role="row" key={r.id} className={on?"on":""} onClick={()=>onPick(r.id)}>
          <td role="cell" className="num place">{place.get(r.id)??"–"}</td>
          <th role="rowheader" scope="row"><button className="rank" aria-pressed={on}>{r.name}</button>{r.partial[metric]&&<span className="caution">Partial coverage</span>}</th>
          <td role="cell" className="sector">{r.sector}</td>
          <td role="cell" className="track-cell"><div className="track" aria-hidden="true">{s.zero>0&&<i className="zero" style={{left:s.zero+"%"}}/>}
            {v===null?<i className="none"/>:<i className={`bar ${r.partial[metric]?"incomplete":""}`} style={{left:s.left(size(v))+"%",width:s.width(size(v))+"%"}}/>}
            {prior!==null&&<i className="tick" style={{left:s.at(size(prior))+"%"}}/>}</div></td>
          <td role="cell" className="num amount" title={v===null?undefined:exact(v)}>{v===null?<span className="quiet">Not reported</span>:inUnit(v,unit)}</td>
          <td role="cell" className="num delta">{m?inUnit(m.delta,unit,true):first?"–":<span className="quiet">{v===null||r.before[metric]===null?"–":"Not comparable"}</span>}</td>
          <td role="cell" className="num percent">{m?.percent??"–"}</td>{parts&&<td role="cell" className="num share">{share(v,total)??"–"}</td>}</tr>})}</tbody>
      {total!==null&&<tfoot role="rowgroup"><tr role="row"><td role="cell" className="place"/><th role="rowheader" scope="row">Total{!parts&&metric==="contributions"&&<span className="quiet">Each contribution counted once</span>}</th><td role="cell" className="sector"/><td role="cell" className="track-cell"/>
        <td role="cell" className="num amount" title={exact(total)}>{inUnit(total,unit)}</td><td role="cell" className="delta"/><td role="cell" className="percent"/>{parts&&<td role="cell" className="num share">{cents(total)>0n?"100.0%":"–"}</td>}</tr></tfoot>}
    </table>
    <ul className="key">{!first&&<li><i className="key-tick" aria-hidden="true"/>{year-1} on the same scale</li>}{rows.some(r=>r.partial[metric])&&<li><i className="key-part" aria-hidden="true"/>Partial coverage, may rise or fall</li>}{rows.some(r=>r.now[metric]===null)&&<li><i className="key-none" aria-hidden="true"/>Not reported, not zero</li>}
      {parts&&reportedOnly(rows,metric)&&<li>Shares use reported amounts only. Missing amounts can change the percentages.</li>}
      {!parts&&rows.length>1&&total!==null&&<li>Shares are not shown because the rows do not add up to the total or include net reductions.</li>}</ul></div>
}
/** Holds the ledger's place while figures load, without showing an old name or amount. */
export const LedgerPending=({rows}:{rows:number})=><div className="ledger loading" role="status" aria-label="Loading organizations"><div className="ledger-blank">{Array.from({length:rows},(_,i)=><i key={i}/>)}</div></div>

export type Point = {key:string,short:string,name:string,group?:string,value:Amount,now:boolean,partial?:boolean}
/** Columns on one zero line. The readout gives the exact amount for pointer, touch and arrow keys alike. */
export function Columns({points,title,dense,onPick}:{points:Point[],title:string,dense?:boolean,onPick?:(p:Point)=>void}){
  const start=Math.max(0,points.map(p=>p.now&&p.value!==null).lastIndexOf(true)),[at,setAt]=useState(start),box=useRef<HTMLDivElement>(null)
  const signature=points.map(p=>p.key+p.value+p.now).join()
  useEffect(()=>setAt(start),[signature])
  const unit:Unit=unitFor(points.map(p=>p.value)),s=scale(points.map(p=>size(p.value))),shown=points[at]??points[start]
  const move=(e:React.KeyboardEvent)=>{
    const to=e.key==="ArrowRight"?at+1:e.key==="ArrowLeft"?at-1:e.key==="Home"?0:e.key==="End"?points.length-1:-1
    if(to<0||to>=points.length)return
    e.preventDefault();setAt(to);(box.current?.children[to] as HTMLElement).focus()
  }
  return <figure className={`columns quarters ${dense?"dense":""}`}><figcaption><span>{title}</span><output aria-live="off"><b>{shown.name}</b> {shown.value===null?"No amount reported":exact(shown.value)}</output></figcaption>
    <div className="plot" ref={box} role="group" aria-label={`${title}. Use the arrow keys to read each amount.`} onKeyDown={move} style={{"--zero":s.zero+"%"} as React.CSSProperties}>{points.map((p,i)=>
      <button key={p.key} tabIndex={i===at?0:-1} className={`${p.now?"now":""} ${p.group!==undefined&&i>0?"opens":""}`} aria-label={`${p.name}: ${p.value===null?"no amount reported":exact(p.value)}${p.partial?", partial coverage":""}`}
        aria-current={i===at?"true":undefined} onMouseEnter={()=>setAt(i)} onFocus={()=>setAt(i)} onClick={()=>{setAt(i);onPick?.(p)}}>
        <span className="field">{p.value===null?<i className="none"/>:<i className={`bar ${p.partial?"incomplete":""}`} style={{bottom:s.left(size(p.value))+"%",height:s.width(size(p.value))+"%"}}/>}
          {!dense&&p.value!==null&&<em style={{bottom:s.at(Math.max(0,size(p.value)))+"%"}}>{inUnit(p.value,unit)}</em>}</span>
        <small>{p.short}</small>{dense&&<small className="group">{p.group??""}</small>}</button>)}</div>
    <p className="scale">{unit.name}. {s.zero>0?"Columns below the line are net reductions.":"Columns start at zero."}</p></figure>
}

export function Profile({row,metric,rows,total,year,first,children}:{row:Row,metric:Key,rows:Row[],total:Amount,year:number,first:boolean,children:ReactNode}){
  const v=row.now[metric],m=comparable(row,metric)?change(v,row.before[metric]):null,place=ranks(rows,metric).get(row.id),part=shareable(rows,metric,total)?share(v,total):null
  return <aside className="profile" aria-labelledby="profile"><h2 id="profile" tabIndex={-1}>{row.name}</h2>
    <p className="scope">{row.sector}. {label[metric]}, {year}</p>
    <p className="figure" aria-live="polite">{v===null?"Not reported":exact(v)}</p>
    <dl className="facts"><div><dt>Rank</dt><dd>{place?`${place.replace("="," (tied)")} of ${rows.filter(r=>r.now[metric]!==null).length}`:"None without an amount"}</dd></div>
      <div><dt>Change from {year-1}</dt><dd>{first?"No earlier year loaded":m?`${signed(m.delta,exact)}${m.percent?` (${m.percent})`:""}`:row.partial[metric]||row.partialBefore[metric]?"Not comparable, coverage is partial":"No comparison available"}</dd></div>
      {part&&<div><dt>{reportedOnly(rows,metric)?"Share of reported total":"Share of total"}</dt><dd>{part}</dd></div>}</dl>
    {children}</aside>
}

/** On small screens the profile sits below the ledger. This keeps the selection in view and one tap away. */
export function Peek({row,metric}:{row:Row,metric:Key}){
  const [away,setAway]=useState(false)
  useEffect(()=>{
    const target=document.querySelector(".profile");if(!target)return
    const watch=new IntersectionObserver(([e])=>setAway(!e.isIntersecting&&e.boundingClientRect.top>0),{rootMargin:"0px 0px -120px"})
    watch.observe(target);return ()=>watch.disconnect()
  },[row.id])
  const v=row.now[metric]
  return <div className={`peek ${away?"up":""}`} aria-hidden={!away}><span><b>{row.name}</b> {v===null?"Not reported":brief(v)}</span><button tabIndex={away?0:-1} onClick={()=>jump("profile")}>View profile</button></div>
}
