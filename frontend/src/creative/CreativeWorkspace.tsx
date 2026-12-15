import { Suspense, useEffect, useRef, useState, type ReactNode } from 'react'
import { AudioLines, Box, ChevronDown, ChevronRight, Dices, History, Mic, Plus, RefreshCw, Sparkles } from 'lucide-react'
import type { Job, Offer } from '../PolzaStudio'
import CreativePlayer from './CreativePlayer'
import { jobState, jobTitle, modeOf, modes, type Mode } from './offers'
import WorkspaceInputs from './WorkspaceInputs'
import './creative.css'

type Props = {
  kind: 'music' | '3d'; account?: string; signIn?: () => void; local?: ReactNode; offline: boolean
  offers: Offer[]; uploads: Record<string, string>; selected?: Offer; history: Job[]; active?: Job; loaded: boolean; busy: boolean
  error: string; pending: boolean; recovering: boolean; prompt: string; setPrompt: (text: string) => void
  choose: (id: string) => void; upload: (name: string, value: string) => void
  invalid: boolean; submit: () => void; reload: () => void
}

const genres = ['Лоу-фай', 'Джаз', 'Электроника', 'Рок', 'Без вокала']
const styles = ['Реализм', 'Лоу-поли', 'Керамика', 'Металл']
const ideas = {
  text: ['Космический шлем с зеркальным визором и оранжевой окантовкой', 'Миниатюрный домик в форме гриба с круглой дверью и окнами'],
  music: ['Энергичный фанк с живой бас-гитарой, короткие духовые партии и чёткий ритм', 'Мягкий эмбиент, морской прибой и медленные аккорды синтезатора'],
}

function Composer(p: Props) {
  const { selected, offers, choose, prompt, setPrompt, busy, pending } = p
  const mesh = p.kind === '3d'
  const mode = selected ? modeOf(selected) : mesh ? 'text' : 'music'
  const options = offers.filter(o => modeOf(o) === mode)
  const tabs: Mode[] = mesh ? ['text', 'photo'] : ['music', 'mix', 'tts', 'stt']
  const chips = mode === 'music' ? genres : mode === 'text' ? styles : []
  const ideaList = [modes[mode].sample, ...((mode === 'music' || mode === 'text') ? ideas[mode] : [])]
  const Title = mesh ? Box : AudioLines
  const limit = selected?.limit || 3000
  const fields = selected?.uploads || []
  const unavailable = !p.account ? 'Войдите, чтобы выбрать модель и открыть свои работы.'
    : p.offline ? 'Нет сети. Для генерации нужно подключение.'
    : !p.loaded ? 'Загружаем доступные модели…'
    : !offers.length && !p.error ? 'Сейчас нет доступных моделей. Проверьте свой тариф или обновите список позже.' : ''

  return <aside className="cr-composer" aria-label="Настройки генерации">
    <h1><Title/>{mesh ? '3D-модели' : 'Звуковая студия'}</h1>
    <div className="cr-tabs" role="group" aria-label="Режим">
      {tabs.map(key => {
        const first = offers.find(o => modeOf(o) === key)
        if (!first && key === 'mix') return null
        const Icon = modes[key].icon
        return <button key={key} type="button" disabled={!first || busy} aria-pressed={!!selected && key === mode}
          title={first ? modes[key].title : 'Нет доступной модели'} onClick={() => first && (!selected || mode !== key) && choose(first.model)}>
          <Icon/>{modes[key].title}
        </button>
      })}
    </div>
    {unavailable && <div className="cr-notice" role="status">{unavailable}</div>}
    {!p.account && p.signIn && <button className="cr-primary" onClick={p.signIn}>Войти по почте</button>}
    {p.account && <>
      <div className="cr-field">
        <label htmlFor="cr-model">Модель</label>
        <div className="cr-model">
          <select id="cr-model" value={selected?.model || ''} disabled={busy || p.offline || !offers.length || (!!selected && options.length < 2)}
            onChange={e => choose(e.target.value)}>
            {!selected && <option disabled value="">{offers.length ? 'Выберите доступную модель' : 'Выбор недоступен'}</option>}
            {(selected ? options : offers).map(o => <option key={o.model} value={o.model}>{o.name}</option>)}
          </select>
          {offers.length > 1 && (!selected || options.length > 1) && <ChevronDown/>}
        </div>
        {!!selected?.defaults?.voice && <small>Голос · {String(selected.defaults.voice)}</small>}
      </div>
      {selected && <>
        {fields.map(name => <WorkspaceInputs key={selected.model + ':' + name} field={name} preview={p.uploads[name] || ''} disabled={busy} upload={p.upload}/>)}
        {fields.length > 1 && <small>Все файлы вместе до 5,6 МБ</small>}
      </>}
      {selected?.promptRequired !== false && <div className="cr-field">
        <label htmlFor="cr-prompt">{modes[mode].label}</label>
        {(!prompt || ideaList.includes(prompt)) && <button className="cr-example" disabled={busy}
          onClick={() => setPrompt(ideaList[(ideaList.indexOf(prompt) + 1) % ideaList.length].slice(0, limit))}><Dices/>Пример</button>}
        <div className="cr-prompt">
          <textarea id="cr-prompt" placeholder={modes[mode].sample} maxLength={limit} value={prompt}
            disabled={busy} onChange={e => setPrompt(e.target.value)}/>
          <small>{prompt.length} / {limit}</small>
        </div>
        {!!chips.length && <div className="cr-chips">{chips.map(item => {
          const next = [prompt.trim(), item].filter(Boolean).join(', ')
          return <button key={item} disabled={busy || next.length > limit || prompt.includes(item)}
            onClick={() => setPrompt(next)}><Plus/>{item}</button>
        })}</div>}
      </div>}
      {(selected || p.error || !p.loaded) && <div className="cr-run">
        <button type="button" className="pzs-submit cr-primary" onClick={p.submit}
          disabled={!selected || !p.loaded || p.offline || busy || p.invalid || !!p.active || p.recovering || (selected.promptRequired !== false && prompt.length > limit)}>
          <Sparkles/>{busy ? 'Отправляем…' : pending ? 'Повторить отправку' : 'Создать'}{selected && <> · {selected.metered ? 'до ' : ''}{selected.tokens} ток.</>}
        </button>
        {selected?.metered && <small>Резерв до {selected.tokens} ток. Спишем по факту генерации.</small>}
      </div>}
    </>}
    {p.error && <div className="cr-notice" role="alert">{p.error}</div>}
    {pending && !busy && <div role="status">Проверяем прошлую отправку. При повторе сохраните исходный запрос и файлы.</div>}
    {p.active && <div role="status">{p.active.status === 'review' ? 'Платёж и результат требуют сверки. Не повторяйте запуск.' : 'Задание выполняется…'}</div>}
    {p.account && !p.offline && (!offers.length || p.error || pending) && <button disabled={busy} onClick={p.reload}><RefreshCw/>Обновить список и историю</button>}
    {p.local && <details className="cr-local">
      <summary><Mic/>{window.location.pathname.startsWith('/phone') ? 'Микрофон и локальная озвучка' : 'Локальная озвучка'}<ChevronRight/></summary>
      <Suspense fallback="Открываем…">{p.local}</Suspense>
    </details>}
  </aside>
}

export default function CreativeWorkspace(p: Props) {
  const { history, kind, offers, selected } = p
  const [picked, setPicked] = useState('')
  const stage = useRef<HTMLDivElement>(null)
  const job = history.find(item => item.id === picked) || history[0]
  const name = (item: Job) => offers.find(o => o.model === item.model)?.name || (kind === '3d' ? '3D-модель' : 'Аудио')
  useEffect(() => {
    stage.current?.closest('.phone-content')?.scrollTo(0, 0)
  }, [])
  const reveal = () => stage.current?.scrollIntoView({ block: 'nearest' })
  const submitting = useRef(false)
  useEffect(() => {
    if (!submitting.current || p.busy) return
    submitting.current = false
    if (p.error) document.querySelector('.cr-composer [role=alert]')?.scrollIntoView({ block: 'nearest' })
    else reveal()
  }, [p.busy, p.error])
  return <section className="pzs-workspace creative">
    <Composer {...p} submit={() => { setPicked(''); submitting.current = true; p.submit() }}/>
    <div className="cr-output">
      <div className="cr-stage" ref={stage}>
        <CreativePlayer key={job?.id || kind} mesh={kind === '3d'} job={p.busy ? undefined : job} account={p.account} model={job && name(job)}
          busy={p.busy} usePrompt={!p.busy && job?.prompt && selected && selected.promptRequired !== false && job.prompt.length <= selected.limit
            ? () => { p.setPrompt(job.prompt); document.getElementById('cr-prompt')?.focus() } : undefined}/>
      </div>
      <section className="cr-history">
        <header><h2><History/>История</h2><span>{history.length}</span>
          {p.account && <button type="button" onClick={p.reload} disabled={p.busy || p.offline} aria-label="Обновить список и историю"><RefreshCw/></button>}
        </header>
        {history.length ? <div className="cr-items">{history.map(item => {
          const Icon = kind === '3d' ? Box : item.kind === 'tts' ? modes.tts.icon : AudioLines
          return <button key={item.id} aria-pressed={job?.id === item.id} title={jobTitle(item)}
            onClick={() => { setPicked(item.id); reveal() }}>
            <Icon/><span><b>{jobTitle(item)}</b><small>{jobState(item)} · {name(item)}</small></span>
          </button>
        })}</div> : <p>{p.account ? 'Здесь сохранятся ваши работы' : 'Войдите, чтобы увидеть свои работы'}</p>}
      </section>
    </div>
  </section>
}
