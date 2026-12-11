// Админ → Модели → «ИЗОчат / Текстовые модели»: одна модель по умолчанию, один
// системный промпт и честная доступность эффективного каталога. Только принятые
// эндпоинты (GET /api/admin/assistants, GET /api/phone/chat/models, POST
// /api/admin/settings/assistant_chat_defaults); пишет только defaultModel, systemPrompt и webSearch.
import { useCallback, useEffect, useMemo, useState } from 'react'
import { ensureSessionRefreshedV2 } from './authV2'
import AdminIzoSearchSettings, { type SearchDraft, type WebSearchPolicy } from './adminIzoSearchSettings'

const API = (import.meta as ImportMeta & { env?: { VITE_API_BASE_URL?: string } }).env?.VITE_API_BASE_URL || '/api'
const PROMPT_LIMIT = 4000

function searchDraft(policy?: WebSearchPolicy) {
  return {
    enabled: policy?.enabled ?? true,
    maxResults: policy?.maxResults ?? 5,
    allowed: policy?.allowedDomains?.join('\n') ?? '',
    blocked: policy?.blockedDomains?.join('\n') ?? '',
  }
}

function searchPayload(draft: SearchDraft): WebSearchPolicy {
  const domains = (value: string) => value.split(/[\s,;]+/).filter(Boolean)
  return {
    enabled: draft.enabled,
    maxResults: draft.maxResults,
    allowedDomains: domains(draft.allowed),
    blockedDomains: domains(draft.blocked),
  }
}


type CatalogModel = {
  id: string
  name: string
  provider: string
  tokenCost: number
  tokenKind: string
  description: string
  available?: boolean
  unavailableReason?: string
  contextChars?: number
}

type ChatConfig = {
  defaultModel: string
  systemPrompt?: string
  localModel?: string
  localLabel?: string
  localEnabled?: boolean
  webSearch?: WebSearchPolicy
  [key: string]: unknown
}

type AssistantsData = { config?: { chat?: ChatConfig }; webSearchRelay?: 'connected' | 'unavailable' }
type CatalogData = { defaultModel?: string; models?: CatalogModel[] }

async function aiczFetch(path: string, init: RequestInit = {}) {
  const headers = new Headers(init.headers)
  const request = () => fetch(`${API}${path}`, { ...init, headers, credentials: 'include' })
  let response = await request()
  if (response.status === 401 && await ensureSessionRefreshedV2()) response = await request()
  return response
}

// Моделью по умолчанию может быть любая доступная строка эффективного
// каталога, включая настоящие строки llama.cpp с точными registry-id:
// normalize_default_model принимает и alias, и llama:<id>, и включённые
// API-модели, а fallback при потере значения идёт только на локальный чат.
function isDefaultEligible(model: CatalogModel): boolean {
  return model.available !== false
}

function modelStatus(model: CatalogModel): { text: string; tone: 'ok' | 'warn' | 'bad' } {
  if (model.available === false) return { text: model.unavailableReason || 'Недоступна', tone: 'bad' }
  if (model.provider === 'local') return { text: 'Локально · доступна', tone: 'ok' }
  return { text: 'Доступна', tone: 'ok' }
}

function modelLabel(model: CatalogModel): string {
  const cost = model.tokenKind === 'free' ? 'бесплатно' : `${model.tokenCost} жет/сообщ.`
  return `${model.name} · ${model.id} · ${cost}`
}

export default function AdminIzoChatModels() {
  const [assistants, setAssistants] = useState<AssistantsData | null>(null)
  const [catalog, setCatalog] = useState<CatalogData | null>(null)
  const [loadErr, setLoadErr] = useState('')
  const [draftModel, setDraftModel] = useState<string | null>(null)
  const [draftPrompt, setDraftPrompt] = useState<string | null>(null)
  const [draftSearch, setDraftSearch] = useState(() => searchDraft())
  const [saving, setSaving] = useState(false)
  const [msg, setMsg] = useState('')
  const [msgTone, setMsgTone] = useState<'ok' | 'bad'>('ok')

  const load = useCallback(async () => {
    setLoadErr('')
    try {
      const assistantsResponse = await aiczFetch('/admin/assistants')
      if (!assistantsResponse.ok) throw new Error(`/api/admin/assistants -> HTTP ${assistantsResponse.status}`)
      const assistantsData = await assistantsResponse.json() as AssistantsData
      const catalogResponse = await aiczFetch('/phone/chat/models')
      if (!catalogResponse.ok) throw new Error(`/api/phone/chat/models -> HTTP ${catalogResponse.status}`)
      const catalogData = await catalogResponse.json() as CatalogData
      setAssistants(assistantsData)
      setCatalog(catalogData)
      setDraftModel(String(assistantsData.config?.chat?.defaultModel || ''))
      setDraftPrompt(String(assistantsData.config?.chat?.systemPrompt || ''))
      setDraftSearch(searchDraft(assistantsData.config?.chat?.webSearch))
    } catch (error) {
      setLoadErr(error instanceof Error ? error.message : 'Не удалось загрузить данные ИЗОчат')
    }
  }, [])

  useEffect(() => {
    // Паттерн существующих админ-страниц: загрузка вне синхронной фазы эффекта.
    queueMicrotask(() => { void load() })
  }, [load])

  const chat = assistants?.config?.chat
  const savedModel = chat?.defaultModel || ''
  const savedPrompt = String(chat?.systemPrompt || '')
  const models = useMemo(() => catalog?.models || [], [catalog])
  // Алиас «ИЗО Чат» бэкенд сохраняет валидным как default навсегда
  // (исторические треды и сохранённые значения зависят от него), даже когда
  // настоящие llama-строки вытеснили его из каталога — поэтому сохранённый
  // alias всегда остаётся вариантом селектора.
  const defaultEligible = useMemo(() => {
    const eligible = models.filter(isDefaultEligible)
    if (savedModel === 'local:izo-chat' && !eligible.some((model) => model.id === savedModel)) {
      return [{ id: savedModel, name: 'ИЗО Чат', provider: 'local', tokenCost: 0, tokenKind: 'free', description: 'Локальный чат · стабильный alias' }, ...eligible]
    }
    return eligible
  }, [models, savedModel])
  const effectiveModel = catalog?.defaultModel || ''
  const effectiveMismatch = Boolean(savedModel) && effectiveModel !== savedModel
  const effectiveIsPaid = models.find((model) => model.id === effectiveModel)?.tokenKind !== 'free'
  const modelMissingInCatalog = Boolean(draftModel) && !models.some((model) => model.id === draftModel)
  const localServerSilent = models.every((model) => model.provider !== 'local')
  const search = searchPayload(draftSearch)
  const searchDirty = JSON.stringify(search) !== JSON.stringify(searchPayload(searchDraft(chat?.webSearch)))
  const dirty = draftModel !== savedModel || (draftPrompt ?? '') !== savedPrompt || searchDirty
  const promptLength = (draftPrompt ?? '').length

  const save = async () => {
    if (!chat || draftModel === null || !dirty || saving) return
    setSaving(true)
    setMsg('')
    try {
      const response = await aiczFetch('/admin/settings/assistant_chat_defaults', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ settings: {
          ...(draftModel !== savedModel ? { defaultModel: draftModel } : {}),
          ...((draftPrompt ?? '') !== savedPrompt ? { systemPrompt: (draftPrompt ?? '').slice(0, PROMPT_LIMIT) } : {}),
          ...(searchDirty ? { webSearch: search } : {}),
        } }),
      })
      const result = await response.json().catch(() => null) as { ok?: boolean; detail?: string } | null
      if (!response.ok || !result?.ok) {
        setMsgTone('bad')
        setMsg(result?.detail === 'INVALID_WEB_SEARCH_POLICY' ? 'Проверьте домены: укажите имена без ссылок, портов и звёздочек.' : result?.detail || `Ошибка сохранения: HTTP ${response.status}`)
        return
      }
      setMsg('Изменения сохранены. Остальные настройки не менялись.')
      setMsgTone('ok')
      await load()
    } finally {
      setSaving(false)
    }
  }

  if (loadErr) return <div className="aicz">
    <style>{CSS}</style>
    <div className="aicz-error" role="alert">{loadErr} <button type="button" onClick={() => { void load() }}>Повторить</button></div>
  </div>

  if (!assistants || !catalog || draftModel === null || draftPrompt === null) return <div className="aicz">
    <style>{CSS}</style>
    <div className="aicz-loading">Загружаем настройки ИЗОчат…</div>
  </div>

  return <div className="aicz">
    <style>{CSS}</style>

    <section className="aicz-card" aria-label="Модель по умолчанию ИЗОчат">
      <h2>Модель по умолчанию</h2>
      <p className="aicz-hint">
        Значение применяется только когда пользователь не выбрал модель явно. Алиас «ИЗО Чат» —
        это чат, а не отдельная модель: пока локальный рантайм даёт настоящие строки, в каталоге
        видны реальные llama.cpp-модели с точными registry-id, и любая из них может быть дефолтом.
      </p>
      <label className="aicz-field">
        <span>Сохранённая модель</span>
        <select value={draftModel} onChange={(event) => setDraftModel(event.target.value)} aria-label="Модель по умолчанию">
          {!defaultEligible.some((model) => model.id === draftModel) && <option value={draftModel}>{draftModel || '—'} · недоступна сейчас</option>}
          {defaultEligible.map((model) => <option key={model.id} value={model.id}>{modelLabel(model)}</option>)}
        </select>
      </label>
      {!defaultEligible.some((model) => model.id === draftModel) && draftModel && <div className="aicz-note warn">
        Сохранённая модель «{draftModel}» сейчас недоступна в эффективном каталоге и не может работать
        дефолтом. Сервер не подменяет её платной моделью молча — восстановите доступность или
        выберите доступную модель, чтобы зафиксировать явное решение.
      </div>}
      {modelMissingInCatalog && <div className="aicz-note warn">
        Сохранённая модель «{draftModel}» сейчас отсутствует в эффективном каталоге. Сервер не подменяет её
        платной моделью молча — проверьте доступность и выберите новую модель по умолчанию.
      </div>}
      {effectiveMismatch && <div className={`aicz-note ${effectiveIsPaid ? 'bad' : 'warn'}`}>
        Эффективный каталог сейчас использует «{effectiveModel}» (fallback сервера, сохранённая модель недоступна).
        {effectiveIsPaid
          ? ' Это платная модель: она не была включена автоматически — восстановите доступность локальной модели или сохраните явный выбор.'
          : ' Платный fallback не выбирается этой страницей автоматически.'}
      </div>}
      <table className="aicz-table" aria-label="Каталог текстовых моделей">
        <thead><tr><th>Модель</th><th>Id</th><th>Тип</th><th>Статус</th></tr></thead>
        <tbody>
          {models.map((model) => {
            const status = modelStatus(model)
            return <tr key={model.id}>
              <td>{model.name}</td>
              <td><code>{model.id}</code></td>
              <td>{model.provider === 'local' ? 'локальная' : 'API'}</td>
              <td><span className={`aicz-status ${status.tone}`}>{status.text}</span></td>
            </tr>
          })}
        </tbody>
      </table>
      {localServerSilent && <div className="aicz-note warn">
        Локальных моделей в каталоге нет: llama.cpp-сервер офлайн или отключён. Пользователи видят это
        состояние явно — страница не включает доступ ничего автоматически.
      </div>}
    </section>

    <AdminIzoSearchSettings value={draftSearch} onChange={setDraftSearch} relay={assistants.webSearchRelay} />

    <section className="aicz-card" aria-label="Системный промпт ИЗОчат">
      <h2>Системный промпт ИЗОчат</h2>
      <p className="aicz-hint">
        Приватный промпт основной модели: не входит в публичный каталог и не показывается пользователям.
        Ограничение {PROMPT_LIMIT} символов; инъектируется ровно один раз к каждому ответу.
      </p>
      <label className="aicz-field">
        <span>Промпт</span>
        <textarea
          value={draftPrompt}
          maxLength={PROMPT_LIMIT}
          rows={6}
          placeholder="Например: ты — ИЗО АСА, помогаешь школьникам…"
          onChange={(event) => setDraftPrompt(event.target.value.slice(0, PROMPT_LIMIT))}
          aria-label="Системный промпт"
        />
      </label>
      <div className="aicz-counter">{promptLength} / {PROMPT_LIMIT}</div>
      <div className="aicz-actions">
        <button type="button" className="primary" disabled={!dirty || saving} onClick={() => { void save() }}>
          {saving ? 'Сохраняем…' : 'Сохранить'}
        </button>
        <button type="button" disabled={saving || draftPrompt === ''} onClick={() => setDraftPrompt('')}>Очистить промпт</button>
      </div>
      {msg && <div className={`aicz-note ${msgTone}`} role="status">{msg}</div>}
      <p className="aicz-hint">
        Сохранение пишет только defaultModel, systemPrompt и webSearch в существующий конфиг assistant_models:
        цены, тарифы, опубликованные модели и остальные разделы не изменяются. Значения по умолчанию
        применяются лишь при отсутствии явного выбора.
      </p>
    </section>
  </div>
}

const CSS = `
.aicz { display: flex; flex-direction: column; gap: 16px; }
.aicz-card { border: 1px solid rgba(148, 163, 184, 0.25); border-radius: 14px; padding: 16px 18px; background: rgba(15, 23, 42, 0.35); }
.aicz-card h2 { margin: 0 0 6px; font-size: 17px; }
.aicz-hint { margin: 0 0 12px; color: #94a3b8; font-size: 13px; line-height: 1.45; }
.aicz-field { display: flex; flex-direction: column; gap: 6px; font-size: 13px; color: #cbd5e1; }
.aicz-field select, .aicz-field textarea { background: rgba(2, 6, 23, 0.6); color: #e2e8f0; border: 1px solid rgba(148, 163, 184, 0.35); border-radius: 10px; padding: 9px 10px; font: inherit; }
.aicz-field textarea { resize: vertical; }
.aicz-counter { margin-top: 6px; font-size: 12px; color: #64748b; text-align: right; }
.aicz-actions { display: flex; gap: 10px; margin-top: 12px; }
.aicz-actions button, .aicz-error button { border-radius: 10px; border: 1px solid rgba(148, 163, 184, 0.35); background: rgba(2, 6, 23, 0.5); color: #e2e8f0; padding: 8px 14px; cursor: pointer; }
.aicz-actions button.primary { background: #2563eb; border-color: #2563eb; }
.aicz-actions button:disabled { opacity: 0.5; cursor: default; }
.aicz-note { margin-top: 10px; border-radius: 10px; padding: 9px 12px; font-size: 13px; line-height: 1.45; }
.aicz-note.warn { background: rgba(217, 119, 6, 0.14); border: 1px solid rgba(217, 119, 6, 0.4); color: #fbbf24; }
.aicz-note.bad { background: rgba(220, 38, 38, 0.14); border: 1px solid rgba(220, 38, 38, 0.45); color: #fca5a5; }
.aicz-note.ok { background: rgba(22, 163, 74, 0.14); border: 1px solid rgba(22, 163, 74, 0.4); color: #86efac; }
.aicz-table { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 13px; }
.aicz-table th, .aicz-table td { text-align: left; padding: 7px 8px; border-bottom: 1px solid rgba(148, 163, 184, 0.18); }
.aicz-table th { color: #94a3b8; font-weight: 600; }
.aicz-table code { font-size: 12px; color: #cbd5e1; }
.aicz-status { font-size: 12px; }
.aicz-status.ok { color: #86efac; }
.aicz-status.warn { color: #fbbf24; }
.aicz-status.bad { color: #fca5a5; }
.aicz-loading { color: #94a3b8; padding: 18px 4px; }
.aicz-error { color: #fca5a5; display: flex; gap: 10px; align-items: center; }
@media (max-width: 720px) { .aicz-table { display: block; overflow-x: auto; } }
`
