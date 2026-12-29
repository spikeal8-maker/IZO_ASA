import type {ReactNode} from 'react'
import { CatalogSupplierRates } from './adminPolzaCatalogMatrix'
import { useEffect, useRef, useState } from 'react'
import { adminFetch } from './adminApi'
import { parseRubScaled, providerRubLabel, type CatalogBusinessRow } from './polzaCatalogBusiness.ts'
import { formatRubTwoDecimals, parseMarginPercent, proposedKopecks, suggestedKopeckLabel } from './polzaAdminQuote.ts'

const tiers = [['free','Free'],['mini','Мини'],['plus','Плюс'],['pro','Про'],['business','Бизнес']] as const
type Tier = typeof tiers[number][0]
type Policy = {enabled: boolean; plans: Tier[]; retailRub: string; supplierCapRub?: string}
type State = {revision: string; policy: Policy; model: string; supplierRub?: string | null; maximumKnownRub?: string | null; routeReady?: boolean; runtimeState?: string}
type PolicyEditor = {state: State | null; draft: Policy | null; catalogue: number | null}
const dirtyPolicy = (state: State | null, draft: Policy | null) =>
  !!state && !!draft && (draft.enabled !== state.policy.enabled || draft.plans.join(',') !== state.policy.plans.join(','))
const POLICY_LOAD_TIMEOUT_MS = 8_000
const errors: Record<string,string> = {
  POLZA_IMAGE_CONFIG_STALE:'Настройки изменились в другой вкладке. Можно сбросить черновик и обновить строку.',
  POLZA_MEDIA_SUPPLIER_PRICE_CHANGED:'Цена поставщика изменилась. Проверьте новый расчёт и нажмите «Применить».',
  POLZA_MEDIA_REPRICE_SEPARATE:'Примените новую цену отдельно от показа и тарифов.',
  POLZA_IMAGE_ROUTE_DISABLED:'Генерация этой моделью ещё не включена.',
  POLZA_MEDIA_ECONOMY_UNAVAILABLE:'Не подтверждён курс токена ИЗО.',
  POLZA_MEDIA_SUPPLIER_PRICE_UNCONFIRMED:'Не подтверждена цена поставщика.',
  POLZA_IMAGE_ABOVE_CONFIGURED_PRICE:'Цена поставщика выше сохранённого предела.',
  VIDEO_POLICY_STALE:'Настройки изменились в другой вкладке. Можно сбросить черновик и обновить строку.',
  VIDEO_POLICY_UNCONFIRMED:'Не подтверждена цена или доступность видео.',
}
// Runtime-only blocker notes; independent of price, margin and saved visibility.
const runtimeNotes: Record<string,string> = {
  image_disabled:'Обработка изображений выключена',
  key_missing:'Ключ Polza не настроен',
  qa_only:'Доступ только тестовому аккаунту',
  worker_disabled:'Видеогенерация не включена',
  sales_disabled:'Продажи видео выключены',
  relay_not_ready:'Подключение не готово',
  ready:'Подключение готово',
}
function VideoDurationPreview({ row, margin }: { row: CatalogBusinessRow; margin: bigint | null }) {
  const data = row.catalogVideoDurationExample
  const [picked, setPicked] = useState<number | null>(null)
  if (data?.route !== 'mie' || data.mode !== 'text_to_video' || data.refs !== 0 ||
      !Number.isInteger(data.minSeconds) || !Number.isInteger(data.maxSeconds) ||
      data.minSeconds < 1 || data.maxSeconds > 120 || data.minSeconds > data.maxSeconds ||
      !Array.isArray(data.rates) || data.rates.length !== 2) return null
  const seconds = picked !== null && picked >= data.minSeconds && picked <= data.maxSeconds ? picked : data.minSeconds
  const values = ['480p', '720p'].map(resolution => {
    const matches = data.rates.filter(rate => rate?.resolution === resolution)
    const perSecond = matches.length === 1 ? parseRubScaled(matches[0].rubPerSecond) : null
    if (perSecond === null || perSecond <= 0n) return null
    const base = perSecond * BigInt(seconds)
    return { resolution, base: formatRubTwoDecimals(base), sale: suggestedKopeckLabel(base, margin) }
  })
  if (values.some(value => value === null)) return null
  return <details className="polza-video-duration-preview">
    <summary>Ориентир: 480p и 720p</summary>
    <label>Длительность для расчёта, с <select value={seconds} onChange={event => setPicked(Number(event.target.value))}>
      {Array.from({ length: data.maxSeconds - data.minSeconds + 1 }, (_, index) => data.minSeconds + index)
        .map(n => <option key={n} value={n}>{n}</option>)}
    </select></label>
    <small>Видео по тексту · MIE · без исходников · не применяется к списаниям</small>
    {values.map(value => value && <div key={value.resolution}><small>{value.resolution} · закупка {value.base}</small><br />Продажа {value.sale ?? '—'}</div>)}
  </details>
}

export function AdminPolzaMediaPolicyRow({media,row,supplierDate,busy,marginInput,catalogRevision,onDirtyChange,picker,report}: {
  picker:ReactNode; report:(id:string,n:State|null)=>void
  media:'image'|'video'; row:CatalogBusinessRow; supplierDate:string
  busy:boolean; marginInput:string; catalogRevision:number; onDirtyChange:(model:string,dirty:boolean)=>void
}) {
  const video=media==='video', model='polza:'+row.upstreamId
  const route='/admin/polza/'+media+'-policy'+(!video&&model!=='polza:bytedance/seedream-4'?'?model='+encodeURIComponent(model):'')
  const [{state,draft,catalogue},setEditor]=useState<PolicyEditor>({state:null,draft:null,catalogue:null})
  const [notice,setNotice]=useState('')
  const [conflicted,setConflicted]=useState(false)
  const [policyLoad,setPolicyLoad]=useState<'loading'|'ready'|'failed'>('loading')
  const [policyAttempt,setPolicyAttempt]=useState(0)
  const [saving,setSaving]=useState(false)
  const running=useRef(false)
  const readEpoch=useRef(0)
  const dirty=dirtyPolicy(state,draft)
  const refreshing=catalogue!==catalogRevision
  function setDraft(next:Policy){
    if (busy || saving || conflicted || refreshing || !state || running.current) return
    if (state.policy.enabled && !next.plans.length) next={...next,enabled:false}
    setEditor(current=>({...current,draft:next}))
    setNotice('')
    // Confirm only a complete access change. Repricing remains a separate action.
    if (!dirtyPolicy(state,next) || (!state.policy.enabled && !next.enabled)) return
    if (next.enabled && (!next.plans.length || state.routeReady===false || cost===null || !(current || suggested))) return
    void save(next)
  }
  useEffect(()=>onDirtyChange(model,dirty),[model,dirty,onDirtyChange])
  useEffect(()=>{
    const controller=new AbortController()
    const epoch=++readEpoch.current
    const isCurrent=()=>!controller.signal.aborted && epoch===readEpoch.current && !running.current
    const timeout=setTimeout(()=>{
      if(isCurrent()){setPolicyLoad('failed');report(row.upstreamId,null)}
      controller.abort()
    }, POLICY_LOAD_TIMEOUT_MS)
    void adminFetch(route,{signal:controller.signal}).then(async res=>{
      if(!res.ok) throw Error()
      const next:State=await res.json()
      if(next.model!==model) throw Error()
      if(!isCurrent())return
      setEditor(current=>{
        // Fetch newer economics, but never rebase an unsaved policy on a concurrent write.
        if(current.state && dirtyPolicy(current.state,current.draft)){
          const {supplierRub,maximumKnownRub,routeReady,runtimeState}=next
          return {state:{...current.state,supplierRub,maximumKnownRub,routeReady,runtimeState},draft:current.draft,catalogue:catalogRevision}
        }
        return {state:next,draft:next.policy,catalogue:catalogRevision}
      })
      report(row.upstreamId,next)
      setPolicyLoad('ready')
    }).catch(()=>{if(isCurrent()){setPolicyLoad('failed');report(row.upstreamId,null)}})
      .finally(()=>clearTimeout(timeout))
    return ()=>{clearTimeout(timeout);controller.abort()}
  },[route,model,policyAttempt,catalogRevision,report,row.upstreamId])

  const supplier=video ? state?.maximumKnownRub : state?.supplierRub
  const cost=typeof supplier==='string' ? parseRubScaled(providerRubLabel(supplier)) : null
  const margin=parseMarginPercent(marginInput)
  const cents=cost===null || margin===null ? null : proposedKopecks(cost,margin)
  const suggested=cents===null ? null : `${cents/100n}.${String(cents%100n).padStart(2,'0')}`
  const current=state?.policy.retailRub || ''
  const price=dirty && current ? current : suggested ?? (!draft?.enabled ? current : null)
  const currentCap=parseRubScaled(state?.policy.supplierCapRub)
  const reprice=!dirty && !!current && cost!==null && suggested!==null && price!==null && (parseRubScaled(price)!==parseRubScaled(current) ||
    (currentCap!==null && cost>currentCap))
  const stop=busy || saving || conflicted || refreshing || !state || !draft || (!dirty && !reprice) ||
    (draft.enabled && (state.routeReady===false || !draft.plans.length || cost===null || !price))
  async function save(change?:Policy){
    const target=change??draft
    if((!change&&stop) || running.current || !state || !target)return
    running.current=true;readEpoch.current++;setSaving(true);setNotice('')
    try{
      const quote=typeof supplier==='string' ? providerRubLabel(supplier) : null
      const firstPrice=target.enabled && !state.policy.supplierCapRub
      const payload={enabled:target.enabled,plans:target.plans,retailRub:change?(current||suggested||''):(price??current),
        ...(!change && reprice && quote!==null ? {repriceSupplierRub:quote} :
          firstPrice && quote!==null ? {previewQuoteRub:quote} : {})}
      const res=await adminFetch(route,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:state.revision,policy:payload})})
      const reply=await res.json()
      if(!res.ok || reply.model!==model){
        if(res.status===409 && (reply?.detail==='POLZA_IMAGE_CONFIG_STALE' || reply?.detail==='VIDEO_POLICY_STALE'))setConflicted(true)
        if(res.status===409 && reply?.detail==='POLZA_MEDIA_SUPPLIER_PRICE_CHANGED'){
          setEditor(current=>({...current,catalogue:null}))
          setPolicyLoad('loading')
        }
        setNotice(errors[reply?.detail]||'Настройки не сохранены.')
        return
      }
      const savedState={...reply,runtimeState:reply.runtimeState??state.runtimeState}
      setEditor({state:savedState,draft:reply.policy,catalogue:catalogRevision})
      report(row.upstreamId,savedState)
      setNotice('Настройки сохранены.')
    }catch{setNotice('Не удалось подтвердить сохранение.')}
    finally{running.current=false;setSaving(false);setPolicyAttempt(attempt=>attempt+1)}
  }
  function resetConflictedDraft(){
    if(busy || running.current || !conflicted)return
    readEpoch.current++
    setEditor(current=>({...current,draft:current.state?.policy ?? null,catalogue:null}))
    setConflicted(false)
    setNotice('')
    setPolicyLoad('loading')
    setPolicyAttempt(attempt=>attempt+1)
  }
  const runtimeNote=state?.runtimeState&&Object.hasOwn(runtimeNotes,state.runtimeState)
    ? runtimeNotes[state.runtimeState] : undefined
  const buying=cost===null ? null : formatRubTwoDecimals(cost)
  const sale=parseRubScaled(price), saved=parseRubScaled(current)
  const selling=sale===null ? null : formatRubTwoDecimals(sale)
  const unit=video?'за ролик 1 с, 480p':'за изображение'
  const hint=(conflicted ? notice : policyLoad==='failed' ? 'Не загрузились настройки этой модели.' :
    policyLoad==='loading' || refreshing ? 'Загрузка настроек модели…' : notice) || (state?.routeReady===false ? 'Генерация пока не включена' : draft?.enabled && !draft.plans.length ? 'Выберите тариф' : dirty && current ? 'Цена не изменится' : '')
  return <tr className="polza-media-policy-row" data-media={media} aria-busy={saving}>
    <td className="polza-cell-model">{picker}<strong>{row.name}</strong><small>{row.upstreamId}</small><small>{supplierDate}</small></td>
    <td className="api-enabled">{draft && <label className="polza-publish-toggle">
      <input type="checkbox" aria-label={'На сайте: '+row.name} checked={draft.enabled} disabled={busy||saving||conflicted||refreshing||policyLoad==='loading'||(state?.routeReady===false&&!draft.enabled)}
        onChange={e=>setDraft({...draft,enabled:e.target.checked})}/></label>}</td>
    <td>{draft && <div className="tier-checks">{tiers.map(([key,label])=><label key={key}>
      <input type="checkbox" aria-label={`Тариф ${key}: ${row.name}`} checked={draft.plans.includes(key)} disabled={busy||saving||conflicted||refreshing||policyLoad==='loading'}
        onChange={e=>setDraft({...draft,plans:e.target.checked?[...draft.plans,key]:draft.plans.filter(p=>p!==key)})}/><span>{label}</span>
    </label>)}</div>}</td>
    <td><div className="polza-retail-editor"><div className="polza-inline-actions">
      {conflicted
        ? <button type="button" disabled={busy||saving} aria-label={`Сбросить черновик и обновить: ${row.name}`}
            onClick={resetConflictedDraft}>Сбросить черновик</button>
        : policyLoad==='failed'
        ? <button type="button" aria-label={`Повторить загрузку настроек: ${row.name}`}
            onClick={()=>{setPolicyLoad('loading');setPolicyAttempt(attempt=>attempt+1)}}>Повторить</button>
        : <button type="button" className={!dirty&&!reprice&&state?.policy.enabled&&state.runtimeState==='ready'?'pz-saved':undefined} disabled={stop} aria-label={`Применить: ${row.name}`} onClick={()=>void save()}>{saving?'Сохраняем…':!dirty&&!reprice&&state?.policy.enabled?(state.runtimeState&&state.runtimeState!=='ready'?'Есть ограничение':'Сохранено'):'Применить'}</button>}
    </div><small className="polza-retail-status" title={hint} role="status">{hint||String.fromCharCode(160)}</small></div></td>
    <td className="polza-cell-buy"><small className="polza-phone-price-title">Покупаем</small>{buying ? <>{buying} <small>{unit}</small></> : !row.catalogSupplierRates?.length ? '—' : null}<CatalogSupplierRates row={row} /></td>
    <td className="polza-cell-sell"><small className="polza-phone-price-title">Продаём</small>{selling??'—'} <small>{unit}</small>
      {reprice && <small className="polza-cell-sell-note">Сейчас {saved===null ? String.fromCharCode(8212) : formatRubTwoDecimals(saved)} · расчёт не применён</small>}
      {video && <VideoDurationPreview row={row} margin={margin} />}</td>
    <td><span>{cost===null?(row.catalogSupplierRates?.length?'Ставки каталога · продажа не подтверждена':'Цена не подтверждена'):state?.policy.enabled?(runtimeNote?'Показ настроен':'Показ включён'):'Показ выключен'}</span>
      {runtimeNote&&<small className="polza-retail-status">{runtimeNote}</small>}
      {video && draft?.plans.includes('free') && <small>Free без видеослотов позволяет хранить один оплаченный ролик. Для следующего нужно освободить место.</small>}</td>
  </tr>
}
