import demo from "./chain-demo.json"
import {useState} from "react"
import {Link,short,usd,useApi} from "./live"

type Law = {law_id:string,bill_id:string,title:string,enacted_on:string,filings:number,filings_before:number,filings_same_quarter:number,
  filings_after:number,inferred_filings:number,tagged_obligation:string|null,tagged_awards:number,appropriated_accounts:number}
type Chains = {notice:string,bills:{outcome:string,bills:number}[],laws:Law[]}
type Chain = {law:Omit<Law,"tagged_obligation"|"tagged_awards"|"appropriated_accounts">&{public_url:string},timeline:{quarter_start:string,filings:number,obligation:string|null}[],
  citations:{filing_id:string,quarter_end:string,citation:string,congress_stated:boolean,timing:string,public_url:string}[],
  funding:{period_end:string,fiscal_year:number,fiscal_period:number,federal_account:string,account_title:string,fund_code:string,locator:string,text_url:string,awards:number,obligation:string}[],
  appropriations:{federal_account:string,account_title:string,treasury_account:string,heading:string,statute_page:string,amount:string,
    award_years:number[],text_url:string,crosswalk_url:string,crosswalk_locator:string}[]}

const outcomes:[string,string][] = [["enacted","became law"],["not_enacted","not enacted under that number when loaded"],["enactment_not_confirmed","enactment not confirmed"],["not_loaded","status not loaded"]]
// Modern Intl accepts decimal strings directly, preserving cents above Number.MAX_SAFE_INTEGER.
const exactUSD = new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format as unknown as (amount:string)=>string
const timings:Record<string,string> = {before:"Before enactment",same_quarter:"Quarter of enactment",after:"After enactment"}
const plural=(n:number,word:string)=>`${n} ${word}${n===1?"":"s"}`
const assumed=(l:Pick<Law,"filings"|"inferred_filings">)=>l.inferred_filings===0?"Congress stated in every report":l.inferred_filings===l.filings?"Congress assumed in every report":`Congress assumed in ${l.inferred_filings} of ${l.filings} reports`

/** Quarter position on a calendar axis. Reports only state a quarter, so nothing is drawn more finely than that. */
const quarter=(day:string)=>+day.slice(0,4)*4+Math.floor((+day.slice(5,7)-1)/3)

function Timeline({data}:{data:Chain}){
  const money=new Map<number,number>()
  for(const q of data.timeline)if(q.obligation!==null)money.set(quarter(q.quarter_start),Number(q.obligation))
  const enacted=quarter(data.law.enacted_on),all=[enacted,...money.keys(),...data.timeline.map(q=>quarter(q.quarter_start))]
  const first=Math.floor(Math.min(...all)/4)*4,count=Math.ceil((Math.max(...all)+1)/4)*4-first
  const W=Math.max(620,110+count*34),step=(W-110)/count,x=(q:number)=>110+(q-first)*step
  const top=Math.max(0,...money.values()),bottom=Math.min(0,...money.values()),y=(v:number)=>62+(top-v)/(top-bottom||1)*84
  const right=x(enacted)>W-220,name=(q:number)=>`${Math.floor(q/4)} Q${q%4+1}`
  return <><div className="scroll"><svg className="timeline" viewBox={`0 0 ${W} 186`} style={{minWidth:W}} role="img" aria-label="Reports citing the bill and award money tagged to the law, by calendar quarter. Exact values are in the tables below.">
    <text x="0" y="37">Reports citing it</text><text x="0" y="104">Money tagged</text><text x="0" y="119">to the law</text>
    <rect className="enacted" x={x(enacted)} y="18" width={step} height="142"/><text x={right?x(enacted)+step:x(enacted)} y="12" textAnchor={right?"end":"start"}>Enacted this quarter, {data.law.enacted_on}</text>
    {Array.from({length:count/4},(_,i)=><g key={i}><line className="year" x1={x(first+i*4)} x2={x(first+i*4)} y1="18" y2="160"/><text x={x(first+i*4)+4} y="178">{(first+i*4)/4}</text></g>)}
    <line x1="110" x2={W} y1={y(0)} y2={y(0)}/>
    {data.timeline.filter(q=>q.filings>0).map(q=>{const k=quarter(q.quarter_start);return <g key={k} className="mark"><rect x={x(k)} y="18" width={step} height="32" fill="transparent"/>
      <circle cx={x(k)+step/2} cy="33" r="9"/><text className="count" x={x(k)+step/2} y="37">{q.filings}</text><title>{`${name(k)}: ${plural(q.filings,"report")}`}</title></g>})}
    {[...money].map(([k,v])=><g key={k} className="mark"><rect x={x(k)} y="58" width={step} height="96" fill="transparent"/>
      <rect className="bar" x={x(k)+step/2-10} width="20" rx="3" y={Math.min(y(v),y(0))} height={Math.max(1,Math.abs(y(v)-y(0)))}/><title>{`${name(k)}: ${usd(v)}`}</title></g>)}
  </svg></div>
    <details className="quarter-data"><summary>Quarterly totals and reporting gaps</summary>
      <p>Quarters with at least one citation or funding record. Dates reflect reporting periods. A missing link has no dollar value.</p>
      <div className="scroll"><table aria-label="Calendar quarter evidence"><thead><tr><th>Calendar quarter</th><th>Reports citing the bill</th><th>Net obligations tagged to the law</th></tr></thead>
        <tbody>{data.timeline.map(q=><tr key={q.quarter_start}><th scope="row">{name(quarter(q.quarter_start))}</th><td>{q.filings}</td>
          <td>{q.obligation===null?"No reviewed link":exactUSD(q.obligation)}</td></tr>)}</tbody></table></div>
    </details></>
}

function Detail({org,law}:{org:string,law:string}){
  const chain=useApi<Chain>(`/api/organizations/${org}/chains/${law}`),d=chain.data
  if(chain.error)return <p role="alert" className="problem">The records could not be loaded. {chain.error}</p>
  if(!d)return <p>Loading records…</p>
  return <Records d={d}/>
}

export function WorkedExample(){
  return <article className="records chains example">
    <small>FICTIONAL CASE STUDY · MERIDIAN VALE</small>
    <details><summary>Trace a cited bill to award records</summary>
      <p>This separate example covers all loaded years, independent of the filters above. The filing year suggests which Congress the filer meant. No report confirms it. The records cannot establish why an award was made.</p>
      <Records d={demo}/>
    </details>
  </article>
}

function Records({d}:{d:Chain}){
  return <section className="proof"><h3>{d.law.title} · P.L. {d.law.law_id}</h3>
    <p>{assumed(d.law)}. All loaded years. A report covers a whole quarter. Order in time does not show cause.</p>
    <Timeline data={d}/>
    <h3>1. Reports that cite the bill</h3>
    <div className="scroll"><table><thead><tr><th>Quarter ending</th><th>Report</th><th>Citation</th><th>Timing</th><th>Source</th></tr></thead><tbody>
      {d.citations.map(c=><tr key={c.filing_id}><td className="date">{c.quarter_end}</td><td>{c.filing_id}</td><td>{c.citation}{!c.congress_stated&&<><br/><span>Congress assumed from the filing year</span></>}</td><td>{timings[c.timing]}</td><td><Link url={c.public_url}/></td></tr>)}</tbody></table>
      {d.law.filings>d.citations.length&&<p>Showing {d.citations.length} of {d.law.filings} reports.</p>}</div>
    <h3>2. Enactment</h3><p>The legislative record lists bill {d.law.bill_id} becoming Public Law {d.law.law_id} on {d.law.enacted_on}. <Link url={d.law.public_url}/></p>
    <h3>3. Award money tagged to the law</h3>
    {d.funding.length?<div className="scroll"><table><thead><tr><th>Period ending</th><th>Federal account</th><th>Fund code</th><th>Awards</th><th>Obligations reported</th><th>Law text reviewed</th></tr></thead><tbody>
      {d.funding.map((f,i)=><tr key={i}><td className="date">{f.period_end}<br/><span>FY {f.fiscal_year}, period {f.fiscal_period}</span></td><td>{f.account_title}<br/><span>{f.federal_account}</span></td><td>{f.fund_code}</td><td>{f.awards}</td><td>{exactUSD(f.obligation)}</td><td>{f.locator}<br/><Link url={f.text_url}/></td></tr>)}</tbody></table></div>
      :<p>No reviewed fund code ties this organization&#8217;s awards to this law.</p>}
    {d.appropriations.length>0&&<><h3>Also: appropriations to accounts behind the awards</h3><p>These amounts went to the whole account. None is attributed to an award.</p>
      <div className="scroll"><table><thead><tr><th>Enacted paragraph</th><th>Treasury account</th><th>Award funding years</th><th>Amount enacted</th><th>Evidence</th></tr></thead><tbody>
      {d.appropriations.map(a=><tr key={a.treasury_account+a.statute_page}><td>{a.heading}<br/><span>{a.statute_page}</span></td><td>{a.account_title}<br/><span>{a.treasury_account}</span></td><td>{a.award_years.map(y=>`FY ${y}`).join(", ")}</td><td>{exactUSD(a.amount)}</td>
        <td>Law text <Link url={a.text_url}/><br/>{a.crosswalk_locator} <Link url={a.crosswalk_url}/></td></tr>)}</tbody></table></div></>}
  </section>
}

export function ChainPanel({org,year}:{org:string,year:number}){
  const chains=useApi<Chains>(`/api/organizations/${org}/chains?fiscal_year=${year}`),[picked,P]=useState("")
  const d=chains.data,open=picked.startsWith(org+"|")?picked.slice(org.length+1):"",total=d?.bills.reduce((n,b)=>n+b.bills,0)??0
  return <article className="records chains"><small>CITED BILLS TO AWARDS &nbsp; / &nbsp; FISCAL YEAR {year}</small><h2>Where cited bills and award funding meet</h2>
    {chains.error&&<p role="alert" className="problem">Some data could not be loaded. {chains.error}</p>}
    {d&&<><p>{d.notice}</p>
      <p><b>{plural(total,"bill")} cited in all loaded years.</b> {outcomes.flatMap(([k,label])=>{const n=d.bills.find(b=>b.outcome===k)?.bills;return n?[`${n} ${label}`]:[]}).join(" · ")}</p>
      {d.laws.length>0&&<div className="scroll"><table><thead><tr><th>Enacted law</th><th>Reports citing its bill</th><th>Before / same quarter / after enactment</th><th>Tagged on awards in FY {year}</th><th>Accounts with a reviewed appropriation</th><th/></tr></thead><tbody>
        {d.laws.map(l=><tr key={l.law_id}><td>{l.title}<br/><span>P.L. {l.law_id} · {l.bill_id}</span></td><td>{l.filings}<br/><span>{assumed(l)}</span></td><td>{l.filings_before} / {l.filings_same_quarter} / {l.filings_after}</td>
          <td>{l.tagged_obligation===null?"No reviewed link":<span title={usd(l.tagged_obligation)}>{short(l.tagged_obligation)} on {plural(l.tagged_awards,"award")}</span>}</td><td>{l.appropriated_accounts||"None"}</td>
          <td><button className="link" aria-expanded={open===l.law_id} onClick={()=>P(open===l.law_id?"":org+"|"+l.law_id)}>{open===l.law_id?"Hide records":"Show records"}</button></td></tr>)}</tbody></table></div>}
      {open&&d.laws.some(l=>l.law_id===open)&&<Detail org={org} law={open}/>}</>}
  </article>
}
