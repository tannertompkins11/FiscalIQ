import {useEffect,useRef,useState} from "react"
import {accept,choose,create,drop,edit,importFile,SaveButton,useCases,verify} from "./cases"
import {CAUTION,bases,compare,doubt,essence,fields,kinds,money,reportCSV,reportHTML,reportJSON,states,sums,writeFile,type Case,type Checked,type Item,type Report} from "./casefile"
import {Pages} from "./chains"
import {Link,useApi} from "./live"

type Found = {total:number,doubtful:number,offset:number,limit:number,items:Item[]}
type Orgs = {org_id:string,name:string}[]
const PAGE=15
const message=(e:unknown)=>e instanceof Error?e.message:"Request failed"

function Finder({orgs,org,onOrg}:{orgs:Orgs,org:string,onOrg:(id:string)=>void}){
  const [kind,K]=useState(""),[text,T]=useState(""),[since,A]=useState(""),[until,U]=useState(""),[low,L]=useState(""),[high,H]=useState(""),[doubtful,D]=useState(false),[offset,O]=useState(0)
  const [typed,Y]=useState({text:"",low:"",high:""})
  useEffect(()=>{const t=setTimeout(()=>Y({text,low,high}),250);return ()=>clearTimeout(t)},[text,low,high])
  const q=new URLSearchParams({limit:String(PAGE)})
  if(kind)q.set("kind",kind)
  for(const [k,v] of [["text",typed.text],["since",since],["until",until],["smallest",typed.low],["largest",typed.high]])if(v)q.set(k,v)
  if(doubtful)for(const b of Object.keys(bases))q.append("basis",b)
  const filter=org+q.toString()
  const [shown,N]=useState(filter)
  if(shown!==filter){N(filter);O(0)} // Another filter starts at its first page.
  q.set("offset",String(shown===filter?offset:0))
  const reply=useApi<Found>(org?`/api/organizations/${org}/items?${q}`:null),d=reply.data
  return <section aria-label="Find evidence"><h3>Find evidence</h3>
    <div className="finder">
      <label>Organization<select value={org} onChange={e=>onOrg(e.target.value)}>{orgs.map(o=><option key={o.org_id} value={o.org_id}>{o.name}</option>)}</select></label>
      <label>Kind of record<select value={kind} onChange={e=>K(e.target.value)}><option value="">All kinds</option>{Object.entries(kinds).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
      <label>Words or number<input value={text} maxLength={100} onChange={e=>T(e.target.value)} placeholder="Award, bill, account"/></label>
      <label>From<input type="date" value={since} onChange={e=>A(e.target.value)}/></label><label>To<input type="date" value={until} onChange={e=>U(e.target.value)}/></label>
      <label>Smallest amount<input type="number" step="0.01" value={low} onChange={e=>L(e.target.value)}/></label><label>Largest amount<input type="number" step="0.01" value={high} onChange={e=>H(e.target.value)}/></label>
    </div>
    <label className="tick"><input type="checkbox" checked={doubtful} onChange={e=>D(e.target.checked)}/> Include doubtful bill matches{d&&!doubtful&&d.doubtful>0&&` (${d.doubtful} left out)`}</label>
    {reply.error&&<p role="alert" className="problem">Evidence could not be loaded. {reply.error}</p>}
    {d&&<><p aria-live="polite">{d.total===0?"No approved record fits.":`${d.total} approved ${d.total===1?"record fits":"records fit"}. Showing ${d.offset+1} to ${d.offset+d.items.length}.`}</p>
      {d.items.length>0&&<div className="scroll"><table aria-label="Evidence found"><thead><tr><th>Date</th><th>Record</th><th>Basis</th><th>Amount</th><th>Source</th></tr></thead><tbody>
        {d.items.map(i=><tr key={i.ref}><td className="date">{i.on_date}</td><td><b>{i.title}</b><br/><span>{kinds[i.kind]}. {i.detail}</span></td><td><Basis i={i}/></td>
          <td className="sum">{i.amount===null?"None":money(i.amount)}<br/><span>{i.measure}</span></td><td><Link url={i.source.public_url}/><SaveButton item={i.ref} name={i.title}/></td></tr>)}</tbody></table></div>}
      {d.total>PAGE&&<div className="switch"><button disabled={d.offset===0} onClick={()=>O(Math.max(0,d.offset-PAGE))}>Previous</button><button disabled={d.offset+d.items.length>=d.total} onClick={()=>O(d.offset+PAGE)}>Next</button></div>}</>}
  </section>
}

const Basis=({i}:{i:Item})=><><b className={`match ${i.basis==="documented"?"stated":i.basis}`}>{bases[i.basis]}</b>{i.doubts.map(d=><div key={d}><span>{doubt(d)}</span></div>)}</>

function Comparison({items}:{items:Item[]}){
  const c=compare(items)
  return <section aria-label="Comparison" className="proof"><h3>Compare {items.length} items</h3>
    <div className="scroll"><table aria-label="Side by side"><thead><tr><th/>{items.map((i,n)=><th key={i.ref}>{n+1}. {i.title}</th>)}</tr></thead><tbody>
      {c.rows.map(r=><tr key={r.label} className={r.same?"":"differs"}><th scope="row">{r.label}</th>{r.values.map((v,n)=><td key={n}>{v}</td>)}</tr>)}</tbody></table></div>
    <h4>What they have in common</h4>{c.common.length?<ul>{c.common.map(t=><li key={t}>{t}</li>)}</ul>:<p>No shared award, law, bill, account or organization is stated.</p>}
    {c.difference!==null&&<p>Item 2 minus item 1: <b>{money(c.difference)}</b>. Both state: {c.measure}.</p>}
    <h4>What this comparison cannot show</h4><ul>{c.limits.map(t=><li key={t}>{t}</li>)}</ul></section>
}

async function digest(text:string){
  if(!crypto.subtle)return "not available in this browser"
  return [...new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(text)))].map(b=>b.toString(16).padStart(2,"0")).join("")
}
function download(name:string,type:string,body:string){
  const url=URL.createObjectURL(new Blob([body],{type:type+";charset=utf-8"})),a=document.createElement("a")
  a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),10000)
}

function CaseView({c,dataset}:{c:Case,dataset:Report["dataset"]}){
  const [result,R]=useState<{checked_at:string,items:Checked[],of:string}|null>(null),[problem,P]=useState(""),[picked,X]=useState<string[]>([])
  const [kind,K]=useState(""),[state,S]=useState(""),[text,T]=useState(""),[sure,D]=useState(false),[said,Y]=useState("")
  const seals=c.items.map(i=>i.ref+i.seal).join(),latest=useRef("")
  latest.current=seals
  const again=async()=>{
    P("")
    if(!c.items.length)return R({checked_at:"",items:[],of:seals})
    try{const r=await verify(c);if(latest.current===seals)R({...r,of:seals})}catch(e){R(null);P(`Saved evidence could not be checked. ${message(e)}`)}
  }
  useEffect(()=>{void again()},[c.id,seals])
  const by=new Map(result?.items.map(r=>[r.saved.ref,r]))
  // Notes can change after a check, so the saved half always comes from the case itself.
  const all=c.items.flatMap(saved=>{const r=by.get(saved.ref);return r?[{...r,saved}]:[]})
  const fits=(r:Checked)=>(!kind||r.saved.ref.split("|")[1]===kind)&&(!state||(state in bases?r.item?.basis===state:r.state===state))
    &&(!text||[r.saved.note,r.saved.ref,r.item?.title,r.item?.detail,r.item?.bill_id,r.item?.law_id,r.item?.federal_account].join(" ").toLowerCase().includes(text.toLowerCase()))
  const list=all.filter(fits),chosen=picked.flatMap(ref=>by.get(ref)?.item??[])
  const report=async(kind:"html"|"csv"|"json")=>{
    Y("");P("")
    try{
      const r=await verify(c) // A report never rests on an earlier check.
      R({...r,of:seals})
      const made:Report={dataset,made_at:new Date().toISOString(),checked_at:r.checked_at,case:{title:c.title,question:c.question,created_at:c.created_at},items:r.items}
      const name=`fiscaliq-${dataset==="synthetic"?"fictional":"private"}-${c.title.toLowerCase().replace(/[^a-z0-9]+/g,"-").replace(/^-|-$/g,"").slice(0,50)||"case"}-${made.made_at.slice(0,10)}`,sum=await digest(essence(made))
      if(kind==="html")download(name+".html","text/html",reportHTML(made,sum))
      else if(kind==="csv")download(name+".csv","text/csv",reportCSV(made))
      else download(name+".json","application/json",reportJSON(made,sum))
      Y(`Report made from ${r.items.length} items, all checked now.`)
    }catch(e){P(`No report was made. ${message(e)}`)}
  }
  const note=(ref:string,note:string)=>edit(c.id,k=>({items:k.items.map(i=>i.ref===ref?{...i,note}:i)}))
  return <section aria-label="Case">
    <div className="finder"><label className="wide">Case title<input value={c.title} maxLength={200} onChange={e=>edit(c.id,()=>({title:e.target.value}))}/></label>
      <label className="wide">Question or scope<textarea rows={2} value={c.question} maxLength={4000} onChange={e=>edit(c.id,()=>({question:e.target.value}))}/></label></div>
    {problem&&<p role="alert" className="problem">{problem} <button className="link" onClick={()=>void again()}>Check again</button></p>}
    <h3>Saved evidence ({c.items.length})</h3>
    {c.items.length===0?<p>Nothing saved yet. Find evidence below, or use “+ Case” next to a record anywhere on the dashboard.</p>:!result&&!problem?<p>Checking against the database…</p>:result&&<>
      <p aria-live="polite">Checked {result.checked_at.slice(0,16).replace("T"," ")} UTC. {(["unchanged","changed","unavailable"] as const).map(s=>`${all.filter(r=>r.state===s).length} ${s}`).join(", ")}.</p>
      <div className="finder"><label>Kind<select value={kind} onChange={e=>K(e.target.value)}><option value="">All</option>{Object.entries(kinds).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
        <label>Status or basis<select value={state} onChange={e=>S(e.target.value)}><option value="">All</option>{Object.entries({...states,...bases}).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
        <label>Search saved evidence and notes<input value={text} onChange={e=>T(e.target.value)}/></label></div>
      <div className="scroll"><table aria-label="Saved evidence"><thead><tr><th>Compare</th><th>Evidence</th><th>Basis</th><th>Amount</th><th>Note</th><th/></tr></thead><tbody>
        {list.map(r=>{const i=r.item,ref=r.saved.ref,name=i?.title??ref.split("|").slice(1).join(" ")
          return <tr key={ref}><td><input type="checkbox" aria-label={`Compare ${name}`} disabled={!i||!picked.includes(ref)&&chosen.length>=4} checked={picked.includes(ref)} onChange={e=>X(e.target.checked?[...picked,ref]:picked.filter(p=>p!==ref))}/></td>
            <td><b>{i?name:"Record no longer available"}</b><br/><span>{i?<>{i.org_id} · {i.on_date} · {kinds[i.kind]}. {i.detail}{i.law_id&&` · P.L. ${i.law_id}`}</>:name}</span>
              <div className={`status ${r.state}`}>{states[r.state]}</div>
              {r.state==="changed"&&<details open><summary>What changed</summary>{r.changes.length?r.changes.map(x=><div key={x.label}>{x.label}: <s>{x.before}</s> → <b>{x.now}</b></div>):<div>The earlier values were not kept.</div>}<button className="link" onClick={()=>accept(c.id,r)}>Keep the present values</button></details>}
              {i&&<details><summary>All facts and sources</summary>{fields(i).map(([l,v])=><div className="fact" key={l}><span>{l}</span> {v}</div>)}
                <div><span title={i.source.payload_sha256}>{i.source.source} {i.source.native_id} · SHA-256 {i.source.payload_sha256.slice(0,10)}… · {i.source.retrieved_at.slice(0,10)} </span><Link url={i.source.public_url}/></div>
                {i.kind==="funding"&&<Pages pages={i.pages} name={name}/>}</details>}</td>
            <td>{i?<Basis i={i}/>:"Unknown"}</td><td className="sum">{i?i.amount===null?"None":money(i.amount):"Withheld"}<br/><span>{i?.measure}</span></td>
            <td><textarea aria-label={`Note on ${name}`} rows={2} maxLength={4000} value={r.saved.note} onChange={e=>note(ref,e.target.value)}/></td>
            <td><button className="link" aria-label={`Remove ${name}`} onClick={()=>{X(picked.filter(p=>p!==ref));edit(c.id,k=>({items:k.items.filter(k=>k.ref!==ref)}))}}>Remove</button></td></tr>})}</tbody></table>
        {!list.length&&<p>No saved evidence fits this filter.</p>}</div>
      {sums(all.flatMap(r=>r.item??[])).map(t=><div className="pair" key={t.measure}><span>{t.measure} · {t.items} saved</span><b>{money(t.amount)}</b></div>)}
      <p>Sums cover saved items only. Different measures can describe the same money, so never add them.</p>
      {chosen.length>1?<Comparison items={chosen}/>:<p>Tick two to four items to compare them.</p>}
      <h3>Evidence report</h3><p>Every item is checked against the database again before a report is made. {CAUTION}</p>
      <div className="switch"><button onClick={()=>void report("html")}>Download report (HTML)</button><button onClick={()=>void report("csv")}>Download table (CSV)</button><button onClick={()=>void report("json")}>Download data (JSON)</button></div>
      <p role="status">{said}</p></>}
    <div className="switch"><button onClick={()=>download(`fiscaliq-case-${c.created_at.slice(0,10)}.json`,"application/json",writeFile([c],dataset))}>Export case file</button>
      {sure?<><button onClick={()=>drop(c.id)}>Yes, delete this case</button><button onClick={()=>D(false)}>Keep it</button></>:<button onClick={()=>D(true)}>Delete case</button>}</div>
  </section>
}

export function Workspace({orgs,org,onOrg}:{orgs:Orgs,org:string,onOrg:(id:string)=>void}){
  const {cases,active,problem,dataset}=useCases(),[said,S]=useState(""),c=cases.find(c=>c.id===active)
  const guard=(f:()=>void)=>{S("");try{f()}catch(e){S(message(e))}}
  return <article className="workspace"><small>INVESTIGATIONS</small><h2>Cases and evidence</h2>
    <p>Cases are saved in this browser only. {dataset==="production"&&"A case can hold records that are not cleared for publication. Keep files and reports private. "}They keep your notes and what each record said when you saved it. Each time you open a case, its evidence is checked again.</p>
    {problem&&<p role="alert" className="problem">{problem}</p>}
    <div className="finder">{cases.length>0&&<label>Case<select value={active} onChange={e=>choose(e.target.value)}>{cases.map(c=><option key={c.id} value={c.id}>{c.title||"Untitled case"} ({c.items.length})</option>)}</select></label>}
      <div className="switch"><button onClick={()=>guard(()=>create(`Case ${cases.length+1}`))}>New case</button>
        <label className="file">Import case file<input type="file" accept=".json,application/json" onChange={async e=>{const input=e.target,file=input.files?.[0];if(!file)return
          try{if(file.size>5e6)throw Error("The file is too large");const n=await importFile(await file.text());S(`${n===1?"1 case":`${n} cases`} imported. The facts were read again from the database.`)}catch(e){S(`Not imported. ${message(e)}`)}
          input.value=""}}/></label></div></div>
    <p role="status">{said}</p>
    {c?<CaseView key={c.id} c={c} dataset={dataset!}/>:<p>No case yet. Start one, or save a record and a case is made for you.</p>}
    <Finder orgs={orgs} org={org} onOrg={onOrg}/>
  </article>
}
