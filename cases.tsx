import {useState,useSyncExternalStore} from "react"
import {MAX_CASES,MAX_ITEMS,check,readFile,writeFile,type Case,type CaseFile,type Checked,type Dataset,type Reply,type Saved} from "./casefile"
export {money} from "./casefile"

/** Cases live in this browser only. The API stays read-only and never learns about them. */
type Store = {dataset:Dataset|null,cases:Case[],active:string,problem:string,locked?:boolean}
let store:Store={dataset:null,cases:[],active:"",problem:""}
const listeners=new Set<()=>void>()
const slot=(d:Dataset)=>`fiscaliq.cases.${d}`
const tell=(next:Store)=>{store=next;listeners.forEach(f=>f())}
const now=()=>new Date().toISOString()

function read(dataset:Dataset){
  let text:string|null=null
  try{text=localStorage.getItem(slot(dataset))}catch{return {cases:[],problem:"This browser does not let the page save cases. They will be lost when it closes. Export them to keep them."}}
  if(!text)return {cases:[],problem:""}
  try{
    readFile(text,dataset) // Checks the shape. The snapshots it drops are taken from the same text below.
    return {cases:(JSON.parse(text) as CaseFile).cases,problem:""}
  }catch{
    const aside=`${slot(dataset)}.damaged.${Date.now()}`
    try{localStorage.setItem(aside,text);localStorage.removeItem(slot(dataset))}
    catch{return {cases:[],locked:true,problem:`Saved cases could not be read, and there is no room to set them aside. They stay in this browser as ${slot(dataset)}. Changes made now are not saved. Export them to keep them.`}}
    return {cases:[],problem:`Saved cases could not be read. They were set aside in this browser as ${aside}.`}
  }
}
export function openCases(dataset:Dataset){
  if(store.dataset===dataset)return
  const found=read(dataset)
  tell({dataset,active:found.cases[0]?.id??"",...found})
  // Another tab may change the same cases. The latest saved state wins in both.
  addEventListener("storage",e=>{if(e.key===slot(dataset)){const found=read(dataset),cases=found.cases;tell({...store,locked:false,...found,active:cases.some(c=>c.id===store.active)?store.active:cases[0]?.id??""})}})
}
function save(cases:Case[],active=store.active){
  let problem=""
  if(store.locked)return tell({...store,cases,active}) // Never write over cases that could not be read.
  try{localStorage.setItem(slot(store.dataset!),writeFile(cases,store.dataset!))}catch{problem="The last change could not be saved in this browser. Export the case to keep it."}
  tell({...store,cases,active,problem})
}
export const useCases=()=>useSyncExternalStore(f=>{listeners.add(f);return ()=>listeners.delete(f)},()=>store)
export const choose=(active:string)=>tell({...store,active})
export function create(title:string){
  if(store.cases.length>=MAX_CASES)throw Error(`A browser can hold ${MAX_CASES} cases. Delete or export one first`)
  const id=crypto.randomUUID(),at=now()
  save([{id,title,question:"",created_at:at,updated_at:at,items:[]},...store.cases],id)
}
export const edit=(id:string,change:(c:Case)=>Partial<Case>)=>save(store.cases.map(c=>c.id===id?{...c,...change(c),updated_at:now()}:c))
export function drop(id:string){const cases=store.cases.filter(c=>c.id!==id);save(cases,cases[0]?.id??"")}

/** Ask the database for the present state of these references. Any gap in the answer is an error, never an empty result. */
export async function present(refs:string[]):Promise<Reply>{
  const all:Reply={dataset:store.dataset!,checked_at:now(),items:[]}
  for(let n=0;n<refs.length;n+=50){
    const r=await fetch(`/api/items?${new URLSearchParams(refs.slice(n,n+50).map(ref=>["ref",ref]))}`,{cache:"no-store"})
    if(!r.ok)throw Error(`Request failed (${r.status})`)
    const part=await r.json() as Reply
    if(part.dataset!==store.dataset)throw Error("The database behind this page has changed. Reload the page")
    all.items.push(...part.items)
    if(!n)all.checked_at=part.checked_at
  }
  return all
}
export async function add(ref:string){
  const {items:[found]}=await present([ref])
  if(!found?.available||!found.item)throw Error("This record is not available")
  if(!store.active)create("My first case")
  const c=store.cases.find(c=>c.id===store.active)!
  if(c.items.some(i=>i.ref===ref))return
  if(c.items.length>=MAX_ITEMS)throw Error(`A case can hold ${MAX_ITEMS} items`)
  edit(c.id,c=>({items:[...c.items,{ref,added_at:now(),note:"",seal:found.item!.seal,snapshot:found.item}]}))
}
export const accept=(id:string,c:Checked)=>edit(id,k=>({items:k.items.map(i=>i.ref===c.saved.ref&&c.item?{...i,seal:c.item.seal,snapshot:c.item}:i)}))
export async function verify(c:Case){const reply=await present(c.items.map(i=>i.ref));return {checked_at:reply.checked_at,items:check(c.items,reply)}}
export async function importFile(text:string){
  const cases=readFile(text,store.dataset!)
  if(store.cases.length+cases.length>MAX_CASES)throw Error(`A browser can hold ${MAX_CASES} cases`)
  const found=new Map((await present([...new Set(cases.flatMap(c=>c.items.map(i=>i.ref)))])).items.map(r=>[r.ref,r.item]))
  // A seal from the file is kept, so a fact that has changed since shows as changed. Its old values are not trusted.
  const fresh=cases.map(c=>({...c,id:crypto.randomUUID(),items:c.items.map((i):Saved=>{const item=found.get(i.ref)??null;return {...i,snapshot:item?.seal===i.seal?item:null}})}))
  save([...fresh,...store.cases],fresh[0]?.id??store.active)
  return fresh.length
}

export function SaveButton({item,name}:{item:string,name:string}){
  const {cases,active,dataset}=useCases(),[state,S]=useState(""),c=cases.find(c=>c.id===active)
  if(!dataset)return null
  if(c?.items.some(i=>i.ref===item))return <span className="saved">In case</span>
  return <button className="save" disabled={state==="…"} aria-label={`Save ${name} to ${c?`case ${c.title}`:"a new case"}`} title={state} onClick={async()=>{
    S("…")
    try{await add(item);S("")}catch(e){S(e instanceof Error?e.message:"Request failed")}
  }}>{state&&state!=="…"?`Not saved. ${state}`:"Save to case"}</button>
}
