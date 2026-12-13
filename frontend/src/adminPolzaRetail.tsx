import { useEffect, useState } from 'react'
import { adminFetch } from './adminApi'
import {
  buildRetailEntry, draftFromEntry, emptyRetailDraft,
  publicPolzaId, retailActiveLabel, saveRetailEntry,
  type RetailDraft, type RetailEntry, type RetailPlan, type RetailState,
} from './polzaRetailPolicy.ts'
import type { CatalogBusinessRow } from './polzaCatalogBusiness.ts'

interface RetailAccessEditorProps {
  row: CatalogBusinessRow
  entry: RetailEntry | undefined
  revision: string
  busy: boolean
  requestedEnabled?: boolean
  requestedPlans?: RetailPlan[]
  openDetails?: boolean
  onSavingChange: (saving: boolean) => void
  onDirtyChange: (dirty: boolean) => void
  suggestedPrices: { priceIn: string | null; priceOut: string | null }
  onSaved: (retail: RetailState, message: string) => void
  onClose: () => void
}

export function RetailAccessEditor({ row, entry, revision, busy, requestedEnabled, requestedPlans, openDetails, onSavingChange, onDirtyChange, suggestedPrices, onSaved, onClose }: RetailAccessEditorProps) {
  // New rows (no saved entry yet) flow the recommended prices in automatically;
  // existing retail stays actual until the explicit apply button is pressed.
  const [initial] = useState<RetailDraft>(() => (entry ? draftFromEntry(entry) : {
    ...emptyRetailDraft(),
    retailInRub: suggestedPrices.priceIn ?? '',
    retailOutRub: suggestedPrices.priceOut ?? '',
  }))
  const [fields, setFields] = useState<RetailDraft>(initial)
  const currentQuote = suggestedPrices.priceIn !== null && suggestedPrices.priceOut !== null
    ? JSON.stringify([suggestedPrices.priceIn, suggestedPrices.priceOut]) : null
  const [usedQuote, setUsedQuote] = useState<string | null>(() => entry ? null : currentQuote)
  const staleQuote = usedQuote !== null && usedQuote !== currentQuote

  const draft: RetailDraft = { ...fields, enabled: requestedEnabled ?? fields.enabled, plans: requestedPlans ?? fields.plans }
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const dirty = JSON.stringify(draft) !== JSON.stringify(initial)
  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange])

  function patch(next: Partial<RetailDraft>) { setFields((current) => ({ ...current, ...next })) }

  function apply() {
    if (busy || saving || staleQuote) return
    const built = buildRetailEntry(draft)
    if (!built) { setError('Укажи цены, кредит ₽/ед. и целые лимиты — значения по умолчанию не подставляются.'); return }
    setError('')
    setSaving(true)
    onSavingChange(true)
    void saveRetailEntry(adminFetch, revision, publicPolzaId(row.upstreamId), built).then((outcome) => {
      if (outcome.status === 'saved') { onSaved(outcome.retail, outcome.message); onClose() }
      else setError(outcome.message) // conflict or failure: keep the panel and the draft, never claim saved
    }).finally(() => { setSaving(false); onSavingChange(false) })
  }

  function cancel() {
    if (dirty && !window.confirm('Закрыть панель без сохранения изменений?')) return
    onClose()
  }

  const canRecommend = currentQuote !== null

  return <form className="polza-retail-editor" aria-label={`Доступ: ${row.name}`} onSubmit={(event) => event.preventDefault()} aria-busy={saving || busy}>
    <div className="polza-inline-actions">
      <button type="button" aria-label="Применить доступ и цены" title="Применяет показ, тарифы и активные цены этой строки" disabled={saving || busy || !dirty || staleQuote} onClick={apply}>Применить</button>
      <button type="button" disabled={saving} onClick={cancel}>Отмена</button>
    </div>
    {dirty && <small className="polza-row-draft" role="status">Черновик · не применён</small>}
    {error && <small role="alert">{error}</small>}
    {staleQuote && <small role="alert">Расчёт устарел. Открой «Условия» и подставь новый расчёт.</small>}
    <details open={openDetails || undefined}>
      <summary>Условия</summary>
      <small>Активно: {retailActiveLabel(entry)}</small>
      <div className="polza-controls">
      <label>Вход, ₽/млн<input aria-label="Активная цена входа, ₽/млн" inputMode="decimal" maxLength={19} disabled={saving} value={draft.retailInRub} onChange={(e) => patch({ retailInRub: e.target.value.trim().replace(',', '.') })} /></label>
      <label>Выход, ₽/млн<input aria-label="Активная цена выхода, ₽/млн" inputMode="decimal" maxLength={19} disabled={saving} value={draft.retailOutRub} onChange={(e) => patch({ retailOutRub: e.target.value.trim().replace(',', '.') })} /></label>
      <label>Кредит, ₽/ед.<input aria-label="Кредит, ₽ за единицу" inputMode="decimal" maxLength={19} disabled={saving} value={draft.creditRub} onChange={(e) => patch({ creditRub: e.target.value.trim().replace(',', '.') })} /></label>
      <label>Лимит входа, токенов<input aria-label="Лимит входных токенов" inputMode="numeric" maxLength={9} disabled={saving} value={draft.maxInputTokens} onChange={(e) => patch({ maxInputTokens: e.target.value })} /></label>
      <label>Лимит выхода, токенов<input aria-label="Лимит выходных токенов" inputMode="numeric" maxLength={9} disabled={saving} value={draft.maxOutputTokens} onChange={(e) => patch({ maxOutputTokens: e.target.value })} /></label>
      <label>Резерв, тысячные кредита<input aria-label="Максимальный резерв, тысячные кредита" inputMode="numeric" maxLength={10} disabled={saving} value={draft.maxReserveMilli} onChange={(e) => patch({ maxReserveMilli: e.target.value })} /></label>
    </div>
    <div className="polza-controls">
      <button type="button" disabled={saving || busy || !canRecommend}
        title="Подставляет рассчитанные цены в поля формы; сама цена продажи не меняется, пока не нажмёшь «Применить»"
        onClick={() => { setUsedQuote(currentQuote); patch({ retailInRub: suggestedPrices.priceIn ?? '', retailOutRub: suggestedPrices.priceOut ?? '' }) }}>Подставить расчёт</button>
    </div>
    <small>Кредит и лимиты обязательны.</small>
    </details>
  </form>
}
