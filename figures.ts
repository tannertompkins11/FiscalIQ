/** Exact arithmetic and wording for figures on screen. No React here, so node can test it. */
import {cents,fromCents} from "./casefile"

export type Key = "obligations"|"lobbying"|"contributions"
export type Amount = string|null
export const label:Record<Key,string> = {obligations:"Contract obligations",lobbying:"Lobbying expenses",contributions:"Affiliated PAC giving"}

const abs=(n:bigint)=>n<0n?-n:n
const group=(s:string)=>s.replace(/\B(?=(\d{3})+(?!\d))/g,",")
const plural=(n:number,one:string,many=one+"s")=>`${n} ${n===1?one:many}`

/** One unit for a whole column, so digits line up and sizes compare by eye. */
export type Unit = {name:string,short:string,cents:bigint,digits:number}
export function unitFor(values:Amount[]):Unit{
  const top=values.reduce((m,v)=>{const n=v===null?0n:abs(cents(v));return n>m?n:m},0n)
  if(top>=1_000_000_000n)return {name:"$ millions",short:"M",cents:100_000_000n,digits:1}
  if(top>=100_000_000n)return {name:"$ millions",short:"M",cents:100_000_000n,digits:2}
  if(top>=100_000n)return {name:"$ thousands",short:"K",cents:100_000n,digits:1}
  return {name:"$",short:"",cents:100n,digits:2}
}
/** A value too small for the unit reads as "<0.1", never as zero. */
export function inUnit(amount:string,u:Unit,signed=false){
  const n=cents(amount),step=u.cents/10n**BigInt(u.digits),whole=(abs(n)+step/2n)/step
  const sign=n<0n?"−":signed&&n>0n?"+":""
  if(whole===0n&&n!==0n)return `${sign}<0.${"1".padStart(u.digits,"0")}`
  const s=whole.toString().padStart(u.digits+1,"0")
  return sign+group(s.slice(0,-u.digits))+"."+s.slice(-u.digits)
}

export type Change = {delta:string,percent:string|null}
/** A percentage needs a positive base and a result that is not negative. Otherwise only the dollar change is stated. */
export function change(now:Amount,before:Amount):Change|null{
  if(now===null||before===null)return null
  const a=cents(now),b=cents(before),d=a-b
  if(b<=0n||a<0n)return {delta:fromCents(d),percent:null}
  const tenths=(abs(d)*1000n+b/2n)/b,sign=tenths===0n?"":d<0n?"−":"+"
  if(d!==0n&&tenths===0n)return {delta:fromCents(d),percent:d<0n?"−<0.1%":"+<0.1%"}
  if(d<0n&&a>0n&&tenths===1000n)return {delta:fromCents(d),percent:">−100%"}
  return {delta:fromCents(d),percent:`${sign}${group((tenths/10n).toString())}.${tenths%10n}%`}
}
export function share(part:Amount,total:Amount){
  if(part===null||total===null||cents(total)<=0n||cents(part)<0n)return null
  if(cents(part)>cents(total))return null
  const t=(cents(part)*1000n+cents(total)/2n)/cents(total)
  if(t===0n&&cents(part)>0n)return "<0.1%"
  if(t===1000n&&cents(part)<cents(total))return ">99.9%"
  return `${t/10n}.${t%10n}%`
}
export const add=(values:Amount[])=>{const v=values.filter(x=>x!==null);return v.length?fromCents(v.reduce((n,x)=>n+cents(x),0n)):null}
export const size=(v:Amount)=>v===null?0:Number(v)

export type Row = {id:string,name:string,sector:string,now:Record<Key,Amount>,before:Record<Key,Amount>,
  /** Why a figure is incomplete, by measure, for the year shown and the year before. */
  partial:Partial<Record<Key,string>>,partialBefore:Partial<Record<Key,string>>}
export const comparable=(r:Row,k:Key)=>r.now[k]!==null&&r.before[k]!==null&&!r.partial[k]&&!r.partialBefore[k]

/** Organizations that make a year-over-year change in the total unsafe: covered in part, or reported in one year only. */
export const loose=(rows:Row[],k:Key)=>rows.filter(r=>!(r.now[k]===null&&r.before[k]===null)&&!comparable(r,k)).length

/** Competition ranking. Equal amounts share a rank and say so. A missing amount has no rank. */
export function ranks(rows:Row[],k:Key){
  const out=new Map<string,string>()
  for(const r of rows){
    if(r.now[k]===null)continue
    const mine=cents(r.now[k]),others=rows.filter(o=>o.id!==r.id&&o.now[k]!==null).map(o=>cents(o.now[k]!))
    out.set(r.id,`${others.filter(o=>o>mine).length+1}${others.some(o=>o===mine)?"=":""}`)
  }
  return out
}
/** Shares only when the rows add up to the total and none is negative: a PAC tied to two organizations counts in both rows. */
export function shareable(rows:Row[],k:Key,total:Amount){
  const sum=add(rows.map(r=>r.now[k]))
  return total!==null&&sum!==null&&cents(sum)===cents(total)&&rows.every(r=>r.now[k]===null||cents(r.now[k]!)>=0n)
}
export const reportedOnly=(rows:Row[],k:Key)=>rows.some(r=>r.now[k]===null||r.partial[k])

/** The first sentence of the page: who leads, by how much, and what weakens the comparison. */
export function headline(rows:Row[],k:Key,total:Amount){
  const known=rows.filter(r=>r.now[k]!==null).sort((a,b)=>Number(cents(b.now[k]!)>cents(a.now[k]!))-Number(cents(b.now[k]!)<cents(a.now[k]!)))
  if(!known.length)return "No organization has a reported amount for this selection."
  const u=unitFor(known.map(r=>r.now[k])),first=known[0],tied=known.filter(r=>cents(r.now[k]!)===cents(first.now[k]!))
  const figure=(v:string)=>{const s=inUnit(v,u);return (s[0]==="−"?"−$"+s.slice(1):"$"+s)+u.short}
  const part=shareable(rows,k,total)?share(first.now[k],total):null
  const lead=known.length===1?`${first.name} reported ${figure(first.now[k]!)}.`
    :tied.length>1?`${tied.length} organizations share the lead at ${figure(first.now[k]!)}.`
    :`${first.name} leads ${known.length} organizations with ${figure(first.now[k]!)}${part?`, ${part} of the ${reportedOnly(rows,k)?"reported ":""}total`:""}.`
  const missing=rows.length-known.length,partial=rows.filter(r=>r.partial[k]).length
  const gaps=[missing&&`${plural(missing,"organization has","organizations have")} no reported amount.`,
    partial&&`${plural(partial,"organization has","organizations have")} partial coverage, so ${partial===1?"its rank":"their ranks"} may change.`]
  return [lead,...gaps.filter(Boolean)].join(" ")
}

/** Where zero sits and how wide a bar is, in percent of the track. The prior year shares the scale. */
export function scale(values:number[]){
  const top=Math.max(0,...values),bottom=Math.min(0,...values),span=top-bottom||1
  const at=(v:number)=>(v-bottom)/span*100
  return {zero:at(0),at,left:(v:number)=>Math.min(at(v),at(0)),width:(v:number)=>Math.abs(at(v)-at(0))}
}
