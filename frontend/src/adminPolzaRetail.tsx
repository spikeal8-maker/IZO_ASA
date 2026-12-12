import { useEffect, useState, type FormEvent } from 'react'
import { adminFetch } from './adminApi'
import {
  PLANS, buildRetailEntry, draftFromEntry, draftPricesLabel, emptyRetailDraft,
  publicPolzaId, retailActiveLabel, retailActivePricesLabel, saveRetailEntry,
  type RetailDraft, type RetailEntry, type RetailPlan, type RetailState,
} from './polzaRetailPolicy.ts'
import type { CatalogBusinessRow } from './polzaCatalogBusiness.ts'

interface RetailAccessEditorProps {
  row: CatalogBusinessRow
  entry: RetailEntry | undefined
  revision: string
  busy: boolean
  requestedEnabled?: boolean
  onDirtyChange: (dirty: boolean) => void
  draftPrices: { priceIn: string | null; priceOut: string | null }
  onSaved: (retail: RetailState, message: string) => void
  onClose: () => void
}

export function RetailAccessEditor({ row, entry, revision, busy, requestedEnabled, onDirtyChange, draftPrices, onSaved, onClose }: RetailAccessEditorProps) {
  const [initial] = useState<RetailDraft>(() => (entry ? draftFromEntry(entry) : emptyRetailDraft()))
  const [draft, setDraft] = useState<RetailDraft>(() => requestedEnabled === undefined ? initial : { ...initial, enabled: requestedEnabled })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const dirty = JSON.stringify(draft) !== JSON.stringify(initial)
  useEffect(() => onDirtyChange(dirty), [dirty, onDirtyChange])
  const canCopy = Boolean(draftPrices.priceIn || draftPrices.priceOut)

  function patch(next: Partial<RetailDraft>) { setDraft((current) => ({ ...current, ...next })) }

  function togglePlan(plan: RetailPlan, on: boolean) {
    setDraft((current) => ({ ...current, plans: on ? [...current.plans, plan] : current.plans.filter((p) => p !== plan) }))
  }

  function apply(event: FormEvent) {
    event.preventDefault()
    const built = buildRetailEntry(draft)
    if (!built) { setError('Укажи цены, кредит ₽/ед. и целые лимиты — значения по умолчанию не подставляются.'); return }
    setError('')
    setSaving(true)
    void saveRetailEntry(adminFetch, revision, publicPolzaId(row.upstreamId), built).then((outcome) => {
      if (outcome.status === 'saved') { onSaved(outcome.retail, outcome.message); onClose() }
      else setError(outcome.message) // conflict or failure: keep the panel and the draft, never claim saved
    }).finally(() => setSaving(false))
  }

  function cancel() {
    if (dirty && !window.confirm('Закрыть панель без сохранения изменений?')) return
    onClose()
  }

  return <form className="polza-retail-editor" onSubmit={apply} aria-busy={saving || busy}>
    <p><strong>Доступ в ИЗОчат — {row.name && row.name !== row.upstreamId ? `${row.name} (${row.upstreamId})` : row.upstreamId}</strong></p>
    <p>Активно сейчас: {retailActiveLabel(entry)} · {retailActivePricesLabel(entry)}</p>
    <p>Проект цен (черновик, не публикуется): {draftPricesLabel(draftPrices.priceIn, draftPrices.priceOut)}</p>
    <label><input type="checkbox" checked={draft.enabled} disabled={saving} onChange={(e) => patch({ enabled: e.target.checked })} /> Включено в ИЗОчат</label>
    <p>Тарифы с доступом:</p>
    <div>
      {PLANS.map((plan) => <label key={plan}>
        <input type="checkbox" checked={draft.plans.includes(plan)} disabled={saving} onChange={(e) => togglePlan(plan, e.target.checked)} /> {plan}
      </label>)}
    </div>
    <div className="polza-controls">
      <label>Вход, ₽/млн<input aria-label="Активная цена входа, ₽/млн" inputMode="decimal" maxLength={19} disabled={saving} value={draft.retailInRub} onChange={(e) => patch({ retailInRub: e.target.value.trim().replace(',', '.') })} /></label>
      <label>Выход, ₽/млн<input aria-label="Активная цена выхода, ₽/млн" inputMode="decimal" maxLength={19} disabled={saving} value={draft.retailOutRub} onChange={(e) => patch({ retailOutRub: e.target.value.trim().replace(',', '.') })} /></label>
      <label>Кредит, ₽/ед.<input aria-label="Кредит, ₽ за единицу" inputMode="decimal" maxLength={19} disabled={saving} value={draft.creditRub} onChange={(e) => patch({ creditRub: e.target.value.trim().replace(',', '.') })} /></label>
      <label>Лимит входа, токенов<input aria-label="Лимит входных токенов" inputMode="numeric" maxLength={9} disabled={saving} value={draft.maxInputTokens} onChange={(e) => patch({ maxInputTokens: e.target.value })} /></label>
      <label>Лимит выхода, токенов<input aria-label="Лимит выходных токенов" inputMode="numeric" maxLength={9} disabled={saving} value={draft.maxOutputTokens} onChange={(e) => patch({ maxOutputTokens: e.target.value })} /></label>
      <label>Резерв, тысячные кредита<input aria-label="Максимальный резерв, тысячные кредита" inputMode="numeric" maxLength={10} disabled={saving} value={draft.maxReserveMilli} onChange={(e) => patch({ maxReserveMilli: e.target.value })} /></label>
    </div>
    <div className="polza-controls">
      <button type="submit" disabled={saving || busy}>Применить доступ и цены</button>
      <button type="button" disabled={saving || busy || !canCopy} title="Копирует цены проекта в активные поля; сам проект не меняется"
        onClick={() => patch({ retailInRub: draftPrices.priceIn ?? '', retailOutRub: draftPrices.priceOut ?? '' })}>Скопировать из проекта цен</button>
      <button type="button" disabled={saving} onClick={cancel}>Отмена</button>
    </div>
    {error && <p role="alert">{error}</p>}
    <p>Кредит и лимиты обязательны, пустые значения не подставляются автоматически. Основной чат по умолчанию настраивается в <a href="/admin/models/izochat">ИЗОчат</a>.</p>
  </form>
}
