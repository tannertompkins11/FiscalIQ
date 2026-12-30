import {useEffect,useRef,useState} from "react"
import {SaveButton} from "./cases"
import {Link,short,usd,useApi} from "./live"

type Node = {type:string,id:string,label:string,depth:number}
type Edge = {src_type:string,src_id:string,dst_type:string,dst_id:string,kind:string,basis:"reviewed"|"documented"|"inferred",
  records:number,inferred_records:number,doubtful_records:number,amount:string|null,measure:string|null}
type Graph = {nodes:Node[],edges:Edge[],truncated:boolean,doubtful_left_out:number}
const supportLabels:Record<string,string> = {fund_code:"Code definition",fund_code_listing:"Account listing",enacted_law:"Enactment",law_text:"Law text",treasury_account:"Treasury account"}
type Support = {record_type:string,source:string,native_id:string,retrieved_at:string,payload_sha256:string,public_url:string}
type Proof = {organizations:string[],doubtful:boolean,record_type:string|null,support:Support[]|null,basis:string,on_date:string|null,amount:string|null,rationale:string,total_records:number,source:string|null,
  native_id:string|null,payload_sha256:string|null,retrieved_at:string|null,public_url:string,reviewer:string|null,decided_at:string|null,locator:string|null,text_url:string|null}

const types:Record<string,string> = {organization:"Organization",recipient:"Contract recipient",lda_client:"Lobbying client",committee:"Political committee",
  agency:"Awarding agency",issue:"Lobbying issue",bill:"Bill",congressional_committee:"Congressional committee",award:"Contract award",federal_account:"Federal account",law:"Enacted law"}
const kinds:Record<string,string> = {same_entity:"is the same entity as",subsidiary:"owns",connected_pac:"is connected to",contract_obligation:"received obligations from",
  reported_issue:"reported lobbying on",cited_bill:"lobbying reports cite",referred_to:"was referred to",pac_contribution:"contributed to",
  holds_award:"holds",account_funding:"was funded by",became_law:"became",law_account:"is cited by a fund code on",law_funding:"reported a fund code citing",appropriation:"appropriated money to",stated_parent:"was recorded as the parent of"}
const W=178,H=46,COL=286,ROW=58
const nodeKey=(type:string,id:string)=>type+"|"+id
const src=(e:Edge)=>nodeKey(e.src_type,e.src_id),dst=(e:Edge)=>nodeKey(e.dst_type,e.dst_id)
const edgeKey=(e:Edge)=>[src(e),dst(e),e.kind].join("|")
const cut=(s:string,n:number)=>s.length>n?s.slice(0,n-1)+"…":s
const query=(o:Record<string,string|number>)=>new URLSearchParams(Object.entries(o).map(([k,v])=>[k,String(v)])).toString()
/** The evidence item behind one record of a connection, where it is one that a case can hold. */
const ref=(e:Edge,p:Proof)=>p.record_type==="award_action"?`action|${p.native_id}`:p.record_type==="fec_disbursement"?`contribution|${p.native_id}`:p.record_type==="lda_filing"&&e.kind==="cited_bill"?`citation|${p.native_id}:${e.dst_id}`:""
const amount=(e:Edge)=>e.amount!==null?short(e.amount):e.basis==="reviewed"?"approved":`${e.records} ${e.records===1?"record":"records"}`

export function Explorer({orgs,org,year,onOrg}:{orgs:{org_id:string,name:string}[],org:string,year:number,onOrg:(id:string)=>void}){
  const [doubts,D]=useState(false),seen={year,doubtful:String(doubts)}
  const base=useApi<Graph>(`/api/graph?${query({type:"organization",id:org,depth:2,...seen})}`)
  const [extra,X]=useState<{nodes:Node[],edges:Edge[],truncated:boolean}>({nodes:[],edges:[],truncated:false})
  const [open,O]=useState<string[]>([]),[picked,P]=useState<Edge|null>(null),[problem,B]=useState("")
  const view=org+year+doubts,current=useRef(view)
  current.current=view
  useEffect(()=>{X({nodes:[],edges:[],truncated:false});O([]);P(null);B("")},[view])
  const proof=useApi<Proof[]>(picked&&`/api/evidence?${query({src_type:picked.src_type,src_id:picked.src_id,dst_type:picked.dst_type,dst_id:picked.dst_id,kind:picked.kind,...seen})}`)
  if(base.error)return <p role="alert" className="problem">Connections could not be loaded. {base.error}</p>
  if(!base.data)return <article>Loading connections…</article>

  const nodes=new Map([...base.data.nodes,...extra.nodes].reverse().map(n=>[nodeKey(n.type,n.id),n]))
  const edges=[...new Map([...base.data.edges,...extra.edges].map(e=>[edgeKey(e),e])).values()]
  const columns:Node[][]=[]
  for(const n of [...nodes.values()].sort((a,b)=>a.type.localeCompare(b.type)||a.label.localeCompare(b.label)))(columns[n.depth]??=[]).push(n)
  // Order each column by the average position of its neighbors on the left, so lines cross less.
  const rank=new Map<string,number>()
  columns.forEach((c,x)=>{
    const pull=new Map(c.map(n=>{const k=nodeKey(n.type,n.id)
      const left=edges.flatMap(e=>src(e)===k?[dst(e)]:dst(e)===k?[src(e)]:[]).filter(o=>(nodes.get(o)?.depth??x)<x).map(o=>rank.get(o)??0)
      return [n,left.length?left.reduce((a,b)=>a+b,0)/left.length:0]}))
    c.sort((a,b)=>pull.get(a)!-pull.get(b)!)
    c.forEach((n,i)=>rank.set(nodeKey(n.type,n.id),(i+.5)/c.length))
  })
  const height=Math.max(...columns.map(c=>c?.length??0))*ROW+20,width=columns.length*COL-COL+W+70
  const place=new Map<string,[number,number]>()
  columns.forEach((c,x)=>c.forEach((n,i)=>place.set(nodeKey(n.type,n.id),[x*COL+4,(height-c.length*ROW)/2+i*ROW+6])))
  const name=(k:string)=>nodes.get(k)?.label??k

  const follow=async(n:Node)=>{
    const k=nodeKey(n.type,n.id)
    if(open.includes(k))return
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
  const act=(f:()=>void)=>({role:"button",tabIndex:0,onClick:f,onKeyDown:(e:React.KeyboardEvent)=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();f()}}})
  const describe=(e:Edge)=>`${name(src(e))} ${kinds[e.kind]} ${name(dst(e))}`
  return <article className="explorer">
    <label>Organization<select value={org} onChange={e=>onOrg(e.target.value)}>{orgs.map(o=><option key={o.org_id} value={o.org_id}>{o.name}</option>)}</select></label>
    <p>Select a box to follow its other connections. Select a line to see the records behind it.</p>
    <label className="tick"><input type="checkbox" checked={doubts} onChange={e=>D(e.target.checked)}/> Include doubtful bill matches{base.data.doubtful_left_out>0&&` (${base.data.doubtful_left_out} ${base.data.doubtful_left_out===1?"connection":"connections"} with doubtful reports left out)`}</label>
    <div className="legend"><span><i className="reviewed"/>Approved by a reviewer</span><span><i className="documented"/>Stated in a source record</span><span><i className="inferred"/>Partly assumed</span></div>
    {problem&&<p role="alert" className="problem">{problem}</p>}
    {(base.data.truncated||extra.truncated)&&<p className="problem">Some connections are hidden because this view reached its size limit.</p>}
    <div className="scroll"><svg className="graph" width={width} height={height}>
      {edges.map(e=>{
        const a=place.get(src(e)),b=place.get(dst(e));if(!a||!b)return null
        const [l,r]=a[0]<=b[0]?[a,b]:[b,a],same=l[0]===r[0]
        const x1=l[0]+W,x2=same?r[0]+W:r[0],y1=l[1]+H/2,y2=r[1]+H/2,mid=same?x1+60:(x1+x2)/2
        const d=`M${x1} ${y1}C${mid} ${y1} ${mid} ${y2} ${x2} ${y2}`
        return <g key={edgeKey(e)} className={`edge ${e.basis} ${picked&&edgeKey(picked)===edgeKey(e)?"picked":""}`} {...act(()=>P(e))} aria-label={`${describe(e)}, ${amount(e)}`}>
          <title>{describe(e)+" · "+amount(e)}</title><path d={d} className="hit"/><path d={d}/>
          <text x={same?x1+48:x1+(x2-x1)*.73} y={same?(y1+y2)/2:y1+(y2-y1)*.876+4}>{amount(e)}</text></g>})}
      {[...nodes].map(([k,n])=>{const [x,y]=place.get(k)!
        return <g key={k} transform={`translate(${x} ${y})`} className={`node ${n.depth?"":"start"} ${open.includes(k)?"open":""}`} {...act(()=>void follow(n))} aria-label={`${types[n.type]} ${n.label}. Follow connections.`}>
          <title>{n.label+" · "+n.id}</title><rect width={W} height={H} rx="8"/><text x="11" y="17" className="type">{types[n.type]}</text><text x="11" y="35">{cut(n.label,20)}</text></g>})}
    </svg></div>
    {picked&&<section className="proof" aria-live="polite"><small>{picked.basis==="reviewed"?picked.kind==="appropriation"?"Reviewed link":"Reviewed identity":picked.basis==="documented"?"Documented":"Partly assumed"}</small>
      <h3>{describe(picked)}</h3>
      {picked.amount!==null&&<p>{usd(picked.amount)} · {picked.measure} · {year}</p>}
      {picked.basis==="documented"&&picked.inferred_records>0&&<p>{picked.inferred_records} of {picked.records} records rely on an assumption, noted below.</p>}
      {picked.doubtful_records>0&&doubts&&<p className="problem">{picked.doubtful_records} of {picked.records} records are doubtful matches: another loaded bill fits the same number, or the bill came later. They do not confirm a relationship.</p>}
      {proof.error&&<p role="alert" className="problem">Evidence could not be loaded. {proof.error}</p>}
      {proof.data&&<div className="scroll"><table><thead><tr><th>Date</th><th>Basis</th><th>What the record shows</th><th>Amount</th><th>Origin</th></tr></thead><tbody>
        {proof.data.map((p,i)=><tr key={i}><td className="date">{p.on_date??p.decided_at?.slice(0,10)??"Undated"}</td><td>{p.doubtful?"doubtful":p.basis}</td><td>{p.rationale}{p.locator&&p.text_url&&<><br/><span>{picked.kind==="appropriation"?"Account stated in":"Reviewed against the law text"}: {p.locator} </span><Link url={p.text_url}/>
            {p.support&&<details><summary>Review sources · {p.decided_at?.slice(0,10)}</summary>
              {p.support.map(s=><div key={s.record_type}><b>{supportLabels[s.record_type]}</b> · {s.source} {s.native_id} · {s.retrieved_at.slice(0,10)}
                <br/><span title={s.payload_sha256}>SHA-256 {s.payload_sha256.slice(0,10)}… </span><Link url={s.public_url}/></div>)}
            </details>}</>}</td><td>{p.amount===null?"—":usd(p.amount)}</td>
          <td>{p.reviewer?<>Approved by {p.reviewer} </>:<>{p.source} {p.native_id}<br/><span title={p.payload_sha256??""}>SHA-256 {p.payload_sha256?.slice(0,10)}… · retrieved {p.retrieved_at?.slice(0,10)}</span><br/></>}<Link url={p.public_url}/>{ref(picked,p)&&p.organizations.length>0&&<SaveButton item={`${p.organizations.includes(org)?org:p.organizations[0]}|${ref(picked,p)}`} name={p.native_id!}/>}</td></tr>)}</tbody></table>
        {proof.data[0].total_records>proof.data.length&&<p>Showing {proof.data.length} of {proof.data[0].total_records} records.</p>}</div>}
    </section>}
    <details><summary>All {edges.length} connections as a table</summary><div className="scroll"><table><thead><tr><th>Connection</th><th>Basis</th><th>Records</th><th>Amount</th><th/></tr></thead>
      <tbody>{edges.map(e=><tr key={edgeKey(e)}><td>{describe(e)}</td><td>{e.basis}</td><td>{e.records}</td><td>{e.amount===null?"—":usd(e.amount)}</td><td><button className="link" onClick={()=>P(e)}>Evidence</button></td></tr>)}</tbody></table></div></details>
  </article>
}
