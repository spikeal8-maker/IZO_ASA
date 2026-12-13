import { useRef, useState } from 'react'
import { adminFetch } from './adminApi'
import { publicPolzaId, saveRetailEntry, type RetailEntry, type RetailPlan, type RetailState } from './polzaRetailPolicy.ts'

type Props = {
  modelId: string; name: string; entry?: RetailEntry; revision: string; busy: boolean
  requestedEnabled?: boolean; requestedPlans?: RetailPlan[]; hasDraft: boolean
  suggestedPrices: { priceIn: string | null; priceOut: string | null }
  onSavingChange: (saving: boolean) => void; onSaved: (retail: RetailState) => void; onClose: () => void
}

export function RetailAccessEditor(p: Props) {
  const running = useRef(false)
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState('')
  const enabled = p.requestedEnabled ?? p.entry?.enabled ?? false
  const plans = p.requestedPlans ?? p.entry?.plans ?? []
  const accessOnly = p.hasDraft ? p.entry : undefined
  const priceIn = accessOnly?.retailInRub ?? p.suggestedPrices.priceIn
  const priceOut = accessOnly?.retailOutRub ?? p.suggestedPrices.priceOut
  const pricesChanged = Boolean(p.entry && priceIn !== null && priceOut !== null &&
    (Number(priceIn) !== Number(p.entry.retailInRub) || Number(priceOut) !== Number(p.entry.retailOutRub)))
  const blocked = enabled && plans.length === 0 ? 'Выберите тариф' : priceIn === null || priceOut === null ? 'Проверьте цену и маржу' : ''
  async function apply() {
    if (running.current || p.busy || blocked || priceIn === null || priceOut === null || (!p.hasDraft && !pricesChanged)) return
    running.current = true
    setSaving(true); setNotice(''); p.onSavingChange(true)
    try {
      const outcome = await saveRetailEntry(adminFetch, p.revision, publicPolzaId(p.modelId), { enabled, plans, retailInRub: priceIn, retailOutRub: priceOut })
      if (outcome.status === 'saved') p.onSaved(outcome.retail)
      setNotice(outcome.message)
    } finally { running.current = false; setSaving(false); p.onSavingChange(false) }
  }
  const status = (p.hasDraft ? blocked : '') || notice || (accessOnly ? 'Цена не изменится' : '')
  return <div className="polza-retail-editor" aria-label={`Доступ: ${p.name}`} aria-busy={saving}>
    <div className="polza-inline-actions">
      <button type="button" aria-label={accessOnly ? "Применить только доступ" : p.entry ? "Применить цены" : "Применить доступ и цены"} disabled={p.busy || saving || !!blocked || (!p.hasDraft && !pricesChanged)} onClick={() => void apply()}>Применить</button>
      <button type="button" disabled={!p.hasDraft || saving} onClick={() => {setNotice(''); p.onClose()}}>Отмена</button>
    </div>
    <small className="polza-retail-status" title={status} role="status">{status || String.fromCharCode(160)}</small>
  </div>
}
