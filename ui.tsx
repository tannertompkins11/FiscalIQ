import {useCallback,useEffect,useRef,useState,type ReactNode} from "react"
import {useCases} from "./cases"
import type {Key} from "./figures"

export const views=["Overview","Influence Explorer","Investigations"] as const
export type View = typeof views[number]
export type Route = {view:View,year:number,sector:string,metric:Key,org:string}
const slugs:Record<View,string>={Overview:"overview","Influence Explorer":"explorer",Investigations:"investigations"}
const measures:Key[]=["obligations","lobbying","contributions"]

function read(hash:string,base:Route,years:number[],sectors:string[],open:readonly View[]):Route{
  const q=new URLSearchParams(hash.replace(/^#/,"")),year=Number(q.get("year"))
  return {view:open.find(v=>slugs[v]===q.get("view"))??base.view,year:years.includes(year)?year:base.year,sector:sectors.includes(q.get("sector")??"")?q.get("sector")!:"",
    metric:measures.find(m=>m===q.get("measure"))??base.metric,org:(q.get("org")??"").slice(0,100)}
}
const write=(r:Route)=>"#"+new URLSearchParams({view:slugs[r.view],year:String(r.year),measure:r.metric,...(r.sector&&{sector:r.sector}),...(r.org&&{org:r.org})})

/** The selection lives in the address after "#", which browsers do not send to a server. Back returns to the last view. */
export function useRoute(base:Route,years:number[],sectors:string[],open:readonly View[]){
  const [route,set]=useState(()=>read(location.hash,base,years,sectors,open)),shown=useRef(route.view),places=useRef<Partial<Record<View,number>>>({})
  useEffect(()=>{
    const next=write(route)
    if(location.hash!==next)try{history[shown.current===route.view?"replaceState":"pushState"](null,"",next)}catch{/* A sandboxed preview has no history. */}
    if(shown.current!==route.view){shown.current=route.view;scrollTo(0,places.current[route.view]??0)}
  },[route])
  useEffect(()=>{
    const back=()=>set(read(location.hash,base,years,sectors,open))
    addEventListener("popstate",back)
    return ()=>removeEventListener("popstate",back)
  },[])
  const go=useCallback((p:Partial<Route>)=>set(r=>{if(p.view&&p.view!==r.view)places.current[r.view]=scrollY;return {...r,...p}}),[])
  return [route,go] as const
}

/** True below a width, kept current as the window changes. */
export function useNarrow(width:number){
  const query=`(max-width:${width}px)`,[on,set]=useState(()=>matchMedia(query).matches)
  useEffect(()=>{const m=matchMedia(query),f=()=>set(m.matches);m.addEventListener("change",f);return ()=>m.removeEventListener("change",f)},[query])
  return on
}
export function jump(id:string){
  const target=document.getElementById(id)
  if(!target)return
  target.scrollIntoView({behavior:matchMedia("(prefers-reduced-motion:reduce)").matches?"auto":"smooth",block:"start"})
  target.focus({preventScroll:true})
}

/** Two rules of a ledger, the second one broken: the record continues only as far as the evidence does. */
const Mark=()=><svg className="mark-logo" viewBox="0 0 26 22" width="26" height="22" aria-hidden="true"><path d="M7 1H25L22 8H4Z"/><path d="M3 13H11L8 20H0Z"/><path className="gap" d="M14.5 13H20.5L17.5 20H11.5Z"/></svg>

export function Masthead({view,open,onView,kind}:{view:View,open:readonly View[],onView:(v:View)=>void,kind:"fictional"|"public"}){
  const {cases,active,dataset}=useCases(),held=dataset?cases.find(c=>c.id===active)?.items.length??0:0
  return <header className="masthead">
    <div className="brand"><Mark/><strong>FiscalIQ</strong><span className={`dataset ${kind}`}>{kind==="fictional"?"Fictional data":"Public records"}</span></div>
    <nav aria-label="Main">{open.map(v=><button key={v} aria-current={view===v?"page":undefined} onClick={()=>onView(v)}>{v}{v==="Investigations"&&held>0&&<span className="held" title={`${held} saved in the open case`}> {held}</span>}</button>)}</nav>
  </header>
}
export const Notice=({kind,title,children}:{kind:"fictional"|"public",title:string,children:ReactNode})=><aside className={`notice ${kind}`}><p><b>{title}.</b> {children}</p></aside>

export function PageHead({title,lead,year,years,sector,sectors,onYear,onSector,noYear}:{noYear?:boolean,title:string,lead:ReactNode,year:number,years:number[],sector:string,sectors:string[],onYear:(y:number)=>void,onSector:(s:string)=>void}){
  return <section className="page-head"><div><h1>{title}</h1><p className="lead">{lead}</p></div>
    <div className="filters"><label>Sector<select value={sector} onChange={e=>onSector(e.target.value)}><option value="">All sectors</option>{sectors.map(s=><option key={s}>{s}</option>)}</select></label>
      {!noYear&&<label>Calendar year<select value={year} onChange={e=>onYear(+e.target.value)}>{years.map(y=><option key={y}>{y}</option>)}</select></label>}</div></section>
}
/** One titled part of a page. The heading can take focus, so a jump lands where reading starts. */
export const Part=({id,title,scope,className="",children}:{id:string,title:string,scope?:ReactNode,className?:string,children:ReactNode})=>
  <section className={`section ${className}`} aria-labelledby={id}><h2 id={id} tabIndex={-1}>{title}</h2>{scope&&<p className="scope">{scope}</p>}{children}</section>

export const Pending=({children="Loading"}:{children?:ReactNode})=><p className="pending" role="status">{children}…</p>
