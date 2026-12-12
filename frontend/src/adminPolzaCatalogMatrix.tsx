import { useMemo, useState, type ReactNode } from 'react'
import {
  GROUP_LABELS,
  catalogDateLabel,
  filterRows,
  groupRows,
  makerLabel,
  providerRubLabel,
  type CatalogBusinessRow,
  type CatalogGroup,
} from './polzaCatalogBusiness.ts'
import {
  mediaEstimate, pageSlice, parseMarginPercent, projectionFor, projectionLabel,
  simpleProviderCost, suggestedRubLabel,
} from './polzaAdminQuote.ts'
import { PLANS, isRetailEligible, retailActiveLabel, retailActivePricesLabel, type RetailPlan, type RetailState } from './polzaRetailPolicy.ts'

import { computeRecommendation, type Recommendation } from './polzaQuoteFingerprint.ts'

export type DraftPrices = Record<string, { priceIn?: string | null; priceOut?: string | null }>
export type RetailChange = { enabled?: boolean; plans?: RetailPlan[] }
export type RetailOpener = (row: CatalogBusinessRow, change: RetailChange) => void
const primaryGroups: readonly CatalogGroup[] = ['text', 'image', 'video', 'audio']
const planLabel: Record<RetailPlan,string> = { mini: "Mini", plus: "Plus", pro: "Pro", business: "Business", admin: "Админ" }

interface MatrixProps {
  rows: CatalogBusinessRow[]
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
  drafts: DraftPrices
  onDraft: (upstreamId: string, field: 'priceIn' | 'priceOut', value: string) => void
  onSaveDrafts: () => void
  canSaveDrafts: boolean
  canRecommend: boolean
  staleIds: Set<string>
  onDiscardStale: () => void
  onApply: (quote: Recommendation) => void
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

function providerCostCell(row: CatalogBusinessRow) {
  const parts: string[] = []
  if (row.pricingVerified && !row.pricingConditional) {
    if (row.inputPerMillionRub != null) parts.push(`вход ${providerRubLabel(row.inputPerMillionRub)} ₽/млн`)
    if (row.outputPerMillionRub != null) parts.push(`выход ${providerRubLabel(row.outputPerMillionRub)} ₽/млн`)
  }
  for (const entry of row.quotedUnits ?? []) {
    parts.push(`${unitLabel(entry.unit)}: ${providerRubLabel(entry.amount)}`)
  }
  if (!parts.length) return <span className="polza-margin-unavailable">—</span>
  const quote = parts.join('; ')
  return <span>{quote}{row.pricingConditional ? ' (условная цена)' : ''}</span>
}

function stateLabel(row: CatalogBusinessRow): { text: string; ok: boolean } {
  if (!row.pricingVerified) return { text: 'цена не подтверждена', ok: false }
  if (row.pricingConditional) return { text: 'условная цена', ok: false }
  if (row.quotedUnits?.length) return { text: 'прочая единица', ok: true }
  return { text: 'подтверждена', ok: true }
}

export function PolzaCatalogMatrix({
  rows, group, onGroupChange, mediaPanel, renderAccess, editingToggle, busy, marginInput, onMarginChange, savedMarginBps, marginError, onSaveMargin, drafts, onDraft, onSaveDrafts, canSaveDrafts,
  retail, retailError, onOpenRetail, canRecommend, staleIds, onApply, onDiscardStale,
}: MatrixProps) {
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(1)

  const textControls = group === 'all' || group === 'text'
  const columns = textControls ? 9 : 5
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
      <details className="polza-matrix-formula"><summary>Как считается</summary><small>Цена = себестоимость / (1 − маржа/100), округление вверх до 8 знаков. Расчёт не изменяет цены на сайте.</small></details>
      {canSaveDrafts && <button type="button" disabled={busy} onClick={onSaveDrafts}>Сохранить цены ИЗО</button>}
    </div>
    {staleIds.size > 0 && <div role="alert">
      <p>Каталог изменился. Пересчитайте цены или сбросьте устаревшие расчёты.</p>
      <button type="button" disabled={busy} onClick={onDiscardStale}>Сбросить устаревшие расчёты</button>
    </div>}
    {mediaPanel}
    {rows.length > 0 && <>
      {marginInput.trim() !== '' && marginBps === null && (
        <p role="alert">Маржа должна быть числом от 0 до 100 (не включая 100), не более двух знаков после запятой.</p>
      )}
      {flat.length === 0 && <p>Ничего не найдено по запросу «{search.trim()}».</p>}
      {flat.length > 0 && <div className="polza-table"><table className={textControls ? "polza-text-table" : undefined}>
        <thead><tr>
          <th>Модель · поставщик · дата</th><th className="api-enabled">Показ</th>
          {textControls && <><th aria-label="Тарифы"><div className="tier-checks tier-head">{PLANS.map((plan) => <span key={plan}>{planLabel[plan]}</span>)}</div></th><th>Изменения</th></>}
          <th>Себестоимость провайдера</th>
          {textControls && <><th>Проект: вход/выход ₽/млн</th><th>Проекция вклада</th></>}
          <th>Рекомендация</th><th>Состояние цены</th>
        </tr></thead>
        {visibleGroups.map(({ group: entry, rows: entryRows }) => {
          const entryVisible = visible.filter((row) => entryRows.includes(row))
          if (!entryVisible.length) return null
          return <tbody key={entry}>
            <tr className="polza-group-row"><th colSpan={columns} scope="colgroup">{GROUP_LABELS[entry]} ({entryRows.length})</th></tr>
            {entryVisible.map((row) => {
              const editor = renderAccess(row)
              return <MatrixRow key={row.upstreamId} row={row} busy={busy} marginBps={marginBps} textControls={textControls}
                drafts={drafts} onDraft={onDraft} canRecommend={canRecommend} stale={staleIds.has(row.upstreamId)} onApply={onApply} retail={retail}
                retailError={retailError} onOpenRetail={onOpenRetail} change={editingToggle?.id === row.upstreamId ? editingToggle : undefined} editor={editor} />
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

function MatrixRow({ row, busy, marginBps, drafts, onDraft, retail, retailError, onOpenRetail, canRecommend, stale, onApply, change, editor, textControls }: {
  row: CatalogBusinessRow
  change?: RetailChange
  editor: ReactNode
  textControls: boolean
  canRecommend: boolean
  stale: boolean
  onApply: (quote: Recommendation) => void
  busy: boolean
  marginBps: bigint | null
  drafts: DraftPrices
  onDraft: (upstreamId: string, field: 'priceIn' | 'priceOut', value: string) => void
  retail: RetailState | null
  retailError: string
  onOpenRetail: RetailOpener
}) {
  const draft = drafts[row.upstreamId] ?? {}
  const state = stateLabel(row)
  const eligible = isRetailEligible(row)
  const recommendation = canRecommend && eligible && marginBps !== null ? computeRecommendation(row, marginBps) : null
  const entry = retail?.rows[`polza:${row.upstreamId}`]
  const activePlans = change?.plans ?? entry?.plans ?? []
  const mediaUnits = (row.quotedUnits ?? []).map((quoted) => ({
    quoted, estimate: mediaEstimate(row, quoted.unit, marginBps),
  }))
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
      {entry && <small>{retailActivePricesLabel(entry)}</small>}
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
    <td>{providerCostCell(row)}</td>
    {textControls && <><td className="polza-cell-drafts">{eligible ? <div>
      {(['priceIn', 'priceOut'] as const).map((field) => <label key={field}>
        <span>{field === 'priceIn' ? 'вход' : 'выход'}</span>
        <input aria-label={`${field === 'priceIn' ? 'Проект входа' : 'Проект выхода'}, ${row.upstreamId}`}
          inputMode="decimal" maxLength={19} disabled={busy || stale}
          value={draft[field] ?? ''}
          onChange={(e) => onDraft(row.upstreamId, field, e.target.value.trim().replace(',', '.'))} />
      </label>)}
    </div> : <span className="polza-margin-unavailable">—</span>}</td>
    <td className="polza-cell-projection"><div>
      {(['in', 'out'] as const).map((direction) => {
        const cost = simpleProviderCost(row, direction)
        const value = direction === 'in' ? draft.priceIn : draft.priceOut
        const projection = projectionFor(cost, value ? parseScaled(value) : null)
        return <span key={direction} className={projection ? 'polza-margin-estimate' : 'polza-margin-unavailable'}
          title={cost === null ? 'Себестоимость не в ₽ за млн токенов — не сравнимо' : 'Проекция по проекту цен, не списание'}>
          {direction === 'in' ? 'вход' : 'выход'}: {projectionLabel(projection)}
        </span>
      })}
    </div></td></>}
    <td className="polza-cell-suggested"><div>
      {textControls && (['in', 'out'] as const).map((direction) => {
        const cost = simpleProviderCost(row, direction)
        const suggested = cost !== null ? suggestedRubLabel(cost, marginBps) : null
        return <span key={direction}>{direction === 'in' ? 'вход' : 'выход'}: {suggested ?? '—'}</span>
      })}
      {recommendation && <button type="button" disabled={busy} onClick={() => onApply(recommendation)}>
        {stale ? 'Пересчитать проект' : 'Применить к проекту'}
      </button>}
      {mediaUnits.map(({ quoted, estimate }) => (
        <span key={quoted.unit} title={`Каталожная оценка в единице «${unitLabel(quoted.unit)}», не привязка продажи`}>
          {unitLabel(quoted.unit)}: {estimate?.suggested ?? '—'}
        </span>
      ))}
    </div></td>
    <td><span className={state.ok ? '' : 'polza-margin-unavailable'}
      title={state.ok ? 'Цена подтверждена каталогом' : 'Цена не подтверждена или условная'}>{state.text}</span></td>

  </tr>
}

function parseScaled(value: string): bigint | null {
  const text = value.trim()
  if (!/^(?:0|[0-9]{1,12})(?:\.[0-9]{1,8})?$/.test(text)) return null
  const [whole, fraction = ''] = text.split('.')
  return BigInt(whole) * 100_000_000n + BigInt((fraction + '00000000').slice(0, 8))
}
