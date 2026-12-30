import {useEffect,useState} from "react"
import {ChainPanel} from "./chains"
import {Explorer} from "./explorer"
import {openCases,SaveButton} from "./cases"
import {held} from "./casefile"
import {Workspace} from "./workspace"

export type Meta = {dataset:"synthetic"|"production",notice:string,years:number[],
  sources:{source:string,runs:number,last_success:string,records:number}[],
  quality:{id:string,label:string,records:number,effect:string}[]}
type Key = "obligations"|"lobbying"|"contributions"
type Totals = Record<Key,string|null>
type Org = Totals & {org_id:string,name:string,sector:string,outside_income:string|null}
type Quarter = Totals & {quarter_start:string}
type Coverage = {year:number,contract_days:number|null,contract_days_covered:number|null,pac_days:number|null,pac_days_covered:number|null,
  lobbying_quarters:number,pac_refunds_reported:string|null,pac_reports_without_refund_data:number}
type Account = {federal_account:string,account_title:string,agency:string|null,program_activity_code:string,program_activity_name:string|null,
  awards:number,obligation:string,account_share:string|null}
type Funding = {fiscal_year:number,accounts:Account[],coverage:{awards:number,traced:number,award_obligation:string|null,account_obligation:string|null}}
type LawRow = {law_id:string,law_title:string,enacted_on:string,designation:string,fund_code:string,federal_account:string,account_title:string,
  awards:number,obligation:string,text_url:string,locator:string}
type Laws = {fiscal_year:number,laws:LawRow[],status:{status:string,awards:number,obligation:string}[]}
type Appropriation = {law_id:string,provision_key:string,law_title:string,enacted_on:string,heading:string,division:string|null,title:string|null,statute_page:string,
  excerpt:string,amount:string,first_year:number,last_year:number|null,treasury_account:string,federal_account:string,account_title:string,
  budgetary_resources:string|null,crosswalk_url:string,crosswalk_locator:string,text_url:string}
type Appropriations = {fiscal_year:number,appropriations:Appropriation[],accounts:{federal_account:string,account_title:string,linked:boolean}[]}
type Origin = {public_url:string,retrieved_at:string,payload_sha256:string}
type Recipient = Partial<Origin> & {uei:string,name:string,relations:string[],status:string,actions:number,loaded:string,stated:string|null,difference:string|null,days:number,days_covered:number}
type Family = Origin & {searched_uei:string,name:string,has_unidentified:boolean,members:number,standings:{standing:string,recipients:number,obligation:string|null}[]}
type Recipients = {year:number,notice:string,recipients:Recipient[],families:Family[]}
type Rec = {id:string,on_date:string,amount:string,detail:string,source:string,public_url:string,total_records:number}

const metrics:[Key,string,string][] = [
  ["obligations","Contract obligations","Signed contract actions, net"],
  ["lobbying","Lobbying expenses","In-house expenses, latest amendment"],
  ["contributions","Affiliated PAC giving","PAC-to-committee, memo entries removed"]
]
const views=["Overview","Influence Explorer","Investigations"] as const
const item:Record<Key,string> = {obligations:"action",lobbying:"report",contributions:"contribution"}
const sectors = ["Defense","Healthcare","Technology","Energy"]
const format = (n:string|number|null,compact=false) => n===null?"No data":new Intl.NumberFormat("en-US",
  {style:"currency",currency:"USD",...(compact?{notation:"compact",maximumFractionDigits:2}:{})} as Intl.NumberFormatOptions).format(+n)
export const usd = (n:string|number|null) => format(n)
export const short = (n:string|number|null) => format(n,true)

/** Loads one API path. A failure is shown to the reader and never replaced with demo data. */
export function useApi<T>(path:string|null){
  const [state,set]=useState<{path:string|null,data?:T,error?:string}>({path:null})
  useEffect(()=>{
    if(!path)return
    const stop=new AbortController()
    fetch(path,{signal:stop.signal}).then(async r=>{
      if(!r.ok)throw Error(`Request failed (${r.status})`)
      set({path,data:await r.json()})
    }).catch(e=>{if(!stop.signal.aborted)set({path,error:String(e.message)})})
    return ()=>stop.abort()
  },[path])
  return state.path===path?state:{path}
}
export const Link = ({url}:{url:string}) => url.startsWith("https://example.invalid/")
  ?<span title={url}>Simulated source</span>:<a href={url} target="_blank" rel="noreferrer">Source</a>

function Trend({rows,metric,year}:{rows:Quarter[],metric:Key,year:number}){
  const values=rows.map(r=>r[metric]===null?0:+r[metric]!)
  const top=Math.max(0,...values),bottom=Math.min(0,...values),span=top-bottom||1
  const y=(v:number)=>8+(top-v)/span*124
  return <svg className="quarters" viewBox="0 -8 372 176" role="img" aria-label="Quarterly amounts. Exact values are in the records table.">
    <text x="0" y="2" className="tick">{short(top)}</text>
    {rows.map((r,i)=>{
      const v=values[i],q=i%4+1,label=`${r.quarter_start.slice(0,4)} Q${q}: ${usd(r[metric])}`
      return <g key={r.quarter_start} className={r.quarter_start.startsWith(String(year))?"now":""}>
        <rect x={i*31} y="0" width="31" height="150" fill="transparent"><title>{label}</title></rect>
        <rect className="bar" x={i*31+5} width="21" rx="3" y={Math.min(y(v),y(0))} height={Math.abs(y(v)-y(0))}><title>{label}</title></rect>
        {q===1&&<text x={i*31+5} y="164">{r.quarter_start.slice(0,4)}</text>}
      </g>})}
    <line x1="0" x2="372" y1={y(0)} y2={y(0)}/>
    {bottom<0&&<text x="0" y="146" className="tick">{short(bottom)}</text>}
  </svg>
}

/** States how much of the year was captured for one measure, so a partial total is never read as complete. */
function covered(c:Coverage,metric:Key){
  if(metric==="lobbying")return {part:c.lobbying_quarters<4,text:`${c.lobbying_quarters} of 4 quarters have a usable report.`}
  const [days,seen,what]=metric==="obligations"?[c.contract_days,c.contract_days_covered,"Complete award listings"]:[c.pac_days,c.pac_days_covered,"Reconciled PAC reports"]
  return days?{part:(seen??0)<days,text:`${what} cover ${seen??0} of ${days} days.`}:{part:true,text:"No approved identifier for this measure."}
}

function Accounts({data,year}:{data:Funding,year:number}){
  const c=data.coverage,gap=c.award_obligation!==null&&c.account_obligation!==null&&+c.award_obligation!==+c.account_obligation
  return <><p>Agencies report which federal account funded each award. The source does not say which contract action the money funded.</p>
    {data.accounts.length?<div className="scroll"><table><thead><tr><th>Federal account</th><th>Program activity</th><th>Awards</th><th>Obligations reported in FY {year}</th><th>Share of account</th></tr></thead>
      <tbody>{data.accounts.map((a,i)=>{const first=data.accounts[i-1]?.federal_account!==a.federal_account
        return <tr key={a.federal_account+a.program_activity_code+a.program_activity_name}><td>{first&&<>{a.account_title}<br/><span>{a.federal_account}{a.agency&&` · ${a.agency}`}</span></>}</td>
          <td>{a.program_activity_name??"Not stated"}</td><td>{a.awards}</td><td>{usd(a.obligation)}</td><td>{first&&(a.account_share===null?"—":`${a.account_share}%`)}</td></tr>})}</tbody></table></div>
      :<p>No account funding is available for this fiscal year.</p>}
    <p>{c.traced} of {c.awards} {c.awards===1?"award":"awards"} with activity in FY {year} {c.traced===1?"has":"have"} funding lines that match the total stated on the award.
      {gap&&<> Over their lifetime, accounts explain {usd(c.account_obligation)} of {usd(c.award_obligation)} obligated on those awards.</>}</p></>
}

function LawTable({data,year}:{data:Laws,year:number}){
  return <><p>A reviewed fund code links reported award obligations to one enacted law. The amount is what the agency reported for the award, not the amount appropriated by a particular section. It does not show why an award was made.</p>
    {data.laws.length?<div className="scroll"><table><thead><tr><th>Law</th><th>Federal account</th><th>Fund code</th><th>Awards</th><th>Obligations reported in FY {year}</th><th>Law text</th></tr></thead>
      <tbody>{data.laws.map(l=><tr key={l.law_id+l.fund_code+l.federal_account}><td>{l.law_title}<br/><span>P.L. {l.law_id} · enacted {l.enacted_on}</span></td>
        <td>{l.account_title}<br/><span>{l.federal_account}</span></td><td>{l.fund_code} · {l.designation}</td><td>{l.awards}</td><td>{usd(l.obligation)}</td><td>{l.locator}<br/><Link url={l.text_url}/></td></tr>)}</tbody></table></div>
      :<p>No reviewed link to a law for this fiscal year.</p>}
    {data.status.length>0&&<><h3>All account funding by whether a law can be named</h3>{[...data.status].sort((a,b)=>+(b.status==="linked")-+(a.status==="linked")).map(s=>
      <div className="pair" key={s.status}><span>{held[s.status]??s.status}</span><b>{s.obligation===null?"Withheld":usd(s.obligation)}</b></div>)}</>}</>
}

function AppropriationTable({data,year}:{data:Appropriations,year:number}){
  const rest=data.accounts.filter(a=>!a.linked)
  return <><h3>Appropriations to the same accounts</h3>
    <p>These amounts were provided to the whole account for every recipient. Award records do not name a Treasury account, so none of this money is attributed to an award.</p>
    {data.appropriations.length>0&&<div className="scroll"><table><thead><tr><th>Enacted paragraph</th><th>Treasury account</th><th>Available</th><th>Amount enacted</th><th>Account resources in FY {year}</th><th>Evidence</th></tr></thead>
      <tbody>{data.appropriations.map(a=><tr key={a.law_id+a.provision_key+a.treasury_account}><td title={a.excerpt}>{a.heading}<br/><span>P.L. {a.law_id} · {[a.division,a.title,a.statute_page].filter(Boolean).join(" · ")}</span></td>
        <td>{a.account_title}<br/><span>{a.treasury_account}</span></td><td>{a.last_year===null?"Until expended":a.first_year===a.last_year?`FY ${a.first_year}`:`FY ${a.first_year}–${a.last_year}`}</td>
        <td>{usd(a.amount)}</td><td>{a.budgetary_resources===null?"—":usd(a.budgetary_resources)}</td>
        <td>Law text <Link url={a.text_url}/><br/>{a.crosswalk_locator} <Link url={a.crosswalk_url}/></td></tr>)}</tbody></table></div>}
    {data.appropriations.length>0&&<p>Account resources can include earlier balances and transfers, so they need not equal the amount enacted.</p>}
    {rest.length>0&&<p>No reviewed appropriation for {rest.map(a=>`${a.account_title} (${a.federal_account})`).join(", ")}.</p>}</>
}

const relations:Record<string,string> = {same_entity:"Same entity",subsidiary:"Subsidiary"}
const standings:[string,string][] = [["counted","Counted for this organization"],["part_year","Approved for part of the year"],["undecided","Awaiting a decision, not counted"],
  ["elsewhere","Approved for another organization"],["rejected","Reviewed and left out"]]
function verdict(r:Recipient):[string,string]{
  if(r.status==="matches")return ["","Matches the source total"]
  if(r.status==="differs")return ["doubtful","Differs from the source total"]
  if(r.status==="incomplete")return ["assumed",`Not comparable: ${r.days_covered} of ${r.days} days captured`]
  return ["assumed",r.status==="part_year"?"Not comparable: approved for part of the year":"No source total loaded"]
}
const Cite = ({o}:{o:Partial<Origin>}) => o.public_url?<><Link url={o.public_url}/><br/><span title={o.payload_sha256}>Retrieved {o.retrieved_at?.slice(0,10)}</span></>:<>—</>

/** Checks each approved recipient against the total the source states, and shows how much of its family was reviewed. */
function RecipientPanel({data,year}:{data:Recipients,year:number}){
  return <><p>Each total is compared with the one USAspending states for the same recipient and calendar year through a separate search.</p>
    {data.recipients.length?<div className="scroll"><table aria-label="Recipient totals"><thead><tr><th>Recipient</th><th>Loaded obligations</th><th>USAspending total</th><th>Difference</th><th>Result</th><th>Evidence</th></tr></thead>
      <tbody>{data.recipients.map(r=>{const [tone,text]=verdict(r),compared=r.status==="matches"||r.status==="differs"
        return <tr key={r.uei}><td>{r.name}<br/><span>{r.uei} · {r.relations.map(v=>relations[v]??v).join(", ")}</span></td><td>{usd(r.loaded)}</td><td>{r.stated===null?"—":usd(r.stated)}</td>
          <td>{compared?usd(r.difference):"—"}</td><td><span className={`match ${tone}`}>{text}</span></td><td><Cite o={r}/></td></tr>})}</tbody></table></div>
      :<p>No approved contract recipient for this year.</p>}
    {data.families.map(f=><section className="family" key={f.searched_uei}><h3>Recipients returned by the search for {f.name}, {year}</h3>
      <p>{f.members} {f.members===1?"recipient":"recipients"} · <Link url={f.public_url}/></p>
      {standings.map(([k,label])=>{const s=f.standings.find(v=>v.standing===k)
        return s&&<div className="pair" key={k}><span>{label} · {s.recipients}</span><b>{s.obligation===null?"Withheld":usd(s.obligation)}</b></div>})}
      {f.has_unidentified&&<div className="pair"><span>No identifier in the source</span><b>Withheld</b></div>}</section>)}
    <p>{data.notice}{data.families.length>1&&" The groups above can overlap, so they are never added."}</p></>
}

export function Live({meta}:{meta:Meta}){
  const [year,Y]=useState(2025),[sector,S]=useState(""),[metric,M]=useState<Key>("obligations")
  const [focus,F]=useState(""),[view,V]=useState<typeof views[number]>("Overview"),explore=view==="Influence Explorer",overview=view==="Overview"
  useEffect(()=>openCases(meta.dataset),[meta.dataset])
  const scope=sector&&`&sector=${sector}`
  const orgs=useApi<Org[]>(`/api/organizations?year=${year}${scope}`)
  const totals=useApi<Totals>(`/api/totals?year=${year}${scope}`)
  const before=useApi<Totals>(year>2023?`/api/totals?year=${year-1}${scope}`:null)
  const list=[...orgs.data??[]].sort((a,b)=>+(b[metric]??-Infinity)-+(a[metric]??-Infinity))
  const org=list.find(o=>o.org_id===focus)??list[0]
  const quarters=useApi<Quarter[]>(org&&overview?`/api/organizations/${org.org_id}/quarters`:null)
  const records=useApi<Rec[]>(org&&overview?`/api/organizations/${org.org_id}/records?measure=${metric}&year=${year}`:null)
  const coverage=useApi<Coverage[]>(org&&overview?`/api/organizations/${org.org_id}/coverage`:null)
  const recipients=useApi<Recipients>(org&&overview?`/api/organizations/${org.org_id}/recipients?year=${year}`:null)
  const funding=useApi<Funding>(org&&overview?`/api/organizations/${org.org_id}/funding?fiscal_year=${year}`:null)
  const laws=useApi<Laws>(org&&overview?`/api/organizations/${org.org_id}/laws?fiscal_year=${year}`:null)
  const enacted=useApi<Appropriations>(org&&overview?`/api/organizations/${org.org_id}/appropriations?fiscal_year=${year}`:null)
  const now=coverage.data?.find(c=>c.year===year),extent=now&&covered(now,metric)
  const label=metrics.find(m=>m[0]===metric)![1]
  const max=Math.max(1,...list.map(o=>+(o[metric]??0)))
  const error=orgs.error??totals.error??before.error??quarters.error??records.error??coverage.error??funding.error??laws.error??enacted.error??recipients.error
  return <>
    <header><div><strong><i>▥</i> Fiscal<span>IQ</span></strong><nav>
      {views.map(s=><button key={s} aria-pressed={view===s} onClick={()=>V(s)}>{s}</button>)}
    </nav><small>US FEDERAL &nbsp; / &nbsp; USD</small></div></header>
    <main>
      {meta.dataset==="synthetic"
        ?<aside><b>FICTIONAL DATABASE</b> Every name, record and amount is simulated. Served by the FiscalIQ API.</aside>
        :<aside><b>PUBLIC RECORDS</b> Only human-approved entities are included. Coverage is partial. See the exclusions below.</aside>}
      <section className="heading"><div><small>FEDERAL OVERSIGHT &nbsp; / &nbsp; CY {year}</small><h1>{overview?"Funding overview":view}</h1></div>
      <div className="filters"><label>Sector<select value={sector} onChange={e=>S(e.target.value)}><option value="">All sectors</option>{sectors.map(v=><option key={v}>{v}</option>)}</select></label>
      <label>Calendar year<select value={year} onChange={e=>Y(+e.target.value)}>{meta.years.map(v=><option key={v}>{v}</option>)}</select></label></div></section>
      {error&&<p role="alert" className="problem">Some data could not be loaded. {error}</p>}
      {orgs.data&&!list.length&&<article>No approved organizations match this selection.</article>}
      {org&&explore&&<Explorer orgs={list} org={org.org_id} year={year} onOrg={F}/>}
      {view==="Investigations"&&<Workspace orgs={list} org={org?.org_id??""} onOrg={F}/>}
      {org&&overview&&<><section className="metrics">
        {metrics.map(([k,name,sub])=>{
          const n=totals.data?.[k],p=before.data?.[k]
          return <button key={k} aria-pressed={metric===k} onClick={()=>M(k)}>
            {name}<div><strong title={n===undefined?"":usd(n)}>{n===undefined?"…":short(n)}</strong>
            {n&&p&&+p>0&&<em>{+n>=+p?"+":""}{((+n/+p-1)*100).toFixed(1)}% YoY</em>}</div><small>{sub}</small></button>})}
      </section>
      <section className="panels">
        <article><small>RANKING &nbsp; / &nbsp; {list.length} ORGANIZATIONS</small><h2>{label}</h2>
          {list.map((o,i)=><button key={o.org_id} className="rank" aria-pressed={org===o} onClick={()=>F(o.org_id)}>
            <small>{i+1}</small><b>{o.name}</b><div><div style={{width:Math.max(0,+(o[metric]??0))/max*100+"%"}}/></div><b title={usd(o[metric])}>{short(o[metric])}</b>
          </button>)}
        </article>
        <article><small>ORGANIZATION &nbsp; / &nbsp; {org.sector.toUpperCase()}</small><h2>{org.name}</h2>
          <p>{label} by quarter · 2023–25</p>
          {quarters.data&&<Trend rows={quarters.data} metric={metric} year={year}/>}
          {extent&&<p className={extent.part?"coverage part":"coverage"}><b>{extent.part?"Partial coverage":"Full coverage"}</b> {extent.text}</p>}
          {metric==="contributions"&&now&&(now.pac_reports_without_refund_data>0?<p>Refund totals are missing for {now.pac_reports_without_refund_data} reports.</p>
            :+(now.pac_refunds_reported??0)>0&&<p>The PAC also reported {usd(now.pac_refunds_reported)} in refunds of earlier contributions. Refunds are not subtracted, because reports do not say which contribution was returned.</p>)}
          {metric==="lobbying"&&org.outside_income&&<p>Outside firms separately reported {usd(org.outside_income)} in income from this client. In-house totals can already include those payments, so the two are never added.</p>}
          <button className="cta" onClick={()=>{F(org.org_id);V("Influence Explorer")}}>Explore connections →</button>
        </article>
      </section>
      <article className="records"><small>SOURCE RECORDS</small><h2>{org.name} · {label} · {year}</h2>
        {records.data&&(records.data.length?<div className="scroll"><table><thead><tr><th>Date</th><th>Record</th><th>Detail</th><th>Amount</th><th>Evidence</th></tr></thead>
          <tbody>{records.data.map(r=><tr key={r.id}><td className="date">{r.on_date}</td><td>{r.id}</td><td>{r.detail}</td><td>{usd(r.amount)}</td><td><Link url={r.public_url}/><SaveButton item={`${org.org_id}|${item[metric]}|${r.id}`} name={r.id}/></td></tr>)}</tbody></table>
          {records.data[0].total_records>records.data.length&&<p>Showing {records.data.length} of {records.data[0].total_records} records.</p>}</div>
          :<p>No records for this measure and year.</p>)}
      </article>
      <article className="records recipients"><small>CONTRACT RECIPIENTS &nbsp; / &nbsp; CY {year}</small><h2>Who received the contracts, and what was reviewed</h2>
        {recipients.data&&<RecipientPanel data={recipients.data} year={year}/>}
      </article>
      <article className="records funding"><small>PROGRAM FUNDING &nbsp; / &nbsp; FISCAL YEAR {year}</small><h2>Federal accounts behind the awards</h2>
        {funding.data&&<Accounts data={funding.data} year={year}/>}
      </article>
      <article className="records laws"><small>ENACTED LAWS &nbsp; / &nbsp; FISCAL YEAR {year}</small><h2>Laws named by agency fund codes</h2>
        {laws.data&&<LawTable data={laws.data} year={year}/>}
        {enacted.data&&enacted.data.accounts.length>0&&<AppropriationTable data={enacted.data} year={year}/>}
      </article>
      <ChainPanel org={org.org_id} year={year}/></>}
      <article className="records"><small>COVERAGE</small><h2>What is loaded and what is left out</h2>
        <div className="evidence"><section><h3>Sources</h3>{meta.sources.map(s=><div className="pair" key={s.source}><span>{s.source}</span><span>{s.records} records · {s.last_success.slice(0,10)}</span></div>)}</section>
        <section><h3>Open conditions</h3>{meta.quality.filter(q=>q.records>0).map(q=><div className="pair" key={q.id}><span>{q.label}</span><b>{q.records} {q.effect}</b></div>)}</section></div>
      </article>
      <footer>{meta.notice} Obligations are commitments, not payments.</footer>
    </main></>
}
