import { AdminPolzaMediaPolicyRow } from './AdminPolzaImagePolicy'
import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { adminFetch } from './adminApi'
import { RetailAccessEditor } from './adminPolzaRetail'
import { PolzaCatalogMatrix, type RetailChange } from './adminPolzaCatalogMatrix'
import { formatRubTwoDecimals, parseMarginPercent, proposedKopecks } from './polzaAdminQuote.ts'
import {
  hasRetailPrice, loadRetail, publicPolzaId, retailControl, type RetailState,
} from './polzaRetailPolicy.ts'
import { catalogErrorText, catalogStatusText } from './polzaCatalogStatus.ts'
import {
  RETRY_CATALOG_LABEL, RETRY_PAGE_LABEL, RETRY_RETAIL_LABEL, boundedPolzaRead, loadFailureText,
} from './adminPolzaLoadRecovery.ts'
import {
  GROUP_ORDER, PUBLISHABLE_MEDIA_MODELS, catalogDateLabel, parseRubScaled, providerRubLabel, type CatalogBusinessRow, type CatalogGroup, type Direction,
} from './polzaCatalogBusiness.ts'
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
type CatalogLoadPhase = 'loading' | 'ready' | 'failed'
type LoadFailure = 'page' | 'catalog' | 'retail' | null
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
/** Compact wallet summary: at most two decimals, integer bigint math, exact value stays in the detail table. */
function healthRubCompact(value: string | null | undefined): string {
  const negative = typeof value === 'string' && value.startsWith('-')
  const exact = parseRubScaled(typeof value === 'string' ? providerRubLabel(negative ? value.slice(1) : value) : null)
  if (exact === null) return '—'
  const label = formatRubTwoDecimals(exact)
  if (!negative || exact === 0n) return label
  return label.startsWith('<') ? `>−${label.slice(1)}` : `−${label}`
}
function healthLimitRub(value: string | null | undefined): string {
  return value === null ? 'Без лимита' : healthRub(value)
}
function healthTime(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('ru-RU')
}

const messages: Record<string, string> = {
  NO_KEY: 'Сначала сохрани API-ключ.',
  KEY_REJECTED: 'Polza AI не приняла этот ключ.',
  ACCESS_DENIED: 'Ключу или серверу не разрешена проверка баланса.',
  RATE_LIMITED: 'Polza AI ограничила частоту проверок. Попробуй позже.',
  PROVIDER_UNAVAILABLE: 'Не удалось связаться с Polza AI.',
  INVALID_RESPONSE: 'Polza AI вернула неожиданный формат баланса.',
}

async function request<T>(path: string, method = 'GET', body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await adminFetch(endpoint + path, {
    method,
    cache: 'no-store',
    signal,
    ...(body === undefined ? {} : {
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    const detail = typeof payload?.detail === 'string' ? payload.detail : ''
    if (detail === 'POLZA_RECOMMENDATION_STALE') throw new Error('Себестоимость изменилась. Обнови каталог перед следующим применением.')
    throw new Error(response.status === 409
      ? 'Цены были изменены в другой вкладке. Обнови страницу перед сохранением.'
      : response.status === 422 ? 'Проверь формат ключа, ID модели и цен.'
        : response.status === 401 || response.status === 403 ? 'Нужен вход с правами администратора.'
          : response.status === 502 ? catalogErrorText(detail) : 'Операцию не удалось подтвердить. Обнови страницу и проверь состояние.')
  }
  return response.json() as Promise<T>
}

/** Kopeck-rounded proposed price as a plain decimal string, or null when not computable. */
function suggestedPriceFor(row: CatalogBusinessRow, direction: Direction, marginInput: string): string | null {
  const marginBps = parseMarginPercent(marginInput)
  if (marginBps === null || !hasRetailPrice(row)) return null
  const price = direction === 'in' ? row.inputPerMillionRub : row.outputPerMillionRub
  if (typeof price !== 'string') return null
  const cost = parseRubScaled(providerRubLabel(price))
  if (cost === null) return null
  const kopecks = proposedKopecks(cost, marginBps)
  if (kopecks === null) return null
  return `${kopecks / 100n}.${String(kopecks % 100n).padStart(2, '0')}`
}

function readRetail() {
  return boundedPolzaRead((signal) => loadRetail((path, init) => adminFetch(path, { ...init, signal })))
}

export default function AdminPolza() {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [key, setKey] = useState('')
  const [singleBusy, setBusy] = useState(false)
  const [batchBusy,setBatchBusy]=useState(false)
  const busy=singleBusy||batchBusy
  const [message, setMessage] = useState('')
  const [balance, setBalance] = useState<Balance | null>(null)
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [catalogPhase, setCatalogPhase] = useState<CatalogLoadPhase>('loading')
  const [loadFailure, setLoadFailure] = useState<LoadFailure>(null)
  const [loadRetry, setLoadRetry] = useState(0)
  const [margin, setMargin] = useState('40')
  const marginDraft = useRef<string | null>(null)
  const [marginError, setMarginError] = useState('')
  const [group, setGroup] = useState<CatalogGroup | 'all'>(() => {
    const value = new URLSearchParams(window.location.search).get('polzaType')
    return value === 'all' || GROUP_ORDER.includes(value as CatalogGroup) ? value as CatalogGroup | 'all' : 'text'
  })
  const [retail, setRetail] = useState<RetailState | null>(null)
  const [retailError, setRetailError] = useState('')
  const [editing, setEditing] = useState<({ id: string } & RetailChange) | null>(null)
  const [accessDirty, setAccessDirty] = useState(false)
  const [accessSaving, setAccessSaving] = useState(false)
  const [mediaDirty, setMediaDirty] = useState<Record<string, boolean>>({})
  const onMediaDirty = useCallback((model: string, dirty: boolean) => {
    setMediaDirty(previous => Boolean(previous[model]) === dirty ? previous : {...previous, [model]:dirty})
  }, [])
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

  // Явная загрузка с видимым состоянием ошибки: ни один GET не проглатывается молча.
  const loadAll = useCallback(async (signal: { cancelled: boolean }) => {
    let catalogOk = true
    let settingsOk = true
    let retailOk = true
    const settingsTask = boundedPolzaRead((abort) => request<Settings>('/settings', 'GET', undefined, abort)).then((state) => {
      if (signal.cancelled) return
      setSettings(state)
      if (marginDraft.current === null && typeof state.targetMarginBps === 'number') setMargin(String(state.targetMarginBps / 100))
    }).catch(() => { settingsOk = false })
    const catalogTask = boundedPolzaRead((abort) => request<{ catalog: Catalog }>('/catalog', 'GET', undefined, abort)).then((state) => {
      if (!signal.cancelled) setCatalog(state.catalog)
    }).catch(() => {
      catalogOk = false
    }).finally(() => { if (!signal.cancelled) setCatalogPhase(catalogOk ? 'ready' : 'failed') })
    const retailTask = readRetail().then((outcome) => {
      if (signal.cancelled) return
      if (outcome.status === 'loaded') { setRetail(outcome.retail); setRetailError('') }
      else { retailOk = false; setRetailError(outcome.message) }
    }).catch(() => { retailOk = false })
    void Promise.allSettled([settingsTask, catalogTask, retailTask]).then(() => {
      if (signal.cancelled) return
      setLoadFailure(null)
      if (!catalogOk || !settingsOk) setLoadFailure('page')
      else if (!retailOk) setLoadFailure('retail')
    })
  }, [])

  useEffect(() => {
    const signal = { cancelled: false }
    void loadAll(signal)
    return () => { signal.cancelled = true }
  }, [loadAll, loadRetry])

  function retryLoad() { setCatalogPhase('loading'); setLoadRetry((attempt) => attempt + 1) }

  function retryRetail() {
    void run(async () => {
      const outcome = await readRetail()
      if (outcome.status === 'loaded') { setRetail(outcome.retail); setRetailError(''); setLoadFailure((current) => current === 'retail' ? null : current); setMessage('Состояние активной публикации обновлено.') }
      else { setRetailError(outcome.message); setMessage(outcome.message) }
    })
  }

  useEffect(()=>{
    if(busy||accessSaving||editing||accessDirty||Object.values(mediaDirty).some(Boolean)||catalogPhase!=='ready')return
    const controller=new AbortController()
    const check=async()=>{
      if(document.hidden)return
      try{
        const result=await boundedPolzaRead(abort=>request<{catalog:Catalog}>('/catalog','GET',undefined,abort))
        if(controller.signal.aborted || !result.catalog || result.catalog.revision<=(catalog?.revision??0))return
        const rules=await readRetail()
        if(controller.signal.aborted)return
        if(rules.status==='loaded'){setRetail(rules.retail);setRetailError('')}
        setCatalog(result.catalog)
        setMessage('Каталог обновился. Проверьте новые цены.')
      }catch{ /* Keep the last snapshot on a transient read failure. */ }
    }
    const timer=window.setInterval(()=>void check(),60000)
    return ()=>{controller.abort();window.clearInterval(timer)}
  },[busy,accessSaving,editing,accessDirty,mediaDirty,catalogPhase,catalog?.revision])

  const catalogRows = useMemo(() => catalog?.rows ?? [], [catalog])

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

  // Native editors re-read the supplier quote while preserving their drafts.
  // Studio and selection rows, in contrast, are keyed by quote revision.
  const nativeIds=Object.values(PUBLISHABLE_MEDIA_MODELS).flat()
  const refreshBlocked=Object.entries(mediaDirty).some(([id,dirty])=>dirty&&!nativeIds.includes(id))
  function refreshCatalog() {
    void run(async () => {
      setCatalogPhase('loading')
      try {
        const state = await request<{ catalog: Catalog }>('/catalog/refresh', 'POST')
        setCatalog(state.catalog)
        const missing=nativeIds.filter(id=>mediaDirty[id]&&!state.catalog.rows.some(row=>publicPolzaId(row.upstreamId)===id))
        for(const id of missing)onMediaDirty(id,false)
        const rules=await readRetail()
        if(rules.status==='loaded'){setRetail(rules.retail);setRetailError('')}
        setCatalogPhase('ready')
        setLoadFailure((current) => current === 'catalog' ? null : current)
        setMessage(missing.length?'В новом каталоге нет моделей с черновиками. Изменения не применены. '+missing.join(', '):state.catalog.rows.length
          ? 'Каталог обновлён без платного запроса. Цены провайдера — только для чтения.'
          : 'Каталог обновлён: в нём нет моделей.')
      } catch (error) {
        setCatalogPhase('failed')
        const fresh = await boundedPolzaRead((abort) => request<{ catalog: Catalog }>('/catalog', 'GET', undefined, abort)).catch(() => null)
        if (fresh) setCatalog(fresh.catalog)
        throw error
      }
    })
  }

  function refreshRetail() {
    void run(async () => {
      const outcome = await readRetail()
      if (outcome.status === 'loaded') { setRetail(outcome.retail); setRetailError(''); setLoadFailure((current) => current === 'retail' ? null : current); setMessage('Состояние активной публикации обновлено.') }
      else setMessage(outcome.message)
    })
  }

  const confirmed = healthPhase === 'ready' && !health?.stale ? health : null
  const catalogLoading = catalogPhase === 'loading'
  const catalogFailed = catalogPhase === 'failed' && !catalog
  return <section className="polza-admin" aria-busy={busy}>
    {loadFailure && (
      <div className="polza-load-failure" role="alert">
        <p>{loadFailure === 'page'
          ? loadFailureText(loadRetry)
          : loadFailure === 'catalog'
            ? `Каталог не загружен. ${loadFailureText(loadRetry)}`
            : retailError || loadFailureText(loadRetry)}</p>
        <div className="polza-inline-actions">
          {loadFailure === 'page' && (
            <button type="button" onClick={retryLoad} disabled={busy}>{RETRY_PAGE_LABEL}</button>
          )}
          {loadFailure === 'catalog' && (
            <button type="button" onClick={retryLoad} disabled={busy}>{RETRY_CATALOG_LABEL}</button>
          )}
          {loadFailure === 'retail' && (
            <button type="button" onClick={retryRetail} disabled={busy}>{RETRY_RETAIL_LABEL}</button>
          )}
        </div>
      </div>
    )}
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
        <span title="Точная сумма — в развёрнутой таблице ниже">Кошелёк: <strong>{healthRubCompact(confirmed?.balanceRub?.amount)}</strong></span>
        <span title="Точная сумма — в развёрнутой таблице ниже">Доступно: <strong>{healthRubCompact(confirmed?.balanceRub?.available)}</strong></span>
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
        <small>{catalogLoading ? 'Каталог загружается…' : catalogFailed ? 'Каталог не загружен.' : catalogStatusText(catalog)}</small>
        <button type="button" disabled={busy || accessSaving || accessDirty || refreshBlocked || (!settings && !catalogFailed)} onClick={catalogFailed ? retryLoad : refreshCatalog}>{catalogFailed ? RETRY_CATALOG_LABEL : 'Обновить каталог'}</button>
        <button type="button" disabled={busy} onClick={refreshRetail}>Обновить доступ</button>
      </div>
      {catalogLoading && <p role="status">Загружаем каталог моделей Polza AI…</p>}
      {catalogFailed && <p role="alert">Каталог моделей и цены сейчас недоступны — это не пустой каталог. Повтори загрузку или обнови каталог вручную.</p>}
      {(catalog || (!catalogLoading && !catalogFailed)) && <PolzaCatalogMatrix
        rows={catalogRows} catalogCurrent={catalogPhase === 'ready' && !!catalog && !catalog.lastError}
        catalogRevision={catalog?.revision ?? 0}
        group={group}
        onGroupChange={(value) => {
          if (accessSaving) return false
          if (value === group) return false
          if ((accessDirty || Object.values(mediaDirty).some(Boolean)) && !window.confirm('В этом разделе есть несохранённые настройки модели. Отменить изменения и перейти?')) return false
          setAccessDirty(false)
          setMediaDirty({})
          setGroup(value)
          setEditing(null)
          const here = new URL(window.location.href)
          if (value === 'text') here.searchParams.delete('polzaType')
          else here.searchParams.set('polzaType', value)
          window.history.replaceState(window.history.state, '', here)
          return true
        }}
        onDirty={onMediaDirty} mediaDirty={mediaDirty}
        onBatch={setBatchBusy} onRetailSaved={setRetail}
        renderMediaRow={(row, media, picker, report, epoch) => {
          return (
            <AdminPolzaMediaPolicyRow key={group + ':' + row.upstreamId+':'+epoch} picker={picker} report={report} media={media} row={row}
              supplierDate={catalogDateLabel(row)} busy={busy || accessSaving}
              marginInput={margin} catalogRevision={catalog?.revision ?? 0} onDirtyChange={onMediaDirty} />
          )
        }}
        busy={busy || accessSaving}
        marginInput={margin}
        onMarginChange={(value) => { marginDraft.current = value; setMargin(value); setMarginError('') }}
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
            if (marginDraft.current === margin) marginDraft.current = null
            setSettings((current) => current && { ...current, targetMarginBps })
            setMessage('Маржа сохранена. Цены для пользователей не изменены.')
          })
        }}
        retail={retail}
        retailError={retailError}
        onOpenRetail={(row, change) => {
          if (accessSaving) return
          if (editing?.id !== row.upstreamId && accessDirty && !window.confirm('Не сохранены настройки этой модели. Отменить изменения?')) return
          setAccessDirty(true)
          if (retailControl(row, retail) === 'disable-only' && change.enabled === false) {
            setEditing({ id: row.upstreamId, enabled: false }); return
          }
          setEditing((current) => ({
            ...(current?.id === row.upstreamId ? current : { id: row.upstreamId }),
            ...change,
          }))
        }}
        editingToggle={editing}
        renderAccess={(row) => retail && (retailControl(row, retail) === 'full' ||
          (retailControl(row, retail) === 'disable-only' && editing?.id === row.upstreamId && editing.enabled === false)) ? (
          <RetailAccessEditor key={row.upstreamId} modelId={row.upstreamId} name={row.name} entry={retail.rows[publicPolzaId(row.upstreamId)]} revision={retail.revision} busy={busy || accessSaving || (editing !== null && editing.id !== row.upstreamId)}
            hasDraft={editing?.id === row.upstreamId} requestedEnabled={editing?.id === row.upstreamId ? editing.enabled : undefined}
            requestedPlans={editing?.id === row.upstreamId ? editing.plans : undefined} onSavingChange={setAccessSaving}
            suggestedPrices={{ priceIn: catalog?.lastError ? null : suggestedPriceFor(row, 'in', margin), priceOut: catalog?.lastError ? null : suggestedPriceFor(row, 'out', margin) }}
            onSaved={(state) => { setRetail(state); if (editing?.id === row.upstreamId) { setEditing(null); setAccessDirty(false) } }}
            onClose={() => { setEditing(null); setAccessDirty(false) }} />
        ) : null}
      />}
      {catalog && catalog.rows.length === 0 && catalog.fetchedAt && <p>В каталоге нет моделей.</p>}
    </article>
  </section>
}
