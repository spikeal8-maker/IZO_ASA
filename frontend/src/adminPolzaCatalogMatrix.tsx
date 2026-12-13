import { useMemo, useState, type ReactNode } from 'react'
import {
  GROUP_LABELS,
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
  costTwoDecimalLabel, formatRubTwoDecimals, mediaEstimate, pageSlice, parseMarginPercent,
  suggestedKopeckLabel,
} from './polzaAdminQuote.ts'
import { PLANS, isRetailEligible, retailActiveLabel, type RetailPlan, type RetailState } from './polzaRetailPolicy.ts'

export type RetailChange = { enabled?: boolean; plans?: RetailPlan[] }
export type RetailOpener = (row: CatalogBusinessRow, change: RetailChange) => void
const primaryGroups: readonly CatalogGroup[] = ['text', 'image', 'video', 'audio']
const planLabel: Record<RetailPlan,string> = { mini: "Mini", plus: "Plus", pro: "Pro", business: "Business", admin: "Админ" }

interface MatrixProps {
  rows: CatalogBusinessRow[]
  catalogCurrent: boolean
  group: CatalogGroup | 'all'
  onGroupChange: (group: CatalogGroup | 'all') => boolean
  mediaPanel: ReactNode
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
function supplierCost(row: CatalogBusinessRow, direction: Direction): bigint | null {
  if (!row.pricingVerified || row.pricingConditional || row.quotedUnits?.length) return null
  const price = direction === 'in' ? row.inputPerMillionRub : row.outputPerMillionRub
  return typeof price === 'string' ? parseRubScaled(providerRubLabel(price)) : null
}

function buySellHeaders(textControls: boolean) {
  return <>{['Покупаем', 'Продаём'].map((label) => <th key={label} scope="col">
    {label}{textControls && <small className="polza-col-unit">₽ за 1 млн токенов</small>}
  </th>)}</>
}

function stateLabel(row: CatalogBusinessRow): { text: string; ok: boolean } {
  if (!row.pricingVerified) return { text: 'цена не подтверждена', ok: false }
  if (row.pricingConditional) return { text: 'условная цена', ok: false }
  if (row.quotedUnits?.length) return { text: 'прочая единица', ok: true }
  return { text: 'подтверждена', ok: true }
}

export function PolzaCatalogMatrix({
  rows, catalogCurrent, group, onGroupChange, mediaPanel, renderAccess, editingToggle, busy, marginInput, onMarginChange, savedMarginBps, marginError, onSaveMargin,
  retail, retailError, onOpenRetail,
}: MatrixProps) {
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(1)

  const textControls = group === 'all' || group === 'text'
  const columns = textControls ? 7 : 5
  const marginBps = parseMarginPercent(marginInput)
  const categories = useMemo(() => new Map(groupRows(rows).map((entry) => [entry.group, entry.rows.length])), [rows])
  const otherGroups = [...categories.keys()].filter((item) => !primaryGroups.includes(item))
  const chooseGroup = (value: CatalogGroup | 'all') => { if (onGroupChange(value)) setPage(1) }
  const grouped = useMemo(() => groupRows(filterRows(rows, search)), [rows, search])
  const visibleGroups = useMemo(
    () => (group === 'all' ? grouped : grouped.filter((entry) => entry.group === group)),
    [grouped, group],
  )
  const flat = useMemo(() => visibleGroups.flatMap((entry) => entry.rows), [visibleGroups])
  const { visible, pages, page: currentPage } = pageSlice(flat, page)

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
      <label>Поиск<input type="search" disabled={editingToggle !== null} value={search} maxLength={120} placeholder="название или ID модели"
        onChange={(e) => { setSearch(e.target.value); setPage(1) }} /></label>
      <label>Целевая маржа, %<input inputMode="decimal" maxLength={6} value={marginInput} aria-label="Целевая маржа, процентов"
        placeholder="например 38.77" onChange={(e) => onMarginChange(e.target.value)} /></label>
      <button type="button" disabled={busy || marginBps === null || savedMarginBps === undefined || marginBps === BigInt(savedMarginBps)} onClick={onSaveMargin}>Сохранить маржу</button>
      {savedMarginBps !== undefined && <small className="polza-margin-saved">Сохранено: {savedMarginBps / 100}%</small>}
      {marginError && <small role="alert">{marginError}</small>}
      <details className="polza-matrix-formula"><summary>Как считается</summary><small>Цена продажи = закупка / (1 − маржа/100), округление вверх до копейки. Для текста вход — запрос и контекст, выход — ответ модели. Расчёт не изменяет активные цены: они меняются только явным применением в строке.</small></details>
    </div>
    {mediaPanel}
    {rows.length > 0 && <>
      {marginInput.trim() !== '' && marginBps === null && (
        <p role="alert">Маржа должна быть числом от 0 до 100 (не включая 100), не более двух знаков после запятой.</p>
      )}
      {flat.length === 0 && <p>Ничего не найдено по запросу «{search.trim()}».</p>}
      {flat.length > 0 && <div className="polza-table"><table className="polza-text-table">
        <thead><tr>
          <th>Модель · поставщик · дата</th><th className="api-enabled">Показ</th>
          {textControls && <><th aria-label="Тарифы"><div className="tier-checks tier-head">{PLANS.map((plan) => <span key={plan}>{planLabel[plan]}</span>)}</div></th><th>Изменения</th></>}
          {buySellHeaders(textControls)}
          <th>Состояние цены</th>
        </tr></thead>
        {visibleGroups.map(({ group: entry, rows: entryRows }) => {
          const entryVisible = visible.filter((row) => entryRows.includes(row))
          if (!entryVisible.length) return null
          return <tbody key={entry}>
            <tr className="polza-group-row"><th colSpan={columns} scope="colgroup">{GROUP_LABELS[entry]} ({entryRows.length})</th></tr>
            {entryVisible.map((row) => {
              const editor = renderAccess(row)
              return <MatrixRow key={row.upstreamId} row={row} busy={busy} marginBps={catalogCurrent ? marginBps : null} textControls={textControls}
                retail={retail} retailError={retailError} onOpenRetail={onOpenRetail}
                change={editingToggle?.id === row.upstreamId ? editingToggle : undefined} editor={editor} />
            })}
          </tbody>
        })}
      </table></div>}
      {pages > 1 && <nav className="polza-controls polza-matrix-pages" aria-label="Страницы каталога">
        <button type="button" disabled={editingToggle !== null || currentPage <= 1} onClick={() => setPage(currentPage - 1)}>Назад</button>
        <span>Стр. {currentPage} из {pages} ({flat.length} моделей)</span>
        <button type="button" disabled={editingToggle !== null || currentPage >= pages} onClick={() => setPage(currentPage + 1)}>Вперёд</button>
      </nav>}
    </>}
  </section>
}

function MatrixRow({ row, busy, marginBps, retail, retailError, onOpenRetail, change, editor, textControls }: {
  row: CatalogBusinessRow
  change?: RetailChange
  editor: ReactNode
  textControls: boolean
  busy: boolean
  marginBps: bigint | null
  retail: RetailState | null
  retailError: string
  onOpenRetail: RetailOpener
}) {
  const state = stateLabel(row)
  const eligible = isRetailEligible(row)
  const entry = retail?.rows[`polza:${row.upstreamId}`]
  const activePlans = change?.plans ?? entry?.plans ?? []
  const mediaUnits = (row.quotedUnits ?? []).map((quoted) => ({
    quoted, estimate: mediaEstimate(row, quoted.unit, marginBps),
  }))
  const tokenPrices = !mediaUnits.length && (row.group === 'text' || typeof row.inputPerMillionRub === 'string' || typeof row.outputPerMillionRub === 'string')
  return <tr>
    <td className="polza-cell-model">
      <strong>{row.name && row.name !== row.upstreamId ? row.name : row.upstreamId}</strong>
      {row.name && row.name !== row.upstreamId && <small>{row.upstreamId}</small>}
      <small>{makerLabel(row)} · {catalogDateLabel(row)}</small>
    </td>
    <td className="api-enabled">{eligible && retail ? <div className="polza-cell-active">
      <label className="polza-publish-toggle">
        <input type="checkbox" checked={change?.enabled ?? entry?.enabled === true} disabled={busy} aria-label={'На сайте: ' + row.name}
          onChange={(event) => onOpenRetail(row, { enabled: event.target.checked })} />
      </label>
      <small>{!entry ? 'Не настроена' : retailActiveLabel(entry)}</small>
    </div> : !textControls ? (
      (row.group === 'image' && row.upstreamId === 'bytedance/seedream-4') ||
      (row.group === 'video' && row.upstreamId === 'grok-imagine-video-1-5')
      ? <a href="#polza-media-access">Тарифы и цена</a>
      : <small className="polza-margin-unavailable" title="Запуск этой модели пока не подключён в ИЗО">Только каталог</small>
    ) : <span className="polza-margin-unavailable" title={retailError || 'Настройки зависят от типа модели'}>—</span>}</td>
    {textControls && <><td>{eligible && retail ? <div className="tier-checks">{PLANS.map((plan) =>
      <label key={plan}><input type="checkbox" checked={activePlans.includes(plan)} disabled={busy}
        aria-label={`Тариф ${plan}: ${row.name}`} onChange={(event) => onOpenRetail(row, { plans: event.target.checked
          ? [...activePlans, plan] : activePlans.filter((current) => current !== plan) })} /><span>{planLabel[plan]}</span></label>
    )}</div> : <span className="polza-margin-unavailable" title={retailError}>—</span>}</td>
    <td>{editor ?? (eligible && retail
      ? <button type="button" disabled={busy} onClick={() => onOpenRetail(row, {})}>Условия</button>
      : <small className="polza-margin-unavailable">—</small>)}</td></>}
    <td className="polza-cell-buy">
      <small className="polza-phone-price-title">Покупаем</small>
      {tokenPrices ? (['in', 'out'] as const).map((direction) => <div key={direction}>
        <small>{directionLabel(direction)}{row.group !== 'text' && ' / 1 млн токенов'}</small> {buySellCell(row, direction)}
      </div>) : mediaUnits.length ? mediaUnits.map(({ quoted, estimate }) => <div key={quoted.unit}>
        <span title={estimate ? providerRubLabel(quoted.amount) + ' ₽' : undefined}>
          {costTwoDecimalLabel(estimate?.costScaled ?? null) ?? '—'}
        </span> <small>{unitLabel(quoted.unit)}</small>
      </div>) : '—'}
    </td>
    <td className="polza-cell-sell">
      <small className="polza-phone-price-title">Продаём</small>
      {tokenPrices ? (['in', 'out'] as const).map((direction) => <div key={direction}>
        <small>{directionLabel(direction)}{row.group !== 'text' && ' / 1 млн токенов'}</small> {sellCell(row, entry, marginBps, direction)}
      </div>) : mediaUnits.length ? mediaUnits.map(({ quoted, estimate }) => <div key={quoted.unit}>
        <span>{estimate?.suggested ?? '—'}</span> <small>{unitLabel(quoted.unit)}</small>
        {estimate?.suggested && <small className="polza-cell-sell-note">расчёт · не применён</small>}
      </div>) : '—'}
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

function buySellCell(row: CatalogBusinessRow, direction: Direction) {
  const cost = supplierCost(row, direction)
  const exact = direction === 'in' ? row.inputPerMillionRub : row.outputPerMillionRub
  return <span title={cost !== null && typeof exact === 'string' ? providerRubLabel(exact) + ' ₽' : undefined}>
    {costTwoDecimalLabel(cost) ?? '—'}
  </span>
}

function sellCell(row: CatalogBusinessRow, entry: RetailState['rows'][string] | undefined, marginBps: bigint | null, direction: Direction) {
  const stored = direction === 'in' ? entry?.retailInRub : entry?.retailOutRub
  const active = entry?.enabled && stored ? parseRubScaled(stored.trim()) : null
  const cost = supplierCost(row, direction)
  const suggestion = cost === null ? null : suggestedKopeckLabel(cost, marginBps)
  const applied = active === null ? null : formatRubTwoDecimals(active)
  return <>
    <span title={applied ? 'Действующая цена' : undefined}>{applied ?? suggestion ?? '—'}</span>
    {suggestion && suggestion !== applied && <small className="polza-cell-sell-note">
      {applied ? suggestion + ' · не применено' : 'расчёт · не применён'}
    </small>}
  </>
}
