import {createContext,useContext,useEffect,useState,type ReactNode} from "react"
import {ChainPanel} from "./chains"
import {Explorer} from "./explorer"
import {openCases,SaveButton} from "./cases"
import {held} from "./casefile"
import {headline,label,loose,type Key,type Row} from "./figures"
import {Columns,Ledger,LedgerPending,MetricStrip,Peek,Profile,keys,type Point} from "./overview"
import {Masthead,Notice,PageHead,Part,Pending,jump,useRoute,views,type View} from "./ui"
import {Workspace} from "./workspace"

export type Meta = {dataset:"synthetic"|"production",notice:string,years:number[],
  sources:{source:string,runs:number,last_success:string,records:number}[],
  quality:{id:string,label:string,records:number,effect:string}[]}
type Totals = Record<Key,string|null>
type Org = Totals & Record<`prior_${Key}`,string|null> & {org_id:string,name:string,sector:string,outside_income:string|null}
type Quarter = Totals & {quarter_start:string}
type Coverage = {year:number,contract_days:number|null,contract_days_covered:number|null,pac_days:number|null,pac_days_covered:number|null,
  lobbying_quarters:number,pac_refunds_reported:string|null,pac_reports_without_refund_data:number}
type Account = {federal_account:string,account_title:string,agency:string|null,program_activity_code:string,program_activity_name:string|null,
  awards:number,obligation:string,account_share:string|null}
type Funding = {fiscal_year:number,accounts:Account[],coverage:{awards:number,traced:number,award_obligation:string|null,account_obligation:string|null,not_refreshed:number,held:{reason:string,awards:number}[]}}
type LawRow = {listing_refused_at:string|null,law_id:string,law_title:string,enacted_on:string,designation:string,fund_code:string,federal_account:string,account_title:string,
  awards:number,obligation:string,text_url:string,locator:string}
type Laws = {fiscal_year:number,laws:LawRow[],status:{status:string,awards:number,obligation:string}[]}
type Appropriation = {law_id:string,provision_key:string,law_title:string,enacted_on:string,heading:string,division:string|null,title:string|null,statute_page:string,
  excerpt:string,amount:string,first_year:number,last_year:number|null,treasury_account:string,federal_account:string,account_title:string,
  budgetary_resources:string|null,crosswalk_url:string,crosswalk_locator:string,text_url:string}
type Appropriations = {fiscal_year:number,appropriations:Appropriation[],accounts:{federal_account:string,account_title:string,linked:boolean}[]}
type Origin = {public_url:string,retrieved_at:string,payload_sha256:string}
type Recipient = Partial<Origin> & {uei:string,name:string,relations:string[],status:string,actions:number,loaded:string,stated:string|null,difference:string|null,days:number,days_covered:number,refresh_withheld_at:string|null}
type Refresh = Origin & {record_type:string,native_id:string,reason:string,standing:string,withheld_at:string,last_valid_at:string|null,attempts:number}
type Refreshes = {notice:string,refreshes:Refresh[]}
type Family = Origin & {searched_uei:string,name:string,has_unidentified:boolean,members:number,standings:{standing:string,recipients:number,obligation:string|null}[]}
type Recipients = {year:number,notice:string,recipients:Recipient[],families:Family[]}
type Rec = {id:string,on_date:string,amount:string,detail:string,source:string,public_url:string,total_records:number}

const definitions:Record<Key,string> = {obligations:"Signed contract actions, net",lobbying:"In-house expenses, latest amendment",contributions:"PAC-to-committee, memo entries removed"}
const item:Record<Key,string> = {obligations:"action",lobbying:"report",contributions:"contribution"}
const sectors = ["Defense","Healthcare","Technology","Energy"]
const format = (n:string|number|null,compact=false) => n===null?"No data":new Intl.NumberFormat("en-US",
  {style:"currency",currency:"USD",...(compact?{notation:"compact",maximumFractionDigits:2}:{})} as Intl.NumberFormatOptions).format(+n)
export const usd = (n:string|number|null) => format(n)
export const short = (n:string|number|null) => format(n,true)

/** Raised by "Try again", so every request that failed is made once more. */
const Attempt=createContext(0)
/** Loads one API path. A failure is shown to the reader and never replaced with demo data. */
export function useApi<T>(path:string|null){
  const attempt=useContext(Attempt),[state,set]=useState<{path:string|null,data?:T,error?:string}>({path:null}),again=state.error?attempt:0
  useEffect(()=>{
    if(!path)return
    const stop=new AbortController()
    fetch(path,{signal:stop.signal}).then(async r=>{
      if(!r.ok)throw Error(`Request failed (${r.status})`)
      set({path,data:await r.json()})
    }).catch(e=>{if(!stop.signal.aborted)set({path,error:e instanceof TypeError?"The API could not be reached":String(e.message)})})
    return ()=>stop.abort()
  },[path,again])
  return state.path===path?state:{path}
}
/** Coverage of every listed organization, so a partial total is marked where it is ranked and not only in the profile. */
function useCoverages(ids:string[],years:number[],sector:string){
  const attempt=useContext(Attempt)
  const path="/api/coverage"+(sector?"?sector="+encodeURIComponent(sector):"")
  const batch=useApi<(Coverage & {org_id:string})[]>(path+(sector?"&":"?")+"attempt="+attempt)
  const all:Record<string,Coverage[]>=Object.create(null)
  for(const row of batch.data??[])(all[row.org_id]??=[]).push(row)
  // Never treat a missing or duplicated organization-year as fully captured.
  const ready=!!batch.data&&ids.every(id=>years.every(y=>all[id]?.filter(c=>c.year===y).length===1))
  const error=batch.error??(batch.data&&!ready?"Coverage is missing or duplicated. Comparisons are withheld":"")
  return {all,ready,error}
}
export const Link = ({url}:{url:string}) => url.startsWith("https://example.invalid/")
  ?<span title={url}>Simulated source</span>:<a href={url} target="_blank" rel="noreferrer">Source</a>

/** States how much of the year was captured for one measure, so a partial total is never read as complete. */
function covered(c:Coverage,metric:Key){
  if(metric==="lobbying")return {part:c.lobbying_quarters<4,text:`${c.lobbying_quarters} of 4 quarters have a usable report.`}
  const [days,seen,what]=metric==="obligations"?[c.contract_days,c.contract_days_covered,"Complete award listings"]:[c.pac_days,c.pac_days_covered,"Reconciled PAC reports"]
  return days?{part:(seen??0)<days,text:`${what} cover ${seen??0} of ${days} days.`}:{part:true,text:"No approved identifier for this measure."}
}

const untraced:Record<string,string> = {not_loaded:"no account funding loaded",disputed:"the source gave conflicting records",coded_only:"the stated total leaves out older rows without a fund code; separate totals confirm both parts, but the award stays out",
  award_unreconciled:"lines do not match the stated total",control_differs:"lines differ from the source's own account totals",control_missing:"required source pages or independent account totals are unavailable",other_year:"funding reported in other fiscal years only"}

function Accounts({data,year}:{data:Funding,year:number}){
  const c=data.coverage,gap=c.award_obligation!==null&&c.account_obligation!==null&&+c.award_obligation!==+c.account_obligation
  return <><p>Agencies report which federal account funded each award. The source does not say which contract action the money funded.</p>
    {data.accounts.length?<div className="scroll"><table><thead><tr><th>Federal account</th><th>Program activity</th><th>Awards</th><th className="num">Obligations reported in FY {year}</th><th className="num">Share of account</th></tr></thead>
      <tbody>{data.accounts.map((a,i)=>{const first=data.accounts[i-1]?.federal_account!==a.federal_account
        return <tr key={a.federal_account+a.program_activity_code+a.program_activity_name}><td>{first&&<>{a.account_title}<br/><span>{a.federal_account}{a.agency&&`, ${a.agency}`}</span></>}</td>
          <td>{a.program_activity_name??"Not stated"}</td><td>{a.awards}</td><td className="sum">{usd(a.obligation)}</td><td className="sum">{first&&(a.account_share===null?"—":`${a.account_share}%`)}</td></tr>})}</tbody></table></div>
      :<p>No account funding is available for this fiscal year.</p>}
    <p>{c.traced} of {c.awards} {c.awards===1?"award":"awards"} with activity in FY {year} {c.traced===1?"has":"have"} funding lines that match the total stated on the award.
      {gap&&<> Over their lifetime, accounts explain {usd(c.account_obligation)} of {usd(c.award_obligation)} obligated on those awards.</>}</p>
    {c.not_refreshed>0&&<p className="not-refreshed">{c.not_refreshed} {c.not_refreshed===1?"award is":"awards are"} shown from an earlier reading, because the newest one failed a completeness check.</p>}
    {c.held.length>0&&<div className="held-awards"><p>Not counted here:</p><ul>{c.held.map(h=><li key={h.reason}>{h.awards} {h.awards===1?"award":"awards"}: {untraced[h.reason]??h.reason}.</li>)}</ul></div>}</>
}

/** Marks a law link whose account list could not be refreshed. */
export const Stale=({at}:{at:string|null|undefined})=>at?<><br/><span className="not-refreshed link-only">Link from an earlier account list. The one of {at.slice(0,10)} was refused, so this link may be out of date.</span></>:null

function LawTable({data,year}:{data:Laws,year:number}){
  return <><p>A reviewed fund code links reported award obligations to one enacted law. The amount is what the agency reported for the award, not the amount appropriated by a particular section. It does not show why an award was made.</p>
    {data.laws.length?<div className="scroll"><table><thead><tr><th>Law</th><th>Federal account</th><th>Fund code</th><th>Awards</th><th className="num">Obligations reported in FY {year}</th><th>Law text</th></tr></thead>
      <tbody>{data.laws.map(l=><tr key={l.law_id+l.fund_code+l.federal_account}><td>{l.law_title}<br/><span>P.L. {l.law_id}, enacted {l.enacted_on}</span></td>
        <td>{l.account_title}<br/><span>{l.federal_account}</span></td><td>{l.fund_code}, {l.designation}<Stale at={l.listing_refused_at}/></td><td>{l.awards}</td><td className="sum">{usd(l.obligation)}</td><td>{l.locator}<br/><Link url={l.text_url}/></td></tr>)}</tbody></table></div>
      :<p>No reviewed link to a law for this fiscal year.</p>}
    {data.status.length>0&&<><h3>All account funding by whether a law can be named</h3>{[...data.status].sort((a,b)=>+(b.status==="linked")-+(a.status==="linked")).map(s=>
      <div className="pair" key={s.status}><span>{held[s.status]??s.status}</span><b>{s.obligation===null?"Withheld":usd(s.obligation)}</b></div>)}</>}</>
}

function AppropriationTable({data,year}:{data:Appropriations,year:number}){
  const rest=data.accounts.filter(a=>!a.linked)
  return <><h3>Appropriations to the same accounts</h3>
    <p>These amounts were provided to the whole account for every recipient. Award records do not name a Treasury account, so none of this money is attributed to an award.</p>
    {data.appropriations.length>0&&<div className="scroll"><table><thead><tr><th>Enacted paragraph</th><th>Treasury account</th><th>Available</th><th className="num">Amount enacted</th><th className="num">Account resources in FY {year}</th><th>Evidence</th></tr></thead>
      <tbody>{data.appropriations.map(a=><tr key={a.law_id+a.provision_key+a.treasury_account}><td title={a.excerpt}>{a.heading}<br/><span>P.L. {a.law_id}, {[a.division,a.title,a.statute_page].filter(Boolean).join(", ")}</span></td>
        <td>{a.account_title}<br/><span>{a.treasury_account}</span></td><td>{a.last_year===null?"Until expended":a.first_year===a.last_year?`FY ${a.first_year}`:`FY ${a.first_year}–${a.last_year}`}</td>
        <td className="sum">{usd(a.amount)}</td><td className="sum">{a.budgetary_resources===null?"—":usd(a.budgetary_resources)}</td>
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
const Cite = ({o}:{o:Partial<Origin>}) => o.public_url?<><Link url={o.public_url}/> <span title={o.payload_sha256}>Retrieved {o.retrieved_at?.slice(0,10)}</span></>:<>—</>

/** Checks each approved recipient against the total the source states, and shows how much of its family was reviewed. */
function RecipientPanel({data,year}:{data:Recipients,year:number}){
  return <><p>Each total is compared with the one USAspending states for the same recipient and calendar year through a separate search.</p>
    {data.recipients.length?<div className="scroll"><table aria-label="Recipient totals"><thead><tr><th>Recipient</th><th className="num">Loaded obligations</th><th className="num">USAspending total</th><th className="num">Difference</th><th>Result</th><th>Evidence</th></tr></thead>
      <tbody>{data.recipients.map(r=>{const [tone,text]=verdict(r),compared=r.status==="matches"||r.status==="differs"
        return <tr key={r.uei}><td>{r.name}<br/><span>{r.uei}, {r.relations.map(v=>relations[v]??v).join(", ")}</span></td><td className="sum">{usd(r.loaded)}</td><td className="sum">{r.stated===null?"—":usd(r.stated)}</td>
          <td className="sum">{compared?usd(r.difference):"—"}</td><td><span className={`match ${tone}`}>{text}</span></td><td><Cite o={r}/>{r.refresh_withheld_at&&<><br/><span className="not-refreshed">Earlier reading. The one of {r.refresh_withheld_at.slice(0,10)} was refused.</span></>}</td></tr>})}</tbody></table></div>
      :<p>No approved contract recipient for this year.</p>}
    {data.families.map(f=><section className="family" key={f.searched_uei}><h3>Recipients returned by the search for {f.name}, {year}</h3>
      <p>{f.members} {f.members===1?"recipient":"recipients"} · <Link url={f.public_url}/></p>
      {standings.map(([k,label])=>{const s=f.standings.find(v=>v.standing===k)
        return s&&<div className="pair" key={k}><span>{label} · {s.recipients}</span><b>{s.obligation===null?"Withheld":usd(s.obligation)}</b></div>})}
      {f.has_unidentified&&<div className="pair"><span>No identifier in the source</span><b>Withheld</b></div>}</section>)}
    <p>{data.notice}{data.families.length>1&&" The groups above can overlap, so they are never added."}</p></>
}

const refreshed:Record<string,string> = {award_window:"Contract actions",award_funding:"Award funding",recipient_profile:"Recipient profile",recipient_family:"Yearly recipient total",fund_code_listing:"Accounts under a fund code"}
const refused:Record<string,string> = {search_rows_not_separable:"Too many equal amounts to read without loss",search_count_differs:"Rows read differ from the source's own count",award_history_not_separable:"Too many actions on one date to read without loss",
  search_and_history_disagree:"Search and award history list different actions",family_rows_not_separable:"Too many equal amounts to read without loss",family_total_differs:"Recipients do not add up to the stated total",
  listing_total_differs:"Accounts do not add up to the stated total",funding_rows_not_separable:"Too many equal amounts to read without loss",award_control_unclear:"The source's own totals contradict each other",
  no_account_data:"The source gave no account data",organization_status_unresolved:"Not shown to be an organization",recipient_not_listed:"The source no longer lists this recipient"}

/** Records whose newest reading was refused. They must not pass for current ones. */
function RefreshTable({data}:{data:Refreshes}){
  return <section className="refreshes"><h3>Refreshes that were not accepted</h3>
    {data.refreshes.length?<><p>{data.notice}</p><div className="scroll"><table aria-label="Refreshes not accepted"><thead><tr><th>Record</th><th>Reason</th><th>Refused</th><th>Shown instead</th><th>Evidence</th></tr></thead>
      <tbody>{data.refreshes.map(r=><tr key={r.record_type+r.native_id}><td>{refreshed[r.record_type]??r.record_type}<br/><span>{r.native_id}</span></td><td>{refused[r.reason]??r.reason}</td>
        <td className="date">{r.withheld_at.slice(0,10)}{r.attempts>1&&<><br/><span>{r.attempts} attempts</span></>}</td><td>{r.last_valid_at?`Reading of ${r.last_valid_at.slice(0,10)}`:"Nothing"}</td><td><Link url={r.public_url}/></td></tr>)}</tbody></table></div></>
      :<p>None for this organization.</p>}</section>
}

const parts:[string,string][] = [["records","Source records"],["recipients","Contract recipients"],["funding","Federal accounts"],["laws","Enacted laws"],["chains","Cited bills"],["coverage","Data coverage"]]

export function Live({meta}:{meta:Meta}){
  const [attempt,again]=useState(0)
  return <Attempt.Provider value={attempt}><Pages meta={meta} retry={()=>again(n=>n+1)}/></Attempt.Provider>
}
function Pages({meta,retry}:{meta:Meta,retry:()=>void}){
  const [{view,year,sector,metric,org:focus},go]=useRoute({view:"Overview",year:Math.max(...meta.years),sector:"",metric:"obligations",org:""},meta.years,sectors,views)
  const explore=view==="Influence Explorer",overview=view==="Overview",first=year===Math.min(...meta.years),fictional=meta.dataset==="synthetic"
  useEffect(()=>openCases(meta.dataset),[meta.dataset])
  const scope=sector&&`&sector=${sector}`
  const orgs=useApi<Org[]>(`/api/organizations?year=${year}${scope}`)
  const totals=useApi<Totals>(`/api/totals?year=${year}${scope}`)
  const before=useApi<Totals>(first?null:`/api/totals?year=${year-1}${scope}`)
  const list=[...orgs.data??[]].sort((a,b)=>+(b[metric]??-Infinity)-+(a[metric]??-Infinity))
  const org=list.find(o=>o.org_id===focus)??list[0]
  const covers=useCoverages(list.map(o=>o.org_id),meta.years,sector)
  const quarters=useApi<Quarter[]>(org&&overview?`/api/organizations/${org.org_id}/quarters`:null)
  const records=useApi<Rec[]>(org&&overview?`/api/organizations/${org.org_id}/records?measure=${metric}&year=${year}`:null)
  const recipients=useApi<Recipients>(org&&overview?`/api/organizations/${org.org_id}/recipients?year=${year}`:null)
  const funding=useApi<Funding>(org&&overview?`/api/organizations/${org.org_id}/funding?fiscal_year=${year}`:null)
  const laws=useApi<Laws>(org&&overview?`/api/organizations/${org.org_id}/laws?fiscal_year=${year}`:null)
  const enacted=useApi<Appropriations>(org&&overview?`/api/organizations/${org.org_id}/appropriations?fiscal_year=${year}`:null)
  const refreshes=useApi<Refreshes>(org&&overview?`/api/organizations/${org.org_id}/refreshes`:null)
  const now=org&&covers.all[org.org_id]?.find(c=>c.year===year),extent=now&&covered(now,metric)
  const gaps=(id:string,y:number)=>Object.fromEntries(keys.flatMap(k=>{const c=covers.all[id]?.find(c=>c.year===y),e=c&&covered(c,k);return e?.part?[[k,e.text]]:[]}))
  const rows:Row[]=list.map(o=>({id:o.org_id,name:o.name,sector:o.sector,now:{obligations:o.obligations,lobbying:o.lobbying,contributions:o.contributions},
    before:{obligations:o.prior_obligations,lobbying:o.prior_lobbying,contributions:o.prior_contributions},partial:gaps(o.org_id,year),partialBefore:first?{}:gaps(o.org_id,year-1)}))
  const row=rows.find(r=>r.id===org?.org_id),total=totals.data?.[metric]??null
  const error=orgs.error??totals.error??before.error??(covers.error||undefined)??quarters.error??records.error??funding.error??laws.error??enacted.error??recipients.error??refreshes.error
  const ready=orgs.data&&(totals.data||totals.error)&&covers.ready
  const points:Point[]=(quarters.data??[]).map((q,i)=>{const y=Number(q.quarter_start.slice(0,4)),n=i%4+1,c=org&&covers.all[org.org_id]?.find(c=>c.year===y)
    return {key:q.quarter_start,short:`Q${n}`,name:`${y} Q${n}`,group:n===1?String(y):undefined,value:q[metric],now:y===year,partial:!!c&&covered(c,metric).part}})
  const place=sector||"all sectors"
  return <>
    <Masthead view={view} open={views} onView={v=>go({view:v as View})} kind={fictional?"fictional":"public"}/>
    <main>
      {fictional?<Notice kind="fictional" title="Fictional database">Every name, record and amount is simulated. Served by the FiscalIQ API.</Notice>
        :<Notice kind="public" title="Public records">Only human-approved entities are included. Coverage is partial. See the exclusions below.</Notice>}
      <PageHead title={overview?`${label[metric]}, ${year}`:view} year={year} years={meta.years} noYear={view==="Investigations"} sector={sector} sectors={sectors} onYear={y=>go({year:y})} onSector={s=>go({sector:s})}
        lead={overview?ready&&rows.length?headline(rows,metric,total):orgs.error?"Figures are unavailable.":`US federal records, ${place}.`
          :explore?"Follow one organization through its contracts, lobbying and PAC giving. Each trail shows where the evidence stops."
          :"Collect records, compare them and make a report that shows where every fact came from."}/>
      {error&&<div role="alert" className="problem"><p>Some data could not be loaded. {error}. Nothing is estimated in its place.</p><button onClick={retry}>Try again</button></div>}
      {orgs.data&&!list.length&&<p className="empty">No approved organizations match this selection. Choose another sector or year.</p>}
      {org&&explore&&<Explorer orgs={list} org={org.org_id} year={year} onOrg={id=>go({org:id})}/>}
      {view==="Investigations"&&<Workspace orgs={list} org={org?.org_id??""} onOrg={id=>go({org:id})}/>}
      {overview&&(orgs.data?list.length>0:!orgs.error)&&<MetricStrip totals={totals.data} before={before.data} metric={metric} year={year} first={first} definitions={definitions} coverageFailed={!!covers.error}
        partial={Object.fromEntries(keys.map(k=>[k,rows.filter(r=>r.partial[k]).length])) as Record<Key,number>}
        loose={orgs.data&&covers.ready?Object.fromEntries(keys.map(k=>[k,loose(rows,k)])) as Record<Key,number>:null} onPick={k=>go({metric:k})}/>}
      {overview&&!orgs.error&&!covers.error&&!ready&&<LedgerPending rows={8}/>}
      {overview&&ready&&row&&org&&<><div className="desk">
        <div><Ledger rows={rows} metric={metric} total={total} year={year} first={first} picked={row.id} onPick={id=>go({org:id})}/><Peek row={row} metric={metric}/></div>
        <Profile row={row} rows={rows} metric={metric} total={total} year={year} first={first}>
          <div className="profile-chart">{quarters.data?<Columns points={points} title="By quarter" dense/>:!quarters.error&&<Pending>Loading quarters</Pending>}</div>
          {extent&&<p className={extent.part?"coverage incomplete":"coverage"}><b>{extent.part?"Partial coverage":"Full coverage"}</b> {extent.text}</p>}
          {metric==="contributions"&&now&&(now.pac_reports_without_refund_data>0?<p>Refund totals are missing for {now.pac_reports_without_refund_data} reports.</p>
            :+(now.pac_refunds_reported??0)>0&&<p>The PAC also reported {usd(now.pac_refunds_reported)} in refunds of earlier contributions. Refunds are not subtracted, because reports do not say which contribution was returned.</p>)}
          {metric==="lobbying"&&org.outside_income&&<p>Outside firms separately reported {usd(org.outside_income)} in income from this client. In-house totals can already include those payments, so the two are never added.</p>}
          <button className="cta" onClick={()=>go({org:org.org_id,view:"Influence Explorer"})}>Trace its connections</button>
          <button className="link" onClick={()=>jump("records")}>{records.data?`Read the ${records.data[0]?.total_records??0} source records`:"Read the source records"}</button>
        </Profile></div>
      <div className="dossier"><nav className="contents" aria-label="Evidence sections"><p>Evidence for <b>{org.name}</b></p><ul>{parts.map(([id,title])=><li key={id}><button onClick={()=>jump(id)}>{title}</button></li>)}</ul></nav>
      <div className="dossier-body">
      <Part id="records" className="records" title="Source records" scope={`${label[metric]}, calendar year ${year}`}>
        {records.data?records.data.length?<><div className="scroll"><table><thead><tr><th>Date</th><th>Record</th><th>Detail</th><th className="num">Amount</th><th>Evidence</th></tr></thead>
          <tbody>{records.data.map(r=><tr key={r.id}><td className="date">{r.on_date}</td><td className="id">{r.id}</td><td>{r.detail}</td><td className="sum">{usd(r.amount)}</td><td className="acts"><Link url={r.public_url}/><SaveButton item={`${org.org_id}|${item[metric]}|${r.id}`} name={r.id}/></td></tr>)}</tbody></table></div>
          {records.data[0].total_records>records.data.length&&<p>Showing {records.data.length} of {records.data[0].total_records} records.</p>}</>
          :<p className="empty">No records for this measure and year.</p>:<Wait e={records.error}/>}
      </Part>
      <Part id="recipients" className="records recipients" title="Who received the contracts, and what was reviewed" scope={`Calendar year ${year}`}>
        {recipients.data?<RecipientPanel data={recipients.data} year={year}/>:<Wait e={recipients.error}/>}
      </Part>
      <Part id="funding" className="records funding" title="Federal accounts behind the awards" scope={`Fiscal year ${year}, October ${year-1} to September ${year}`}>
        {funding.data?<Accounts data={funding.data} year={year}/>:<Wait e={funding.error}/>}
      </Part>
      <Part id="laws" className="records laws" title="Laws named by agency fund codes" scope={`Fiscal year ${year}, October ${year-1} to September ${year}`}>
        {laws.data?<LawTable data={laws.data} year={year}/>:<Wait e={laws.error}/>}
        {enacted.data&&enacted.data.accounts.length>0&&<AppropriationTable data={enacted.data} year={year}/>}
      </Part>
      <ChainPanel org={org.org_id} year={year}/>
      <CoveragePart meta={meta}>{refreshes.data?<RefreshTable data={refreshes.data}/>:<Wait e={refreshes.error}/>}</CoveragePart></div></div></>}
      {!overview&&<details className="section coverage-more"><summary>What is loaded and what is left out</summary><CoverageLists meta={meta}/></details>}
      <footer><p>{meta.notice} Obligations are commitments, not payments.</p></footer>
    </main></>
}
const Wait=({e}:{e?:string})=>e?<p className="empty">Not loaded.</p>:<Pending/>
function CoveragePart({meta,children}:{meta:Meta,children:ReactNode}){
  return <Part id="coverage" className="records" title="What is loaded and what is left out" scope="All loaded years">
    {children}<CoverageLists meta={meta}/></Part>
}
function CoverageLists({meta}:{meta:Meta}){
  return <div className="two"><section><h3>Sources</h3><dl className="facts">{meta.sources.map(s=><div key={s.source}><dt>{s.source}</dt><dd>{s.records} records, {s.last_success.slice(0,10)}</dd></div>)}</dl></section>
      <section><h3>Open conditions</h3><dl className="facts">{meta.quality.filter(q=>q.records>0).map(q=><div key={q.id}><dt>{q.label}</dt><dd>{q.records} {q.effect}</dd></div>)}</dl></section></div>
}
