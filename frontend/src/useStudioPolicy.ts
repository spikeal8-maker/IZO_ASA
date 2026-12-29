import { useEffect, useRef, useState } from 'react'
import type { CatalogBusinessRow } from './polzaCatalogBusiness'
import { adminFetch } from './adminApi'

export type Entry = {
  revision: string
  plans: string[]
  enabled: boolean
  current: boolean
  blockedBy?: string
  quote: { kind?:string;profile?:{operation?:string;uploads?:string[];frame?:boolean;defaults?:{duration?:number|string;resolution?:string}}; cost: string; retail: string; tokens: number; margin: number } | null
}
type Data = { models: Record<string, Entry>; runtime: string; videoModes?:{text:boolean;frame:boolean} }

function withReadiness(entry:Entry,modes:Data['videoModes']){
  const profile=entry.quote?.profile
  if(!modes||(entry.quote?.kind!=='video'&&profile?.operation!=='video')||entry.blockedBy)return entry
  if(!modes.text)return {...entry,blockedBy:'Обработчик не подтвердил продажи видео'}
  if((!profile?.operation||profile.uploads?.length)&&!modes.frame)return {...entry,blockedBy:'Обработка кадров выключена'}
  return entry
}

const endpoint = '/admin/polza/studio-policy'

export function useStudioPolicy(revision: number, margin?: number) {
  const [snapshot, setSnapshot] = useState<{key: string; data: Data} | null>(null)
  const [failure,setFailure]=useState('')
  const [attempt, setAttempt] = useState(0)
  const key = [revision,margin,attempt].join('/')
  const generation = useRef(0)
  async function verify(saved: Map<string,Entry>) {
    // One readiness check for the entire batch. Never use a pre-save health snapshot.
    const sequence = generation.current
    const uncertain = 'Выбор сохранён. Проверьте подключение повторно.'
    let fresh: Data | undefined
    try {
      const response = await adminFetch(endpoint,{cache:'no-store',signal:AbortSignal.timeout(40000)})
      if(response.ok) {
        const data = await response.json() as Data
        if(data?.models && data.runtime) fresh = data
      }
    } catch { /* The write was acknowledged. Do not retry it. */ }
    if(sequence!==generation.current)return saved.size
    const updates:Record<string,Entry> = {}
    let limited=0, conflict=false
    for(const [id,entry] of saved){
      const current=fresh?.models[id]
      const changed=!current || current.revision!==entry.revision
      const verified=current ? withReadiness(current,fresh?.videoModes) : {...entry,blockedBy:uncertain}
      updates[id]=verified
      if(changed)conflict=true
      if(changed || (entry.enabled && (fresh?.runtime!=='ready'||verified.blockedBy||!verified.current||!verified.enabled)))limited++
    }
    setSnapshot(old=>{
      if(!old||old.key!==key)return old
      const data={...old.data,runtime:fresh?.runtime??'unknown',videoModes:fresh?.videoModes,
        models:{...old.data.models,...updates}}
      return {key,data}
    })
    setFailure(fresh&&!conflict?'':key)
    return limited
  }
  useEffect(() => {
    const active = ++generation.current
    const controller = new AbortController()
    const timer=window.setTimeout(()=>{controller.abort();setFailure(key)},40000)
    void adminFetch(endpoint, {signal: controller.signal, cache:'no-store'}).then(async response => {
      if (!response.ok) throw Error()
      const data = await response.json() as Data
      if (!data?.models) throw Error()
      for(const [id,entry] of Object.entries(data.models))data.models[id]=withReadiness(entry,data.videoModes)
      if (!controller.signal.aborted){setFailure('');setSnapshot({key,data})}
    }).catch(() => {if(!controller.signal.aborted)setFailure(key)})
      .finally(()=>clearTimeout(timer))
    return () => {generation.current=active+1;clearTimeout(timer);controller.abort()}
  }, [key])
  return {verify,failed:failure===key,data: snapshot?.key === key ? snapshot.data : null, reload: (model:string,entry?:Entry) => {
    if (!entry) {setAttempt(n => n+1);return}
    return verify(new Map([[model,entry]]))
  }}
}

export type Selection = {enabled:boolean; plans:string[]; revision:string; changed:boolean}
type CatalogAccess = {autoRefresh:boolean;catalogChat:boolean;selections:Record<string,Selection>; archive:CatalogBusinessRow[]; catalogRevision:number}

export function useCatalogAccess(revision:number){
  const [snapshot,setSnapshot]=useState<CatalogAccess|null>(null)
  const [failed,setFailed]=useState(false)
  const [retry,setRetry]=useState(0)
  useEffect(()=>{
    const controller=new AbortController()
    const timer=window.setTimeout(()=>{controller.abort();setFailed(true)},15000)
    void adminFetch('/admin/polza/catalog-access',{signal:controller.signal,cache:'no-store'}).then(async response=>{
      if(!response.ok)throw Error()
      const data=await response.json()
      if(controller.signal.aborted)return
      if(data.selections && data.catalogRevision===revision && Array.isArray(data.archive)){
        setSnapshot(data)
        setFailed(false)
      }else if(data.selections)throw Error()
    }).catch(()=>{if(!controller.signal.aborted)setFailed(true)})
      .finally(()=>clearTimeout(timer))
    return ()=>{clearTimeout(timer);controller.abort()}
  },[revision,retry])
  const data=snapshot?.catalogRevision===revision?snapshot:null
  return {data,failed,reload:()=>setRetry(n=>n+1),update:(id:string,entry:Selection)=>{
    setSnapshot(old=>old?.catalogRevision===revision?{...old,selections:{...old.selections,[id]:entry}}:old)
  }}
}
