import {WorkedExample} from "./chains"
import {useState} from "react"
import {createRoot} from "react-dom/client"
import data from "./demo.json"
import {Live,type Meta} from "./live"

const metrics = [
  ["obligations","Contract obligations","Transaction obligations, net"],
  ["lobbying","Lobbying expenses","Reported in-house expenses"],
  ["contributions","Affiliated PAC giving","PAC-to-committee contributions"]
] as const
type Metric = typeof metrics[number][0]
type Row = typeof data[number]
const usd = (n:number) => new Intl.NumberFormat("en-US",{style:"currency",currency:"USD",maximumFractionDigits:0}).format(n)
const short = (n:number) => new Intl.NumberFormat("en-US",{style:"currency",currency:"USD",notation:"compact",maximumFractionDigits:2}).format(n)
const total = (rows:Row[], k:Metric) => rows.reduce((n,r)=>n+r[k],0)
const sectors = ["All sectors",...new Set(data.map(r=>r.sector))]
const years = [2023,2024,2025]
const sources = [
  ["USAspending","https://api.usaspending.gov/"],
  ["LDA","https://lda.gov/api/"],
  ["OpenFEC","https://api.open.fec.gov/developers/"],
  ["Congress.gov","https://api.congress.gov/"]
]
function App(){
  const [year,Y]=useState(2025),[sector,S]=useState(sectors[0]),[metric,M]=useState<Metric>("obligations")
  const [focus,F]=useState(""),[explore,E]=useState(false)
  const rows=data.filter(r=>sector===sectors[0]||sector===r.sector)
  const current=rows.filter(r=>r.year===year).sort((a,b)=>b[metric]-a[metric])
  const selected=current.find(r=>r.org===focus)??current[0]
  const max=current[0][metric]
  const label=metrics.find(m=>m[0]===metric)![1]
  const timeline=rows.filter(r=>r.org===selected.org)
  return <>
    <header><div><strong><i>▥</i> Fiscal<span>IQ</span></strong><nav>
      {["Overview","Influence Explorer"].map((s,i)=><button key={s} aria-pressed={explore===!!i} onClick={()=>E(!!i)}>{s}</button>)}
    </nav><small>US FEDERAL &nbsp; / &nbsp; USD</small></div></header>
    <main>
      <aside><b>FICTIONAL DEMO</b> All names, records, amounts and links between entities are simulated.</aside>
      <section className="heading"><div><small>FEDERAL OVERSIGHT &nbsp; / &nbsp; CY {year}</small><h1>{explore?"Influence Explorer":"Funding overview"}</h1></div>
      <div className="filters"><label>Sector<select value={sector} onChange={e=>S(e.target.value)}>{sectors.map(v=><option key={v}>{v}</option>)}</select></label>
      <label>Calendar year<select value={year} onChange={e=>Y(+e.target.value)}>{years.map(v=><option key={v}>{v}</option>)}</select></label></div></section>
      {!explore?<><section className="metrics">
        {metrics.map(([k,name,sub])=>{
          const n=total(current,k), prev=total(rows.filter(r=>r.year===year-1),k)
          return <button key={k} aria-pressed={metric===k} onClick={()=>M(k)}>
            {name}<div><strong title={usd(n)}>{short(n)}</strong>{prev>0&&<em>{n>prev?"+":""}{((n/prev-1)*100).toFixed(1)}% YoY</em>}</div><small>{sub}</small>
          </button>})}
      </section>
      <section className="panels">
      <article><small>RANKING &nbsp; / &nbsp; {current.length} ORGANIZATIONS</small>
        <h2>{label}</h2>
        {current.map((r,i)=><button key={r.id} className="rank" aria-pressed={selected.id===r.id} onClick={()=>F(r.org)}>
          <small>{i+1}</small><b>{r.org}</b><div><div style={{width:r[metric]/max*100+"%"}}/></div><b title={usd(r[metric])}>{short(r[metric])}</b>
        </button>)}
      </article>
      <article><small>ORGANIZATION &nbsp; / &nbsp; {selected.sector.toUpperCase()}</small><h2>{selected.org}</h2>
        <p>{label} · 2023–25</p>
        <div className="trend">{timeline.map(r=><button key={r.year} aria-pressed={r.year===year} onClick={()=>Y(r.year)} title={usd(r[metric])}>
          {short(r[metric])}<div style={{height:r[metric]/Math.max(...timeline.map(d=>d[metric]))*98+"px"}}/>{r.year}</button>)}</div>
        <div className="pair"><small>Program</small><b>{selected.program}</b></div>
        <div className="pair"><small>Topic</small><b>{selected.topic}</b></div>
        <button className="cta" onClick={()=>E(true)}>Explore connections →</button>
      </article></section></>:<>
        <WorkedExample/>
        <article><label>Organization<select value={selected.org} onChange={e=>F(e.target.value)}>{current.map(r=><option key={r.org}>{r.org}</option>)}</select></label>
        <h2>{selected.org} · {year}</h2>
        <p>Simulated records · {selected.id} · Source file demo.json</p>
        <div className="chain">
          <b>{selected.org}</b><span>disclosure</span><b>{selected.topic}</b>
          <span className="guess">topic match</span><b>{selected.bill}</b>
          <span className="guess">sector overlap</span><b>{selected.program}</b>
        </div>
        <p>Solid line = fixture record · Dashed line = hypothesis. Program funding is unverified.</p>
        <div className="evidence">{[
          ["Lobbying disclosure", selected.topic, usd(selected.lobbying)+" total annual expenses across topics"],
          ["Committee disclosure", selected.committee, usd(selected.contributions)+" to "+selected.recipient],
          ["Legislative record", selected.bill, "Subject area · "+selected.topic],
          ["Contract transactions", selected.program, usd(selected.obligations)+" net obligations"]
        ].map(([title,name,detail])=><section key={title}><small>{title}</small><h3>{name}</h3><p>{detail}</p></section>)}</div>
        <h3>Inferred connections</h3>
        <p>Topic and bill · {selected.confidence} confidence based on shared subject terms. No filing explicitly names this bill.</p>
        <p>Bill and program · Low confidence based on sector overlap only. No funding provision has been verified.</p>
        <p>Organization and PAC · Affiliation is stipulated in this fixture. The PAC is the contributor. No corporate treasury donation is shown.</p>
        <button className="cta" onClick={()=>E(false)}>← Return to overview</button></article>

      </>}
      <footer>Separate financial measures. Overlap does not establish causation. Obligations are commitments, not payments.
      <p>Planned data sources · {sources.map(([title,url])=><a key={url} href={url}>{title}</a>)}</p></footer>
    </main></>
}
// Opened as a file, or hosted without the API, this stays the labeled offline fixture. Once the API
// answers, only API data is shown; later failures appear as errors and never fall back to the fixture.
const root=createRoot(document.getElementById("root")!)
async function start(){
  if(!document.querySelector('meta[name="fiscaliq-offline"]')&&location.protocol.startsWith("http"))try{
    const r=await fetch("/api/meta")
    if(r.ok&&r.headers.get("content-type")?.includes("json"))return root.render(<Live meta={await r.json() as Meta}/>)
    if(r.status>=500)return root.render(<main><p role="alert" className="problem">The FiscalIQ API is unavailable. No data is shown.</p></main>)
  }catch{/* No API here. */}
  root.render(<App/>)
}
void start()
