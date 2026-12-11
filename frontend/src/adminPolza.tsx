import { stillMatchesRecommendation, type Recommendation } from './polzaQuoteFingerprint.ts'
import { AdminPolzaImagePolicy } from './AdminPolzaImagePolicy'
import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { adminFetch } from './adminApi'
import { RetailAccessEditor } from './adminPolzaRetail'
import { PolzaCatalogMatrix } from './adminPolzaCatalogMatrix'
import {
  isRetailEligible, loadRetail, publicPolzaId, type RetailState,
} from './polzaRetailPolicy.ts'
import { catalogErrorText, catalogStatusText } from './polzaCatalogStatus.ts'
import type { CatalogBusinessRow } from './polzaCatalogBusiness'
import './adminPolza.css'

const endpoint = '/admin/polza'
type PricingRow = { modelId: string; costIn: string | null; costOut: string | null; priceIn: string | null; priceOut: string | null }
type Pricing = { revision: number; rows: PricingRow[] }
type Balance = { verified: boolean; reason?: string; balanceReason?: string; keyUsageRub?: Record<string, string | null>; balanceRub?: Record<string, string> }
type Settings = { configured: boolean; pricing: Pricing }
type CatalogRow = { upstreamId: string } & CatalogBusinessRow
type Catalog = { revision: number; fetchedAt: string | null; lastError: { at: string; code: string } | null; rows: CatalogRow[] }

type DraftEdit = { priceIn?: string | null; priceOut?: string | null }

const messages: Record<string, string> = {
  NO_KEY: 'Сначала сохрани API-ключ.',
  KEY_REJECTED: 'Polza AI не приняла этот ключ.',
  ACCESS_DENIED: 'Ключу или серверу не разрешена проверка баланса.',
  RATE_LIMITED: 'Polza AI ограничила частоту проверок. Попробуй позже.',
  PROVIDER_UNAVAILABLE: 'Не удалось связаться с Polza AI.',
  INVALID_RESPONSE: 'Polza AI вернула неожиданный формат баланса.',
}

async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await adminFetch(endpoint + path, {
    method,
    cache: 'no-store',
    ...(body === undefined ? {} : {
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    const detail = typeof payload?.detail === 'string' ? payload.detail : ''
    if (detail === 'POLZA_RECOMMENDATION_STALE') throw new Error('Себестоимость изменилась. Обнови каталог и снова примени расчёт к проекту.')
    throw new Error(response.status === 409
      ? 'Цены были изменены в другой вкладке. Обнови страницу перед сохранением.'
      : response.status === 422 ? 'Проверь формат ключа, ID модели и цен.'
        : response.status === 401 || response.status === 403 ? 'Нужен вход с правами администратора.'
          : response.status === 502 ? catalogErrorText(detail) : 'Операцию не удалось подтвердить. Обнови страницу и проверь состояние.')
  }
  return response.json() as Promise<T>
}

export default function AdminPolza() {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [balance, setBalance] = useState<Balance | null>(null)
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [margin, setMargin] = useState('')
  const [drafts, setDrafts] = useState<Record<string, DraftEdit>>({})
  const [approvedQuotes, setApprovedQuotes] = useState<Record<string, Recommendation>>({})
  const [retail, setRetail] = useState<RetailState | null>(null)
  const [retailError, setRetailError] = useState('')
  const [editing, setEditing] = useState<string | null>(null)
  const [settingsOpen, setSettingsOpen] = useState(false)

  useEffect(() => {
    let current = true
    void request<Settings>('/settings').then((state) => {
      if (current) setSettings(state)
    }).catch(() => { if (current) setMessage('Не удалось загрузить настройки Polza AI.') })
    void request<{ catalog: Catalog }>('/catalog').then((state) => {
      if (current) setCatalog(state.catalog)
    }).catch(() => undefined)
    void loadRetail(adminFetch).then((outcome) => {
      if (!current) return
      if (outcome.status === 'loaded') setRetail(outcome.retail)
      else setRetailError(outcome.message)
    })
    return () => { current = false }
  }, [])

  const catalogRows = useMemo(() => catalog?.rows ?? [], [catalog])
  const savedPrices = useMemo(() => new Map(settings?.pricing.rows.map((row) => [row.modelId, row])), [settings?.pricing.rows])
  const dirtyDrafts = Object.entries(drafts).some(([id, edit]) => {
    const saved = savedPrices.get(id)
    return (['priceIn', 'priceOut'] as const).some((field) =>
      edit[field] !== undefined && edit[field] !== (saved?.[field] ?? null))
  })
  const byId = useMemo(() => new Map(catalogRows.map((row) => [row.upstreamId, row])), [catalogRows])
  const staleIds = new Set(Object.values(approvedQuotes).filter((quote) =>
    !!catalog?.lastError || !stillMatchesRecommendation(byId.get(quote.modelId), quote),
  ).map((quote) => quote.modelId))
  const editingRow = editing && byId.get(editing)

  // Prefill eligible text rows with their saved draft prices once, without saving.
  const prefilled = useMemo(() => {
    if (!settings) return {}
    const result: Record<string, DraftEdit> = {}
    for (const row of catalogRows) {
      if (!isRetailEligible(row)) continue
      const saved = savedPrices.get(row.upstreamId)
      if (saved?.priceIn || saved?.priceOut) result[row.upstreamId] = { priceIn: saved.priceIn, priceOut: saved.priceOut }
    }
    return result
  }, [settings, catalogRows, savedPrices])
  const displayDrafts = { ...prefilled }
  for (const [id, edit] of Object.entries(drafts)) {
    displayDrafts[id] = { ...prefilled[id], ...edit }
  }

  async function run(action: () => Promise<void>) {
    setBusy(true)
    setMessage('')
    try { await action() }
    catch (error) { setMessage(error instanceof Error ? error.message : 'Операция не выполнена.') }
    finally { setBusy(false) }
  }

  function saveKey(event: FormEvent) {
    event.preventDefault()
    const candidate = key.trim()
    if (!candidate) return
    setKey('')
    setBalance(null)
    void run(async () => {
      await request('/key', 'PUT', { key: candidate })
      setSettings((state) => state && { ...state, configured: true })
      setMessage('Ключ сохранён. Нажми «Проверить ключ», чтобы запросить баланс.')
    })
  }

  function refreshCatalog() {
    void run(async () => {
      try {
        const state = await request<{ catalog: Catalog }>('/catalog/refresh', 'POST')
        setCatalog(state.catalog)
        setMessage(state.catalog.rows.length
          ? 'Каталог обновлён без платного запроса. Цены провайдера — только для чтения.'
          : 'Каталог обновлён: в нём нет моделей.')
      } catch (error) {
        const fresh = await request<{ catalog: Catalog }>('/catalog').catch(() => null)
        if (fresh) setCatalog(fresh.catalog)
        throw error
      }
    })
  }

  function refreshRetail() {
    void run(async () => {
      const outcome = await loadRetail(adminFetch)
      if (outcome.status === 'loaded') { setRetail(outcome.retail); setRetailError(''); setMessage('Состояние активной публикации обновлено.') }
      else setMessage(outcome.message)
    })
  }

  function updateDraft(upstreamId: string, field: 'priceIn' | 'priceOut', value: string) {
    if (staleIds.has(upstreamId)) return
    // Typing is a deliberate switch to a manual project price.
    setApprovedQuotes((current) => {
      if (!(upstreamId in current)) return current
      const next = { ...current }
      delete next[upstreamId]
      return next
    })
    setDrafts((current) => ({
      ...current,
      [upstreamId]: { ...current[upstreamId], [field]: value || null },
    }))
  }

  function applyRecommendation(quote: Recommendation) {
    if (catalog?.lastError || !stillMatchesRecommendation(byId.get(quote.modelId), quote)) return
    setDrafts((current) => ({ ...current, [quote.modelId]: { priceIn: quote.priceIn, priceOut: quote.priceOut } }))
    setApprovedQuotes((current) => ({ ...current, [quote.modelId]: quote }))
  }

  function discardStaleQuotes() {
    setDrafts((current) => Object.fromEntries(Object.entries(current).filter(([id]) => !staleIds.has(id))))
    setApprovedQuotes((current) => Object.fromEntries(Object.entries(current).filter(([id]) => !staleIds.has(id))))
  }

  function saveDrafts(edits: Record<string, DraftEdit>) {
    if (!settings || !catalog || staleIds.size) return
    const allowed = new Set(catalog.rows.map((row) => row.upstreamId))
    const saved = new Map(settings.pricing.rows.map((row) => [row.modelId, row]))
    const merged = new Map(saved)
    for (const [modelId, edit] of Object.entries(edits)) {
      if (!allowed.has(modelId)) continue
      const previous = saved.get(modelId)
      merged.set(modelId, {
        modelId,
        costIn: previous?.costIn ?? null,
        costOut: previous?.costOut ?? null,
        priceIn: edit.priceIn !== undefined ? edit.priceIn : previous?.priceIn ?? null,
        priceOut: edit.priceOut !== undefined ? edit.priceOut : previous?.priceOut ?? null,
      })
    }
    if (merged.size > 120) {
      setMessage('Строк цен слишком много (не больше 120). Убери лишние модели из проекта цен.')
      return
    }
    void run(async () => {
      const recommendations = Object.values(approvedQuotes).map(({ modelId, basisPoints, supplierIn, supplierOut }) =>
        ({ modelId, basisPoints, supplierIn, supplierOut }))
      const state = await request<{ pricing: Pricing }>('/pricing', 'PUT', {
        revision: settings.pricing.revision, rows: [...merged.values()],
        ...(recommendations.length ? { recommendations } : {}),
      })
      setSettings((current) => current && { ...current, pricing: state.pricing })
      setDrafts({})
      setApprovedQuotes({})
      setMessage('Цены ИЗО сохранены. Списания не изменились.')
    })
  }

  return <section className="polza-admin" aria-busy={busy}>
    <article className="card polza-connection">
      <h2>Подключение Polza AI</h2>
      <button type="button" aria-expanded={settingsOpen} onClick={() => setSettingsOpen((open) => !open)}>
        {settingsOpen ? 'скрыть' : 'настройки'}
      </button>
      {settingsOpen && <>
        <p>Ключ хранится на сервере отдельно от OpenRouter и не отображается повторно.</p>
        <p><strong>{settings ? settings.configured ? 'Ключ сохранён' : 'Ключ не настроен' : 'Настройки не загружены'}</strong></p>
        <form className="polza-controls" onSubmit={saveKey}>
          <label>API-ключ Polza AI<input type="password" autoComplete="new-password" spellCheck={false} value={key} maxLength={512} onChange={(e) => setKey(e.target.value)} disabled={busy || !settings} /></label>
          <button type="submit" disabled={busy || !key.trim() || !settings}>Сохранить ключ</button>
          <button type="button" disabled={busy || !settings?.configured} onClick={() => void run(async () => {
            setBalance(null)
            const status = await request<Balance>('/key/check', 'POST')
            setBalance(status)
            setMessage(status.verified
              ? status.balanceReason ? 'Ключ подтверждён, но баланс недоступен.' : 'Ключ и баланс подтверждены без платного запроса.'
              : messages[status.reason || ''] || 'Polza AI не подтвердила ключ.')
          })}>Проверить ключ</button>
          <button type="button" disabled={busy || !settings?.configured} onClick={() => {
            if (!window.confirm('Удалить только ключ Polza AI?')) return
            void run(async () => {
              await request('/key', 'DELETE')
              setBalance(null)
              setSettings((state) => state && { ...state, configured: false })
              setMessage('Ключ Polza AI удалён.')
            })
          }}>Удалить ключ</button>
        </form>
        {balance?.verified && balance.keyUsageRub && <table><caption>Расход по ключу Polza AI</caption><tbody>{Object.entries({
          limit: 'Лимит ключа', limit_remaining: 'Остаток лимита', usage_daily: 'За день', usage_weekly: 'За неделю', usage_monthly: 'За месяц', usage: 'За всё время',
        }).map(([field, label]) => {
          const value = balance.keyUsageRub?.[field]
          return <tr key={field}><th scope="row">{label}</th><td>{value === null ? 'Не задан' : value === undefined ? '—' : value + ' ₽'}</td></tr>
        })}</tbody></table>}
        {balance?.verified && balance.balanceRub && <table><caption>Баланс организации в Polza AI</caption><tbody>{Object.entries({
          amount: 'Баланс организации', available: 'Доступно к трате', reservedAmount: 'Зарезервировано', spentAmount: 'Потрачено организацией',
        }).map(([field, label]) => <tr key={field}><th scope="row">{label}</th><td>{balance.balanceRub?.[field] ? balance.balanceRub[field] + ' ₽' : '—'}</td></tr>)}</tbody></table>}
      </>}
    </article>
    <p role="status">{message}</p>
    <article className="card">
      <h2>Каталог моделей и цен Polza AI</h2>
      <p><strong>{catalogStatusText(catalog)}</strong></p>
      <div className="polza-controls">
        <button type="button" disabled={busy || !settings} onClick={refreshCatalog}>Обновить каталог</button>
        <button type="button" disabled={busy} onClick={refreshRetail}>Обновить доступ</button>
      </div>
      <PolzaCatalogMatrix
        rows={catalogRows}
        busy={busy}
        marginInput={margin}
        onMarginChange={setMargin}
        drafts={displayDrafts}
        onDraft={updateDraft}
        onSaveDrafts={() => saveDrafts(drafts)}
        canSaveDrafts={dirtyDrafts && staleIds.size === 0}
        onApply={applyRecommendation}
        canRecommend={!catalog?.lastError}
        staleIds={staleIds}
        onDiscardStale={discardStaleQuotes}
        retail={retail}
        retailError={retailError}
        onOpenRetail={(row) => setEditing((current) => (current === row.upstreamId ? null : row.upstreamId))}
      />
      {editingRow && retail && isRetailEligible(editingRow) && (
        <div className="polza-retail-panel">
          <RetailAccessEditor key={editingRow.upstreamId} row={editingRow} entry={retail.rows[publicPolzaId(editingRow.upstreamId)]} revision={retail.revision} busy={busy}
            draftPrices={staleIds.has(editingRow.upstreamId) ? { priceIn: null, priceOut: null }
              : { priceIn: displayDrafts[editingRow.upstreamId]?.priceIn ?? null, priceOut: displayDrafts[editingRow.upstreamId]?.priceOut ?? null }}
            onSaved={(state, savedMessage) => { setRetail(state); setMessage(savedMessage); setEditing(null) }}
            onClose={() => setEditing(null)} />
        </div>
      )}
      {catalog && catalog.rows.length === 0 && catalog.fetchedAt && <p>В каталоге нет моделей.</p>}
    </article>
    <AdminPolzaImagePolicy disabled={busy} />
    <AdminPolzaImagePolicy disabled={busy} media="video" />
  </section>
}
