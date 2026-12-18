import { lazy, Suspense, useEffect, useRef, useState, type ReactNode } from 'react'
import './PolzaStudio.css'
import { publicModel } from './profileSupport'
import StudioVideoPanel, { type StudioRoute } from './studio/StudioVideoPanel'
import { useFlowDraft, saveFlow } from './studio/flowState'
import PolzaInputs, { QualityPicker, type ModelPicker } from './PolzaInputs'
import { ensureSessionRefreshedV2 } from './authV2'
import LockedStudioModels, { lockedStudioModels, type LockedStudioModel } from './studio/LockedStudioModels'

const CreativeWorkspace = lazy(()=>import('./creative/CreativeWorkspace'))

type Kind = 'image' | 'music' | '3d' | 'video' | 'tools'
export type Offer = {kind:string; metered?:boolean; frameAllowed?:boolean; uploads?:string[]; promptRequired?:boolean; defaults?:Record<string,unknown>; model:string; name:string; limit:number; quote:string; retail:string; tokens:number}
export type Job = {id:string; kind:string; answer?:string; settled?:boolean; model:string; status:string; prompt:string; files:string[]; tokens:number}
export type StudioPicker = ModelPicker & {
  external: string
  switchTo: (id: string) => void
  imagePrompt?: string
  refreshQuotes?: () => void
}
type Props = {kind:Kind; picker?:StudioPicker; route?:StudioRoute; children?:ReactNode; offline?:boolean; beginPreview?:()=>((url:string)=>void); preview?:(url:string,initial?:boolean)=>void; onVideo?:(available:boolean, loaded:boolean)=>void; textVideo?:boolean; frame?:string; account?:string; signIn?:()=>void; refresh?:()=>void}
const root='/api/polza/studio/'
const titles = {tools:'Разовый запрос, классификация и эмбеддинги', video:'Оживить кадр', image:'Ещё модели изображений', music:'Музыка, синтез и распознавание речи', '3d':'Создать 3D-модель'}
const hints = {tools:'Введите текст', video:'Опишите движение в кадре', image:'Опишите изображение', music:'Например, дождь по крыше и тихие шаги', '3d':'Например, настольная лампа с керамическим основанием и льняным абажуром'}

export default function PolzaStudio(props:Props){
  return <Workspace key={props.kind+':'+props.account+':'+props.textVideo} {...props}/>
}

async function localFrame(value:string){
  if(value.startsWith('data:image/'))return value
  const url=new URL(value,location.origin)
  if(url.origin!==location.origin||!/^\/(api\/)?media\//.test(url.pathname))throw Error()
  const response=await fetch(url,{cache:'no-store',redirect:'error'})
  if(!response.ok)throw Error()
  const blob=await response.blob()
  if(!blob.type.startsWith('image/')||blob.size>3150000)throw Error()
  return new Promise<string>((resolve,reject)=>{
    const reader=new FileReader()
    reader.onload=()=>resolve(String(reader.result))
    reader.onerror=reject
    reader.readAsDataURL(blob)
  })
}

const matches=(kind:Kind,value:string)=>kind===value||(kind==='tools'&&['embedding','classification','chat'].includes(value))
    ||(kind==='music'&&['tts','stt'].includes(value))

function Workspace({kind,picker,route,beginPreview,preview,onVideo,account,signIn,refresh,frame,textVideo,children,offline}:Props){
  const [uploads,setUploads]=useState<Record<string,string>>({})
  const [question,setQuestion]=useState('')
  const [offers,setOffers]=useState<Offer[]>([])
  const [locked,setLocked]=useState<LockedStudioModel[]>([])
  const [jobs,setJobs]=useState<Job[]>([])
  const requested=useRef<{id:string;open:(url:string)=>void}|null>(null)
  const newest=kind==='video'?jobs.find(j=>j.kind==='video'&&j.status==='completed'&&j.files.length)?.files[0]:undefined
  useEffect(()=>{
    if(newest)preview?.(root+'file/'+newest,true)
  },[newest,preview])
  const area='studio-'+kind+(kind==='video'?(textVideo?'-text':'-frame'):'')
  const remember=kind!=='tools' ? account : undefined
  const draft=useFlowDraft(area,remember)
  const [choice,setChoice]=useState(typeof draft.model==='string'?draft.model:'')
  const [localPrompt,setPrompt]=useState(typeof draft.prompt==='string'?draft.prompt:'')
  const prompt=picker?.imagePrompt ?? localPrompt
  useEffect(()=>{
    saveFlow(area,remember,{model:choice,prompt:localPrompt})
  },[area,remember,choice,localPrompt])
  const [version,setVersion]=useState(0)
  const [recovered,setRecovered]=useState(-1)
  const [loaded,setLoaded]=useState(false)
  const [catalogFailed,setCatalogFailed]=useState(false)
  const [historyFailed,setHistoryFailed]=useState(false)
  const [actionError,setError]=useState('')
  const error=actionError || (catalogFailed ? 'Не удалось загрузить модели. Попробуйте ещё раз.'
    : historyFailed ? 'Не удалось обновить историю. Повторите проверку перед запуском.' : '')
  const reload=()=>{
    setError('');setHistoryFailed(false);setCatalogFailed(false);setLoaded(false);setVersion(v=>v+1)
  }
  const [busy,setBusy]=useState(false)
  const running=useRef(false)
  const mutation=useRef(0)
  const refreshLatest=useRef(refresh)
  useEffect(()=>{refreshLatest.current=refresh},[refresh])
  useEffect(()=>{onVideo?.(offers.length>0,loaded)},[onVideo,offers.length,loaded])
  const creative=kind==='music'||kind==='3d'
  const standalone=picker?.external.startsWith('studio:')
  const selected=picker ? offers.find(item=>'studio:'+item.model===picker.external)
    : offers.find(item=>item.model===choice) ?? ((creative||kind==='video')&&choice?undefined:offers[0])
  const promptTooLong=!!selected && selected.promptRequired!==false && prompt.length > selected.limit
  const showingVideoInputs=kind==='video' && !!selected && (!route?.hasNative || route.studio)
  // Reset only a populated, hidden video form. The next render has no files.
  if(kind==='video' && !showingVideoInputs && Object.keys(uploads).length>0)setUploads({})
  const needsFrame=kind==='video'&&!textVideo
  const fields=(selected?.uploads||[]).filter(key=>kind!=='video'||key!=='images')
  const invalid=(!prompt.trim()&&selected?.promptRequired!==false)||fields.some(key=>!uploads[key])
    ||(selected?.kind==='classification'&&!question.trim())||(needsFrame&&!frame)
  const active=jobs.find(job=>['processing','submitting','review'].includes(job.status))
  const headers={'X-IZO-Studio-Owner':account||''}
  const cacheKey='izo.studio.pending.'+account+'.'+kind
  const [pending,setPending]=useState<string>(()=>{try{return sessionStorage.getItem(cacheKey)||''}catch{return ''}})

  // Do not race a generation in flight with a second history read of the same key.
  const recoveryKey=creative&&busy?'':pending
  const recovering=historyFailed||catalogFailed||!loaded||(recovered!==version&&!recoveryKey)
  useEffect(()=>{
    if(!account||offline)return
    const controller=new AbortController()
    const epoch=mutation.current
    const options={signal:controller.signal,headers:{'X-IZO-Studio-Owner':account,...(recoveryKey?{'X-IZO-Pending':recoveryKey}:{})},cache:'no-store' as const}
    let mounted=true
    const read=async (path:string)=>{
      const signal=AbortSignal.any([controller.signal,AbortSignal.timeout(path==='offers'?40000:15000)])
      let response=await fetch(root+path,{...options,signal})
      if(response.status===401 && await ensureSessionRefreshedV2() && !controller.signal.aborted){
        response=await fetch(root+path,{...options,signal})
      }
      if(!response.ok){
        if(response.status===409||response.status===401)refreshLatest.current?.()
        throw Error()
      }
      const value=await response.json()
      if(!Array.isArray(value?.items))throw Error()
      // Isolate broken offers. A damaged history must never acknowledge a pending submission.
      if(path==='offers'){
        const valid=value.items.filter((row:Offer)=>row && typeof row.kind==='string' && typeof row.model==='string'
          && row.model.trim() && typeof row.name==='string' && typeof row.quote==='string' && row.quote.length>0
          && Number.isFinite(row.tokens) && row.tokens>0 && Number.isFinite(row.limit) && row.limit>=0
          && (row.uploads==null || (Array.isArray(row.uploads) && row.uploads.every(v=>typeof v==='string'))))
        if(value.items.length && !valid.length)throw Error()
        if(mounted && !controller.signal.aborted){
          setLocked(lockedStudioModels(value.lockedItems).filter(row=>matches(kind,row.kind)
            && (kind!=='video'||row.videoModes.includes(textVideo?'text':'frame'))))
          setCatalogFailed(value.offersUnavailable===true)
        }
        return valid
      }
      for(const row of value.items){
        if(!row||typeof row.kind!=='string'||typeof row.model!=='string'||typeof row.id!=='string'
          ||typeof row.status!=='string'||!Array.isArray(row.files)||row.files.some((v:unknown)=>typeof v!=='string')
          ||typeof row.prompt!=='string')throw Error()
      }
      if(path==='history'&&value.accepted===true&&recoveryKey&&!controller.signal.aborted&&epoch===mutation.current){
        if(sessionStorage.getItem(cacheKey)===recoveryKey)sessionStorage.removeItem(cacheKey)
        setPending('')
        if(creative){setError('');refreshLatest.current?.()}
      }
      return value.items
    }

    const prices=read('offers').then(items=>{
      if(!mounted)return
      const list:Offer[]=items.filter((q:Offer)=>matches(kind,q.kind)&&(kind!=='video'||(textVideo
        ? q.metered&&!q.uploads?.length : !q.metered||q.frameAllowed||q.uploads?.includes('images'))))
      if(creative){
        const rank=(q:Offer)=>q.kind===kind?(q.uploads?.length?1:0):q.kind==='tts'?2:3
        list.sort((a,b)=>rank(a)-rank(b))
        setChoice(current=>current||list[0]?.model||'')
      }
      if(kind==='video')setChoice(current=>current||list[0]?.model||'')
      setOffers(list.map(item=>({...item,name:publicModel(item.name)})))
    }).catch(()=>{if(mounted){setCatalogFailed(true);setOffers([]);setLocked([])}}).finally(()=>{if(mounted)setLoaded(true)})
    const history=read('history').then(items=>{
      if(!mounted)return
      if(epoch===mutation.current)setJobs(items)
      setHistoryFailed(false)
      setRecovered(version)
    }).catch(()=>{if(mounted&&epoch===mutation.current)setHistoryFailed(true)})
    void Promise.allSettled([prices,history])
    return ()=>{mounted=false;controller.abort()}
  },[account,kind,version,textVideo,recoveryKey,cacheKey,offline,creative])

  useEffect(()=>{
    if(!account||offline||!active||!['processing','submitting'].includes(active.status))return
    const controller=new AbortController()
    let timer:number
    const poll=async()=>{
      try{
        const response=await fetch(root+'poll/'+active.id,{method:'POST',signal:controller.signal,headers:{'X-IZO-Studio-Owner':account}})
        if(!response.ok)throw Error()
        const job=await response.json()
        if(!controller.signal.aborted){
          mutation.current++
          setError('')
          setJobs(items=>items.map(item=>item.id===job.id?job:item))
          if(job.settled)refreshLatest.current?.()
          const request=requested.current
          if(request&&request.id===job.id&&job.status==='completed'&&job.files?.[0])request.open(root+'file/'+job.files[0])
        }
      }catch{
        if(!controller.signal.aborted){
          setError('Не удалось получить результат. Повторяем проверку статуса.')
          timer=window.setTimeout(poll,10000)
        }
      }
    }
    timer=window.setTimeout(poll,4000)
    return ()=>{window.clearTimeout(timer);controller.abort()}
  },[account,active,offline])

  async function submit(){
    if(!account||offline||picker?.disabled||!selected||invalid||running.current||active||recovering||promptTooLong)return
    running.current=true
    const open=beginPreview?.()
    setBusy(true)
    setError('')
    try{
      const input=needsFrame&&frame?await localFrame(frame):undefined
      if(needsFrame&&(!input||input.length>4200000)){setError('Выберите кадр до 3 МБ.');return}
      const files:Record<string,string>=Object.fromEntries(fields.map(key=>[key,uploads[key]]))
      if(input&&selected.uploads?.includes('images'))files.images=input
      if(Object.values(files).reduce((n,value)=>n+value.length,files.images?0:input?.length||0)>7500000){
        setError('Общий размер файлов превышает 5,6 МБ.');return
      }
      const key=pending||crypto.randomUUID()
      sessionStorage.setItem(cacheKey,key)
      setPending(key)
      const response=await fetch(root+'generate',{method:'POST',
        headers:{...headers,'Content-Type':'application/json','Idempotency-Key':key},
        body:JSON.stringify({
          frame:files.images?undefined:input,uploads:selected.metered?files:undefined,
          question:selected.kind==='classification'?question.trim():undefined,
          model:selected.model,prompt:selected.promptRequired===false?'':!creative&&kind!=='video'?prompt.trim():prompt.trim().replace(/[\r\n\t]+/g,' '),quote:selected.quote})})
      const data=await response.json()
      if(response.ok && data.id){
        mutation.current++
        setJobs(items=>[data,...items.filter(j=>j.id!==data.id)])
        if(open&&data.kind==='video'){
          requested.current={id:data.id,open}
          if(data.status==='completed'&&data.files?.[0])open(root+'file/'+data.files[0])
        }
        refresh?.()
      }else if(data.detail==='POLZA_STUDIO_FRAME')setError('Выберите изображение PNG, WebP или JPEG до 3 МБ.')
      else if(data.detail?.code==='social_verification_required')setError('Сначала подтвердите аккаунт в профиле.')
      else if(data.detail==='POLZA_STUDIO_OFFLINE')setError('Не удалось начать генерацию. Попробуйте позже.')
      else if(data.detail==='POLZA_STUDIO_ACCOUNT_CHANGED'){
        setError('Аккаунт изменился. Обновите страницу перед запуском.')
        refreshLatest.current?.()
        return
      }
      else if(data.detail==='POLZA_STUDIO_COMMAND_CHANGED'){
        setError('Запрос уже отправлен с другими данными. Обновите историю перед новым запуском.')
        setVersion(v=>v+1)
        return
      }
      else if(data.detail==='POLZA_STUDIO_IN_PROGRESS'){setError('Дождитесь завершения предыдущего задания.');setVersion(v=>v+1)}
      else if(response.status===402)setError('Недостаточно токенов на основном балансе.')
      else if(data.detail==='POLZA_STUDIO_PRICE_CHANGED'||data.detail==='POLZA_STUDIO_PLAN'){
        setError('Цена или доступ изменились. Проверьте условия перед новым запуском.')
        setVersion(v=>v+1)
      }else if(response.status===422)setError('Проверьте формат файлов, длину текста и уберите переносы строк.')
      else throw Error()
      sessionStorage.removeItem(cacheKey)
      setPending('')
    }catch{
      setVersion(v=>v+1)
      setError('Запуск не подтверждён. Проверьте историю. Повторите только исходный запрос с теми же файлами.')
    }
    finally{running.current=false;setBusy(false)}
  }

  const history=jobs.filter(item=>matches(kind,item.kind))
  const lockedList=account&&!offline&&loaded&&locked.length>0?<LockedStudioModels rows={locked}/>:undefined
  if(kind==='3d'||kind==='music')return <Suspense fallback={<div role="status">Открываем студию…</div>}>
    <CreativeWorkspace kind={kind} account={account} signIn={signIn} local={children} offline={!!offline}
      offers={offers} lockedModelLinks={lockedList} selected={selected} uploads={uploads} history={history} active={active} loaded={loaded} busy={busy}
      error={error} pending={!!pending} recovering={recovering} prompt={prompt} setPrompt={setPrompt}
      choose={id=>{
        const next=offers.find(item=>item.model===id)
        if(!next||next.kind!==selected?.kind||(next.promptRequired===false)!==(selected?.promptRequired===false))setPrompt('')
        setChoice(id);setUploads({})
        if(!recovering&&!pending)setError('')
      }}
      upload={(field,data)=>setUploads(old=>({...old,[field]:data}))}
      invalid={invalid} submit={()=>void submit()} reload={reload}/>
  </Suspense>
  if(kind==='video' && route)return <StudioVideoPanel route={route} offers={offers} lockedModelLinks={lockedList} selected={selected}
    jobs={history} active={active} busy={busy} loaded={loaded} pending={!!pending} prompt={prompt} fields={fields}
    needsImage={needsFrame&&!frame} catalogFailed={catalogFailed} error={error} textVideo={textVideo} preview={preview}
    blocked={busy||recovering||!!active||invalid||!selected||promptTooLong}
    change={id=>{setUploads({});setChoice(id);if(!recovering&&!pending)setError('')}} write={setPrompt}
    file={(field,value,message)=>{setUploads(old=>({...old,[field]:value}));setError(message||'')}}
    reload={reload} submit={()=>void submit()}/>
  const selector=picker && <QualityPicker {...picker} value={picker.external || picker.value}
    extra={lockedList?<>{picker.extra}{lockedList}</>:picker.extra}
    disabled={picker.disabled || busy || (!!pending && !!standalone)}
    tools={<button className="sq-refresh" type="button" disabled={busy || !loaded || picker.disabled} onClick={()=>{picker.refreshQuotes?.();reload()}}
      title="Обновить модели" aria-label="Обновить модели">↻</button>}
    rows={[...picker.rows,...offers.map(item=>({
      id:'studio:'+item.model, name:item.name, tokens:item.tokens,
      manualOnly:(kind==='tools' && (item.kind!=='chat' || picker.rows.length>0)) || !!item.uploads?.length,
      price:(item.metered?'до ':'')+item.tokens+' ток.'+(kind==='tools'?' · разово':''),
      pick:()=>{
        if (selected !== item) {setUploads({});setQuestion('');setError('')}
        picker.switchTo('studio:'+item.model)
      },
    }))]}/>
  if(picker && !standalone)return <>
    {selector}
    {children}
    {kind==='image' && historyFailed && !catalogFailed && !actionError ?
      <div role="status">
        <small>История разовых запросов недоступна. Локальная генерация от неё не зависит.</small>
        {account && !offline && <button type="button" disabled={busy} onClick={reload}>Повторить загрузку истории</button>}
      </div> : error && <small role="status">{error}</small>}
    {history.length>0 && <details className="pzs-workspace pzs-inline"><summary>История разовых запросов</summary>
      {history.map(job=><article key={job.id}><strong>{job.prompt}</strong>
        {job.answer && <p>{job.answer}</p>}
        {job.files.map(file=><a key={file} href={root+'file/'+file} download>Скачать</a>)}
      </article>)}
    </details>}
  </>
  if(!picker&&!offers.length&&!lockedList&&!history.length&&!pending&&!error)return null
  const content=<>
    {!account ? <button type="button" onClick={signIn}>Войти по почте</button>
    : !loaded ? <p>Проверяем доступные модели…</p>
    : !selected ? (error ? null : <p>{offers.length ? 'Модель больше недоступна. Выберите другую.' : 'Сейчас нет доступных моделей.'}</p>)
    : <>
      {picker ? (kind==='tools' && <strong>{selected.kind==='chat'?'Разовый запрос без истории диалога':selected.kind==='embedding'?'Эмбеддинг':'Классификация'}</strong>) : offers.length>1 ? <label>Модель<select value={selected.model} disabled={busy} onChange={e=>{setUploads({});if(kind!=='image')setPrompt('');setError('');setQuestion('');setChoice(e.target.value)}}>
        {offers.map(o=><option key={o.model} value={o.model}>{o.name}</option>)}
      </select></label> : <strong>{selected.name}</strong>}
      {selected.metered&&<small>Резерв до {selected.tokens} ток. · списание по фактической цене. {Object.entries(selected.defaults||{}).map(([k,v])=>k==='duration'?String(v)+' с':k==='resolution'?String(v):k+' '+String(v)).join(' · ')}</small>}
      <PolzaInputs key={selected.model} fields={fields} disabled={busy} onChange={(key,value,message)=>{
        setUploads(prev=>({...prev,[key]:value}));setError(message||'')
      }}/>
      {selected.kind==='classification'&&<label>Вопрос для оценки вероятности<input value={question} maxLength={240} disabled={busy} onChange={e=>setQuestion(e.target.value)}/></label>}
      {picker?.imagePrompt===undefined&&selected.promptRequired!==false&&<label>Описание<textarea rows={3} value={prompt} maxLength={selected.limit} disabled={busy} placeholder={textVideo?'Опишите сцену и движение камеры':hints[kind]} onChange={e=>setPrompt(e.target.value)}/></label>}
      {promptTooLong && <small>Сократите описание до {selected.limit} символов.</small>}
      <button className="pzs-submit" type="button" disabled={picker?.disabled||busy||recovering||!!active||invalid||promptTooLong} onClick={()=>void submit()}>
        {busy?'Отправляем…':recovering?'Проверить историю перед запуском':pending?'Проверить этот запрос':kind==='tools'?'Отправить':'Создать'} · {selected.metered?'до ':''}{selected.tokens} ток.
      </button>
    </>}
    {error && <p role="alert">{error}</p>}
    {active && <p role="status">{active.status==='review'?'Платёж и результат требуют сверки. Не повторяйте запуск.':'Задание выполняется…'}</p>}
    {!picker && account && <button type="button" disabled={busy} onClick={reload}>Обновить список и историю</button>}
    {history.length>0&&<h3>История</h3>}
    {history.map(job=><article key={job.id}>
      <strong>{job.prompt}</strong><small>{offers.find(o=>o.model===job.model)?.name || 'Результат'} · {job.status==='failed'?'Отказ · резерв возвращён':(job.settled?'Списано ':'')+job.tokens+' ток.'}</small>
      {job.answer&&<textarea readOnly aria-label="Результат" rows={5} value={job.answer}/>}
      {job.files.map(file=><div key={file}>
        {kind==='video'&&preview&&<button type="button" onClick={()=>preview(root+'file/'+file)}>Открыть в плеере</button>}
        {kind==='video'&&<video controls playsInline src={root+'file/'+file}/>}
        {kind==='image'&&<img src={root+'file/'+file} alt={job.prompt}/>}
        <a download href={root+'file/'+file}>Скачать {file.split('.').pop()?.toUpperCase()}</a>
      </div>)}
    </article>)}
  </>
  if(picker)return <>{selector}<div className="pzs-workspace pzs-inline sq-action">{content}</div></>
  return <details className="pzs-workspace pzs-inline" open={kind==='video'?true:undefined}><summary>{textVideo?'Видео по описанию':titles[kind]}</summary>{lockedList}{content}</details>
}
