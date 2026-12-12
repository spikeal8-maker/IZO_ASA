import { stillMatchesRecommendation, type Recommendation } from './polzaQuoteFingerprint.ts'
import { AdminPolzaImagePolicy } from './AdminPolzaImagePolicy'
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { adminFetch } from './adminApi'
import { RetailAccessEditor } from './adminPolzaRetail'
import { PolzaCatalogMatrix, type RetailChange } from './adminPolzaCatalogMatrix'
import { parseMarginPercent } from './polzaAdminQuote.ts'
import {
  isRetailEligible, loadRetail, publicPolzaId, type RetailState,
} from './polzaRetailPolicy.ts'
import { catalogErrorText, catalogStatusText } from './polzaCatalogStatus.ts'
import { GROUP_ORDER, type CatalogBusinessRow, type CatalogGroup } from './polzaCatalogBusiness.ts'
import './adminPolza.css'

const endpoint = '/admin/polza'
type PricingRow = { modelId: string; costIn: string | null; costOut: string | null; priceIn: string | null; priceOut: string | null }
type Pricing = { revision: number; rows: PricingRow[] }
type Balance = { verified: boolean; reason?: string; balanceReason?: string; keyUsageRub?: Record<string, string | null>; balanceRub?: Record<string, string> }
type Settings = { configured: boolean; pricing: Pricing; targetMarginBps?: number }
type CatalogRow = { upstreamId: string } & CatalogBusinessRow
type Catalog = { revision: number; fetchedAt: string | null; lastError: { at: string; code: string } | null; rows: CatalogRow[] }

// Единое состояние провайдера из GET /health того же backend (админ-контракт, не публичное).
type ProviderHealth = {
  configured: boolean
  status: string
  checkedAt: string | null
  stale: boolean
  verified: boolean
  balanceReason?: string | null
  keyUsageRub?: Record<string, string | null> | null
  balanceRub?: Record<string, string> | null
  lastConfirmedBalanceRub?: Record<string, string> | null
  balanceObservedAt?: string | null
}
type HealthPhase = 'loading' | 'ready' | 'staged' | 'failed'
const HEALTH_REFRESH_MS = 60_000

async function fetchHealth(signal: AbortSignal): Promise<{ status: 'ok'; health: ProviderHealth } | { status: 'staged' } | { status: 'failed' }> {
  try {
    const response = await adminFetch(endpoint + '/health', { method: 'GET', cache: 'no-store', signal })
    if (response.status === 404) return { status: 'staged' }
    if (!response.ok) return { status: 'failed' }
    return { status: 'ok', health: await response.json() as ProviderHealth }
  } catch {
    return { status: 'failed' }
  }
}

// Неизвестное значение — «—», а не 0; null в остатке лимита ключа означает «без лимита».
const HEALTH_LABELS: Record<string, string> = {
  OK: 'Готов к работе',
  NO_KEY: 'Ключ не настроен',
  UNCHECKED: 'Ещё не проверено',
  KEY_REJECTED: 'Ключ отклонён',
  ACCESS_DENIED: 'Доступ запрещён провайдером',
  LIMIT_EXHAUSTED: 'Лимит ключа исчерпан',
  SPENDABLE_ZERO: 'Нет доступных средств',
  BALANCE_UNKNOWN: 'Не удалось подтвердить баланс',
  PROVIDER_UNAVAILABLE: 'Провайдер не отвечает',
  INVALID_RESPONSE: 'Некорректный ответ провайдера',
  RATE_LIMITED: 'Провайдер ограничил частоту проверок',
}
function healthRub(value: string | null | undefined): string {
  return value === null || value === undefined ? '—' : `${value} ₽`
}
function healthLimitRub(value: string | null | undefined): string {
  return value === null ? 'Без лимита' : healthRub(value)
}
function healthTime(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('ru-RU')
}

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
  const [margin, setMargin] = useState('40')
  const [marginError, setMarginError] = useState('')
  const [group, setGroup] = useState<CatalogGroup | 'all'>(() => {
    const value = new URLSearchParams(window.location.search).get('polzaType')
    return value === 'all' || GROUP_ORDER.includes(value as CatalogGroup) ? value as CatalogGroup | 'all' : 'text'
  })
  const [drafts, setDrafts] = useState<Record<string, DraftEdit>>({})
  const [approvedQuotes, setApprovedQuotes] = useState<Record<string, Recommendation>>({})
  const [retail, setRetail] = useState<RetailState | null>(null)
  const [retailError, setRetailError] = useState('')
  const [editing, setEditing] = useState<({ id: string; details: boolean } & RetailChange) | null>(null)
  const [accessDirty, setAccessDirty] = useState(false)
  const [accessSaving, setAccessSaving] = useState(false)
  const [mediaDirty, setMediaDirty] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [health, setHealth] = useState<ProviderHealth | null>(null)
  const [healthPhase, setHealthPhase] = useState<HealthPhase>('loading')
  const healthRequest = useRef<AbortController | null>(null)

  const loadHealth = useCallback(async (replace = false) => {
    if (healthRequest.current && !replace) return
    healthRequest.current?.abort()
    if (replace) { setHealth(null); setHealthPhase('loading') }
    const controller = new AbortController()
    healthRequest.current = controller
    try {
      const outcome = await fetchHealth(controller.signal)
      if (controller.signal.aborted) return
      if (outcome.status === 'ok') { setHealth(outcome.health); setHealthPhase('ready') }
      else if (outcome.status === 'staged') setHealthPhase('staged')
      else setHealthPhase('failed')
    } finally {
      if (healthRequest.current === controller) healthRequest.current = null
    }
  }, [])

  // Один запрос при открытии и не чаще чем раз в 60 секунд, только пока вкладка видима; таймер очищается.
  useEffect(() => {
    const initial = window.setTimeout(() => { void loadHealth() }, 0)
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void loadHealth()
    }, HEALTH_REFRESH_MS)
    return () => {
      window.clearTimeout(initial)
      window.clearInterval(timer)
      healthRequest.current?.abort()
      healthRequest.current = null
    }
  }, [loadHealth])

  useEffect(() => {
    let current = true
    void request<Settings>('/settings').then((state) => {
      if (current) {
        setSettings(state)
        if (typeof state.targetMarginBps === 'number') setMargin(String(state.targetMarginBps / 100))
      }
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
      void loadHealth(true)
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

  const confirmed = healthPhase === 'ready' && !health?.stale ? health : null
  return <section className="polza-admin" aria-busy={busy}>
    <div className="polza-overview">
    <article className="card polza-connection">
      <button type="button" aria-label="настройки" aria-expanded={settingsOpen} onClick={() => setSettingsOpen((open) => !open)}>
        {settingsOpen ? 'Скрыть подключение' : 'Ключ API'}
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
            await loadHealth(true)
          })}>Проверить ключ</button>
          <button type="button" disabled={busy || !settings?.configured} onClick={() => {
            if (!window.confirm('Удалить только ключ Polza AI?')) return
            void run(async () => {
              await request('/key', 'DELETE')
              setBalance(null)
              setSettings((state) => state && { ...state, configured: false })
              setMessage('Ключ Polza AI удалён.')
              void loadHealth(true)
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
    <details className="card polza-health">
      <summary className="polza-health-summary">
        <span className="polza-health-state">{confirmed ? HEALTH_LABELS[confirmed.status] || 'Состояние неизвестно' : 'Статус не подтверждён'}</span>
        <span>Кошелёк: <strong>{healthRub(confirmed?.balanceRub?.amount)}</strong></span>
        <span>Доступно: <strong>{healthRub(confirmed?.balanceRub?.available)}</strong></span>
      </summary>
      {healthPhase === 'loading' && <p role="status">Загружаем состояние провайдера…</p>}
      {healthPhase === 'staged' && <p role="status">Состояние провайдера ещё не развёрнуто на сервере. Страница и «Проверить ключ» работают как раньше.</p>}
      {healthPhase === 'failed' && !health && <p role="status">Не удалось загрузить состояние провайдера. Баланс неизвестен — это не 0 ₽. Повтори позже или нажми «Проверить ключ».</p>}
      {health && <>
        {healthPhase === 'failed' && <p role="status">Обновление состояния не подтвердилось — показаны данные последней успешной проверки.</p>}
        {health.stale && healthPhase !== 'failed' && <p role="status">Данные устарели: последняя проверка провайдера не подтверждена.</p>}
        <p><strong>Статус:</strong> {healthPhase !== 'ready' || health.stale ? (HEALTH_LABELS[health.status] === HEALTH_LABELS.OK ? 'Состояние не подтверждено' : HEALTH_LABELS[health.status] || 'Состояние неизвестно') : HEALTH_LABELS[health.status] || 'Состояние неизвестно'} · {health.verified ? 'ключ подтверждён' : 'ключ не подтверждён'}{health.configured ? '' : ' · ключ не настроен'}</p>
        {health.balanceReason && <p>Причина: {messages[health.balanceReason] || 'Провайдер не подтвердил баланс'}</p>}
        {health.checkedAt && <p>Последняя проверка: {healthTime(health.checkedAt)}</p>}
        <div className="polza-table">
          <table>
            <caption>Баланс и лимит ключа — видно только администратору</caption>
            <tbody>
              <tr><th scope="row">Баланс кошелька</th><td>{healthRub(healthPhase === 'ready' && !health.stale ? health.balanceRub?.amount : undefined)}</td></tr>
              <tr><th scope="row">Доступно к трате</th><td>{healthRub(healthPhase === 'ready' && !health.stale ? health.balanceRub?.available : undefined)}</td></tr>
              <tr><th scope="row">Остаток лимита ключа</th><td>{healthLimitRub(healthPhase === 'ready' && !health.stale ? health.keyUsageRub?.limit_remaining : undefined)}</td></tr>
            </tbody>
          </table>
        </div>
        {(health.stale || healthPhase === 'failed') && (
          <p role="status">
            {health.lastConfirmedBalanceRub?.amount !== undefined
              ? `Последний подтверждённый баланс: ${healthRub(health.lastConfirmedBalanceRub.amount)} · доступно ${healthRub(health.lastConfirmedBalanceRub.available)} (от ${healthTime(health.balanceObservedAt)})`
              : 'Подтверждённых данных о балансе ещё нет.'}
          </p>
        )}
      </>}
    </details>
    </div>
    {message && <p className="polza-message" role="status">{message}</p>}
    <article className="card polza-main-catalog">
      <h2>Каталог моделей и цен Polza AI</h2>
      <div className="polza-catalog-sync">
        <small>{catalogStatusText(catalog)}</small>
        <button type="button" disabled={busy || !settings} onClick={refreshCatalog}>Обновить каталог</button>
        <button type="button" disabled={busy} onClick={refreshRetail}>Обновить доступ</button>
      </div>
      <PolzaCatalogMatrix
        rows={catalogRows}
        group={group}
        onGroupChange={(value) => {
          if (accessSaving) return false
          if (value === group) return false
          if ((accessDirty || mediaDirty) && !window.confirm('В этом разделе есть несохранённые настройки модели. Отменить изменения и перейти?')) return false
          setAccessDirty(false)
          setMediaDirty(false)
          setGroup(value)
          setEditing(null)
          const here = new URL(window.location.href)
          if (value === 'text') here.searchParams.delete('polzaType')
          else here.searchParams.set('polzaType', value)
          window.history.replaceState(window.history.state, '', here)
          return true
        }}
        mediaPanel={group === 'image' || group === 'video' ? <AdminPolzaImagePolicy key={group} disabled={busy} media={group} marginInput={margin} onDirtyChange={setMediaDirty} /> : null}
        busy={busy || accessSaving}
        marginInput={margin}
        onMarginChange={(value) => { setMargin(value); setMarginError('') }}
        marginError={marginError}
        savedMarginBps={settings?.targetMarginBps}
        onSaveMargin={() => {
          const value = parseMarginPercent(margin)
          if (value === null || !settings) return
          void run(async () => {
            setMarginError('')
            const targetMarginBps = Number(value)
            const saved = await request<{ targetMarginBps: number }>('/target-margin', 'PUT', { targetMarginBps }).catch(() => null)
            if (saved?.targetMarginBps !== targetMarginBps) return setMarginError('Сохранение маржи не подтверждено. Показано последнее подтверждённое значение.')
            setSettings((current) => current && { ...current, targetMarginBps })
            setMessage('Маржа сохранена. Цены для пользователей не изменены.')
          })
        }}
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
        onOpenRetail={(row, change) => {
          if (accessSaving) return
          if (editing?.id !== row.upstreamId && accessDirty && !window.confirm('Не сохранены настройки этой модели. Отменить изменения?')) return
          if (editing?.id !== row.upstreamId) setAccessDirty(false)
          setEditing((current) => ({
            ...(current?.id === row.upstreamId ? current : { id: row.upstreamId, details: false }),
            ...change,
            ...(Object.keys(change).length === 0 ? { details: true } : {}),
          }))
        }}
        editingToggle={editing}
        renderAccess={(row) => editing?.id === row.upstreamId && retail && isRetailEligible(row) ? (
          <RetailAccessEditor key={row.upstreamId} row={row} entry={retail.rows[publicPolzaId(row.upstreamId)]} revision={retail.revision} busy={busy}
            requestedEnabled={editing.enabled} requestedPlans={editing.plans} openDetails={editing.details} onSavingChange={setAccessSaving} onDirtyChange={setAccessDirty}
            draftPrices={staleIds.has(row.upstreamId) ? { priceIn: null, priceOut: null }
              : { priceIn: displayDrafts[row.upstreamId]?.priceIn ?? null, priceOut: displayDrafts[row.upstreamId]?.priceOut ?? null }}
            onSaved={(state, savedMessage) => { setRetail(state); setMessage(savedMessage); setEditing(null); setAccessDirty(false) }}
            onClose={() => { setEditing(null); setAccessDirty(false) }} />
        ) : null}
      />
      {catalog && catalog.rows.length === 0 && catalog.fetchedAt && <p>В каталоге нет моделей.</p>}
    </article>
  </section>
}
