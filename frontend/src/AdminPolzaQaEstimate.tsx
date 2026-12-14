// Read-only admin check of one Nano Banana 3 test against the live catalogue.
// The server owns price, route, mode and model identity; this control only sends
// revision, size and a local budget limit. No dispatch, charge, audit or vendor call.
import { useEffect, useRef, useState } from 'react'
import { adminFetch } from './adminApi'
import { type CatalogBusinessRow } from './polzaCatalogBusiness'

const SIZES = ['1K', '2K', '4K', '8K'] as const
const UNAVAILABLE = 'Платный запуск пока недоступен'
const FAILED = 'Проверка цены не выполнена. Обнови каталог и повтори.'
const UNKNOWN = 'Проверка цены недоступна для этого выбора.'
type Reply = { catalogRevision: number; canEstimate: boolean; estimatedCostRub: string | null; canDispatch: boolean; blocker: string | null }
const NOTES: Record<string, string> = {
  POLZA_QA_OVER_BUDGET: 'Цена теста выше указанного предела расчёта.',
  POLZA_QA_BUDGET_INVALID: 'Укажи предел расчёта числом больше нуля.',
  POLZA_QA_CATALOG_REVISION_STALE: 'Каталог изменился. Обнови каталог и повтори.',
  POLZA_QA_CATALOG_STALE: 'Каталог устарел — обнови каталог и повтори.',
  POLZA_QA_CATALOG_REFRESH_FAILED: 'Каталог не обновлён — обнови каталог и повтори.',
  POLZA_QA_CATALOG_MODEL_MISSING: 'Модель не найдена в каталоге — обнови каталог.',
  POLZA_QA_CATALOG_TABLE_INVALID: 'Цены этого размера не подтверждены каталогом.',
  POLZA_QA_EVIDENCE_STALE: 'Сведения о цене устарели — обнови каталог.',
}

/** Exact supplier cost of the chosen size, or the reason it cannot be shown. */
export function AdminPolzaQaEstimate({ row, catalogRevision, disabled }: {
  row: CatalogBusinessRow; catalogRevision: number; disabled: boolean
}) {
  // Only the one expandable reference row the trusted catalogue publishes.
  const rates = row.catalogResolutionExample
  const known = row.upstreamId === 'google/gemini-nano-banana-3' && rates?.route === 'mie'
    && rates.mode === 'text_to_image' && rates.refs === 0
    && Array.isArray(rates.rates) && rates.rates.length === SIZES.length
  return known ? <QaCheck key={catalogRevision} catalogRevision={catalogRevision} disabled={disabled} /> : null
}

function QaCheck({ catalogRevision, disabled }: { catalogRevision: number; disabled: boolean }) {
  // Local draft only: a calculation limit, never a charge and never a balance.
  const [size, setSize] = useState<(typeof SIZES)[number]>('1K')
  const [budget, setBudget] = useState('10')
  const [reply, setReply] = useState<Reply | null>(null)
  const [pending, setPending] = useState(false)
  const [failed, setFailed] = useState(false)
  const epoch = useRef(0)
  const controller = useRef<AbortController | null>(null)

  // Any size or budget change aborts and invalidates the shown answer at once.
  const change = (next: () => void) => {
    controller.current?.abort()
    epoch.current++
    setReply(null); setFailed(false); setPending(false)
    next()
  }
  useEffect(() => () => controller.current?.abort(), [])

  async function check() {
    controller.current?.abort()
    const active = new AbortController()
    controller.current = active
    const mine = ++epoch.current
    const current = () => mine === epoch.current && !active.signal.aborted
    setReply(null); setFailed(false); setPending(true)
    const timeout = window.setTimeout(() => {
      if (!current()) return
      setFailed(true); setPending(false); active.abort()
    }, 8000)
    try {
      const query = new URLSearchParams({ revision: String(catalogRevision), resolution: size, budgetRub: budget.trim().replace(',', '.') })
      const res = await adminFetch('/admin/polza/qa-image-estimate?' + query, { signal: active.signal })
      const body: Reply = await res.json()
      if (!current()) return
      // Never trust a reply that could imply dispatch or carry an internal message.
      if (res.status === 409 && body?.blocker === 'POLZA_QA_CATALOG_REVISION_STALE') {
        setReply({ catalogRevision, canEstimate: false, estimatedCostRub: null, canDispatch: false, blocker: body.blocker })
      } else if (!res.ok || body?.catalogRevision !== catalogRevision || body.canDispatch !== false ||
                 typeof body.canEstimate !== 'boolean' || typeof body.blocker !== 'string') setFailed(true)
      else setReply(body)
    } catch {
      if (current()) setFailed(true)
    } finally {
      window.clearTimeout(timeout)
      if (current()) setPending(false)
    }
  }

  const note = failed ? FAILED : reply && !reply.canEstimate ? NOTES[reply.blocker ?? ''] ?? UNKNOWN : UNAVAILABLE
  return <div className="polza-qa-estimate">
    <label>Размер для проверки
      <select value={size} aria-label="Размер для проверки цены теста" disabled={disabled}
        onChange={(event) => change(() => setSize(event.target.value as (typeof SIZES)[number]))}>
        {SIZES.map((item) => <option key={item} value={item}>{item}</option>)}
      </select>
    </label>
    <label>Предел расчёта, ₽
      <input inputMode="decimal" maxLength={10} value={budget} disabled={disabled}
        aria-label="Предел расчёта цены теста, рублей" aria-describedby="polza-qa-estimate-limit"
        onChange={(event) => change(() => setBudget(event.target.value))} />
    </label>
    <small id="polza-qa-estimate-limit">Локальный предел расчёта — не списание и не баланс.</small>
    <button type="button" disabled={disabled || pending} onClick={() => void check()}>
      {pending ? 'Проверяем…' : 'Проверить цену теста'}
    </button>
    <small role="status" aria-live="polite" className="polza-qa-estimate-result">
      {reply && !failed && typeof reply.estimatedCostRub === 'string' && /^[0-9]{1,7}(?:\.[0-9]{1,8})?$/.test(reply.estimatedCostRub) ? <>{reply.estimatedCostRub} ₽ · закупка 1 изображения</> : null}
      <em className="polza-qa-estimate-note">{note}</em>
    </small>
  </div>
}
