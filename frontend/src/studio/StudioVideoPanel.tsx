import { createPortal } from 'react-dom'
import { ChevronDown, Clapperboard, Clock3, Film, History, Maximize, Play, RefreshCw, Sparkles } from 'lucide-react'
import type { Job, Offer } from '../PolzaStudio'
import PolzaInputs from '../PolzaInputs'
import './videoPanel.css'

export type StudioRoute = {
  host: HTMLElement | null
  hasNative: boolean
  nativeLoading: boolean
  nativeFailed: boolean
  locked: boolean
  retryNative: () => void
  nativeActive: boolean
  studio: boolean
  choose: (value: boolean) => void
  current: string
}

type Props = {
  route: StudioRoute
  selected?: Offer
  offers: Offer[]
  active?: Job
  jobs: Job[]
  busy: boolean
  loaded: boolean
  catalogFailed: boolean
  blocked: boolean
  pending: boolean
  error: string
  prompt: string
  fields: string[]
  needsImage: boolean
  textVideo?: boolean
  change: (id: string) => void
  write: (value: string) => void
  file: (field: string, value: string, message?: string) => void
  preview?: (url: string) => void
  reload: () => void
  submit: () => void
}

function settings(offer: Offer) {
  const values = offer.defaults || {}
  return [
    values.duration && [Clock3, String(values.duration) + ' с'] as const,
    values.resolution && [Film, String(values.resolution)] as const,
    values.aspect_ratio && [Maximize, String(values.aspect_ratio)] as const,
  ].map(item => {
    if (!Array.isArray(item)) return null
    const [Icon, label] = item
    return <span key={label}><Icon/>{label}</span>
  })
}

export default function StudioVideoPanel(p: Props) {
  const { route, selected, active, busy, pending, offers } = p
  const show = route.studio
  const draftOnly = show && !offers.length
  const unavailable = p.catalogFailed || (draftOnly && route.nativeFailed)
  const loading = !unavailable && (!p.loaded || (draftOnly && route.nativeLoading))
  const message = p.error || (unavailable ? 'Не удалось загрузить модели. Попробуйте ещё раз.' : '')
  const retry = () => {
    if (route.nativeFailed) route.retryNative()
    p.reload()
  }
  const prompt = <div className="sv-editor">
    <div className="sv-heading"><label htmlFor="sv-prompt">{p.textVideo ? 'Описание сцены' : 'Движение в кадре'}</label></div>
    <div className="sv-prompt">
      <textarea rows={4} id="sv-prompt" value={p.prompt} maxLength={selected?.limit || 3000} disabled={busy}
        placeholder={p.textVideo ? 'Опишите сцену и движение камеры' : 'Как двигаются объекты и камера?'}
        onChange={event => { route.choose(true); p.write(event.target.value) }}/>
      <small>{p.prompt.length} / {selected?.limit || 3000}</small>
    </div>
  </div>
  const current = p.jobs.find(job => job.files.some(f => route.current === '/api/polza/studio/file/' + f))
  const status = active?.status === 'review' ? 'Платёж и результат на сверке. Не отправляйте запрос повторно.'
    : active ? 'Задание выполняется…' : pending && !busy ? 'Проверьте историю. Повторите только исходный запрос.' : ''
  const refresh = <button type="button" className="sv-refresh" disabled={busy} title="Обновить список и историю"
    aria-label="Обновить список и историю" onClick={retry}><RefreshCw/></button>
  return <>
    {(draftOnly || offers.length > 0 || message || pending || status) && <section className="pzs-workspace sv-panel">
      {route.hasNative && offers.length > 0 && <div className="sv-switch" role="group" aria-label="Настройки генерации">
        <button type="button" disabled={busy} aria-pressed={!show} onClick={() => route.choose(false)}>Ручные настройки</button>
        <button type="button" disabled={busy} aria-pressed={show} onClick={() => route.choose(true)}>Готовые настройки</button>
      </div>}
      {draftOnly && <>
        <div className="sv-heading"><label htmlFor="sv-model">Модель</label>{!message && refresh}</div>
        <div className="sv-model phone-video-model"><select id="sv-model" value="" disabled>
          <option value="">{unavailable ? 'Не загружена' : loading ? 'Загрузка…' : route.locked ? 'Требуется другой тариф' : 'Нет доступных моделей'}</option>
        </select></div>
        {prompt}
        {!message && !loading && !route.locked && <small>Для этого режима пока нет доступных моделей.</small>}
        <button type="button" className="sv-draft-action" disabled><Sparkles/>Создать видео</button>
      </>}
      {show && !!offers.length && <>
        <div className="sv-heading"><label htmlFor="sv-model">Модель</label>{!message && refresh}</div>
        <div className="sv-model"><select id="sv-model" value={selected?.model || ''} disabled={busy || (!!selected && offers.length === 1)}
          onChange={event => { route.choose(true); p.change(event.target.value) }}>
          {!selected && <option value="" disabled>Выберите доступную модель</option>}
          {offers.map(item => <option key={item.model} value={item.model}>{item.name}</option>)}
        </select>{(offers.length > 1 || !selected) && <ChevronDown/>}</div>
        {!selected && prompt}
        {selected && <>
          <div className="sv-spec">{settings(selected)}</div>
          <PolzaInputs key={selected.model} fields={p.fields} disabled={busy} onChange={p.file}/>
          {selected.promptRequired !== false && prompt}
          <button type="button" className="pzs-submit" disabled={p.blocked || route.nativeActive} onClick={p.submit}>
            <Sparkles/>{busy ? 'Отправляем…' : pending ? 'Проверить этот запрос' : 'Создать видео'} · {selected.metered ? 'до ' : ''}{selected.tokens} ток.
          </button>
          <small>{p.needsImage ? 'Сначала добавьте исходный кадр.' : route.nativeActive ? 'Дождитесь завершения активного задания.'
            : selected.promptRequired !== false && p.prompt.length > selected.limit ? 'Сократите описание до лимита модели.'
            : selected.metered ? 'Резерв до ' + selected.tokens + ' ток. Спишем по факту генерации.' : 'Стоимость указана за один ролик.'}</small>
        </>}
      </>}
      {status && <p role="status">{status}</p>}
      {message && <div className="sv-retry"><span role="alert">{message}</span>
        <button type="button" onClick={retry} disabled={busy}><RefreshCw/>Повторить</button>
      </div>}
      {!message && !show && status && refresh}
    </section>}
    {route.host && !!p.jobs.length && createPortal(<section className="sv-history" aria-label="Мои ролики">
      <header><History/>Мои ролики<span>{p.jobs.length}</span></header>
      <div>{p.jobs.map(job => {
        const file = job.files[0]
        const ready = job.status === 'completed' && !!file && /^[a-z0-9_-]+\.mp4$/i.test(file)
        const cost = job.status === 'failed' ? 'Не создано' : job.status === 'review' ? 'На сверке' :
          ready ? (job.settled ? 'Списано ' : '') + job.tokens + ' ток.' : 'В работе'
        return <button type="button" key={job.id} aria-pressed={job.id === current?.id} title={ready ? 'Открыть в плеере' : cost}
          disabled={!ready} onClick={() => {
            p.preview?.('/api/polza/studio/file/' + file)
            document.querySelector('.video-stage, .phone-video-preview')?.scrollIntoView({block:'nearest'})
          }}>
          {ready ? <Play/> : <Clapperboard/>}
          <span><b>{job.prompt || 'Видео по кадру'}</b><small>{cost}</small></span>
        </button>
      })}</div>
    </section>, route.host)}
  </>
}
