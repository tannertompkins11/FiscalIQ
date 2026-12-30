import {useState} from "react"
import {createRoot} from "react-dom/client"
import {WorkedExample} from "./chains"
import data from "./demo.json"
import {add,headline,label,type Key,type Row} from "./figures"
import {Live,type Meta} from "./live"
import {Columns,Ledger,MetricStrip,Peek,Profile,brief,exact,keys} from "./overview"
import {BasisTag,Trail,nodeKey,type Lane,type Link,type Node} from "./trail"
import {Masthead,Notice,PageHead,jump,useNarrow,useRoute,type View} from "./ui"

type Fixture = typeof data[number]
const years=[2023,2024,2025],sectors=[...new Set(data.map(r=>r.sector))],open=["Overview","Influence Explorer"] as const
const definitions:Record<Key,string>={obligations:"Transaction obligations, net",lobbying:"Reported in-house expenses",contributions:"PAC-to-committee contributions"}
const sources=[["USAspending","https://api.usaspending.gov/"],["LDA","https://lda.gov/api/"],["OpenFEC","https://api.open.fec.gov/developers/"],["Congress.gov","https://api.congress.gov/"]]
const dollars=(n:number)=>n.toFixed(2)
const figures=(r:Fixture|undefined):Record<Key,string|null>=>({obligations:r?dollars(r.obligations):null,lobbying:r?dollars(r.lobbying):null,contributions:r?dollars(r.contributions):null})
const totals=(rows:Fixture[])=>Object.fromEntries(keys.map(k=>[k,add(rows.map(r=>dollars(r[k])))])) as Record<Key,string|null>

const lanes:Lane[]=[
  {id:"contracts",title:"Contracts",holds:["transactions"],stops:"No record says why the award was made."},
  {id:"lobbying",title:"Lobbying",holds:["topic"],stops:"No filing names this bill. The dashed lines are guesses to check, not findings."},
  {id:"pac",title:"PAC giving",holds:["committee"],stops:"The record ends at the receiving committee. No bill or award follows."}]
const typeName:Record<string,string>={organization:"Organization",transactions:"Contract transactions",program:"Program",topic:"Lobbying topic",bill:"Bill",committee:"Political committee",recipient:"Receiving committee"}
type Claim = Link&{title:string,detail:string,limit:string,amount?:string,measure?:string}
function trail(r:Fixture):{nodes:Node[],links:Claim[]}{
  const node=(type:string,label:string,depth:number):Node=>({type,id:label,label,depth}),k=(type:string,id:string)=>nodeKey(type,id)
  const org=k("organization",r.org),deals=k("transactions",r.id),program=k("program",r.program),topic=k("topic",r.topic),bill=k("bill",r.bill),pac=k("committee",r.committee),taker=k("recipient",r.recipient)
  const claim=(from:string,to:string,basis:Link["basis"],figure:string,says:string,detail:string,limit:string,amount?:string,measure?:string):Claim=>({key:from+">"+to,from,to,basis,doubtful:false,figure,says,title:says,detail,limit,amount,measure})
  return {nodes:[node("organization",r.org,0),node("transactions",r.id,1),node("topic",r.topic,1),node("committee",r.committee,1),node("program",r.program,2),node("bill",r.bill,2),node("recipient",r.recipient,2)],
    links:[
      claim(org,deals,"documented","",`${r.org} has contract transactions`,"The fixture states one yearly total for this organization.","This demo holds yearly totals only. It has no dated transactions to open."),
      claim(deals,program,"documented",brief(dollars(r.obligations)),`Contract transactions fall under ${r.program}`,"The fixture names the program with the yearly total.","An obligation is a commitment, not a payment. Program funding is unverified.",dollars(r.obligations),"net contract obligations"),
      claim(org,topic,"documented","disclosed",`${r.org} disclosed lobbying on ${r.topic}`,"The fixture lists this topic on the lobbying disclosure.",`The ${exact(dollars(r.lobbying))} in total annual expenses covers all topics. None of it is assigned to this one.`),
      claim(topic,bill,"inferred","topic match",`${r.topic} shares subject terms with ${r.bill}`,`${r.confidence} confidence in the fixture, based on shared subject terms only.`,"No filing explicitly names this bill."),
      claim(bill,program,"inferred","sector overlap",`${r.bill} is in the same sector as ${r.program}`,"Low confidence, based on sector overlap only.","No funding provision has been verified."),
      claim(org,pac,"documented","affiliated",`${r.org} is affiliated with ${r.committee}`,"The affiliation is stipulated in this fixture.","The PAC is the contributor. No corporate treasury donation is shown."),
      claim(pac,taker,"documented",brief(dollars(r.contributions)),`${r.committee} contributed to ${r.recipient}`,"The fixture states one yearly total.","The records do not say what a contribution was for.",dollars(r.contributions),"PAC contributions")]}
}

function DemoExplorer({row,rows,onOrg,onBack}:{row:Fixture,rows:Fixture[],onOrg:(o:string)=>void,onBack:()=>void}){
  const {nodes,links}=trail(row),[picked,pick]=useState<string|null>(null),[focus,look]=useState<string|null>(null)
  const narrow=useNarrow(1100),show=(k:string)=>{pick(k);look(null);if(narrow)requestAnimationFrame(()=>jump("evidence"))}
  const claim=links.find(l=>l.key===picked),seen=focus?nodes.find(n=>nodeKey(n.type,n.id)===focus):undefined
  const choices=(list:Claim[])=><ul className="choices">{list.map(l=><li key={l.key}><button onClick={()=>show(l.key)}><span>{l.says}</span><span className="step-facts"><BasisTag link={l} text={l.basis==="inferred"?"Unverified":"In the fixture"}/><b>{l.figure}</b></span></button></li>)}</ul>
  return <div className="explorer"><div className="explorer-bar"><label>Organization<select value={row.org} onChange={e=>{onOrg(e.target.value);pick(null);look(null)}}>{rows.map(r=><option key={r.org}>{r.org}</option>)}</select></label>
      <button className="cta quiet-cta" onClick={onBack}>Return to overview</button></div>
    <Trail nodes={nodes} links={links} lanes={lanes} typeName={typeName} picked={picked} onLink={show} onNode={n=>{look(nodeKey(n.type,n.id));pick(null)}} opened={[]} nodeAct="Show its connections."
      legend={{documented:"Stated in the fixture",inferred:"Unverified guess"}}>
      <div id="evidence" tabIndex={-1}>{narrow&&(claim||seen)&&<button className="link back" onClick={()=>jump("trail")}>Back to the trail</button>}{claim?<section className="proof" aria-live="polite"><p className="kicker"><BasisTag link={claim} text={claim.basis==="inferred"?"Unverified guess":"Stated in the fixture"}/></p><h2>{claim.title}</h2>
          {claim.amount&&<p className="figure">{exact(claim.amount)}<span>{claim.measure}, {row.year}</span></p>}
          <p>{claim.detail}</p><p className="limit"><b>What this does not show.</b> {claim.limit}</p>
          <dl className="facts"><div><dt>Record</dt><dd>{row.id}</dd></div><div><dt>Period</dt><dd>Calendar year {row.year}</dd></div><div><dt>Source</dt><dd>demo.json, simulated</dd></div><div><dt>Revision</dt><dd>None, fixed example</dd></div></dl></section>
        :seen?<section className="about"><p className="kicker">{typeName[seen.type]}</p><h2>{seen.label}</h2><h3>Its connections</h3>{choices(links.filter(l=>l.from===focus||l.to===focus))}</section>
        :<section className="about"><h2>Start with a line</h2><p>Each line is a claim about {row.org} in {row.year}. Select one to see what supports it and what it cannot show.</p><h3>Good places to start</h3>{choices([links[1],links[3],links[6]])}</section>}</div>
    </Trail>
    <WorkedExample/></div>
}

function App(){
  const [{view,year,sector,metric,org},go]=useRoute({view:"Overview",year:2025,sector:"",metric:"obligations",org:""},years,sectors,open)
  const scope=data.filter(r=>!sector||r.sector===sector),current=scope.filter(r=>r.year===year).sort((a,b)=>b[metric]-a[metric]),first=year===years[0]
  const selected=current.find(r=>r.org===org)??current[0],now=totals(current),before=totals(scope.filter(r=>r.year===year-1))
  const none={obligations:0,lobbying:0,contributions:0}
  const rows:Row[]=current.map(r=>({id:r.org,name:r.org,sector:r.sector,now:figures(r),before:figures(data.find(p=>p.org===r.org&&p.year===year-1)),partial:{},partialBefore:{}}))
  const row=rows.find(r=>r.id===selected.org)!
  return <>
    <Masthead view={view} open={open} onView={(v:View)=>go({view:v})} kind="fictional"/>
    <main>
      <Notice kind="fictional" title="Fictional demo">All names, records, amounts and links between entities are simulated.</Notice>
      <PageHead title={view==="Overview"?`${label[metric]}, ${year}`:"Influence Explorer"} year={year} years={years} sector={sector} sectors={sectors} onYear={y=>go({year:y})} onSector={s=>go({sector:s})}
        lead={view==="Overview"?headline(rows,metric,now[metric]):"Follow one organization through its contracts, lobbying and PAC giving. Each trail shows where the evidence stops."}/>
      {view==="Overview"?<>
        <MetricStrip totals={now} before={before} metric={metric} year={year} first={first} definitions={definitions} partial={none} loose={none} onPick={k=>go({metric:k})}/>
        <div className="desk"><div><Ledger rows={rows} metric={metric} total={now[metric]} year={year} first={first} picked={row.id} onPick={o=>go({org:o})}/><Peek row={row} metric={metric}/></div>
          <Profile row={row} rows={rows} metric={metric} total={now[metric]} year={year} first={first}>
            <div className="profile-chart"><Columns title="Year by year" onPick={p=>go({year:Number(p.key)})} points={years.map(y=>{const r=data.find(r=>r.org===selected.org&&r.year===y);return {key:String(y),short:String(y),name:String(y),value:figures(r)[metric],now:y===year}})}/></div>
            <dl className="facts"><div><dt>Program</dt><dd>{selected.program}</dd></div><div><dt>Lobbying topic</dt><dd>{selected.topic}</dd></div></dl>
            <p className="coverage incomplete"><b>Yearly totals only.</b> The offline demo has no dated records for this figure. The Explorer shows what each link rests on.</p>
            <button className="cta" onClick={()=>go({org:selected.org,view:"Influence Explorer"})}>Trace its connections</button>
          </Profile></div></>
        :<DemoExplorer key={selected.id} row={selected} rows={current} onOrg={o=>go({org:o})} onBack={()=>go({view:"Overview"})}/>}
      <footer><p>Three separate measures that must not be added. Overlap does not establish causation. Obligations are commitments, not payments.</p>
        <p>Planned data sources: {sources.map(([title,url])=><a key={url} href={url}>{title}</a>)}</p></footer>
    </main></>
}
// Opened as a file, or hosted without the API, this stays the labeled offline fixture. Once the API
// answers, only API data is shown; later failures appear as errors and never fall back to the fixture.
const root=createRoot(document.getElementById("root")!)
async function start(){
  if(!document.querySelector('meta[name="fiscaliq-offline"]')&&location.protocol.startsWith("http"))try{
    const r=await fetch("/api/meta")
    if(r.ok&&r.headers.get("content-type")?.includes("json"))return root.render(<Live meta={await r.json() as Meta}/>)
    if(r.status>=500)return root.render(<main><h1>FiscalIQ</h1><div role="alert" className="problem"><p>The FiscalIQ API is unavailable. No data is shown.</p><button onClick={()=>location.reload()}>Try again</button></div></main>)
  }catch{/* No API here. */}
  root.render(<App/>)
}
void start()
