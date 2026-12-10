import { useCallback, useEffect, useState } from 'react'
import { ensureSessionRefreshedV2 } from './authV2'

// Bounded admin component for the private ComfyUI source registry
// (COMFY-SOURCE-REGISTRY-001). Only deployment-enrolled sources can be
// selected; saving requires a fresh read-only probe and is refused by the
// backend while generation jobs are active. Rendered inside the Config UI tab
// of adminModels.tsx, so .amv2 styles apply.

type SourceEntry = { id: string; label: string; baseUrl: string }
type SourceStatus = {
  registryConfigured: boolean
  registryError: string | null
  sources: SourceEntry[]
  active: {
    sourceId: string | null
    label: string | null
    baseUrl: string
    isDeploymentDefault: boolean
    savedSourceUnenrolled: boolean
  }
  revision: number
  probe: { sourceId: string; validUntilIn: number } | null
}
type TestResult = { ok: boolean; detail: string }

const API = (import.meta as ImportMeta & { env?: { VITE_API_BASE_URL?: string } }).env?.VITE_API_BASE_URL || '/api'

async function sourceFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const request = () => fetch(`${API}${path}`, { ...init, credentials: 'include' })
  let response = await request()
  if (response.status === 401 && await ensureSessionRefreshedV2()) response = await request()
  return response
}

async function errorDetail(response: Response): Promise<string> {
  try {
    const body = await response.json() as { detail?: unknown }
    return String(body?.detail || `HTTP ${response.status}`)
  } catch {
    return `Сервер вернул HTTP ${response.status}.`
  }
}

async function fetchSourceStatus(signal?: AbortSignal): Promise<SourceStatus> {
  const response = await sourceFetch('/admin/comfyui-source/status', { signal })
  if (!response.ok) throw new Error(await errorDetail(response))
  return await response.json() as SourceStatus
}

export function AdminComfyUiSource() {
  const [status, setStatus] = useState<SourceStatus | null>(null)
  const [loadError, setLoadError] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [busy, setBusy] = useState<'test' | 'save' | ''>('')
  const [testResult, setTestResult] = useState<TestResult | null>(null)
  const [message, setMessage] = useState('')

  const showStatus = useCallback((next: SourceStatus) => {
    setStatus(next)
    setLoadError('')
    setSelectedId((current) => current || next.active.sourceId || next.sources[0]?.id || '')
  }, [])

  const showLoadError = useCallback((error: unknown) => {
    setLoadError(error instanceof Error ? error.message : String(error))
  }, [])

  async function load() {
    await fetchSourceStatus().then(showStatus, showLoadError)
  }

  useEffect(() => {
    const controller = new AbortController()
    void fetchSourceStatus(controller.signal).then(
      (next) => { if (!controller.signal.aborted) showStatus(next) },
      (error: unknown) => { if (!controller.signal.aborted) showLoadError(error) },
    )
    return () => controller.abort()
  }, [showStatus, showLoadError])

  const selected = status?.sources.find((item) => item.id === selectedId) || null
  const probeFreshForSelected = Boolean(status?.probe && selected && status.probe.sourceId === selected.id)

  async function runTest() {
    if (!selected) return
    setBusy('test')
    setMessage('')
    try {
      const response = await sourceFetch('/admin/comfyui-source/test', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ label: selected.label, address: selected.baseUrl }),
      })
      const body = await response.json() as TestResult & { detail?: string }
      const passed = response.ok && body.ok
      setTestResult(passed ? { ok: true, detail: body.detail } : { ok: false, detail: response.ok ? body.detail || 'Проверка не пройдена.' : body.detail || `HTTP ${response.status}` })
      if (passed) await load()
    } finally {
      setBusy('')
    }
  }

  async function saveSelected() {
    if (!selected || !status) return
    setBusy('save')
    setMessage('')
    try {
      const response = await sourceFetch('/admin/comfyui-source/activate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ label: selected.label, address: selected.baseUrl, revision: status.revision }),
      })
      if (response.ok) {
        setMessage(`Сервер «${selected.label}» активирован. Новые задачи пойдут на него; уже запущенные завершаются на старом.`)
        setTestResult(null)
      } else {
        setMessage(await errorDetail(response))
      }
      await load()
    } finally {
      setBusy('')
    }
  }

  return <section className="server-layout" style={{ marginTop: 16 }}>
    <article className="card">
      <div className="card-head">
        <div>
          <h2 className="card-title">Сервер ComfyUI</h2>
          <p className="card-note">Откуда берутся изображения: только источники, зарегистрированные развёртыванием (человеческое имя и приватный адрес с портом). Это отдельно от модели 4B/9B и от состояния сервера. «Проверить» — read-only запрос /object_info без запуска генерации; «Сохранить» доступно только после свежей успешной проверки и когда нет активных задач; при неудаче действует ранее сохранённый рабочий источник.</p>
        </div>
      </div>
      {loadError && <p className="hint" style={{ color: 'var(--red)' }}>{loadError}</p>}
      {!loadError && status && !status.registryConfigured && <p className="hint" style={{ color: 'var(--yellow)' }}>{status.registryError}</p>}
      {status && <div className="assistant-form">
        <div className="assistant-summary">
          <div>
            <span>Текущий сервер</span>
            <strong>{status.active.isDeploymentDefault ? 'Настройка развёртывания по умолчанию' : status.active.label}</strong>
            <small>{status.active.baseUrl}</small>
          </div>
          <div>
            <span>Ревизия конфигурации</span>
            <strong>{status.revision}</strong>
            <small>{status.active.savedSourceUnenrolled ? 'Сохранённый источник вышел из реестра — действует значение развёртывания.' : 'Меняется только через проверку и сохранение.'}</small>
          </div>
          <div>
            <span>Свежая проверка</span>
            <strong>{probeFreshForSelected ? `да, ещё ${status.probe?.validUntilIn ?? 0} с` : 'нет'}</strong>
            <small>Проба действует 2 минуты и привязана к конкретному источнику.</small>
          </div>
        </div>
        {status.sources.length > 0 && <div className="field">
          <label>Зарегистрированные серверы</label>
          <div style={{ display: 'grid', gap: 6 }}>
            {status.sources.map((item) => <label key={item.id} style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <input
                type="radio"
                name="comfyui-source-choice"
                checked={selectedId === item.id}
                onChange={() => { setSelectedId(item.id); setTestResult(null); setMessage('') }}
              />
              <span>{item.label}</span>
              <small style={{ color: 'var(--muted)' }}>{item.baseUrl}{status.active.sourceId === item.id ? ' · активен' : ''}</small>
            </label>)}
          </div>
        </div>}
        <div className="actions">
          <button className="ghost" disabled={!selected || busy !== ''} onClick={() => void runTest()}>
            {busy === 'test' ? 'Проверяю…' : 'Проверить (read-only)'}
          </button>
          <button
            className="primary"
            disabled={!selected || busy !== '' || !testResult?.ok || !probeFreshForSelected}
            onClick={() => void saveSelected()}
          >
            {busy === 'save' ? 'Сохраняю…' : 'Сохранить и активировать'}
          </button>
          <button className="ghost" disabled={busy !== ''} onClick={() => void load()}>Обновить</button>
        </div>
        {testResult && <p className="hint" style={{ color: testResult.ok ? 'var(--green)' : 'var(--red)' }}>{testResult.detail}</p>}
        {message && <p className="hint" style={{ color: 'var(--lime)' }}>{message}</p>}
        <p className="hint">Активные задачи не прерываются и не переназначаются: если сохранение заблокировано, дождитесь их завершения и повторите.</p>
      </div>}
    </article>
  </section>
}
