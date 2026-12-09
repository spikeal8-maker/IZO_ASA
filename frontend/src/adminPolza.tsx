import { useEffect, useState, type FormEvent } from 'react'
import { adminFetch } from './adminApi'
import './adminPolza.css'

const endpoint = '/admin/polza'
const fields = ['costIn', 'costOut', 'priceIn', 'priceOut'] as const
const labels = ['Вход: себестоимость', 'Выход: себестоимость', 'Вход: цена в ИЗО', 'Выход: цена в ИЗО']
type PriceField = typeof fields[number]
type Row = { modelId: string } & Record<PriceField, string | null>
type Pricing = { revision: number; rows: Row[] }
type Balance = { verified: boolean; reason?: string; balanceReason?: string; keyUsageRub?: Record<string, string | null>; balanceRub?: Record<string, string> }
type Settings = { configured: boolean; pricing: Pricing }

const rub = /^[0-9]{1,10}(?:\.[0-9]{1,8})?$/
const emptyRow: Row = { modelId: '', costIn: null, costOut: null, priceIn: null, priceOut: null }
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
    throw new Error(response.status === 409
      ? 'Цены были изменены в другой вкладке. Обнови страницу перед сохранением.'
      : response.status === 422 ? 'Проверь формат ключа, ID модели и цен.'
        : response.status === 401 || response.status === 403 ? 'Нужен вход с правами администратора.'
          : 'Операцию не удалось подтвердить. Обнови страницу и проверь состояние.')
  }
  return response.json() as Promise<T>
}

export default function AdminPolza() {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [rows, setRows] = useState<Row[]>([])
  const [key, setKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [balance, setBalance] = useState<Balance | null>(null)

  useEffect(() => {
    let current = true
    void request<Settings>('/settings').then((state) => {
      if (current) { setSettings(state); setRows(state.pricing.rows) }
    }).catch(() => { if (current) setMessage('Не удалось загрузить настройки Polza AI.') })
    return () => { current = false }
  }, [])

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

  function savePrices(event: FormEvent) {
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
  }

  return <section className="polza-admin" aria-busy={busy}>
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
      <h2>Проект цен на текстовые модели</h2>
      <p>Рубли за 1 млн токенов. Пустое поле означает «не задано», а не нулевую цену. Проект не участвует в списаниях и не включает платную генерацию.</p>
      <form onSubmit={savePrices}>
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
