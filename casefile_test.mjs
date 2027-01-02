// Case logic without a browser: `npm run test:cases`. Fictional records only.
import assert from "node:assert/strict"
import {mkdtempSync,rmSync} from "node:fs"
import {tmpdir} from "node:os"
import {join} from "node:path"
import test from "node:test"
import {pathToFileURL} from "node:url"
import {buildSync} from "esbuild"

const dir=mkdtempSync(join(tmpdir(),"casefile-"))
buildSync({entryPoints:["casefile.ts"],bundle:true,format:"esm",outfile:join(dir,"casefile.mjs")})
const m=await import(pathToFileURL(join(dir,"casefile.mjs")).href)
rmSync(dir,{recursive:true})

const at="2025-01-01T00:00:00Z",sha="a".repeat(64)
const item=(n,over={})=>({ref:`org|action|T${n}`,seal:"s"+n,org_id:"org",kind:"action",id:"T"+n,on_date:"2024-05-01",basis:"documented",amount:"1.00",measure:"M",title:"Record "+n,detail:"d",
  award_id:null,federal_account:null,bill_id:null,law_id:null,law_title:null,enacted_on:null,doubts:[],law_status:null,fund_code:null,locator:null,text_url:null,reversals:null,
  source:{source:"USAspending",native_id:"T"+n,public_url:"https://example.invalid/x",request:null,retrieved_at:at,payload_sha256:sha},pages:[],...over})
const saved=(i,over={})=>({ref:i.ref,added_at:at,note:"",seal:i.seal,snapshot:i,...over})
const reply=(...items)=>({dataset:"synthetic",checked_at:at,items:items.map(i=>typeof i==="string"?{ref:i,available:false,item:null}:{ref:i.ref,available:true,item:i})})
const report=(items,over={})=>({dataset:"synthetic",made_at:at,checked_at:at,case:{title:"T",question:"",created_at:at},items,...over})
const unknown={source_rows:null,source_reductions:null,source_increases:null,reversals_known:false}

test("money is exact beyond double precision",()=>{
  assert.equal(m.money("9999999999999999.99"),"$9,999,999,999,999,999.99")
  assert.deepEqual(["-0.01","0.00","-12.30"].map(v=>m.fromCents(m.cents(v))),["-0.01","0.00","-12.30"])
  assert.throws(()=>m.cents("1.5"))
  const [t]=m.sums([item(1,{amount:"9999999999999999.99"}),item(2,{amount:"-9999999999999999.98"})])
  assert.equal(t.amount,"0.01")
})
test("sums keep measures apart, skip missing amounts and count a shared contribution once",()=>{
  const twice=item(3,{kind:"contribution",measure:"PAC"})
  assert.deepEqual(m.sums([item(1),item(2,{measure:"N"}),twice,{...twice,org_id:"b",ref:"b|contribution|T3"},item(4,{amount:null,measure:null})]),
    [{measure:"M",items:1,amount:"1.00"},{measure:"N",items:1,amount:"1.00"},{measure:"PAC",items:1,amount:"1.00"}])
})
test("the seal decides whether evidence changed",()=>{
  const a=item(1),b=item(1,{amount:"2.00",seal:"new"})
  assert.equal(m.check([saved(a)],reply(a))[0].state,"unchanged")
  const [c]=m.check([saved(a)],reply(b))
  assert.deepEqual([c.state,c.changes],["changed",[{label:"Amount",before:"$1.00",now:"$2.00"}]])
  assert.deepEqual(m.check([saved(a,{snapshot:null})],reply(b))[0].changes,[])
  assert.equal(m.check([saved(a)],reply(a.ref))[0].state,"unavailable")
  assert.throws(()=>m.check([saved(a)],reply()))
})
test("unknown reversals are words, never zero",()=>{
  const line=item(1,{kind:"funding",reversals:unknown})
  assert.deepEqual(m.fields(line).slice(-3).map(f=>f[1]),["Not recorded","Not recorded","Not recorded"])
  assert.match(m.compare([line,item(2)]).limits.join(),/unknown, not zero/)
  const csv=m.reportCSV(report(m.check([saved(line)],reply(line))))
  assert.equal(csv.split("Not recorded").length,4)
  const known=item(1,{kind:"funding",reversals:{source_rows:2,source_reductions:"0.00",source_increases:"1.00",reversals_known:true}})
  assert.deepEqual(m.fields(known).slice(-3).map(f=>f[1]),["2","$1.00","$0.00"])
})
test("a comparison states shared facts and refuses unlike amounts",()=>{
  const c=m.compare([item(1,{law_id:"118-1",amount:"5.00"}),item(2,{law_id:"118-1",amount:"3.50"})])
  assert.ok(c.common.includes("Items 1 and 2 name the same public law: 118-1."))
  assert.equal(c.difference,"-1.50")
  const d=m.compare([item(1),item(2,{measure:"N",basis:"doubtful"})])
  assert.equal(d.difference,null)
  assert.match(d.limits.join(),/must not be added/)
  assert.match(d.limits.join(),/not a confirmed relationship/)
})
test("a report escapes text, links official addresses only and withholds what is gone",()=>{
  const bad=item(1,{title:"<img src=x onerror=alert(1)>",source:{...item(1).source,public_url:"javascript:alert(1)"}})
  const real=item(2,{source:{...item(2).source,public_url:"https://api.usaspending.gov/api/v2/x"}}),lost=item(3,{title:"SECRET",amount:"77.00"})
  const page=m.reportHTML(report(m.check([saved(bad,{note:"</p><script>x</script>"}),saved(real),saved(lost)],reply(bad,real,lost.ref))),"d")
  assert.ok(!/<img|<script|href="javascript|SECRET|77\.00/.test(page))
  assert.equal(page.match(/<a /g).length,1)
  assert.match(page,/FICTIONAL DATA/)
  assert.match(page,/No longer available/)
  assert.match(m.reportHTML(report([],{dataset:"production"}),"d"),/PRIVATE WORKING PAPER.*not been cleared for publication/)
})
test("doubtful evidence has its own part of a report",()=>{
  const page=m.reportHTML(report(m.check([saved(item(1)),saved(item(2,{basis:"doubtful",doubts:["118-s-1"]}))],reply(item(1),item(2,{basis:"doubtful",doubts:["118-s-1"]})))),"d")
  assert.ok(page.indexOf("Record 1")<page.indexOf("Doubtful matches, not confirmed")&&page.indexOf("Doubtful matches, not confirmed")<page.indexOf("Record 2"))
})
test("a table cannot carry formulas, and every row has every column",()=>{
  const i=item(1,{amount:"-5.00",title:"=HYPERLINK(1)",detail:'say "hi", then'})
  const csv=m.reportCSV(report([...m.check([saved(i,{note:"+1"}),saved(item(2))],reply(i,item(2).ref))]))
  assert.ok(csv.includes(`"'=HYPERLINK(1)"`)&&csv.includes(`"'+1"`)&&csv.includes(`"-5.00"`)&&csv.includes('"say ""hi"", then"'))
  const widths=csv.trim().split("\r\n").map(l=>l.match(/"(?:[^"]|"")*"/g).length)
  assert.deepEqual(new Set(widths).size,1)
})
test("the digest follows the evidence and the notes, not the clock",()=>{
  const a=report(m.check([saved(item(1))],reply(item(1)))),b=report(m.check([saved(item(1),{note:"n"})],reply(item(1))))
  assert.equal(m.essence(a),m.essence({...a,made_at:"x",checked_at:"y"}))
  assert.notEqual(m.essence(a),m.essence(b))
})
test("a case file gives references and notes, never facts",()=>{
  const c={id:"1",title:"T",question:"Q",created_at:at,updated_at:at,items:[saved(item(1),{note:"n"})]}
  const text=m.writeFile([c],"synthetic"),[back]=m.readFile(text,"synthetic")
  assert.deepEqual(back.items,[{ref:"org|action|T1",added_at:at,note:"n",seal:"s1",snapshot:null}])
  assert.throws(()=>m.readFile(text,"production"),/fictional database/)
  const broken=change=>{const f=JSON.parse(text);change(f);return JSON.stringify(f)}
  for(const t of ["","[]","null","{}",broken(f=>f.version=2),broken(f=>f.cases={}),broken(f=>f.cases=[null]),broken(f=>f.cases[0].items[0].ref="x"),broken(f=>f.cases[0].items[0].ref="o|password|x"),
    broken(f=>f.cases[0].items[0].note=5),broken(f=>f.cases[0].items[0].added_at="soon"),broken(f=>f.cases[0].items.push(f.cases[0].items[0])),
    broken(f=>f.cases[0].items=Array(201).fill(f.cases[0].items[0])),broken(f=>f.cases=Array(101).fill(f.cases[0]))])
    assert.throws(()=>m.readFile(t,"synthetic"),Error,t.slice(0,60))
})
test("times are stated in UTC whatever offset the database uses",()=>{
  assert.equal(m.utc("2026-12-30T14:30:26.48-07:00"),"2026-12-30 21:30 UTC")
  assert.equal(m.utc("2026-12-30T21:30:26Z"),"2026-12-30 21:30 UTC")
})

const listing=(refresh,source={source:"USAspending",public_url:"https://example.invalid/list",request:null,retrieved_at:at,payload_sha256:"b".repeat(64)})=>
  ({role:"fund_code_accounts",record_type:"fund_code_listing",native_id:"XA",source,refresh})
const no={withheld_at:"2025-02-02T00:00:00Z",reason:"listing_total_differs",standing:"earlier_snapshot"}
test("a refused supporting record warns about the link and leaves the amount alone",()=>{
  const fine=item(1,{law_id:"118-1",supports:[listing(null)]}),stale=item(1,{law_id:"118-1",supports:[listing(no)]}),other=item(2,{law_id:"119-1",supports:[listing(null)]})
  const make=(...i)=>report(m.check(i.map(x=>saved(x.ref===fine.ref?fine:other)),reply(...i)))
  const r=make(stale,other),page=m.reportHTML(r,"d"),[head,first,second]=m.reportCSV(r).trim().split("\r\n").map(l=>l.match(/"(?:[^"]|"")*"/g).map(v=>v.slice(1,-1)))
  assert.deepEqual(r.items.map(c=>c.state),["unchanged","unchanged"])
  assert.match(page,/Earlier supporting records/)
  assert.doesNotMatch(page,/Earlier readings included/) // That warning is about amounts.
  assert.equal(page.match(/failed a completeness check/g).length,1)
  const at_=name=>[first,second].map(row=>row[head.indexOf(name)])
  assert.deepEqual(at_("refused_supporting_records"),["fund_code_listing XA",""])
  assert.deepEqual(at_("supporting_refusal_reason"),["listing_total_differs",""])
  assert.deepEqual(at_("refused_update"),["",""])
  assert.match(at_("supporting_records")[1],/b{64}/)
  assert.deepEqual(JSON.parse(m.reportJSON(r,"d")).items.map(i=>i.evidence.supports[0].refresh?.reason??null),["listing_total_differs",null])
  assert.match(m.compare([stale,other]).limits.join(),/supporting record from an earlier reading/)
  // The digest follows the refusal and returns with the recovery.
  assert.notEqual(m.essence(r),m.essence(make(fine,other)))
  assert.equal(m.essence(make(fine,other)),m.essence(make(item(1,{law_id:"118-1"}),other)))
})
test("both refusals can stand side by side, and a list never accepted says so",()=>{
  const both=item(1,{refresh:{record_type:"award_funding",withheld_at:at,reason:"award_control_unclear"},supports:[listing({...no,standing:"never_loaded"},null)]})
  const page=m.reportHTML(report(m.check([saved(both)],reply(both))),"d")
  assert.match(page,/Earlier readings included/)
  assert.match(page,/Earlier supporting records/)
  assert.match(page,/no reading was ever accepted/)
  assert.match(page,/Never accepted/)
})
test("a refused refresh changes the report digest and warns even if facts have not changed",()=>{
  const original=item(1),stale=item(1,{refresh:{record_type:"award_window",withheld_at:at,reason:"search_count_differs"}})
  const make=i=>report(m.check([saved(original)],reply(i)))
  const r=make(stale)
  assert.equal(r.items[0].state,"unchanged")
  assert.notEqual(m.essence(r),m.essence(make(original)))
  assert.match(m.reportHTML(r,"d"),/Earlier reading/)
  assert.match(m.reportCSV(r),/search_count_differs/)
  assert.match(m.reportJSON(r,"d"),/search_count_differs/)
  assert.doesNotMatch(m.reportHTML(make(original),"d"),/Earlier reading/)
})
