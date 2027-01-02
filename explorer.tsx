import {useEffect,useRef,useState} from "react"
import {SaveButton} from "./cases"
import {exact} from "./overview"
import {Link,short,usd,useApi} from "./live"
import {BasisTag,Trail,basisText,nodeKey,type Lane,type Link as Connection,type Node} from "./trail"
import {Pending,jump,useNarrow} from "./ui"

type Edge = {src_type:string,src_id:string,dst_type:string,dst_id:string,kind:string,basis:"reviewed"|"documented"|"inferred",
  records:number,inferred_records:number,doubtful_records:number,amount:string|null,measure:string|null}
type Graph = {nodes:Node[],edges:Edge[],truncated:boolean,doubtful_left_out:number}
const supportLabels:Record<string,string> = {fund_code:"Code definition",fund_code_listing:"Account listing",enacted_law:"Enactment",law_text:"Law text",treasury_account:"Treasury account"}
type Support = {record_type:string,source:string,native_id:string,retrieved_at:string,payload_sha256:string,public_url:string,refused_at:string|null}
type Proof = {organizations:string[],doubtful:boolean,record_type:string|null,support:Support[]|null,basis:string,on_date:string|null,amount:string|null,rationale:string,total_records:number,source:string|null,
  native_id:string|null,payload_sha256:string|null,retrieved_at:string|null,public_url:string,reviewer:string|null,decided_at:string|null,revision:number|null,locator:string|null,text_url:string|null}

const types:Record<string,string> = {organization:"Organization",recipient:"Contract recipient",lda_client:"Lobbying client",committee:"Political committee",
  agency:"Awarding agency",issue:"Lobbying issue",bill:"Bill",congressional_committee:"Congressional committee",award:"Contract award",federal_account:"Federal account",law:"Enacted law"}
const kinds:Record<string,string> = {same_entity:"is the same entity as",subsidiary:"owns",connected_pac:"is connected to",contract_obligation:"received obligations from",
  reported_issue:"reported lobbying on",cited_bill:"lobbying reports cite",referred_to:"was referred to",pac_contribution:"contributed to",
  holds_award:"holds",account_funding:"was funded by",became_law:"became",law_account:"is cited by a fund code on",law_funding:"reported a fund code citing",appropriation:"appropriated money to",stated_parent:"returned a search match for"}
/** What each kind of connection cannot establish. Shown with the evidence, not in a footnote. */
const limits:Record<string,string> = {same_entity:"A reviewer matched these two identities. The source records do not state the match.",subsidiary:"A reviewer approved this relationship for stated dates only.",
  connected_pac:"A committee is a separate entity. Its giving is not a payment by the organization.",contract_obligation:"An obligation is a commitment, not a payment. The records do not say why an award was made.",
  holds_award:"An obligation is a commitment, not a payment. The records do not say why an award was made.",reported_issue:"A report covers all its issues with one amount, so no amount belongs to this issue.",
  cited_bill:"A citation does not state support, opposition or spending on the bill.",pac_contribution:"The records do not say what a contribution was for.",account_funding:"The source does not say which contract action the money funded.",
  law_funding:"The amount is what an agency tagged to the law. It does not show why the award was made.",law_account:"The code covers the whole account, not one recipient.",appropriation:"The money went to the whole account. None of it is attributed to an award.",
  became_law:"Enactment does not show that a report citing the bill had any effect.",referred_to:"A referral is routine. It does not show interest or influence.",stated_parent:"A search match is not proof of ownership."}
const lanes=(left:number,edges:Edge[]):Lane[]=>[
  {id:"contracts",title:"Contracts",holds:["recipient"],stops:"No record says why an award was made.",missing:"No approved contract recipient for this year."},
  {id:"lobbying",title:"Lobbying",holds:["lda_client"],missing:"No approved lobbying client for this year.",
    stops:edges.some(e=>e.kind==="cited_bill")?"Reports name bills and issues, not a position or an outcome."+(left?` ${left} doubtful ${left===1?"match is":"matches are"} left out.`:""):`No confirmed bill citation this year.${left?` ${left} doubtful ${left===1?"match is":"matches are"} left out.`:""}`},
  {id:"pac",title:"PAC giving",holds:["committee"],stops:"The record ends at the receiving committee. No bill or award follows.",missing:"No approved PAC affiliation for this year."}]

const src=(e:Edge)=>nodeKey(e.src_type,e.src_id),dst=(e:Edge)=>nodeKey(e.dst_type,e.dst_id)
const edgeKey=(e:Edge)=>[src(e),dst(e),e.kind].join("|")
const query=(o:Record<string,string|number>)=>new URLSearchParams(Object.entries(o).map(([k,v])=>[k,String(v)])).toString()
/** The evidence item behind one record of a connection, where it is one that a case can hold. */
const ref=(e:Edge,p:Proof)=>p.record_type==="award_action"?`action|${p.native_id}`:p.record_type==="fec_disbursement"?`contribution|${p.native_id}`:p.record_type==="lda_filing"&&e.kind==="cited_bill"?`citation|${p.native_id}:${e.dst_id}`:""
const amount=(e:Edge)=>e.amount!==null?short(e.amount):e.basis==="reviewed"?"":`${e.records} ${e.records===1?"record":"records"}`

type Added = {nodes:Node[],edges:Edge[],truncated:boolean}
const nothing:Added={nodes:[],edges:[],truncated:false}
/** What was open when the reader left for another view, so coming back shows the same trail. */
let left:{view:string,extra:Added,open:string[],picked:Edge|null}|null=null

export function Explorer({orgs,org,year,onOrg}:{orgs:{org_id:string,name:string}[],org:string,year:number,onOrg:(id:string)=>void}){
  const [doubts,D]=useState(false),seen={year,doubtful:String(doubts)},view=org+year+doubts,kept=left?.view===view?left:null
  const base=useApi<Graph>(`/api/graph?${query({type:"organization",id:org,depth:2,...seen})}`)
  const [extra,X]=useState<Added>(kept?.extra??nothing)
  const [open,O]=useState<string[]>(kept?.open??[]),[picked,P]=useState<Edge|null>(kept?.picked??null),[focus,N]=useState<string|null>(null),[problem,B]=useState("")
  const current=useRef(view),narrow=useNarrow(1100),panel=useRef<HTMLDivElement>(null)
  useEffect(()=>{if(current.current!==view){current.current=view;X(nothing);O([]);P(null);N(null);B("")}},[view])
  useEffect(()=>{left={view,extra,open,picked}},[extra,open,picked])
  const proof=useApi<Proof[]>(picked&&`/api/evidence?${query({src_type:picked.src_type,src_id:picked.src_id,dst_type:picked.dst_type,dst_id:picked.dst_id,kind:picked.kind,...seen})}`)
  const reveal=()=>{if(narrow)requestAnimationFrame(()=>panel.current?.scrollIntoView({block:"start",behavior:matchMedia("(prefers-reduced-motion:reduce)").matches?"auto":"smooth"}))}

  const head=<div className="explorer-bar"><label>Organization<select value={org} onChange={e=>onOrg(e.target.value)}>{orgs.map(o=><option key={o.org_id} value={o.org_id}>{o.name}</option>)}</select></label>
    <label className="tick"><input type="checkbox" checked={doubts} onChange={e=>D(e.target.checked)}/> Include doubtful bill matches{base.data&&base.data.doubtful_left_out>0&&` (${base.data.doubtful_left_out} ${base.data.doubtful_left_out===1?"connection":"connections"} with doubtful reports left out)`}</label></div>
  if(base.error)return <div className="explorer">{head}<p role="alert" className="problem">Connections could not be loaded. {base.error}</p></div>
  if(!base.data)return <div className="explorer">{head}<div className="explorer-wait"><Pending>Loading connections</Pending></div></div>

  const nodes=new Map([...base.data.nodes,...extra.nodes].reverse().map(n=>[nodeKey(n.type,n.id),n]))
  const edges=[...new Map([...base.data.edges,...extra.edges].map(e=>[edgeKey(e),e])).values()]
  const name=(k:string)=>nodes.get(k)?.label??k
  const describe=(e:Edge)=>`${name(src(e))} ${kinds[e.kind]} ${name(dst(e))}`
  const links:Connection[]=edges.map(e=>({key:edgeKey(e),from:src(e),to:dst(e),basis:e.basis,doubtful:doubts&&e.doubtful_records>0,figure:amount(e),says:describe(e)}))
  const pick=(key:string)=>{P(edges.find(e=>edgeKey(e)===key)??null);N(null);reveal()}

  const follow=async(n:Node)=>{
    const k=nodeKey(n.type,n.id)
    N(k);P(null)
    if(open.includes(k)||!n.depth)return reveal()
    try{
      const r=await fetch(`/api/graph?${query({type:n.type,id:n.id,...seen})}`)
      if(!r.ok)throw Error(`Request failed (${r.status})`)
      const g:Graph=await r.json()
      if(current.current!==view)return // Another organization, year or filter was chosen meanwhile.
      X(x=>({truncated:x.truncated||g.truncated,edges:[...x.edges,...g.edges],
        nodes:[...x.nodes,...g.nodes.filter(m=>!nodes.has(nodeKey(m.type,m.id))).map(m=>({...m,depth:n.depth+1}))]}))
      O(o=>[...o,k]);B("")
    }catch(e){if(current.current===view)B(e instanceof Error?e.message:"Request failed")}
  }
  const chosen=focus?nodes.get(focus):undefined
  return <div className="explorer">{head}
    {problem&&<p role="alert" className="problem">These connections could not be followed. {problem}</p>}
    {(base.data.truncated||extra.truncated)&&<p className="problem">Some connections are hidden because this view reached its size limit.</p>}
    <Trail nodes={[...nodes.values()].sort((a,b)=>a.depth-b.depth)} links={links} lanes={lanes(base.data.doubtful_left_out,edges)} typeName={types} picked={picked&&edgeKey(picked)} onLink={pick} onNode={n=>void follow(n)} opened={open} nodeAct="Follow connections."
      legend={{reviewed:basisText.reviewed,documented:basisText.documented,inferred:basisText.inferred,...(doubts&&{disputed:"Includes disputed records"})}}>
      <div ref={panel}>{narrow&&(picked||chosen)&&<button className="link back" onClick={()=>jump("trail")}>Back to the trail</button>}{picked?<section className="proof" aria-live="polite"><p className="kicker"><BasisTag link={{basis:picked.basis,doubtful:doubts&&picked.doubtful_records>0}} text={picked.basis==="reviewed"?picked.kind==="appropriation"?"Reviewed link":"Reviewed identity":picked.basis==="documented"?"Documented":"Partly assumed"}/></p>
        <h2>{describe(picked)}</h2>
        {picked.amount!==null&&<p className="figure">{exact(picked.amount)}<span>{picked.measure}, {year}</span></p>}
        {picked.basis==="documented"&&picked.inferred_records>0&&<p>{picked.inferred_records} of {picked.records} records rely on an assumption, noted below.</p>}
        {picked.doubtful_records>0&&doubts&&<p className="problem">{picked.doubtful_records} of {picked.records} records are doubtful matches: another loaded bill fits the same number, or the bill came later. They do not confirm a relationship.</p>}
        {limits[picked.kind]&&<p className="limit"><b>What this does not show.</b> {limits[picked.kind]}</p>}
        {proof.error&&<p role="alert" className="problem">Evidence could not be loaded. {proof.error}</p>}
        {!proof.data&&!proof.error&&<Pending>Loading the records</Pending>}
        {proof.data&&<><h3>{proof.data[0]?.total_records??proof.data.length} {(proof.data[0]?.total_records??proof.data.length)===1?"record":"records"}</h3><ol className="entries">{proof.data.map((p,i)=><li key={i} className={p.doubtful?"disputed":""}>
          <div className="entry-head"><time>{p.on_date??p.decided_at?.slice(0,10)??"Undated"}</time><b>{p.amount===null?p.doubtful?"Doubtful":p.basis==="inferred"?"Assumed":p.basis==="reviewed"?"Approved":"No amount":usd(p.amount)}</b></div>
          <p>{p.rationale}</p>{p.locator&&p.text_url&&<p>{picked.kind==="appropriation"?"Account stated in":"Reviewed against the law text"}: {p.locator} <Link url={p.text_url}/></p>}
          {p.support&&<details><summary>Review sources, {p.decided_at?.slice(0,10)}</summary>{p.support.map(s=><p key={s.record_type}><b>{supportLabels[s.record_type]}</b> {s.source} {s.native_id}, {s.retrieved_at.slice(0,10)}<br/><span className="hash" title={s.payload_sha256}>SHA-256 {s.payload_sha256.slice(0,10)}… </span><Link url={s.public_url}/>{s.refused_at&&<><br/><span className="not-refreshed">Earlier reading. The one of {s.refused_at.slice(0,10)} was refused.</span></>}</p>)}</details>}
          <div className="entry-foot">{p.reviewer?<span>Approved by {p.reviewer}</span>:<span className="hash">{p.source} {p.native_id}<br/><span title={p.payload_sha256??""}>{p.revision!==null&&p.revision!==undefined&&`Version ${String(p.revision).slice(0,8)}, `}retrieved {p.retrieved_at?.slice(0,10)}, SHA-256 {p.payload_sha256?.slice(0,10)}…</span></span>}
            <span className="entry-acts"><Link url={p.public_url}/>{ref(picked,p)&&p.organizations.length>0&&<SaveButton item={`${p.organizations.includes(org)?org:p.organizations[0]}|${ref(picked,p)}`} name={p.native_id!}/>}</span></div></li>)}</ol>
          {proof.data[0]?.total_records>proof.data.length&&<p>Showing {proof.data.length} of {proof.data[0].total_records} records.</p>}</>}
      </section>
      :chosen?<section className="about"><p className="kicker">{types[chosen.type]??chosen.type}</p><h2>{chosen.label}</h2><p className="hash">{chosen.id}</p>
        <h3>Its connections</h3><ul className="choices">{links.filter(l=>l.from===focus||l.to===focus).map(l=><li key={l.key}><button onClick={()=>pick(l.key)}><span>{l.says}</span><span className="step-facts"><BasisTag link={l}/><b>{l.figure}</b></span></button></li>)}</ul></section>
      :<section className="about"><h2>Start with a line</h2><p>Each line is a claim. Select one to read the dated records behind it. Select a box to follow it further.</p>
        <h3>Good places to start</h3><ul className="choices">{links.filter(l=>l.basis!=="reviewed").sort((a,b)=>Number(b.figure.startsWith("$"))-Number(a.figure.startsWith("$"))).filter((l,i,all)=>all.findIndex(o=>o.from===l.from)===i).slice(0,3).map(l=><li key={l.key}><button onClick={()=>pick(l.key)}><span>{l.says}</span><span className="step-facts"><BasisTag link={l}/><b>{l.figure}</b></span></button></li>)}</ul></section>}</div>
    </Trail></div>
}
