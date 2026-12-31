import assert from "node:assert/strict"
import {mkdtempSync,rmSync} from "node:fs"
import {tmpdir} from "node:os"
import {join} from "node:path"
import test from "node:test"
import {pathToFileURL} from "node:url"
import {buildSync} from "esbuild"

const dir=mkdtempSync(join(tmpdir(),"figures-"))
buildSync({entryPoints:["figures.ts"],bundle:true,format:"esm",outfile:join(dir,"figures.mjs")})
const m=await import(pathToFileURL(join(dir,"figures.mjs")).href)
test.after(()=>rmSync(dir,{recursive:true}))
const row=(id,now,before=null,partial={})=>({id,name:id,sector:"s",now:{obligations:now,lobbying:null,contributions:null},before:{obligations:before,lobbying:null,contributions:null},partial,partialBefore:{}})

test("one unit per column, with exact rounding above the safe integer range",()=>{
  const u=m.unitFor(["483000000.00","91000000.00",null])
  assert.equal(u.name,"$ millions")
  assert.equal(m.inUnit("483000000.00",u),"483.0")
  assert.equal(m.inUnit("-96650000.00",u),"−96.7")
  assert.equal(m.inUnit("33000000.00",u,true),"+33.0")
  assert.equal(m.inUnit("90071992547409930000.49",u),"90,071,992,547,409.9")
  assert.equal(m.unitFor(["90000.00"]).name,"$ thousands")
  assert.equal(m.unitFor([null]).name,"$")
})
test("a tiny amount is never shown as zero",()=>{
  const u=m.unitFor(["483000000.00"])
  assert.equal(m.inUnit("0.01",u),"<0.1")
  assert.equal(m.inUnit("-0.01",u),"−<0.1")
  assert.equal(m.inUnit("0.00",u),"0.0")
})
test("no percentage from a zero, negative or missing base",()=>{
  assert.deepEqual(m.change("150.00","100.00"),{delta:"50.00",percent:"+50.0%"})
  assert.deepEqual(m.change("90.00","100.00"),{delta:"-10.00",percent:"−10.0%"})
  assert.deepEqual(m.change("100.00","100.00"),{delta:"0.00",percent:"0.0%"})
  for(const [a,b] of [["5.00","0.00"],["5.00","-1.00"],["-5.00","10.00"]])assert.equal(m.change(a,b).percent,null)
  assert.equal(m.change(null,"1.00"),null)
  assert.equal(m.change("1.00",null),null)
})
test("ties share a rank and a missing amount has none",()=>{
  assert.deepEqual([...m.ranks([row("a","5.00"),row("b","5.00"),row("c","1.00"),row("d",null)],"obligations")],[["a","1="],["b","1="],["c","3"]])
})
test("shares need rows that add up and are not negative",()=>{
  assert.equal(m.shareable([row("a","5.00"),row("b","5.00")],"obligations","10.00"),true)
  assert.equal(m.shareable([row("a","5.00"),row("b","5.00")],"obligations","5.00"),false)
  assert.equal(m.shareable([row("a","15.00"),row("b","-5.00")],"obligations","10.00"),false)
  assert.equal(m.share("1.00","3.00"),"33.3%")
})
test("the headline names ties, gaps and partial coverage",()=>{
  assert.match(m.headline([row("Vale","483000000.00"),row("Bay","91000000.00")],"obligations","574000000.00"),/^Vale leads 2 organizations with \$483\.0M, 84\.1% of the total\.$/)
  assert.match(m.headline([row("a","5.00"),row("b","5.00")],"obligations","10.00"),/^2 organizations share the lead at \$5\.00\.$/)
  const weak=m.headline([row("a","5.00",null,{obligations:"x"}),row("b","4.00",null,{obligations:"x"}),row("c",null)],"obligations","9.00")
  assert.match(weak,/1 organization has no reported amount\. 2 organizations have partial coverage, so their ranks may change\.$/)
  assert.equal(m.headline([row("a",null)],"obligations",null),"No organization has a reported amount for this selection.")
})
test("a total has a safe change only when every organization is comparable",()=>{
  const full=row("a","5.00","4.00")
  assert.equal(m.loose([full,row("b",null,null)],"obligations"),0)
  assert.equal(m.loose([full,row("b","5.00","4.00",{obligations:"x"})],"obligations"),1)
  assert.equal(m.loose([full,row("b","5.00",null)],"obligations"),1)
  assert.match(m.headline([full,row("b","4.00","4.00",{obligations:"x"})],"obligations","9.00"),/55\.6% of the reported total\./)
})
test("bars grow from zero in both directions",()=>{
  const s=m.scale([100,-100])
  assert.equal(s.zero,50);assert.equal(s.left(-100),0);assert.equal(s.width(-100),50);assert.equal(s.left(100),50)
  assert.equal(m.scale([]).width(0),0)
})

test("small nonzero movements keep their direction and near-total shares remain distinguishable",()=>{
  assert.equal(m.change("1000.01","1000.00").percent,"+<0.1%")
  assert.equal(m.change("999.99","1000.00").percent,"−<0.1%")
  assert.equal(m.change("0.01","1000.00").percent,">−100%")
  assert.equal(m.share("0.01","1000.00"),"<0.1%")
  assert.equal(m.share("999.99","1000.00"),">99.9%")
  assert.equal(m.share("1000.00","1000.00"),"100.0%")
  assert.equal(m.share("1000.01","1000.00"),null)
})
test("matching dollars with leading zeros tie, and a missing row changes the denominator label",()=>{
  const rows=[row("a","01.00"),row("b","1.00")]
  assert.match(m.headline(rows,"obligations","2.00"),/share the lead/)
  assert.equal(m.shareable(rows,"obligations","02.00"),true)
  assert.match(m.headline([row("A","4.00"),row("B","6.00"),row("C",null)],"obligations","10.00"),/of the reported total/)
})
