import { useRef, useState } from 'react'
import { AudioLines, Box, Check, Copy, Download, Pause, Play, RotateCcw, Volume2, VolumeX } from 'lucide-react'
import type { Job } from '../PolzaStudio'
import { jobTitle, mediaUrl } from './offers'
import AudioWave from './AudioWave'
import ModelStage from './ModelStage'
import './creativeStage.css'

function clock(time: number) {
  return Math.floor(time / 60) + ':' + String(Math.floor(time % 60)).padStart(2, '0')
}

function AudioPlayer({ url }: { url: string }) {
  const audio = useRef<HTMLAudioElement>(null)
  const [playing, setPlaying] = useState(false)
  const [muted, setMuted] = useState(false)
  const [time, setTime] = useState(0)
  const [duration, setDuration] = useState(0)
  const [error, setError] = useState(false)
  return <>
    <AudioWave animate={playing}/>
    <audio ref={audio} preload="metadata" src={url} onPlay={() => { setError(false); setPlaying(true) }}
      onPause={() => setPlaying(false)} onError={() => setError(true)}
      onTimeUpdate={e => setTime(e.currentTarget.currentTime)}
      onDurationChange={e => { if (Number.isFinite(e.currentTarget.duration)) setDuration(e.currentTarget.duration) }}/>
    <div className="cr-playback">
      <button className="cr-play" aria-label={playing ? 'Пауза' : 'Воспроизвести'} onClick={() => {
        const player = audio.current
        if (!player) return
        if (!player.paused) player.pause()
        else void player.play().catch(reason => {
          if (reason?.name !== 'AbortError') { setPlaying(false); setError(true) }
        })
      }}>{playing ? <Pause/> : <Play/>}</button>
      <time>{clock(time)}</time>
      <input type="range" min="0" max={duration} value={time} step=".01" disabled={!duration} aria-label="Позиция"
        onChange={e => { setTime(+e.target.value); if (audio.current) audio.current.currentTime = +e.target.value }}/>
      <time>{clock(duration)}</time>
      <button aria-label={muted ? 'Включить звук' : 'Выключить звук'} onClick={() => {
        if (audio.current) audio.current.muted = !muted
        setMuted(!muted)
      }}>{muted ? <VolumeX/> : <Volume2/>}</button>
      {error && <small role="alert">Не удалось воспроизвести. Скачайте файл.</small>}
    </div>
  </>
}

function Transcript({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  const ref = useRef<HTMLTextAreaElement>(null)
  return <div className="cr-transcript">
    <textarea ref={ref} aria-label="Расшифровка" readOnly value={text}/>
    <button onClick={async () => {
      try { await navigator.clipboard.writeText(text); setCopied(true) }
      catch { ref.current?.select() }
    }}>{copied ? <Check/> : <Copy/>}{copied ? 'Скопировано' : 'Копировать текст'}</button>
  </div>
}

type Props = { job?: Job; account?: string; mesh: boolean; model?: string; busy: boolean; usePrompt?: () => void }

export default function CreativePlayer({ job, account, mesh, model, busy, usePrompt: reuse }: Props) {
  const [variant, setVariant] = useState(0)
  const done = job?.status === 'completed'
  const files = done ? job.files.filter(f => mediaUrl(f) && f.endsWith('.glb') === mesh) : []
  const file = files[variant]
  const url = file ? mediaUrl(file) : ''
  const Icon = mesh ? Box : AudioLines
  const working = busy || job?.status === 'processing' || job?.status === 'submitting'
  const message = working ? 'Генерируем…' : job?.status === 'review' ? 'Проверяем результат'
    : job?.status === 'failed' ? 'Генерация не удалась' : done ? 'Предпросмотр недоступен'
    : mesh ? 'Демонстрационная модель' : 'Здесь прозвучит ваша работа'

  return <>
    <div className="cr-stage-top">
      <span><Icon/>{mesh ? '3D-просмотр' : job?.answer ? 'Расшифровка' : 'Аудиоплеер'}</span>
      {files.length > 1 && <div role="group" aria-label="Варианты">{files.map((f, index) =>
        <button key={f} onClick={() => setVariant(index)} aria-pressed={variant === index}>№ {index + 1}</button>)}</div>}
    </div>
    <div className="cr-visual">
      {mesh ? (url || (!job && !busy) ? <ModelStage url={url} owner={account || ''}/> : <Box className="cr-status-icon"/>) : job?.answer ? <Transcript text={job.answer}/>
        : url ? <AudioPlayer key={url} url={url}/> : <AudioWave animate={working}/>}
    </div>
    <div className="cr-caption">
      {(!job || working || (!file && !job.answer)) ? <div role="status"><b>{message}</b>
        {!job && !busy && <small>{mesh ? 'Перетаскивайте для вращения · Масштабируйте колесом или пальцами'
          : 'Готовый звук можно прослушать и скачать'}</small>}
      </div> : <>
        <div><b title={jobTitle(job)}>{jobTitle(job)}</b><small>{model}</small></div>
        {reuse && <button title="Использовать описание" aria-label="Использовать описание" onClick={reuse}><RotateCcw/></button>}
        {file && <a href={url} download><Download/>Скачать {file.split('.').pop()?.toUpperCase()}</a>}
      </>}
    </div>
  </>
}
