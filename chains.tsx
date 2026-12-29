import demo from "./chain-demo.json"
import {useState} from "react"
import {Link,held,short,usd,useApi} from "./live"

type Law = {law_id:string,bill_id:string,title:string,enacted_on:string,filings:number,filings_before:number,filings_same_quarter:number,
  filings_after:number,inferred_filings:number,ambiguous_filings:number,tagged_obligation:string|null,tagged_awards:number,appropriated_accounts:number}
type Related = {bill_id:string,bill_title:string|null,filings:number,inferred_filings:number,related_bill_id:string,law_id:string,law_title:string,enacted_on:string,
  text_in_law:boolean,relationships:string[],public_url:string}
type Chains = {notice:string,bills:{outcome:string,bills:number}[],laws:Law[],related:Related[]}
type Basis = "all"|"stated"
type Sum = {lines:number,source_rows:number|null,awards:number,obligation:string|null,increases:string|null,decreases:string|null}
type Line = {position:number,award_id:string,federal_account:string,account_title:string,program_activity_name:string|null,fund_code:string,fiscal_year:number,fiscal_period:number,
  standing:string,obligation:string,source_rows:number|null,source_reductions:string|null,running:string,locator:string|null,text_url:string|null,public_url:string}
type Lines = {quarter_start:string,version:string,show:string,offset:number,limit:number,total:Sum,counted:Sum,held:(Sum&{standing:string})[],lines:Line[]}
/** Where the lines behind one quarter come from: the API, or the pages stored with the offline example. */
type Origin = {path:string}|{stored:Record<string,Record<string,Lines>>}
type Chain = {law:Omit<Law,"tagged_obligation"|"tagged_awards"|"appropriated_accounts">&{public_url:string},timeline:{quarter_start:string,filings:number,obligation:string|null,held_lines:number}[],
  citations:{filing_id:string,quarter_end:string,citation:string,congress_stated:boolean,timing:string,doubts:string[]|null,public_url:string}[],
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

// Check each page independently of server running totals. Keep only page-opening balances.
const cents=(amount:string)=>{
  if(!/^-?\d+\.\d{2}$/.test(amount))throw Error("Expected exact cents")
  return BigInt(amount.replace(".",""))
}
const firstPage={offset:0,version:"",balances:[0n]}
function checkPage(d:Lines,at:typeof firstPage,quarter:string,show:string,expected:string|null){
  if(d.quarter_start!==quarter||d.show!==show||d.offset!==at.offset||d.limit!==PAGE||
     (at.version&&at.version!==d.version)||d.counted.obligation!==expected||
     !d.lines.length||d.lines.length!==Math.min(PAGE,d.total.lines-d.offset))return null
  let balance=at.balances.at(-1)!
  try{
    for(const [i,line] of d.lines.entries()){
      balance+=cents(line.obligation)
      if(line.position!==d.offset+i+1||balance!==cents(line.running))return null
    }
    if(d.total.obligation===null||(show==="counted"&&d.total.obligation!==expected))return null
    if(d.offset+d.lines.length===d.total.lines&&balance!==cents(d.total.obligation))return null
    if(d.total.source_rows!==null&&(d.total.increases===null||d.total.decreases===null||
       cents(d.total.increases)+cents(d.total.decreases)!==cents(d.total.obligation)))return null
  }catch{return null}
  return balance
}
const PAGE=25
type Asked = {origin:Origin,quarter:string,name:string,expected:string|null}
function QuarterLines(asked:Asked){
  const [attempt,T]=useState(0)
  return <LinePage key={attempt} {...asked} restart={()=>T(attempt+1)}/>
}
/** One page of the lines behind a quarter. The API adds them up; the last running total must equal the quarter. */
function LinePage({origin,quarter,name,expected,restart}:Asked&{restart:()=>void}){
  const [show,S]=useState(expected===null?"held":"counted"),[at,A]=useState(firstPage)
  const live="path" in origin
  const reply=useApi<Lines>(live?`${origin.path}/lines?quarter=${quarter}&show=${show}&limit=${PAGE}&offset=${at.offset}${at.version&&`&version=${at.version}`}`:null)
  const d=live?reply.data:origin.stored[quarter]?.[show]
  if(live&&reply.error)return <p role="alert" className="problem">{reply.error.includes("409")?"These lines changed while you were reading. ":`The lines could not be loaded. ${reply.error} `}
    <button className="link" onClick={restart}>Start again</button></p>
  if(!d)return <p>Loading lines…</p>
  const balance=checkPage(d,at,quarter,show,expected)
  if(balance===null)return <p role="alert" className="problem">These funding lines do not reconcile. Reload the case to review the latest records.</p>
  const end=d.offset+d.lines.length,last=end===d.total.lines
  const turn=(offset:number)=>A({offset,version:d.version,balances:offset>at.offset?[...at.balances,balance]:at.balances.slice(0,-1)})
  return <div className="lines"><h4>{name}: {show==="counted"?"award funding lines in the total":"lines left out of the total"}</h4>
    {d.counted.lines>0&&d.held.length>0&&<div className="switch">{([["counted","In the total",d.counted.lines],["held","Left out",d.held.reduce((n,h)=>n+h.lines,0)]] as const).map(([k,label,n])=>
      <button key={k} aria-pressed={show===k} onClick={()=>{S(k);A({...firstPage,version:d.version})}}>{label} ({n})</button>)}</div>}
    {show==="held"&&d.held.map(h=><div className="pair" key={h.standing}><span>{held[h.standing]??h.standing}</span><b>{plural(h.lines,"line")} · {exactUSD(h.obligation!)}</b></div>)}
    <div className="scroll"><table aria-label={`${name} funding lines`}><thead><tr><th>#</th><th>Award</th><th>Federal account</th><th>Reported in</th><th>{show==="held"?"Why it is left out":"Law text reviewed"}</th><th>Obligation</th><th>Running total</th></tr></thead><tbody>
      {d.lines.map(l=><tr key={l.position}><td>{l.position}</td><td className="id">{l.award_id}<br/><Link url={l.public_url}/></td><td>{l.account_title}<br/><span>{l.federal_account} · code {l.fund_code}</span></td>
        <td>FY {l.fiscal_year}, period {l.fiscal_period}<br/><span>{l.program_activity_name??"No program activity stated"}</span></td>
        <td>{show==="held"?held[l.standing]??l.standing:<>{l.locator} {l.text_url&&<Link url={l.text_url}/>}</>}</td><td className="sum">{exactUSD(l.obligation)}{l.source_rows!==null&&l.source_rows>1&&<><br/><span>Net of {l.source_rows} rows, {exactUSD(l.source_reductions!)} reduced</span></>}</td><td className="sum">{exactUSD(l.running)}</td></tr>)}</tbody></table></div>
    {d.total.obligation!==null&&<p>Lines {d.offset+1} to {end} of {d.total.lines}, on {plural(d.total.awards,"award")}. {d.total.source_rows===null||d.total.increases===null||d.total.decreases===null
        ?"Gross increases and reductions unavailable for this capture."
        :<>Increases {exactUSD(d.total.increases)}, reductions {exactUSD(d.total.decreases)}.</>} Net {exactUSD(d.total.obligation)}.{" "}
      {last?<b>{show==="counted"?"The running total matches the quarter.":"All left-out lines are listed."}</b>:"Continue to the last page to reach the net amount."}</p>}
    {d.total.lines>d.limit&&<div className="switch"><button disabled={d.offset===0} onClick={()=>turn(Math.max(0,d.offset-d.limit))}>Previous</button><button disabled={last} onClick={()=>turn(d.offset+d.limit)}>Next</button></div>}
    <p>Award links open the award overview. Individual source pages are not available here. The source gives lines no identifier. Rows that differ only in amount are added into one line.{d.total.source_rows===null&&" An older capture did not record how many."}{show==="held"&&" A code that names several laws appears under each of them, so never add left-out amounts across laws."}</p>
  </div>
}

function Timeline({data,origin}:{data:Chain,origin:Origin}){
  const [open,O]=useState("")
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
      <p>Quarters with at least one citation or funding record. Dates reflect reporting periods. A missing link has no dollar value. Select an amount to see every award line behind it.</p>
      <div className="scroll"><table aria-label="Calendar quarter evidence"><thead><tr><th>Calendar quarter</th><th>Reports citing the bill</th><th>Net obligations tagged to the law</th><th>Lines left out</th></tr></thead>
        <tbody>{data.timeline.map(q=>{const label=name(quarter(q.quarter_start)),toggle=(text:string)=><button className="link" aria-expanded={open===q.quarter_start} aria-label={`${text}, ${label}, show lines`} onClick={()=>O(open===q.quarter_start?"":q.quarter_start)}>{text}</button>
          return <tr key={q.quarter_start}><th scope="row">{label}</th><td>{q.filings}</td>
            <td>{q.obligation===null?"No reviewed link":toggle(exactUSD(q.obligation))}</td><td>{q.held_lines===0?"None":q.obligation===null?toggle(plural(q.held_lines,"line")):plural(q.held_lines,"line")}</td></tr>})}</tbody></table></div>
      {data.timeline.filter(q=>q.quarter_start===open).map(q=><QuarterLines key={open} origin={origin} quarter={open} name={name(quarter(open))} expected={q.obligation}/>)}
    </details></>
}

function Detail({org,law,basis}:{org:string,law:string,basis:Basis}){
  const path=`/api/organizations/${org}/chains/${law}`,chain=useApi<Chain>(`${path}?citations=${basis}`),d=chain.data
  if(chain.error)return <p role="alert" className="problem">The records could not be loaded. {chain.error}</p>
  if(!d)return <p>Loading records…</p>
  return <Records d={d} origin={{path}}/>
}

export function WorkedExample(){
  return <article className="records chains example">
    <small>FICTIONAL CASE STUDY · MERIDIAN VALE</small>
    <details><summary>Trace a cited bill to award records</summary>
      <div className="case-facts">
        <div><small>Citing reports</small><b>{demo.law.filings}</b>Congress inferred in all four</div>
        <div><small>Quarters with tagged funds</small><b>{demo.timeline.filter(q=>q.obligation!==null).length}</b>Includes signed changes</div>
        <div><small>Excluded lines</small><b>{demo.timeline.reduce((n,q)=>n+q.held_lines,0)}</b>Inspect the reason below</div>
      </div>
      <p>Separate example covering all loaded years. Open quarterly totals and select an amount to check the award lines. The records cannot establish why an award was made.</p>
      <Records d={demo as Chain} origin={{stored:demo.lines as unknown as Record<string,Record<string,Lines>>}}/>
    </details>
  </article>
}

function Records({d,origin}:{d:Chain,origin:Origin}){
  return <section className="proof"><h3>{d.law.title} · P.L. {d.law.law_id}</h3>
    <p>{assumed(d.law)}. All loaded years. A report covers a whole quarter. Order in time does not show cause.</p>
    {d.law.ambiguous_filings>0&&<p className="problem">In {plural(d.law.ambiguous_filings,"report")}, the bill number also fits another Congress or the assumed bill did not exist yet. Treat this link as doubtful.</p>}
    <Timeline data={d} origin={origin}/>
    <h3>1. Reports that cite the bill</h3>
    <div className="scroll"><table><thead><tr><th>Quarter ending</th><th>Report</th><th>Citation</th><th>Timing</th><th>Source</th></tr></thead><tbody>
      {d.citations.map(c=><tr key={c.filing_id}><td className="date">{c.quarter_end}</td><td>{c.filing_id}</td><td>{c.citation}{!c.congress_stated&&<><br/><span>Congress assumed from the filing year</span>{c.doubts?.map(b=><span key={b}><br/>{b==="introduced_after_the_quarter"?"The assumed bill was introduced after this quarter":`Could also mean ${b}`}</span>)}</>}</td><td>{timings[c.timing]}</td><td><Link url={c.public_url}/></td></tr>)}</tbody></table>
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
  const [basis,B]=useState<Basis>("stated"),chains=useApi<Chains>(`/api/organizations/${org}/chains?fiscal_year=${year}&citations=${basis}`),[picked,P]=useState("")
  const d=chains.data,open=picked.startsWith(org+"|")?picked.slice(org.length+1):"",total=d?.bills.reduce((n,b)=>n+b.bills,0)??0
  return <article className="records chains"><small>CITED BILLS TO AWARDS &nbsp; / &nbsp; FISCAL YEAR {year}</small><h2>Where cited bills and award funding meet</h2>
    <label>Bill citations<select value={basis} onChange={e=>B(e.target.value as Basis)}><option value="all">All, including an assumed Congress</option><option value="stated">Only where the report states the Congress</option></select></label>
    {chains.error&&<p role="alert" className="problem">Some data could not be loaded. {chains.error}</p>}
    {d&&<><p>{d.notice}</p>
      <p><b>{plural(total,"bill")} cited in all loaded years{basis==="stated"&&" with the Congress stated"}.</b> {outcomes.flatMap(([k,label])=>{const n=d.bills.find(b=>b.outcome===k)?.bills;return n?[`${n} ${label}`]:[]}).join(" · ")}</p>
      {d.laws.length>0&&<div className="scroll"><table><thead><tr><th>Enacted law</th><th>Reports citing its bill</th><th>Before / same quarter / after enactment</th><th>Tagged on awards in FY {year}</th><th>Accounts with a reviewed appropriation</th><th/></tr></thead><tbody>
        {d.laws.map(l=><tr key={l.law_id}><td>{l.title}<br/><span>P.L. {l.law_id} · {l.bill_id}</span></td><td>{l.filings}<br/><span>{assumed(l)}{l.ambiguous_filings>0&&`, doubtful in ${l.ambiguous_filings}`}</span></td><td>{l.filings_before} / {l.filings_same_quarter} / {l.filings_after}</td>
          <td>{l.tagged_obligation===null?"No reviewed link":<span title={usd(l.tagged_obligation)}>{short(l.tagged_obligation)} on {plural(l.tagged_awards,"award")}</span>}</td><td>{l.appropriated_accounts||"None"}</td>
          <td><button className="link" aria-expanded={open===l.law_id} onClick={()=>P(open===l.law_id?"":org+"|"+l.law_id)}>{open===l.law_id?"Hide records":"Show records"}</button></td></tr>)}</tbody></table></div>}
      {open&&d.laws.some(l=>l.law_id===open)&&<Detail key={open+basis} org={org} law={open} basis={basis}/>}
      {d.laws.length===0&&<p>No enacted law is cited on this basis.</p>}{basis==="stated"&&<p>To examine possible matches, include reports with an assumed Congress in the filter above.</p>}
      {d.related.length>0&&<section className="related"><h3>Laws made from a different, related bill</h3>
        <p>The loaded records do not confirm enactment under the cited bill number. Congress.gov relates it to another bill that did. The two can differ, so these laws are not counted above and no award money is shown for them.</p>
        <div className="scroll"><table aria-label="Related bills that became law"><thead><tr><th>Cited bill</th><th>Reports citing it</th><th>Related bill and law</th><th>What Congress.gov says</th><th>Source</th></tr></thead><tbody>
          {d.related.map(r=><tr key={r.bill_id+r.law_id}><td>{r.bill_title??r.bill_id}<br/><span>{r.bill_id}</span></td><td>{r.filings}<br/><span>{assumed(r)}</span></td>
            <td>{r.law_title}<br/><span>{r.related_bill_id} · P.L. {r.law_id} · {r.enacted_on}</span></td><td><b>{r.text_in_law?"CRS lists this bill as contained in the law":"Related only"}</b><br/><span>{r.relationships.join(", ")}</span></td><td><Link url={r.public_url}/></td></tr>)}</tbody></table></div></section>}</>}
  </article>
}
