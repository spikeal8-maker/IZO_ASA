import { AdminPolzaImagePolicy } from './AdminPolzaImagePolicy'
import { Fragment, useEffect, useMemo, useState, type FormEvent } from 'react'
import { adminFetch } from './adminApi'
import { RetailAccessEditor } from './adminPolzaRetail'
import {
  isRetailEligible, loadRetail, publicPolzaId, retailActiveLabel, retailActivePricesLabel, type RetailState,
} from './polzaRetailPolicy.ts'
import {
  GROUP_LABELS,
  catalogDateLabel,
  directionEconomics,
  filterRows,
  formatMarginBps,
  formatRubScaled,
  groupRows,
  makerLabel,
  providerRubLabel, quotedUnitsLabel,
  type CatalogBusinessRow,
  type CatalogGroup,
} from './polzaCatalogBusiness'
import './adminPolza.css'

const endpoint = '/admin/polza'
const fields = ['costIn', 'costOut', 'priceIn', 'priceOut'] as const
const labels = ['Вход: себестоимость', 'Выход: себестоимость', 'Вход: цена в ИЗО', 'Выход: цена в ИЗО']
type PriceField = typeof fields[number]
type Row = { modelId: string } & Record<PriceField, string | null>
type Pricing = { revision: number; rows: Row[] }
type Balance = { verified: boolean; reason?: string; balanceReason?: string; keyUsageRub?: Record<string, string | null>; balanceRub?: Record<string, string> }
type Settings = { configured: boolean; pricing: Pricing }
type CatalogRow = { upstreamId: string; name: string; inputPerMillionRub: string | null; outputPerMillionRub: string | null } & CatalogBusinessRow
type Catalog = { revision: number; fetchedAt: string | null; lastError: { at: string; code: string } | null; rows: CatalogRow[] }

const rub = /^[0-9]{1,10}(?:\.[0-9]{1,8})?$/
const draftModelId = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\/[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/
const emptyRow: Row = { modelId: '', costIn: null, costOut: null, priceIn: null, priceOut: null }
const messages: Record<string, string> = {
  NO_KEY: 'Сначала сохрани API-ключ.',
  KEY_REJECTED: 'Polza AI не приняла этот ключ.',
  ACCESS_DENIED: 'Ключу или серверу не разрешена проверка баланса.',
  RATE_LIMITED: 'Polza AI ограничила частоту проверок. Попробуй позже.',
  PROVIDER_UNAVAILABLE: 'Не удалось связаться с Polza AI.',
  INVALID_RESPONSE: 'Polza AI вернула неожиданный формат баланса.',
}
const catalogErrors: Record<string, string> = {
  POLZA_CATALOG_UNREACHABLE: 'Каталог Polza AI недоступен.',
  POLZA_CATALOG_OFFLINE: 'Каталог выключен: приватный маршрут не настроен.',
  POLZA_CATALOG_SOCK_INVALID: 'Приватный маршрут каталога настроен неверно.',
  POLZA_CATALOG_TRANSPORT_UNAVAILABLE: 'Приватный маршрут каталога недоступен на этом сервере.',
  POLZA_CATALOG_HTTP_ERROR: 'Polza AI ответила ошибкой на запрос каталога.',
  POLZA_CATALOG_INVALID: 'Polza AI вернула каталог в неожиданном формате.',
  POLZA_CATALOG_TOO_LARGE: 'Каталог слишком большой и не сохранён.',
  POLZA_RESPONSE_TOO_LARGE: 'Каталог слишком большой и не сохранён.',
  POLZA_CONTENT_ENCODING_UNSUPPORTED: 'Каталог пришёл в неожиданном формате.',
  POLZA_CATALOG_SETTINGS_UNAVAILABLE: 'Хранилище каталога повреждено — нужен администратор.',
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
    throw new Error(response.status === 409
      ? 'Цены были изменены в другой вкладке. Обнови страницу перед сохранением.'
      : response.status === 422 ? 'Проверь формат ключа, ID модели и цен.'
        : response.status === 401 || response.status === 403 ? 'Нужен вход с правами администратора.'
          : response.status === 502 ? catalogErrors[detail] || 'Не удалось обновить каталог.'
            : 'Операцию не удалось подтвердить. Обнови страницу и проверь состояние.')
  }
  return response.json() as Promise<T>
}

function catalogStatusText(catalog: Catalog | null): string {
  if (!catalog) return 'Каталог не загружен.'
  const when = catalog.fetchedAt ? new Date(catalog.fetchedAt).toLocaleString('ru-RU') : null
  if (catalog.lastError) {
    const problem = catalogErrors[catalog.lastError.code] || 'Обновление каталога не удалось.'
    return when ? `${problem} Показан последний успешный снимок от ${when}.` : problem
  }
  return when ? `Каталог обновлён: ${when} (ревизия ${catalog.revision}).` : 'Каталог ещё не обновлялся.'
}

function economicsCell(economics: ReturnType<typeof directionEconomics>) {
  if (!economics.comparable) {
    return <span className="polza-margin-unavailable" title={economics.reason ?? undefined}>не сравнимо</span>
  }
  if (economics.contributionScaled === null) {
    return <span className="polza-margin-unavailable" title={economics.reason ?? undefined}>—</span>
  }
  const contribution = formatRubScaled(economics.contributionScaled)
  return <span className="polza-margin-estimate" title="Оценка по каталожной цене провайдера">
    {contribution} ₽/млн{economics.marginBps === null ? '' : ' · ' + formatMarginBps(economics.marginBps)}
  </span>
}

function providerPriceCell(value: string | null | undefined, row: CatalogBusinessRow, native = false) {
  const tokenQuote = row.pricingVerified && value != null ? providerRubLabel(value) + ' ₽' : ''
  const unitQuote = native && row.quotedUnits?.length ? quotedUnitsLabel(row) : ''
  const quote = [tokenQuote, unitQuote].filter(Boolean).join('; ') || '—'
  return quote !== '—' && row.pricingConditional ? quote + ' (условная ставка)' : quote
}

export default function AdminPolza() {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [rows, setRows] = useState<Row[]>([])
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [balance, setBalance] = useState<Balance | null>(null)
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [izo, setIzo] = useState<Record<string, Partial<Pick<Row, 'priceIn' | 'priceOut'>>>>({})
  const [search, setSearch] = useState('')
  const [selectedGroup, setSelectedGroup] = useState<CatalogGroup | null>(null)
  const [retail, setRetail] = useState<RetailState | null>(null)
  const [retailError, setRetailError] = useState('')
  const [editing, setEditing] = useState<string | null>(null)

  useEffect(() => {
    let current = true
    void request<Settings>('/settings').then((state) => {
      if (!current) return
      setSettings(state); setRows(state.pricing.rows)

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

  const savedPrices = useMemo(() => new Map(settings?.pricing.rows.map((row) => [row.modelId, row])), [settings?.pricing.rows])
  const grouped = useMemo(() => groupRows(filterRows(catalog?.rows ?? [], search)), [catalog, search])
  const activeGroup = selectedGroup && grouped.some((g) => g.group === selectedGroup)
    ? selectedGroup
    : grouped[0]?.group ?? null

  async function run(action: () => Promise<void>) {
    setBusy(true)
    setMessage('')
    try { await action() }
    catch (error) { setMessage(error instanceof Error ? error.message : 'Операция не выполнена.') }
    finally { setBusy(false) }
  }

  function update(index: number, patch: Partial<Row>) {
    setRows((current) => current.map((row, i) => i === index ? { ...row, ...patch } : row))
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
        // Surface the server-side provenance: last good snapshot + lastError.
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

  function saveIzoPrices() {
    if (!settings || !catalog) return
    const merged = new Map(savedPrices)
    const allowed = new Set(catalog.rows.map((row) => row.upstreamId).filter((id) => draftModelId.test(id)))
    for (const [modelId, edit] of Object.entries(izo)) {
      if (allowed.has(modelId)) merged.set(modelId, { ...emptyRow, ...savedPrices.get(modelId), modelId, ...edit })
    }
    if (merged.size > 120) {
      setMessage('Строк цен слишком много (не больше 120). Убери лишние модели из проекта цен.')
      return
    }
    void run(async () => {
      const state = await request<{ pricing: Pricing }>('/pricing', 'PUT', { revision: settings.pricing.revision, rows: [...merged.values()] })
      setSettings((current) => current && { ...current, pricing: state.pricing })
      setRows(state.pricing.rows)
      setIzo({})
      setMessage('Цены ИЗО сохранены. Списания не изменились.')
    })
  }

  return <section className="polza-admin" aria-busy={busy}>
    <AdminPolzaImagePolicy disabled={busy} />
    <AdminPolzaImagePolicy disabled={busy} media="video" />
    <article className="card">
      <h2>Подключение Polza AI</h2>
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
    </article>
    <p role="status">{message}</p>
    <article className="card">
      <h2>Каталог моделей и цен Polza AI</h2>
      <p>Цены провайдера — Polza AI, только для чтения; «—» означает, что цена не подтверждена. Маржа — оценка по каталожной цене провайдера и цене ИЗО, не фактическое списание. Обновление — один read-only запрос без ключа и без платных операций. Колонка «Доступ в ИЗОчат» — активная публикация текста; проект цен на неё не влияет.</p>
      <p><strong>{catalogStatusText(catalog)}</strong></p>
      <div className="polza-controls">
        <button type="button" disabled={busy || !settings} onClick={refreshCatalog}>Обновить каталог</button>
        <button type="button" disabled={busy} onClick={refreshRetail}>Обновить доступ</button>
        <button type="button" disabled={busy || !settings || !catalog || !catalog.rows.some((row) => draftModelId.test(row.upstreamId))} onClick={saveIzoPrices}>Сохранить цены ИЗО</button>
        <label>Поиск<input type="search" value={search} maxLength={120} onChange={(e) => setSearch(e.target.value)} placeholder="модель или ID" disabled={!catalog} /></label>
      </div>
      {grouped.length > 0 && <nav className="polza-tabs" aria-label="Группы моделей">
        {grouped.map(({ group, rows: groupRowsList }) => (
          <button key={group} type="button" aria-pressed={activeGroup === group} onClick={() => setSelectedGroup(group)} className={activeGroup === group ? 'active' : ''}>
            {GROUP_LABELS[group]} ({groupRowsList.length})
          </button>
        ))}
      </nav>}
      {catalog && catalog.rows.length > 0 && grouped.length === 0 && <p>Ничего не найдено по запросу «{search.trim()}».</p>}
      {grouped.length > 0 && <div className="polza-table"><table>
        <thead><tr>
          <th>Модель</th><th>Владелец в каталоге</th><th>Дата каталога</th><th>Тип</th>
          <th>Провайдер: вход, ₽/млн</th><th>Провайдер: выход, ₽/млн</th>
          <th>ИЗО проект: вход, ₽/млн</th><th>ИЗО проект: выход, ₽/млн</th>
          <th>Маржа проекта: вход</th><th>Маржа проекта: выход</th>
          <th>Доступ в ИЗОчат</th>
        </tr></thead>
        {grouped.filter((g) => g.group === activeGroup).map(({ group, rows: groupRowsList }) => <tbody key={group}>
          <tr className="polza-group-row"><th colSpan={11} scope="colgroup">{GROUP_LABELS[group]} ({groupRowsList.length})</th></tr>
          {groupRowsList.map((row, i) => {
            const edit = { ...savedPrices.get(row.upstreamId), ...izo[row.upstreamId] }
            const editable = draftModelId.test(row.upstreamId)
            const inputEconomics = directionEconomics(row, edit.priceIn, 'in')
            const outputEconomics = directionEconomics(row, edit.priceOut, 'out')
            const eligible = isRetailEligible(row)
            const entry = retail?.rows[publicPolzaId(row.upstreamId)]
            return <Fragment key={row.upstreamId}>
            <tr>
              <td>{row.name && row.name !== row.upstreamId ? `${row.name} (${row.upstreamId})` : row.upstreamId}</td>
              <td>{makerLabel(row)}</td>
              <td>{catalogDateLabel(row)}</td>
              <td>{row.modelType ?? '—'}</td>
              <td>{providerPriceCell(row.inputPerMillionRub, row, true)}</td>
              <td>{providerPriceCell(row.outputPerMillionRub, row)}</td>
              {(['priceIn', 'priceOut'] as const).map((field, j) => <td key={field}>
                <input aria-label={`${j === 0 ? 'ИЗО вход' : 'ИЗО выход'}, строка ${i + 1}`} inputMode="decimal" maxLength={19} disabled={busy || !settings || !editable}
                  value={edit[field] ?? ''}
                  onChange={(e) => setIzo((current) => ({ ...current, [row.upstreamId]: { ...current[row.upstreamId], [field]: e.target.value.trim().replace(',', '.') || null } }))} />
              </td>)}
              <td>{economicsCell(inputEconomics)}</td>
              <td>{economicsCell(outputEconomics)}</td>
              <td>
                {eligible && retail ? <>
                  <div>{retailActiveLabel(entry)}</div>
                  <div>{retailActivePricesLabel(entry)}</div>
                  <button type="button" disabled={busy} onClick={() => setEditing((current) => (current === row.upstreamId ? null : row.upstreamId))}>
                    {editing === row.upstreamId ? 'скрыть панель' : 'изменить доступ'}
                  </button>
                </> : <span className="polza-margin-unavailable" title={retail ? 'Не подтверждённая текстовая модель или цена в другой единице' : retailError || 'Контроль активной публикации недоступен'}>недоступно</span>}
              </td>
            </tr>
            {eligible && retail && editing === row.upstreamId && <tr className="polza-retail-row"><td colSpan={11}>
              <RetailAccessEditor row={row} entry={entry} revision={retail.revision} busy={busy}
                draftPrices={{ priceIn: edit.priceIn ?? null, priceOut: edit.priceOut ?? null }}
                onSaved={(state, savedMessage) => { setRetail(state); setMessage(savedMessage) }}
                onClose={() => setEditing(null)} />
            </td></tr>}
            </Fragment>
          })}
        </tbody>)}
      </table></div>}
      {catalog && catalog.rows.length === 0 && catalog.fetchedAt && <p>В каталоге нет моделей.</p>}
    </article>
    <article className="card">
      <h2>Проект цен на текстовые модели</h2>
      <p>Рубли за 1 млн токенов. Пустое поле означает «не задано», а не нулевую цену. Проект не участвует в списаниях и не включает платную генерацию.</p>
      <form onSubmit={(event) => {
        event.preventDefault()
        if (!settings) return
        const next = rows.map((row) => ({ ...row, modelId: row.modelId.trim() }))
        if (next.some((row) => !row.modelId.includes('/') || fields.some((field) => row[field] !== null && !rub.test(row[field]!)))) {
          setMessage('Укажи ID вида провайдер/модель и неотрицательные цены с точкой или запятой.')
          return
        }
        void run(async () => {
          const state = await request<{ pricing: Pricing }>('/pricing', 'PUT', {
            revision: settings.pricing.revision, rows: next,
          })
          setSettings((previous) => previous && { ...previous, pricing: state.pricing })
          setRows(state.pricing.rows)
          setMessage('Проект цен сохранён. Списания не изменились.')
        })
      }}>
        <div className="polza-table"><table><thead><tr><th>Точный ID модели Polza AI</th>{labels.map((label) => <th key={label}>{label}, ₽</th>)}<th>Действие</th></tr></thead>
          <tbody>{rows.map((row, i) => <tr key={i}>
            <td><input aria-label={`ID модели, строка ${i + 1}`} placeholder="провайдер/модель" value={row.modelId} maxLength={192} required disabled={busy || !settings} onChange={(e) => update(i, { modelId: e.target.value })} /></td>
            {fields.map((field, j) => <td key={field}><input aria-label={`${labels[j]}, строка ${i + 1}`} inputMode="decimal" maxLength={19} value={row[field] ?? ''} disabled={busy || !settings} onChange={(e) => update(i, { [field]: e.target.value.trim().replace(',', '.') || null })} /></td>)}
            <td><button type="button" disabled={busy || !settings} onClick={() => setRows((current) => current.filter((_, n) => n !== i))}>Удалить</button></td>
          </tr>)}</tbody></table></div>
        <div className="polza-controls"><button type="button" disabled={busy || !settings || rows.length >= 120} onClick={() => setRows((current) => [...current, { ...emptyRow }])}>Добавить модель</button><button type="submit" disabled={busy || !settings}>Сохранить проект цен</button></div>
      </form>
    </article>
  </section>
}