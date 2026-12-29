import { useCallback, useMemo, useState, type ReactNode } from 'react'
import {
  GROUP_LABELS,
  PUBLISHABLE_MEDIA_MODELS,
  catalogDateLabel,
  filterRows,
  groupRows,
  makerLabel,
  parseRubScaled,
  providerRubLabel,
  type CatalogBusinessRow,
  type CatalogGroup,
  type Direction,
} from './polzaCatalogBusiness.ts'
import {
  costTwoDecimalLabel, formatRubTwoDecimals, mediaEstimate, parseMarginPercent, proposedKopecks,
  suggestedKopeckLabel,
} from './polzaAdminQuote.ts'
import { PLANS, publicPolzaId, retailControl, retailUnavailableReason, retailActiveLabel, type RetailPlan, type RetailState } from './polzaRetailPolicy.ts'
import { withPublishableFirst } from './adminPolzaLoadRecovery.ts'
import { CatalogSelection } from './PolzaCatalogAccess'
import { useStudioPolicy, useCatalogAccess } from './useStudioPolicy'
import { PolzaBatch } from './PolzaBatch'
import { describe,type Native,type Item } from './polzaBatchActions'
import { StudioPolicyRow } from './PolzaStudioAdmin'
import { AdminPolzaQaEstimate } from './AdminPolzaQaEstimate'

export type RetailChange = { enabled?: boolean; plans?: RetailPlan[] }
export type RetailOpener = (row: CatalogBusinessRow, change: RetailChange) => void
// Directly visible categories; utility models stay behind one secondary option.
const primaryGroups: readonly CatalogGroup[] = ['text', 'image', 'video', 'audio', 'music', '3d']
const controlGroups: readonly CatalogGroup[] = ['text', 'image', 'video']
const planLabel: Record<RetailPlan,string> = { free: "Free", mini: "Mini", plus: "Plus", pro: "Pro", business: "Business", admin: "Админ" }

interface MatrixProps {
  rows: CatalogBusinessRow[]
  catalogCurrent: boolean
  catalogRevision: number
  group: CatalogGroup | 'all'
  onGroupChange: (group: CatalogGroup | 'all') => boolean
  onBatch:(running:boolean)=>void
  onRetailSaved:(state:RetailState)=>void
  renderMediaRow: (row: CatalogBusinessRow, media: 'image' | 'video', picker:ReactNode, report:(id:string,n:Native|null)=>void, epoch:number) => ReactNode
  onDirty: (id:string,dirty:boolean)=>void
  mediaDirty: Readonly<Record<string, boolean>>
  renderAccess: (row: CatalogBusinessRow) => ReactNode
  editingToggle: ({ id: string } & RetailChange) | null
  busy: boolean
  marginInput: string
  onMarginChange: (value: string) => void
  savedMarginBps?: number
  marginError: string
  onSaveMargin: () => void
  retail: RetailState | null
  retailError: string
  onOpenRetail: RetailOpener
}

const UNIT_LABELS_FALLBACK: Record<string, string> = {
  per_request: '₽ за запрос',
  video_per_second: '₽ за секунду видео',
  stt_per_minute: '₽ за минуту распознавания',
  tts_per_million_characters: '₽ за 1 млн символов',
  image_input_per_million: '₽ за 1 млн входных изображений',
  audio_per_million: '₽ за 1 млн аудио-единиц',
  internal_reasoning_per_million: '₽ за 1 млн reasoning-токенов',
}

function unitLabel(unit: string): string {
  return UNIT_LABELS_FALLBACK[unit] ?? unit
}

/** Verified supplier cost, read-only; exact precision is preserved in the hover title. */
function supplierCost(row: CatalogBusinessRow, direction: Direction, displayBase = false): bigint | null {
  if (!row.pricingVerified || (row.quotedUnits?.length && !displayBase)) return null
  if (row.pricingConditional && !(displayBase && 'currency' in row && row.currency === 'RUB' && row.group === 'text' && row.modelType === 'chat')) return null
  const price = direction === 'in' ? row.inputPerMillionRub : row.outputPerMillionRub
  return typeof price === 'string' ? parseRubScaled(providerRubLabel(price)) : null
}

function buySellHeaders(controlled: boolean) {
  return <>{['Покупаем', 'Продаём'].map((label) => <th key={label} scope="col">
    {label}{controlled && <small className="polza-col-unit">₽ за 1 млн токенов</small>}
  </th>)}</>
}

function stateLabel(row: CatalogBusinessRow): { text: string; ok: boolean } {
  if (row.pricingConditional) return { text: 'цена зависит от параметров', ok: false }
  if (row.quotedUnits?.some(({ unit }) => mediaEstimate(row, unit, null))) return { text: 'ставки каталога', ok: true }
  if (row.catalogSupplierRates?.length) return { text: 'справочные ставки', ok: false }
  if (!row.pricingVerified) return { text: 'цена не подтверждена', ok: false }
  return { text: 'подтверждена', ok: true }
}

/** The trusted backend publishes exactly these catalogue ids for image/video. */
function publishableMedia(row: CatalogBusinessRow): 'image' | 'video' | null {
  for (const [media, modelIds] of Object.entries(PUBLISHABLE_MEDIA_MODELS)) {
    if (modelIds.includes('polza:' + row.upstreamId)) return media as 'image' | 'video'
  }
  return null
}

/** The same eligibility a row uses to render real IZO controls: routed media or routed text. */
function hasIzoControls(row: CatalogBusinessRow, retail: RetailState | null, group: CatalogGroup | 'all'): boolean {
  const media = publishableMedia(row)
  return (media !== null && (group === media || group === 'all')) || (retail !== null && retailControl(row, retail) !== 'none')
}

export function PolzaCatalogMatrix({
  rows: currentRows, onBatch, onRetailSaved, onDirty, catalogCurrent, catalogRevision, group, onGroupChange, renderMediaRow, mediaDirty, renderAccess, editingToggle, busy, marginInput, onMarginChange, savedMarginBps, marginError, onSaveMargin,
  retail, retailError, onOpenRetail,
}: MatrixProps) {
  const [search, setSearch] = useState('')
  const [selected,pick]=useState(new Set<string>())
  const [filter,setFilter]=useState('')
  const [order,setOrder]=useState('')
  const [native,setNative]=useState<Record<string,{revision:number;state:Native|undefined}>>({})
  const [epochs,setEpochs]=useState<Record<string,number>>({})
  const report=useCallback((id:string,state:Native|null)=>{
    setNative(old=>({...old,[id]:{revision:catalogRevision,state:state??undefined}}))
  },[catalogRevision])
  const [onlyConfigured, setOnlyConfigured] = useState(false)

  const access = useCatalogAccess(catalogRevision)
  const [showArchive,setShowArchive] = useState(false)
  const rows = useMemo(()=>showArchive && access.data ? access.data.archive : currentRows,[access.data,showArchive,currentRows])
  const studio = useStudioPolicy(catalogRevision, savedMarginBps)
  const checkingPrices=!showArchive&&!studio.data&&!studio.failed
  const controlled = !!access.data || controlGroups.includes(group as CatalogGroup) || group === 'all' ||
    rows.some(row=>row.group===group && !!studio.data?.models?.[row.upstreamId]?.revision)
  const marginBps = parseMarginPercent(marginInput)
  const categories = useMemo(() => new Map(groupRows(rows).map((entry) => [entry.group, entry.rows.length])), [rows])
  const otherGroups = [...categories.keys()].filter((item) => !primaryGroups.includes(item))
  const chooseGroup = (value: CatalogGroup | 'all') => { if (!busy&&onGroupChange(value)) {setSearch('');pick(new Set());setOrder('');setFilter('')} }
  const grouped = useMemo(() => {
    const matches = filterRows(rows,search)
    const pinned = rows.filter(row => {
      return row.upstreamId === editingToggle?.id || mediaDirty['polza:' + row.upstreamId]
    })
    return groupRows([...matches, ...pinned.filter(row => !matches.includes(row))])
  }, [rows,search,editingToggle?.id,mediaDirty])
  // Focus filter: the exact predicates that render real IZO controls — routed
  // image/video models plus verified text rows — while drafts stay pinned.
  const shown = useMemo(() => {
    const ordered = grouped.map((entry) => ({ group: entry.group, rows: withPublishableFirst(entry.rows, group) }))
    if (!onlyConfigured) return ordered
    return ordered.map((entry) => ({ group: entry.group, rows: entry.rows.filter((row) =>
      !!access.data?.selections[row.upstreamId]?.plans.length || !!studio.data?.models?.[row.upstreamId]?.revision || hasIzoControls(row, retail, group) || row.upstreamId === editingToggle?.id) }))
  }, [grouped, onlyConfigured, retail, group, editingToggle?.id, studio.data, access.data])
  const items = new Map(rows.map(row=>{
    const id=row.upstreamId
    const media=native[id]?.revision===catalogRevision?native[id].state:undefined
    const info=describe(row,{catalogRevision,native:media,studio:studio.data?.models?.[id],selection:access.data?.selections[id],retail,runtime:studio.data?.runtime,margin:marginBps})
    if(publishableMedia(row)&&!media)info.writable=false
    if(info.kind==='selection'&&(!studio.data||(row.group==='text'&&!retail)))info.writable=false
    return [id,info] as const
  }))
  const info=(row:CatalogBusinessRow)=>items.get(row.upstreamId)!
  function show(row:CatalogBusinessRow){
    const item=info(row)
    if(mediaDirty[item.key]||editingToggle?.id===item.id)return true
    if(filter==='picked')return selected.has(item.id)
    if(publishableMedia(row)&&!item.native&&!row.archived)return true
    if(filter==='on')return item.enabled&&item.kind!=='selection'
    if(filter==='off')return !item.enabled||item.kind==='selection'
    if(filter==='priced')return item.writable&&item.canEnable&&!item.reason&&item.sale!==null
    if(filter==='blocked')return !!item.reason
    return true
  }
  function compare(a:CatalogBusinessRow,b:CatalogBusinessRow){
    if(!order)return 0
    if(order==='name')return a.name.localeCompare(b.name,'ru')
    const key=order.replace('-','') as 'cost'|'sale'|'outSale'|'per'
    const left=info(a)[key],right=info(b)[key]
    if(left===null||right===null)return Number(left===null)-Number(right===null)
    return (left-right)*(order.startsWith('-')?-1:1)
  }
  function picker(item:Item){
    if(!item.writable||showArchive)return null
    return <label className="pz-pick"><input type="checkbox" disabled={busy} checked={selected.has(item.id)}
      aria-label={'В группу · '+item.name} onChange={event=>{
        const next=new Set(selected)
        if(event.target.checked)next.add(item.id);else next.delete(item.id)
        pick(next)
      }}/>В группу</label>
  }
  const categoriesShown = useMemo(
    () => (group === 'all' ? shown : shown.filter((entry) => entry.group === group)),
    [shown, group],
  )
  const visibleGroups=categoriesShown.map(entry=>({...entry,rows:entry.rows.filter(show).sort(compare)}))
  const flat=visibleGroups.flatMap(entry=>entry.rows)
  const locked=!!editingToggle||Object.values(mediaDirty).some(Boolean)||!catalogCurrent||marginBps===null||
    savedMarginBps===undefined||Number(marginBps)!==savedMarginBps

  return <section className="polza-matrix" aria-label="Матрица каталога Polza AI">
    <nav className="polza-tabs" aria-label="Категории моделей">
      {primaryGroups.map((entry) => <button key={entry} type="button" aria-pressed={group === entry}
        className={group === entry ? 'active' : ''} onClick={() => chooseGroup(entry)}>{GROUP_LABELS[entry]} ({categories.get(entry) ?? 0})</button>)}
      <button type="button" aria-pressed={group === 'all'} className={group === 'all' ? 'active' : ''} onClick={() => chooseGroup('all')}>Все ({rows.length})</button>
      {otherGroups.length > 0 && <select aria-label="Другие типы моделей" value={group !== 'all' && otherGroups.includes(group) ? group : ''}
        onChange={(e) => { if (otherGroups.includes(e.target.value as CatalogGroup)) chooseGroup(e.target.value as CatalogGroup) }}>
        <option value="" disabled>Другие типы</option>
        {otherGroups.map((entry) => <option key={entry} value={entry}>{GROUP_LABELS[entry]} ({categories.get(entry)})</option>)}
      </select>}
    </nav>
    <div className="polza-controls polza-matrix-controls">
      {checkingPrices&&<small role="status">Проверяем цены и доступные маршруты…</small>}
      {studio.failed && <button type="button" onClick={()=>studio.reload('')}>{studio.data?'Проверьте доступ. Настройки изменились или не подтверждены. Обновить':'Публикация моделей недоступна. Повторить'}</button>}
      {access.failed && <button type="button" onClick={access.reload}>Настройки каталога недоступны. Повторить</button>}
      {!!access.data?.archive.length && <button type="button" aria-pressed={showArchive} disabled={busy||Object.values(mediaDirty).some(Boolean)||!!editingToggle}
        onClick={()=>{
          setShowArchive(!showArchive)
          chooseGroup('all')
          setSearch('');setFilter('');setOnlyConfigured(false);setOrder('');pick(new Set())
        }}>
        {showArchive?'К текущим моделям':'Архив ('+access.data.archive.length+')'}</button>}
      {access.data&&<div style={{flexBasis:'100%'}}>
        <small>{access.data.autoRefresh?'Автообновление каждые 4 часа':'Автообновление на сервере выключено'} · {access.data.catalogChat?'Чаты из каталога':'Чаты по списку сервера'}</small>
        <div><small>У медиа выберите тарифы и включите «Показ». Изменения доступа сохраняются автоматически. «Сохранить выбор» оставляет черновик.</small></div>
      </div>}
      <label>Поиск модели<input type="search" value={search} maxLength={120} placeholder="название или ID модели"
        aria-label="Поиск по каталогу" disabled={busy}
        onChange={(e) => setSearch(e.target.value)} /></label>
      {search && <button type="button" disabled={busy} onClick={() => setSearch('')}>Очистить поиск</button>}
      <button type="button" className="polza-focus-filter" disabled={busy} aria-pressed={onlyConfigured} title="Доступны настройки ИЗО. Чтобы увидеть включённые модели, выберите «Показ сохранён»."
        onClick={() => setOnlyConfigured((value) => !value)}>Только с настройками · включая выключенные</button>
      <small aria-live="polite">Моделей: {flat.length}</small>
      <label>Целевая маржа, %<input inputMode="decimal" disabled={busy} maxLength={6} value={marginInput} aria-label="Целевая маржа, процентов"
        placeholder="например 38.77" onChange={(e) => onMarginChange(e.target.value)} /></label>
      <button type="button" disabled={busy || marginBps === null || savedMarginBps === undefined || marginBps === BigInt(savedMarginBps)} onClick={onSaveMargin}>Сохранить маржу</button>
      {savedMarginBps !== undefined && <small className="polza-margin-saved">Сохранено: {savedMarginBps / 100}%</small>}
      {marginError && <small role="alert">{marginError}</small>}
      <details className="polza-matrix-formula"><summary>Как считается</summary><small>Цена продажи = закупка / (1 − маржа/100), округление вверх до копейки. Для текста вход — запрос и контекст, выход — ответ модели. Расчёт не изменяет активные цены. Новые условия вступают в силу после подтверждения.</small></details>
    </div>
    {!showArchive&&<PolzaBatch key={group+':'+catalogRevision} visible={flat.map(info)} selected={selected} pick={pick}
      filter={filter} setFilter={setFilter} order={order} setOrder={setOrder} group={group} locked={locked}
      busy={busy} running={onBatch} retail={retail} verify={studio.verify} update={{retail:onRetailSaved,studio:studio.reload,selection:access.update,
        native:(id,n)=>{report(id,n);setEpochs(old=>({...old,[id]:(old[id]||0)+1}))}}}/>}
    {rows.length > 0 && <>
      {marginInput.trim() !== '' && marginBps === null && (
        <p role="alert">Маржа должна быть числом от 0 до 100 (не включая 100), не более двух знаков после запятой.</p>
      )}
      {flat.length === 0 && !checkingPrices && (onlyConfigured
        ? <p>Нет моделей с настройками ИЗО. Снимите фильтр, чтобы увидеть весь каталог.</p>
        : filter?<p>Нет моделей с выбранным состоянием.</p>: <p>Ничего не найдено по запросу «{search.trim()}».</p>)}
      {flat.length > 0 && <div className="polza-table"><table className="polza-text-table">
        <thead><tr>
          <th>Модель · поставщик · дата</th><th className="api-enabled">Показ</th>
          {controlled && <><th aria-label="Тарифы"><div className="tier-checks tier-head">{PLANS.filter(plan=>plan!=='admin'||group==='all'||group==='text').map((plan) => <span key={plan}>{planLabel[plan]}</span>)}</div></th><th>Изменения</th></>}
          {buySellHeaders(group === 'text')}
          <th>Состояние цены</th>
        </tr></thead>
        {visibleGroups.map(({ group: entry, rows: entryRows }) => {
          const shown = entryRows
          if (!shown.length) return null
          return <tbody key={entry}>
            <tr className="polza-group-row"><th colSpan={controlled ? 7 : 5} scope="colgroup">{GROUP_LABELS[entry]} ({entryRows.length})</th></tr>
            {shown.map((row) => {
              const media = publishableMedia(row)
              if (!row.archived && media && (group === media || group === 'all')) {
                const rendered = renderMediaRow(row, media,picker(info(row)),report,epochs[row.upstreamId]||0)
                if (rendered) return rendered
              }
              const selection=access.data?.selections[row.upstreamId]
              const studioEntry = studio.data?.models?.[row.upstreamId]
              if (!row.archived && studioEntry?.revision && studio.data && (studioEntry.quote || studioEntry.enabled)) return <StudioPolicyRow key={row.upstreamId+studioEntry.revision}
                entry={studioEntry} picker={picker(info(row))} name={row.name} model={row.upstreamId} runtime={studio.data.runtime}
                busy={busy} reload={studio.reload} rates={<CatalogSupplierRates row={row}/>} onDirty={onDirty}
                selection={!studioEntry.enabled&&!studioEntry.plans.length?selection:undefined} />
              const pending=selection && (row.archived || (!!studio.data && (retailControl(row,retail)==='none' && (row.group!=='text'||retail)))) ?
                <CatalogSelection key={selection.revision} row={row} saved={selection} busy={busy} onDirty={onDirty} update={access.update}/> : null
              const restore=selection?.enabled && !retail?.rows[publicPolzaId(row.upstreamId)] && retailControl(row,retail)==='full'
              const editor = <>{restore && editingToggle?.id!==row.upstreamId && <button type="button" disabled={busy}
                onClick={()=>onOpenRetail(row,{enabled:true,plans:selection.plans.filter((t):t is RetailPlan=>PLANS.includes(t as RetailPlan))})}>
                Взять сохранённый выбор · {selection.plans.join(', ')}</button>}{renderAccess(row)}</>
              return <MatrixRow picker={picker(info(row))} pending={pending} key={row.upstreamId} row={row} busy={busy} marginBps={catalogCurrent ? marginBps : null} controlled={controlled}
                catalogRevision={catalogRevision}
                retail={retail} retailError={retailError} onOpenRetail={onOpenRetail}
                change={editingToggle?.id === row.upstreamId ? editingToggle : undefined} editor={editor} />
            })}
          </tbody>
        })}
      </table></div>}
    </>}
  </section>
}

function MatrixRow({ picker,pending, row, busy, marginBps, retail, retailError, onOpenRetail, change, editor, controlled, catalogRevision }: {
  picker:ReactNode
  pending: ReactNode
  row: CatalogBusinessRow
  change?: RetailChange
  editor: ReactNode
  controlled: boolean
  busy: boolean
  catalogRevision: number
  marginBps: bigint | null
  retail: RetailState | null
  retailError: string
  onOpenRetail: RetailOpener
}) {
  const state = stateLabel(row)
  // Text publication controls follow the server-published routed ids only.
  const control = retailControl(row, retail)
  const reason = retailUnavailableReason(row, retail)
  const entry = retail?.rows[publicPolzaId(row.upstreamId)]
  const activePlans = change?.plans ?? entry?.plans ?? []
  const mediaUnits = (row.quotedUnits ?? []).map((quoted) => ({
    quoted, estimate: mediaEstimate(row, quoted.unit, marginBps),
  }))
  const tokenPrices = (row.group === 'text' || typeof row.inputPerMillionRub === 'string' || typeof row.outputPerMillionRub === 'string')
  return <tr>
    <td className="polza-cell-model">
      {picker}<strong>{row.name && row.name !== row.upstreamId ? row.name : row.upstreamId}</strong>
      {row.name && row.name !== row.upstreamId && <small>{row.upstreamId}</small>}
      <small>{makerLabel(row)} · {catalogDateLabel(row)}</small>
      {row.archivedAt&&<small>Последнее обновление {row.archivedAt.slice(0,10)}</small>}
    </td>
    {pending ?? <><td className="api-enabled">{control === 'full' && retail ? <div className="polza-cell-active">
      <label className="polza-publish-toggle">
        <input type="checkbox" checked={change?.enabled ?? entry?.enabled === true} disabled={busy} aria-label={'На сайте: ' + row.name}
          onChange={(event) => onOpenRetail(row, { enabled: event.target.checked })} />
      </label>
      <small>{!entry ? 'Не настроена' : retailActiveLabel(entry)}</small>
    </div> : control === 'disable-only' && retail && entry?.enabled === true ? <div className="polza-cell-active">
      <label className="polza-publish-toggle">
        <input type="checkbox" checked={change?.enabled ?? true} disabled={busy || change?.enabled === false} aria-label={'На сайте: ' + row.name}
          onChange={(event) => { if (!event.target.checked) onOpenRetail(row, { enabled: false }) }} />
      </label>
      <small>{reason}</small>
    </div> : <span className="polza-margin-unavailable" title={retailError || reason}>{row.group === 'text' && row.modelType === 'chat' ? reason : 'Не подключена к генерации в ИЗО'}</span>}</td>
    {controlled && <><td>{control === 'full' && retail ? <div className="tier-checks">{PLANS.map((plan) =>
      <label key={plan}><input type="checkbox" checked={activePlans.includes(plan)} disabled={busy}
        aria-label={`Тариф ${plan}: ${row.name}`} onChange={(event) => onOpenRetail(row, { plans: event.target.checked
          ? [...activePlans, plan] : activePlans.filter((current) => current !== plan) })} /><span>{planLabel[plan]}</span></label>
    )}</div> : <span className="polza-margin-unavailable" title={retailError}>—</span>}</td>
    <td>{editor ?? <small className="polza-margin-unavailable">—</small>}</td></>}</>}
    <td className="polza-cell-buy">
      <small className="polza-phone-price-title">Покупаем</small>
      {tokenPrices ? (['in', 'out'] as const).map((direction) => <div key={direction}>
        <small>{directionLabel(direction)}{row.group !== 'text' && ' / 1 млн токенов'}</small> {buySellCell(row, direction)}
      </div>) : null}
      {mediaUnits.length ? mediaUnits.map(({ quoted, estimate }) => <div key={quoted.unit}>
        <span title={estimate ? providerRubLabel(quoted.amount) + ' ₽' : undefined}>
          {costTwoDecimalLabel(estimate?.costScaled ?? parseRubScaled(providerRubLabel(quoted.amount))) ?? '—'}
        </span> <small>{unitLabel(quoted.unit)}</small>
      </div>) : !tokenPrices && !row.catalogSupplierRates?.length ? '—' : null}
      <CatalogSupplierRates row={row} />
    </td>
    <td className="polza-cell-sell">
      <small className="polza-phone-price-title">Продаём</small>
      {tokenPrices ? (['in', 'out'] as const).map((direction) => <div key={direction}>
        <small>{directionLabel(direction)}{row.group !== 'text' && ' / 1 млн токенов'}</small> {sellCell(row, entry, marginBps, direction, control === 'full')}
      </div>) : mediaUnits.length ? mediaUnits.map(({ quoted, estimate }) => <div key={quoted.unit}>
        <span>{estimate?.suggested ?? '—'}</span> <small>{unitLabel(quoted.unit)}</small>
        {estimate?.suggested && <small className="polza-cell-sell-note">ориентир · не подключена</small>}
      </div>) : pending && row.catalogSupplierRates?.length && !row.catalogResolutionExample && marginBps!==null ?
        <CatalogSupplierRates row={row} margin={marginBps}/> : <ImageResolutionPreview row={row} marginBps={marginBps} catalogRevision={catalogRevision} busy={busy} />}
    </td>
    <td><span className={state.ok ? '' : 'polza-margin-unavailable'}
      title={state.ok ? 'Цена подтверждена каталогом' : 'Цена не подтверждена или условная'}>{state.text}</span></td>

  </tr>
}

function directionLabel(direction: Direction) {
  return direction === 'in'
    ? <span title="Всё, что модель читает: запрос и контекст">Вход</span>
    : <span title="Всё, что модель пишет: её ответ">Выход</span>
}

const SUPPLIER_RATE_UNITS: Record<string, string> = {
  ...UNIT_LABELS_FALLBACK,
  prompt_per_million: 'за 1 млн входных токенов',
  completion_per_million: 'за 1 млн выходных токенов',
  image_output_per_million: 'за 1 млн единиц изображения на выходе',
  request_per_thousand: 'за 1000 запросов',
  web_search_per_thousand: 'за 1000 поисковых запросов',
  input_cache_read_per_million: 'за 1 млн токенов чтения кэша',
  input_cache_write_per_million: 'за 1 млн токенов записи в кэш',
  input_audio_cache_per_million: 'за 1 млн единиц аудиокэша',
  tier_max_images: 'за единицу max_images',
  tier_parameter: 'по параметрам',
  tier_duration: 'с учётом длительности',
  tier_input_output_duration: 'с учётом входной и выходной длительности',
}

function ImageResolutionPreview({ row, marginBps, catalogRevision, busy }: {
  row: CatalogBusinessRow; marginBps: bigint | null; catalogRevision: number; busy: boolean
}) {
  const part = row.catalogResolutionExample
  if (part?.route !== 'mie' || part.mode !== 'text_to_image' || part.refs !== 0 || !Array.isArray(part.rates)) return '—'
  const sizes = ['1K', '2K', '4K', '8K']
  const values = sizes.map(resolution => {
    const matches = part.rates.filter(rate => rate?.resolution === resolution)
    const amount = matches.length === 1 ? parseRubScaled(matches[0].amount) : null
    return amount === null ? null : suggestedKopeckLabel(amount, marginBps)
  })
  if (part.rates.length !== sizes.length || values.some(value => value === null)) return '—'
  return <details className="polza-image-resolution-preview">
    <summary>Ориентир: 1K–8K</summary>
    <small>1 изображение по тексту · MIE · не применяется к списаниям</small>
    {sizes.map((size, index) => <div key={size}><small>{size}</small> {values[index]}</div>)}
    {/* One in-flow admin check inside the existing row; never a second preview. */}
    <AdminPolzaQaEstimate row={row} catalogRevision={catalogRevision} disabled={busy} />
  </details>
}

export function CatalogSupplierRates({ row, margin }: { row: CatalogBusinessRow; margin?:bigint }) {
  const rates = (Array.isArray(row.catalogSupplierRates) ? row.catalogSupplierRates : []).flatMap(entry => {
    const value = typeof entry?.amount === 'string' ? parseRubScaled(providerRubLabel(entry.amount)) : null
    const unit = entry && Object.hasOwn(SUPPLIER_RATE_UNITS, entry.unit) ? SUPPLIER_RATE_UNITS[entry.unit].replace(/^₽ /, '') : null
    if(value===null||!unit||!Array.isArray(entry.conditions))return []
    if(margin===undefined)return [{...entry,value,unit}]
    const cents=proposedKopecks(value,margin)
    if(cents===null)return []
    const amount=String(cents/100n)+'.'+String(cents%100n).padStart(2,'0')
    return [{...entry,amount,value:cents*1000000n,unit}]
  })
  if (!rates.length) return null
  const note=margin===undefined?'':'Ориентир · '
  const describe = (entry: typeof rates[number]) =>
    <span title={providerRubLabel(entry.amount) + ' ₽'}>{providerRubLabel(entry.amount)} ₽ <small>{entry.unit}{entry.conditions.length ? ' · ' + entry.conditions.map(condition=>condition
        .replace('min_prompt_tokens=', 'вход от ').replace('utc_start=', 'начало UTC ').replace('utc_end=', 'конец UTC ')).join(', ') : ''}</small></span>
  if (rates.length === 1) return <div className="polza-supplier-rates" style={{ whiteSpace: 'normal', maxWidth: '24rem' }}>{note}{describe(rates[0])}</div>
  const group = rates.filter(r => r.unit === rates[0].unit)
  const low = group.reduce((v,r) => r.value < v ? r.value : v, group[0].value)
  const high = group.reduce((v,r) => r.value > v ? r.value : v, group[0].value)
  return <details className="polza-supplier-rates" style={{ whiteSpace: 'normal', maxWidth: '24rem' }}><summary>{note}{group.length === rates.length
    ? (low === high ? formatRubTwoDecimals(low) : formatRubTwoDecimals(low) + ' – ' + formatRubTwoDecimals(high))
    : 'Ставки каталога'} · {rates.length}</summary>
    {rates.map((entry, index) => <div key={index}>{describe(entry)}</div>)}
  </details>
}

function buySellCell(row: CatalogBusinessRow, direction: Direction) {
  const cost = supplierCost(row, direction, true)
  const exact = direction === 'in' ? row.inputPerMillionRub : row.outputPerMillionRub
  return <span title={cost !== null && typeof exact === 'string' ? providerRubLabel(exact) + (row.pricingConditional ? ' ₽ · базовая ставка каталога' : ' ₽') : undefined}>
    {costTwoDecimalLabel(cost) ?? '—'}{cost !== null && row.pricingConditional && <small> · базовая</small>}
  </span>
}

function sellCell(row: CatalogBusinessRow, entry: RetailState['rows'][string] | undefined, marginBps: bigint | null, direction: Direction, canSell: boolean) {
  const stored = direction === 'in' ? entry?.retailInRub : entry?.retailOutRub
  const active = entry?.enabled && stored ? parseRubScaled(stored.trim()) : null
  const cost = supplierCost(row, direction)
  const applied = active === null ? null : formatRubTwoDecimals(active)
  const savedOnly = applied !== null && !canSell
  const suggestion = cost === null || savedOnly ? null : suggestedKopeckLabel(cost, marginBps)
  return <>
    <span title={applied ? (savedOnly ? 'Сохранена, не действует' : 'Действующая цена') : undefined}>{applied ?? suggestion ?? '—'}</span>
    <small className="polza-cell-sell-note" aria-hidden={!savedOnly && (!suggestion || suggestion === applied)}>
      {savedOnly ? 'Сохранена, не действует' : suggestion && suggestion !== applied ? (applied ? suggestion + ' · не применено' : 'расчёт · не применён') : String.fromCharCode(160)}
    </small>
  </>
}
