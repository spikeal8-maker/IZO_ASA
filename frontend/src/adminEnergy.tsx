import { useCallback, useEffect, useState } from 'react'
import { ensureSessionRefreshedV2 } from './authV2'

const API = (import.meta as ImportMeta & { env?: { VITE_API_BASE_URL?: string } }).env?.VITE_API_BASE_URL || '/api'
async function energyFetch(path: string, init: RequestInit = {}) {
  const headers = new Headers(init.headers)
  const request = () => fetch(`${API}${path}`, { ...init, headers, credentials: 'include' })
  let response = await request()
  if (response.status === 401 && await ensureSessionRefreshedV2()) response = await request()
  return response
}

type Sample = { sampled_at: string; server_estimated_watts: number; ups_reference_watts?: number | null; overhead_watts: number; gpu_3090_watts: number; gpu_4070_watts: number; cpu_percent: number; active_local_jobs: number }
type Generation = { job_id: string; provider: string; mode: string; model: string; completed_at: string; duration_seconds: number; average_watts: number; peak_watts: number; energy_wh: number; incremental_wh: number; cost_rub: number }
type ActualSample = { sampled_at: string; average_watts: number }
type Report = {
  ok: boolean
  settings: { rub_per_kwh: number }
  measurement: { realtime_interval_seconds: number; realtime_source: string; billing_source: string; billing_resolution: string; model?: string | null; collector_started_at?: string | null }
  current?: Sample | null
  realtime: Sample[]
  actual_hourly?: ActualSample[]
  daily: Array<{ date: string; energy_kwh: number; cost_rub: number }>
  totals: { today_kwh: number; today_cost_rub: number; month_kwh: number; month_cost_rub: number; period_days: number; period_kwh: number; period_cost_rub: number; idle_today_estimated_kwh: number; generation_today_estimated_kwh: number; measured_samples_today?: number }
  generations: Generation[]
}

const number = (value: number | null | undefined, digits = 1) => Number.isFinite(value) ? Number(value).toLocaleString('ru-RU', { maximumFractionDigits: digits, minimumFractionDigits: digits }) : '—'
const date = (value?: string | null) => value ? new Date(value).toLocaleString('ru-RU', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'

const METER_FRESH_MS = 3 * 60 * 60 * 1000
const moscowDay = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Europe/Moscow', year: 'numeric', month: '2-digit', day: '2-digit' })

function actualMeterSamples(report: Report | null, now: number): ActualSample[] {
  return (Array.isArray(report?.actual_hourly) ? report.actual_hourly : []).filter((row) => {
    if (!row || typeof row.sampled_at !== 'string' || typeof row.average_watts !== 'number' || !Number.isFinite(row.average_watts) || row.average_watts < 0) return false
    const timestamp = Date.parse(row.sampled_at)
    return Number.isFinite(timestamp) && timestamp <= now
  })
}

function LineChart({ samples }: { samples: Sample[] }) {
  const width = 920; const height = 260; const left = 50; const right = 16; const top = 18; const bottom = 30
  const bucket = Math.max(1, Math.ceil(samples.length / 600)); const rows = samples.filter((_, index) => index % bucket === 0 || index === samples.length - 1)
  const maximum = Math.max(50, ...rows.map((row) => Math.max(row.server_estimated_watts || 0, row.gpu_3090_watts || 0, row.gpu_4070_watts || 0)))
  const chartWidth = width - left - right; const chartHeight = height - top - bottom
  const path = (key: keyof Sample) => rows.map((row, index) => `${(left + (rows.length <= 1 ? 0 : index / (rows.length - 1) * chartWidth)).toFixed(1)},${(top + chartHeight - (Number(row[key]) || 0) / maximum * chartHeight).toFixed(1)}`).join(' ')
  if (!rows.length) return <div className="energy-empty">Сборщик запущен. Первые точки появятся в течение нескольких секунд.</div>
  return <div className="energy-chart-wrap"><svg className="energy-chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Мощность сервера в реальном времени">
    {[0, .25, .5, .75, 1].map((share) => { const y = top + chartHeight * share; return <g key={share}><line x1={left} y1={y} x2={width - right} y2={y} className="energy-grid-line" /><text x={left - 8} y={y + 4} textAnchor="end" className="energy-axis-text">{Math.round(maximum * (1 - share))} Вт</text></g> })}
    <polyline points={path('server_estimated_watts')} className="energy-line server" /><polyline points={path('gpu_3090_watts')} className="energy-line gpu3090" /><polyline points={path('gpu_4070_watts')} className="energy-line gpu4070" />
    <text x={left} y={height - 8} className="energy-axis-text">{date(rows[0]?.sampled_at)}</text><text x={width - right} y={height - 8} textAnchor="end" className="energy-axis-text">{date(rows.at(-1)?.sampled_at)}</text>
  </svg></div>
}

function DailyChart({ rows }: { rows: Report['daily'] }) {
  const maximum = Math.max(.001, ...rows.map((row) => row.energy_kwh))
  if (!rows.length) return <div className="energy-empty">PowerPanel ещё не вернул данные за выбранный период.</div>
  return <div className="energy-bars" aria-label="Фактическое энергопотребление по дням">{rows.map((row) => <div className="energy-bar-column" key={row.date} title={`${row.date}: ${number(row.energy_kwh, 3)} кВт·ч · ${number(row.cost_rub, 2)} ₽`}><div className="energy-bar-value">{number(row.energy_kwh, 2)}</div><div className="energy-bar-track"><span style={{ height: `${Math.max(3, row.energy_kwh / maximum * 100)}%` }} /></div><time>{row.date.slice(5)}</time></div>)}</div>
}

const CSS = `
.amv2 .energy-toolbar{display:flex;align-items:flex-end;justify-content:space-between;gap:12px;padding:12px;flex-wrap:wrap}.amv2 .energy-rate{display:flex;align-items:flex-end;gap:8px}.amv2 .energy-rate label{display:grid;gap:5px;color:var(--muted);font-size:11px}.amv2 .energy-rate input{width:130px;min-height:36px;border:1px solid var(--line-strong);border-radius:var(--radius);background:#0c0f0c;color:var(--text);padding:0 10px;font:inherit}.amv2 .energy-periods{display:flex;gap:6px;flex-wrap:wrap}.amv2 .energy-periods button{min-height:34px;border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.035);color:var(--muted);padding:0 10px}.amv2 .energy-periods button.active{border-color:var(--lime);color:#090b08;background:var(--lime)}
.amv2 .energy-note{padding:10px 12px;border:1px solid rgba(216,187,97,.26);border-radius:var(--radius);background:rgba(216,187,97,.07);color:#e8d898;font-size:12px;line-height:1.45;margin-bottom:12px}.amv2 .energy-metrics{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:8px;margin-bottom:12px}.amv2 .energy-metric{min-height:90px;border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.025);padding:11px;display:grid;align-content:start;gap:5px}.amv2 .energy-metric span{color:var(--muted);font-size:10px;text-transform:uppercase}.amv2 .energy-metric strong{font-size:19px;color:var(--lime)}.amv2 .energy-metric small{color:var(--muted);font-size:10px;line-height:1.3}
.amv2 .energy-grid{display:grid;grid-template-columns:minmax(0,1.55fr) minmax(360px,.75fr);gap:12px;margin-bottom:12px}.amv2 .energy-card{border:1px solid var(--line);border-radius:var(--radius);background:rgba(255,255,255,.022);overflow:hidden}.amv2 .energy-card-head{display:flex;align-items:flex-start;justify-content:space-between;gap:10px;padding:12px;border-bottom:1px solid var(--line)}.amv2 .energy-card-head h2{font-size:14px}.amv2 .energy-card-head p{color:var(--muted);font-size:11px;margin-top:4px}.amv2 .energy-legend{display:flex;gap:10px;flex-wrap:wrap;color:var(--muted);font-size:10px}.amv2 .energy-legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:4px}.amv2 .energy-legend .server{background:var(--lime)}.amv2 .energy-legend .gpu3090{background:#61b8ff}.amv2 .energy-legend .gpu4070{background:#c97cff}
.amv2 .energy-chart-wrap{padding:6px 8px 2px;overflow:hidden}.amv2 .energy-chart{display:block;width:100%;height:auto;min-height:210px}.amv2 .energy-grid-line{stroke:rgba(255,255,255,.09);stroke-width:1}.amv2 .energy-axis-text{fill:var(--muted);font:10px system-ui,sans-serif}.amv2 .energy-line{fill:none;stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round}.amv2 .energy-line.server{stroke:var(--lime)}.amv2 .energy-line.gpu3090{stroke:#61b8ff}.amv2 .energy-line.gpu4070{stroke:#c97cff}.amv2 .energy-empty{min-height:210px;display:grid;place-items:center;color:var(--muted);font-size:12px;padding:20px;text-align:center}
.amv2 .energy-bars{height:270px;display:flex;align-items:stretch;gap:4px;padding:18px 12px 10px;overflow-x:auto}.amv2 .energy-bar-column{min-width:20px;flex:1;display:grid;grid-template-rows:18px 1fr 18px;align-items:end;text-align:center;gap:4px}.amv2 .energy-bar-value{font-size:8px;color:var(--muted);overflow:hidden}.amv2 .energy-bar-track{height:100%;display:flex;align-items:flex-end;border-bottom:1px solid var(--line)}.amv2 .energy-bar-track span{display:block;width:100%;min-height:3px;border-radius:3px 3px 0 0;background:linear-gradient(180deg,var(--lime),#6c7d23)}.amv2 .energy-bar-column time{font-size:9px;color:var(--muted)}
.amv2 .energy-table-wrap{overflow:auto}.amv2 .energy-table{width:100%;border-collapse:collapse;font-size:11px}.amv2 .energy-table th,.amv2 .energy-table td{padding:9px 10px;border-top:1px solid var(--line);text-align:left;white-space:nowrap}.amv2 .energy-table th{color:var(--muted);font-size:9px;text-transform:uppercase}.amv2 .energy-table td.model{max-width:260px;overflow:hidden;text-overflow:ellipsis}.amv2 .energy-source{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;padding:12px}.amv2 .energy-source div{border:1px solid var(--line);border-radius:7px;padding:9px}.amv2 .energy-source span{display:block;color:var(--muted);font-size:9px;text-transform:uppercase}.amv2 .energy-source strong{display:block;font-size:11px;margin-top:4px;overflow-wrap:anywhere}
@media(max-width:1360px){.amv2 .energy-grid{grid-template-columns:1fr}.amv2 .energy-metrics{grid-template-columns:repeat(3,minmax(0,1fr))}}@media(max-width:580px){.amv2 .energy-metrics,.amv2 .energy-source{grid-template-columns:1fr}.amv2 .energy-rate{width:100%}.amv2 .energy-rate label{flex:1}.amv2 .energy-rate input{width:100%}.amv2 .energy-chart{min-width:620px}.amv2 .energy-chart-wrap{overflow-x:auto}}
`

export default function AdminEnergy() {
  const [data, setData] = useState<Report | null>(null); const [busy, setBusy] = useState(false); const [error, setError] = useState(''); const [rate, setRate] = useState('0'); const [minutes, setMinutes] = useState(15); const [days, setDays] = useState(30); const [now, setSeenAt] = useState(0)
  const load = useCallback(async (quiet = false, signal?: AbortSignal) => { if (!quiet) setBusy(true); const response = await energyFetch(`/admin/energy?realtime_minutes=${minutes}&period_days=${days}`, { signal }).catch(() => null); const result = response?.ok ? await response.json().catch(() => null) as Report | null : null; if (signal?.aborted) return; setSeenAt(Date.now()); if (result?.ok) { setData(result); if (!quiet) setRate(String(result.settings.rub_per_kwh ?? 0)); setError('') } else { setData(null); setError(response ? `Энергомониторинг недоступен: HTTP ${response.status}` : 'Энергомониторинг не ответил'); } if (!quiet) setBusy(false) }, [days, minutes])
  const actual = actualMeterSamples(data, now)
  const last = actual.reduce<ActualSample | undefined>((latest, item) => !latest || Date.parse(item.sampled_at) > Date.parse(latest.sampled_at) ? item : latest, undefined)
  const meterReady = Boolean(last && now - Date.parse(last.sampled_at) <= METER_FRESH_MS)
  const today = moscowDay.format(now)
  const hasToday = actual.some((item) => moscowDay.format(Date.parse(item.sampled_at)) === today)
  const hasMonth = actual.some((item) => moscowDay.format(Date.parse(item.sampled_at)).slice(0, 7) === today.slice(0, 7))
  useEffect(() => {
    const controller = new AbortController()
    queueMicrotask(() => { if (!controller.signal.aborted) void load(false, controller.signal) })
    return () => controller.abort()
  }, [load])
  useEffect(() => {
    if (!meterReady) return
    const controller = new AbortController()
    let timer: number
    const refresh = async () => {
      await load(true, controller.signal)
      if (!controller.signal.aborted) timer = window.setTimeout(() => void refresh(), 3000)
    }
    timer = window.setTimeout(() => void refresh(), 3000)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [load, meterReady])
  const save = async () => { const parsed = Number(rate.replace(',', '.')); if (!Number.isFinite(parsed) || parsed < 0) { setError('Укажите корректный тариф за 1 кВт·ч'); return } setBusy(true); const response = await energyFetch('/admin/settings/energy_economy', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ settings: { rub_per_kwh: parsed } }) }).catch(() => null); const result = response?.ok ? await response.json().catch(() => null) as { ok?: boolean; settings?: { rub_per_kwh?: number }; detail?: string } | null : null; if (!result?.ok) setError(result?.detail || 'Тариф не сохранён'); else { setRate(String(result.settings?.rub_per_kwh ?? parsed)); setError('') } await load(); setBusy(false) }
  if (!meterReady) return <><style>{CSS}</style><section className="card"><div className="energy-toolbar" role="status"><div><h2 className="card-title">Нет свежих показаний счётчика</h2><p className="card-note">{error || (busy ? 'Проверяю…' : last ? `Последний замер: ${date(last.sampled_at)}. Текущий расход неизвестен.` : 'Фактический расход и стоимость неизвестны.')}</p></div><button className="ghost" disabled={busy} onClick={() => void load()}>Проверить ещё раз</button></div></section></>
  return <><style>{CSS}</style><section className="card"><div className="energy-toolbar"><div><h2 className="card-title">Экономика электроэнергии</h2><p className="card-note">Тариф применяется к фактическим данным ИБП, суточным итогам и себестоимости каждой локальной генерации.</p></div><div className="energy-rate"><label>Цена за 1 кВт·ч, ₽<input inputMode="decimal" value={rate} onChange={(event) => setRate(event.target.value)} /></label><button className="primary" disabled={busy} onClick={() => void save()}>{busy ? 'Сохраняю…' : 'Сохранить тариф'}</button></div><div className="energy-periods">{[1, 7, 30, 90].map((value) => <button key={value} className={days === value ? 'active' : ''} onClick={() => setDays(value)}>{value === 1 ? 'Сегодня' : `${value} дней`}</button>)}</div></div></section>
    {error && <div className="energy-note" style={{ color: 'var(--red)', borderColor: 'rgba(255,116,121,.35)' }}>{error} <button className="ghost" onClick={() => void load()}>Повторить</button></div>}
    {data ? <><div className="energy-note"><strong>Два уровня точности.</strong> Фактические кВт·ч и сумма берутся из CyberPower PowerPanel с шагом один час. График каждые {data.measurement.realtime_interval_seconds} секунды и расчёт одной генерации — оперативная оценка по видеокартам, откалиброванная по последнему часу ИБП.</div>
      <section className="energy-metrics"><div className="energy-metric"><span>Сейчас</span><strong>{number(data.current?.server_estimated_watts)} Вт</strong><small>оценка всего сервера</small></div><div className="energy-metric"><span>Последний час ИБП</span><strong>{number(last?.average_watts)} Вт</strong><small>фактическое среднее PowerPanel</small></div><div className="energy-metric"><span>Сегодня</span><strong>{hasToday ? `${number(data.totals.today_kwh, 3)} кВт·ч` : '—'}</strong><small>{hasToday ? `${number(data.totals.today_cost_rub, 2)} ₽` : 'Нет замеров за сегодня'}</small></div><div className="energy-metric"><span>Текущий месяц</span><strong>{hasMonth ? `${number(data.totals.month_kwh, 2)} кВт·ч` : '—'}</strong><small>{hasMonth ? `${number(data.totals.month_cost_rub, 2)} ₽` : 'Нет замеров в этом месяце'}</small></div><div className="energy-metric"><span>{data.totals.period_days} дней</span><strong>{number(data.totals.period_kwh, 2)} кВт·ч</strong><small>{number(data.totals.period_cost_rub, 2)} ₽</small></div><div className="energy-metric"><span>Оценка сегодня</span><strong>{number(data.totals.measured_samples_today ? data.totals.generation_today_estimated_kwh * 1000 : null, 2)} Вт·ч</strong><small>генерации · простой {number(data.totals.measured_samples_today ? data.totals.idle_today_estimated_kwh * 1000 : null, 2)} Вт·ч</small></div></section>
      <section className="energy-grid"><article className="energy-card"><div className="energy-card-head"><div><h2>Мощность в реальном времени</h2><p>Короткие пики генерации не теряются: новая точка каждые {data.measurement.realtime_interval_seconds} секунды.</p></div><div className="energy-periods">{[15, 30, 60].map((value) => <button key={value} className={minutes === value ? 'active' : ''} onClick={() => setMinutes(value)}>{value} мин</button>)}</div></div><div className="energy-card-head" style={{ borderBottom: 0, paddingBottom: 0 }}><div className="energy-legend"><span><i className="server" />Сервер</span><span><i className="gpu3090" />RTX 3090</span><span><i className="gpu4070" />RTX 4070</span></div><span className={`state ${data.current?.active_local_jobs ? 'warn' : 'ok'}`}>{data.current?.active_local_jobs ? `локальных задач: ${data.current.active_local_jobs}` : 'простой'}</span></div><LineChart samples={data.realtime} /></article><article className="energy-card"><div className="energy-card-head"><div><h2>Фактические кВт·ч по дням</h2><p>Сумма часовых записей PowerPanel.</p></div></div><DailyChart rows={data.daily} /></article></section>
      <section className="energy-card" style={{ marginBottom: 12 }}><div className="energy-card-head"><div><h2>Себестоимость локальных генераций</h2><p>Отдельная строка сохраняется после завершения задачи и не исчезает после очистки частых показаний.</p></div><span className="state ok">{data.generations.length} последних</span></div><div className="energy-table-wrap"><table className="energy-table"><thead><tr><th>Завершено</th><th>Режим</th><th>Модель</th><th>Время</th><th>Средняя / пик</th><th>Энергия</th><th>Сверх простоя</th><th>Стоимость</th></tr></thead><tbody>{data.generations.map((row) => <tr key={row.job_id}><td>{date(row.completed_at)}</td><td>{row.mode}</td><td className="model" title={row.model}>{row.model}</td><td>{number(row.duration_seconds, 1)} с</td><td>{number(row.average_watts)} / {number(row.peak_watts)} Вт</td><td>{number(row.energy_wh, 3)} Вт·ч</td><td>{number(row.incremental_wh, 3)} Вт·ч</td><td>{number(row.cost_rub, 4)} ₽</td></tr>)}{!data.generations.length && <tr><td colSpan={8} style={{ color: 'var(--muted)', textAlign: 'center', padding: 24 }}>После первой локальной генерации здесь появится её время, мощность, энергия и стоимость.</td></tr>}</tbody></table></div></section>
      <section className="energy-card"><div className="energy-source"><div><span>ИБП</span><strong>{data.measurement.model || 'CyberPower'}</strong></div><div><span>Фактический источник</span><strong>{data.measurement.billing_source} · {data.measurement.billing_resolution}</strong></div><div><span>Оперативный источник</span><strong>{data.measurement.realtime_source}</strong></div><div><span>Сбор с</span><strong>{date(data.measurement.collector_started_at)}</strong></div></div></section>
    </> : <div className="energy-empty">{busy ? 'Запускаю мониторинг энергопотребления…' : 'Нет данных энергомониторинга'}</div>}</>
}
