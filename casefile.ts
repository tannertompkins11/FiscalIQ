/** Investigation cases: what is saved, how it is compared and what a report says. No React and no network here, so node can test it. */
export type Dataset = "synthetic"|"production"
export type Reversals = {source_rows:number|null,source_reductions:string|null,source_increases:string|null,reversals_known:boolean}
export type SourcePage = {page:number|null,rows:number,positions:number[],obligation:string,reductions:string,public_url:string,request:unknown,retrieved_at?:string,payload_sha256?:string}
/** A record an item rests on besides its own. `source` is null if no version of it was ever accepted. */
export type Support = {role:string,record_type:string,native_id:string,source:{source:string,public_url:string,request:unknown,retrieved_at:string,payload_sha256:string}|null,
  refresh:{withheld_at:string,reason:string,standing:string}|null}
export type Item = {supports?:Support[],refresh?:{record_type:"award_window"|"award_funding",withheld_at:string,reason:string}|null,ref:string,seal:string,org_id:string,kind:string,id:string,on_date:string,basis:"documented"|"assumed"|"doubtful",amount:string|null,measure:string|null,
  title:string,detail:string,award_id:string|null,federal_account:string|null,bill_id:string|null,law_id:string|null,law_title:string|null,enacted_on:string|null,doubts:string[],
  law_status:string|null,fund_code:string|null,locator:string|null,text_url:string|null,reversals:Reversals|null,
  source:{source:string,native_id:string,public_url:string,request:unknown,retrieved_at:string,payload_sha256:string},pages:SourcePage[]}
/** `snapshot` is null for evidence that was already unavailable when it came in from a file. */
export type Saved = {ref:string,added_at:string,note:string,seal:string,snapshot:Item|null}
export type Case = {id:string,title:string,question:string,created_at:string,updated_at:string,items:Saved[]}
export type CaseFile = {format:"fiscaliq-cases",version:1,dataset:Dataset,cases:Case[]}
export type Reply = {dataset:Dataset,checked_at:string,items:{ref:string,available:boolean,item:Item|null}[]}
export type State = "unchanged"|"changed"|"unavailable"
export type Checked = {saved:Saved,state:State,item:Item|null,changes:{label:string,before:string,now:string}[]}

export const MAX_ITEMS=200,MAX_CASES=100
export const kinds:Record<string,string> = {action:"Contract action",report:"Lobbying report",contribution:"PAC contribution",funding:"Award funding line",citation:"Bill citation"}
export const bases:Record<string,string> = {documented:"Stated in a source record",assumed:"Partly assumed",doubtful:"Doubtful match"}
export const states:Record<State,string> = {unchanged:"Unchanged since saved",changed:"Changed since saved",unavailable:"No longer in the approved records"}
export const CAUTION="These records show what was reported and approved. That they share a bill, a law, an account or a period does not show that one led to another."
export const UNKNOWN="Not recorded"

/** Exact decimal text to dollars. Intl takes the text itself, so cents survive above Number.MAX_SAFE_INTEGER. */
export const money=new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format as unknown as (amount:string)=>string
export const cents=(amount:string)=>{const m=/^(-?)(\d+)\.(\d\d)$/.exec(amount);if(!m)throw Error("Not an exact amount");return BigInt(m[1]+m[2]+m[3])}
export const fromCents=(n:bigint)=>{const s=(n<0n?-n:n).toString().padStart(3,"0");return (n<0n?"-":"")+s.slice(0,-2)+"."+s.slice(-2)}

/** Whether a funding line can be tied to one law, and if not, why. */
export const held:Record<string,string> = {linked:"Linked to one enacted law",no_law_named:"Code names no law, such as ordinary annual funding",no_code:"No fund code recorded",
  ambiguous_law:"Code names several laws",awaiting_review:"Awaiting review of the law's text",review_outdated:"Source changed since review",rejected:"Link rejected by a reviewer",
  outside_period:"Reported before the law or account began",law_not_verified:"Enactment not confirmed",code_not_loaded:"Code list not loaded",
  code_mismatch:"Award totals per code disagree",account_not_listed:"Account not listed under the code",contested:"Source gave conflicting records",reviewer_not_authenticated:"Earlier approval must be repeated by an authenticated reviewer",
  funding_contested:"Source gave conflicting funding records",recipient_mismatch:"Actions and funding name different recipients",award_unreconciled:"Award's lines do not match its stated total",
  control_differs:"Lines differ from the source's own account totals",control_missing:"Required source pages or independent account totals are unavailable",
  outside_mapping:"Recipient not approved for this organization on that date",no_current_action:"Award has no usable contract action"}

const facts:[keyof Item,string][] = [["org_id","Organization"],["on_date","Date"],["basis","Basis"],["amount","Amount"],["measure","What the amount measures"],["title","Record"],["detail","Detail"],
  ["award_id","Award"],["federal_account","Federal account"],["fund_code","Fund code"],["bill_id","Bill"],["law_id","Public law"],["enacted_on","Law enacted on"],["law_status","Law link"],["locator","Law text reviewed"],["doubts","Why it is doubtful"]]
const shown=(item:Item,key:keyof Item):string=>{
  const v=item[key]
  if(key==="kind")return kinds[item.kind]??item.kind
  if(v===null||v===undefined||Array.isArray(v)&&!v.length)return "None stated"
  if(key==="amount")return money(v as string)
  if(key==="basis")return bases[v as string]
  if(key==="law_status")return held[v as string]??String(v)
  if(key==="doubts")return (v as string[]).map(doubt).join("; ")
  return String(v)
}
export const doubt=(d:string)=>d==="introduced_after_the_quarter"?"The assumed bill was introduced after this quarter":`Could also mean ${d}`
const reversed=(item:Item):[string,string][]=>item.kind!=="funding"?[]:item.reversals?.reversals_known
  ?[["Source rows added up",String(item.reversals.source_rows)],["Gross increases",money(item.reversals.source_increases!)],["Gross reductions",money(item.reversals.source_reductions!)]]
  :[["Source rows added up",UNKNOWN],["Gross increases",UNKNOWN],["Gross reductions",UNKNOWN]]
export const refreshNote=(i:Item)=>i.refresh
  ?`Earlier reading. The ${i.refresh.record_type==="award_window"?"contract search":"funding update"} on ${utc(i.refresh.withheld_at)} failed a completeness check.`
  :""
/** What each supporting record contributes. */
export const roles:Record<string,string> = {award_control:"Separate account totals of the award",fund_code:"Meaning of the fund code",fund_code_accounts:"Accounts reported under the fund code",
  enactment:"Enactment of the law",assumed_bill:"The bill in the assumed Congress",other_bill:"A bill with the same number in another Congress",report_total:"Report whose total the contributions match",recipient_name:"Name of the recipient committee"}
export const refusedSupports=(i:Item)=>(i.supports??[]).filter(s=>s.refresh)
/** A refused supporting record puts the relationship in doubt. The amount comes from the item's own record, which `refresh` covers. */
export const supportNote=(s:Support)=>s.refresh
  ?`${roles[s.role]??s.role} (${s.native_id}): ${s.source?`earlier reading of ${s.source.retrieved_at.slice(0,10)}`:"no reading was ever accepted"}. The update on ${utc(s.refresh.withheld_at)} failed a completeness check. ${s.record_type==="fund_code_listing"?"The law link may be out of date. The amount comes from the award's own record.":"The item's own record was accepted."}`
  :""
export const fields=(item:Item):[string,string][]=>[["Kind",shown(item,"kind")],...facts.map(([k,label])=>[label,shown(item,k)] as [string,string]),...reversed(item),...(item.refresh?[["Source update",refreshNote(item)] as [string,string]]:[]),
  ...(refusedSupports(item).length?[["Supporting record",refusedSupports(item).map(supportNote).join(" ")] as [string,string]]:[])]

/** Match saved evidence with its present state. The seal decides, so nothing depends on how a value is displayed. */
export function check(saved:Saved[],reply:Reply):Checked[]{
  const now=new Map(reply.items.map(r=>[r.ref,r]))
  return saved.map(s=>{
    const found=now.get(s.ref)
    if(!found)throw Error("The reply left out saved evidence")
    if(!found.available||!found.item)return {saved:s,state:"unavailable",item:null,changes:[]}
    if(found.item.seal===s.seal)return {saved:s,state:"unchanged",item:found.item,changes:[]}
    const before=new Map(s.snapshot?fields(s.snapshot):[])
    return {saved:s,state:"changed",item:found.item,changes:s.snapshot?fields(found.item).flatMap(([label,value])=>before.get(label)===value?[]:[{label,before:before.get(label)??"None stated",now:value}]):[]}
  })
}

/** The database answers in its own time zone. Every time on screen and in a report is stated in UTC. */
export const utc=(at:string)=>new Date(at).toISOString().slice(0,16).replace("T"," ")+" UTC"
const list=(n:number[])=>n.length<2?String(n[0]):`${n.slice(0,-1).join(", ")} and ${n[n.length-1]}`
/** Side by side, with what the records have in common and what they cannot be used for. Numbers refer to the columns, from 1. */
export function compare(items:Item[]){
  const labels=[...new Set(items.flatMap(i=>fields(i).map(([l])=>l)))]
  const maps=items.map(i=>new Map(fields(i)))
  const rows=labels.map(label=>{const values=maps.map(m=>m.get(label)??"Does not apply");return {label,values,same:values.every(v=>v===values[0])}})
  const common:string[]=[]
  for(const [key,name] of [["award_id","award"],["law_id","public law"],["bill_id","bill"],["federal_account","federal account"],["org_id","organization"]] as [keyof Item,string][]){
    const groups=new Map<string,number[]>()
    items.forEach((i,n)=>{if(i[key])groups.set(String(i[key]),[...groups.get(String(i[key]))??[],n+1])})
    for(const [value,who] of groups)if(who.length>1)common.push(`Items ${list(who)} name the same ${name}: ${value}.`)
  }
  const limits=["Order in time does not show cause."]
  const paid=items.filter(i=>i.amount!==null),measures=new Set(paid.map(i=>i.measure))
  let difference:string|null=null
  if(measures.size>1)limits.push("The amounts measure different things. They must not be added or subtracted.")
  else if(items.length===2&&paid.length===2)difference=fromCents(cents(paid[1].amount!)-cents(paid[0].amount!))
  if(items.some(i=>i.basis==="doubtful"))limits.push("At least one item is a doubtful bill match. It is not a confirmed relationship.")
  if(items.some(i=>i.basis==="assumed"))limits.push("At least one item assumes the Congress of the bill. The report does not state it.")
  if(items.some(i=>refusedSupports(i).length))limits.push("At least one item rests on a supporting record from an earlier reading. What links it to a law may have changed.")
  if(items.some(i=>i.kind==="funding"&&!i.reversals?.reversals_known))limits.push("Reversals inside at least one funding line were not recorded. They are unknown, not zero.")
  return {rows,common,difference,measure:difference===null?null:paid[0].measure,limits}
}

/** Sums per measure over distinct records. One PAC contribution can belong to two organizations and is added once. */
export function sums(items:Item[]){
  const seen=new Set<string>(),totals=new Map<string,{items:number,cents:bigint}>()
  for(const i of items){
    const key=i.kind+"|"+i.id
    if(i.amount===null||!i.measure||seen.has(key))continue
    seen.add(key)
    const t=totals.get(i.measure)??{items:0,cents:0n}
    totals.set(i.measure,{items:t.items+1,cents:t.cents+cents(i.amount)})
  }
  return [...totals].map(([measure,t])=>({measure,items:t.items,amount:fromCents(t.cents)}))
}

const REF=/^[^|\s]{1,100}\|(action|report|contribution|funding|citation)\|[^|]{1,300}$/
const word=(v:unknown,max:number)=>{if(typeof v!=="string")throw Error("This is not a FiscalIQ case file");return v.slice(0,max)}
const day=(v:unknown)=>{const s=word(v,40);if(Number.isNaN(Date.parse(s)))throw Error("This is not a FiscalIQ case file");return s}
/** Read a case file. Only references, notes and seals are taken from it: every fact is asked for again from the database. */
export function readFile(text:string,dataset:Dataset):Case[]{
  let file:CaseFile
  try{file=JSON.parse(text)}catch{throw Error("This is not a FiscalIQ case file")}
  if(file?.format!=="fiscaliq-cases"||file.version!==1||!Array.isArray(file.cases))throw Error("This is not a FiscalIQ case file")
  if(file.dataset!==dataset)throw Error(`This file belongs to a ${file.dataset==="production"?"public-records":"fictional"} database. Cases cannot move between the two`)
  if(file.cases.length>MAX_CASES)throw Error("Too many cases in one file")
  return file.cases.map(c=>{
    if(!Array.isArray(c?.items)||c.items.length>MAX_ITEMS)throw Error("This is not a FiscalIQ case file")
    const refs=c.items.map(i=>word(i?.ref,500))
    if(refs.some(r=>!REF.test(r))||new Set(refs).size!==refs.length)throw Error("This is not a FiscalIQ case file")
    return {id:word(c.id,60),title:word(c.title,200)||"Untitled case",question:word(c.question,4000),created_at:day(c.created_at),updated_at:day(c.updated_at),
      items:c.items.map(i=>({ref:i.ref,added_at:day(i.added_at),note:word(i.note,4000),seal:word(i.seal,64),snapshot:null}))}
  })
}
export const writeFile=(cases:Case[],dataset:Dataset)=>JSON.stringify({format:"fiscaliq-cases",version:1,dataset,cases} satisfies CaseFile,null,2)

export type Report = {dataset:Dataset,made_at:string,checked_at:string,case:Pick<Case,"title"|"question"|"created_at">,items:Checked[]}
const unavailable=(c:Checked)=>{const [org,kind,...id]=c.saved.ref.split("|");return {org,kind:kinds[kind]??kind,id:id.join("|")}}
const banner=(d:Dataset)=>d==="synthetic"?["FICTIONAL DATA","Every name, record and amount in this report is simulated."]
  :["PRIVATE WORKING PAPER","Drawn from approved public records. It has not been cleared for publication."]
/** What a report is about, without when it was made: two reports with the same digest hold the same evidence and notes. */
export const essence=(r:Report)=>JSON.stringify([r.dataset,r.case.title,r.case.question,r.items.map(c=>[c.saved.ref,c.state,c.item?.seal??null,c.saved.note,...(c.item?.refresh?[c.item.refresh.record_type,c.item.refresh.withheld_at,c.item.refresh.reason]:[]),
  ...(c.item?refusedSupports(c.item).map(s=>[s.record_type,s.native_id,s.refresh!.withheld_at,s.refresh!.reason]):[])])])

const html=(s:string)=>s.replace(/[&<>"']/g,c=>`&#${c.charCodeAt(0)};`)
const OFFICIAL=/^https:\/\/(lda\.gov|api\.open\.fec\.gov|api\.congress\.gov|api\.usaspending\.gov|www\.govinfo\.gov|www\.congress\.gov)\//
/** Only an official address becomes a link. A simulated or unexpected one is printed as text. */
const address=(url:string)=>OFFICIAL.test(url)?`<a href="${html(url)}">${html(url)}</a>`:`<code>${html(url)}</code>`
function evidence(c:Checked,n:number){
  const i=c.item!,p=i.source
  return `<section class="item"><h3>${n}. ${html(i.title)}</h3><p class="state ${c.state}">${html(states[c.state])}. ${html(bases[i.basis])}.</p>
<table>${fields(i).filter(([l,v])=>l!=="Record"&&v!=="None stated").map(([l,v])=>`<tr><th>${html(l)}</th><td>${html(v)}</td></tr>`).join("")}</table>
${c.state==="changed"?`<h4>What changed since it was saved on ${html(c.saved.added_at.slice(0,10))}</h4>${c.changes.length?`<table><tr><th>Field</th><th>Saved</th><th>Now</th></tr>${c.changes.map(x=>`<tr><td>${html(x.label)}</td><td>${html(x.before)}</td><td>${html(x.now)}</td></tr>`).join("")}</table>`:"<p>The saved values are not available, or only a linked record changed.</p>"}`:""}
${c.saved.note?`<h4>Note by the investigator</h4><p class="note">${html(c.saved.note)}</p>`:""}
<h4>Source</h4><p>${html(p.source)} ${html(p.native_id)}. Retrieved ${html(utc(p.retrieved_at))}.<br>${address(p.public_url)}${p.request?`<br>Request <code>${html(JSON.stringify(p.request))}</code>`:""}<br>SHA-256 <code>${html(p.payload_sha256)}</code></p>
${i.supports?.length?`<h4>Other records this item rests on</h4><table class="supports"><thead><tr><th>What it supports</th><th>Record</th><th>Response</th></tr></thead><tbody>${i.supports.map(s=>`<tr><td>${html(roles[s.role]??s.role)}</td><td>${html(s.native_id)}${s.refresh?`<br><b>${s.source?"Earlier reading":"Never accepted"}</b>`:""}</td><td>${s.source?`${html(s.source.source)}, retrieved ${html(utc(s.source.retrieved_at))}<br>${address(s.source.public_url)}${s.source.request?`<br><code>${html(JSON.stringify(s.source.request))}</code>`:""}<br>SHA-256 <code>${html(s.source.payload_sha256)}</code>`:"None"}</td></tr>`).join("")}</tbody></table>`:""}
${i.kind!=="funding"?"":i.pages.length?`<h4>Source pages this amount was added up from</h4><table class="pages"><thead><tr><th>Page</th><th>Rows</th><th>Net</th><th>Reductions</th><th>Response</th></tr></thead><tbody>${i.pages.map(g=>`<tr><td>${html(String(g.page??"?"))}</td><td>${html(g.positions.join(", "))}</td><td>${html(money(g.obligation))}</td><td>${html(money(g.reductions))}</td><td>${address(g.public_url)}<br><code>${html(JSON.stringify(g.request))}</code><br>Retrieved ${g.retrieved_at?html(utc(g.retrieved_at)):"time not recorded"}<br>SHA-256 <code>${html(g.payload_sha256??"")}</code></td></tr>`).join("")}</tbody></table>`:"<p>The source pages of this line were not kept when it was captured.</p>"}</section>`
}
const span=(days:string[])=>{const d=[...days].sort();return d[0]===d[d.length-1]?d[0]:`${d[0]} to ${d[d.length-1]}`}
/** One self-contained page. It loads nothing and runs nothing. */
export function reportHTML(r:Report,digest:string){
  const live=r.items.filter(c=>c.item),sure=live.filter(c=>c.item!.basis==="documented"),assumed=live.filter(c=>c.item!.basis==="assumed"),doubtful=live.filter(c=>c.item!.basis==="doubtful"),gone=r.items.filter(c=>!c.item)
  const [head,text]=banner(r.dataset);let n=0
  const part=(title:string,intro:string,items:Checked[])=>items.length?`<h2>${title}</h2><p>${intro}</p>${items.map(c=>evidence(c,++n)).join("")}`:""
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'"><title>${html(r.case.title)} · FiscalIQ evidence report</title>
<style>*{box-sizing:border-box}body{font:15px/1.5 "Public Sans","Segoe UI",Arial,sans-serif;font-variant-numeric:tabular-nums;color:#131b24;max-width:880px;margin:0 auto;padding:36px 24px 60px}h1,h2{font-family:"Source Serif 4",Cambria,Georgia,serif;font-weight:600;line-height:1.2}h1{font-size:32px;margin:26px 0 8px;overflow-wrap:anywhere}h2{font-size:21px;border-top:2px solid #131b24;padding-top:12px;margin:40px 0 6px}h3{font-size:16px;margin:0 0 4px}h4{font-size:13px;margin:16px 0 4px}
.top{display:flex;justify-content:space-between;gap:16px;border-bottom:2px solid #131b24;padding-bottom:8px;font-weight:700}.top span{font-weight:400;color:#45515e}table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;vertical-align:top;border-bottom:1px solid #d5dbe1;padding:6px 12px 6px 0;overflow-wrap:anywhere}section>table:first-of-type th,.scope th{width:30%}th{font-weight:600;color:#45515e}.money th:last-child,.money td:last-child{text-align:right;padding-right:0;white-space:nowrap}.pages td:nth-child(-n+4){white-space:nowrap}
.banner{background:#fff3dc;border-left:4px solid #a35c00;padding:10px 14px;margin:18px 0}.item{border-top:1px solid #8794a2;padding:16px 0 4px;margin:14px 0}.item h3,.state{break-after:avoid}.pages th{white-space:nowrap;padding-right:18px}.state{font-weight:600;margin:0 0 8px}.changed,.unavailable{color:#8f2a1e}.note{white-space:pre-wrap;border-left:3px solid #1b47a8;padding:2px 0 2px 12px;overflow-wrap:anywhere}code{font-size:12px;overflow-wrap:anywhere}a{color:#1b47a8}
@page{margin:18mm 16mm}@media print{body{max-width:none;padding:0;font-size:10.5pt}table{font-size:9pt}h2,h3,h4,h2+p,thead{break-after:avoid}p{orphans:3;widows:3}tr{break-inside:avoid}.banner{-webkit-print-color-adjust:exact;print-color-adjust:exact}a{color:inherit}}</style></head><body>
<div class="top">FiscalIQ evidence report<span>${html(r.made_at.slice(0,10))}</span></div><p class="banner"><b>${head}</b> ${text}</p><h1>${html(r.case.title)}</h1>${r.case.question?`<p class="note">${html(r.case.question)}</p>`:""}
${live.length?`<table class="scope"><tr><th>Organizations</th><td>${html([...new Set(live.map(c=>c.item!.org_id))].sort().join(", "))}</td></tr><tr><th>Evidence dated</th><td>${html(span(live.map(c=>c.item!.on_date)))}</td></tr><tr><th>Kinds of record</th><td>${html([...new Set(live.map(c=>kinds[c.item!.kind]))].join(", "))}</td></tr></table>`:""}
<p>Made ${html(utc(r.made_at))}. All ${r.items.length} items were checked against the database at ${html(utc(r.checked_at))}: ${(["unchanged","changed","unavailable"] as State[]).map(s=>`${r.items.filter(c=>c.state===s).length} ${s}`).join(", ")}.</p>
${live.some(c=>c.item?.refresh)?"<p><b>Earlier readings included.</b> Some source updates failed completeness checks. The amounts below include the last accepted values. See Source update on each affected item.</p>":""}
${live.some(c=>refusedSupports(c.item!).length)?"<p><b>Earlier supporting records.</b> Some law links rest on an account list whose newest update was refused. The links may be out of date. The amounts come from the awards' own records. See Supporting record on each affected item.</p>":""}
<p><b>${CAUTION}</b> No finding of wrongdoing is made or implied. Notes are the investigator's own words, not findings of FiscalIQ.</p>
${sums(live.map(c=>c.item!)).length?`<h2>Amounts in this case</h2><p>Sums of the saved items only, not totals for an organization. Different measures can describe the same money and must never be added.</p><table class="money"><tr><th>Measure</th><th>Items</th><th>Sum</th></tr>${sums(live.map(c=>c.item!)).map(t=>`<tr><td>${html(t.measure)}</td><td>${t.items}</td><td>${html(money(t.amount))}</td></tr>`).join("")}</table>`:""}
${part("Stated in source records","Each item is stated by its source. Organizations were matched to records by a reviewer.",sure)}
${part("Partly assumed","The report cites a bill number without its Congress. The Congress is assumed from the filing year.",assumed)}
${part("Doubtful matches, not confirmed","The assumed Congress conflicts with a loaded record. Do not treat these as relationships.",doubtful)}
${gone.length?`<h2>No longer available</h2><p>These references were saved earlier and are no longer in the approved records. Their content is left out on purpose.</p><table><tr><th>Kind</th><th>Organization</th><th>Record</th><th>Saved</th></tr>${gone.map(c=>{const u=unavailable(c);return `<tr><td>${html(u.kind)}</td><td>${html(u.org)}</td><td>${html(u.id)}</td><td>${html(c.saved.added_at.slice(0,10))}</td></tr>`}).join("")}</table>`:""}
<h2>About this report</h2><p>Hashes identify the exact responses FiscalIQ read. Obligations are commitments, not payments. Evidence digest, SHA-256: <code>${html(digest)}</code></p></body></html>`
}

/** A cell that a spreadsheet could run as a formula is made plain text. Amounts are exact decimals and stay numbers. */
const cell=(v:string|null|undefined,number=false)=>{const s=v??"";return `"${(!number&&/^[\s]*[=+\-@\t\r]/.test(s)?"'"+s:s).replace(/"/g,'""')}"`}
export function reportCSV(r:Report){
  const head=["dataset","status","basis","kind","organization","date","record","detail","amount","measure","award","federal_account","fund_code","bill","law","law_link","doubts",
    "source_rows","gross_increases","gross_reductions","note","saved_at","checked_at","source_url","source_sha256","retrieved_at","source_pages","refused_update","refused_at","refusal_reason",
    "supporting_records","refused_supporting_records","supporting_refused_at","supporting_refusal_reason"]
  const lines=r.items.map(c=>{
    const i=c.item
    if(!i){const u=unavailable(c);return [cell(r.dataset),cell(c.state),cell(""),cell(u.kind),cell(u.org),cell(""),cell(u.id),...Array(13).fill(cell("")),cell(c.saved.note),cell(c.saved.added_at),cell(r.checked_at),...Array(11).fill(cell(""))]}
    const v=i.reversals,known=v?.reversals_known,gross=(x:string|null|undefined)=>i.kind!=="funding"?cell(""):known?cell(x,true):cell(UNKNOWN)
    return [cell(r.dataset),cell(c.state),cell(i.basis),cell(kinds[i.kind]),cell(i.org_id),cell(i.on_date),cell(i.title),cell(i.detail),cell(i.amount,true),cell(i.measure),cell(i.award_id),cell(i.federal_account),cell(i.fund_code),
      cell(i.bill_id),cell(i.law_id),cell(i.law_status),cell(i.doubts.map(doubt).join("; ")),gross(v?.source_rows==null?null:String(v.source_rows)),gross(v?.source_increases),gross(v?.source_reductions),
      cell(c.saved.note),cell(c.saved.added_at),cell(r.checked_at),cell(i.source.public_url),cell(i.source.payload_sha256),cell(i.source.retrieved_at),
      cell(i.pages.map(p=>`page ${p.page} rows ${p.positions.join(" ")} sha256 ${p.payload_sha256}`).join("; ")),
      cell(i.refresh?.record_type??null),cell(i.refresh?.withheld_at??null),cell(i.refresh?.reason??null),
      cell((i.supports??[]).map(s=>`${s.role} ${s.native_id} ${s.source?`sha256 ${s.source.payload_sha256}`:"none accepted"}`).join("; ")),
      ...[(s:Support)=>`${s.record_type} ${s.native_id}`,(s:Support)=>s.refresh!.withheld_at,(s:Support)=>s.refresh!.reason].map(f=>cell(refusedSupports(i).map(f).join("; ")))]
  })
  return "\ufeff"+[head.map(h=>cell(h)),...lines].map(l=>l.join(",")).join("\r\n")+"\r\n"
}
export const reportJSON=(r:Report,digest:string)=>JSON.stringify({format:"fiscaliq-report",version:1,dataset:r.dataset,notice:banner(r.dataset).join(". ")+" "+CAUTION,made_at:r.made_at,checked_at:r.checked_at,evidence_digest:digest,
  case:r.case,sums:sums(r.items.flatMap(c=>c.item??[])),items:r.items.map(c=>({ref:c.saved.ref,saved_at:c.saved.added_at,note:c.saved.note,state:c.state,changes:c.changes,evidence:c.item}))},null,2)
