import { useRef, useEffect, useState, type ReactNode } from 'react'

const labels:Record<string,string>={videos:'Видео движения · MP4 до 10 с',images:'Исходный кадр',front_image_url:'Спереди',left_image_url:'Слева',back_image_url:'Сзади',recording:'Запись',audio1:'Первая дорожка',audio2:'Вторая дорожка'}

export default function PolzaInputs({fields,disabled,onChange}:{fields:string[];disabled:boolean;onChange:(name:string,value:string,error?:string)=>void}){
  const readers=useRef(new Map<string,FileReader>())
  useEffect(()=>{
    const active=readers.current
    return ()=>{active.forEach(reader=>reader.abort());active.clear()}
  },[])
  return <>{fields.map(field=>{
    const audio=['audio1','audio2','recording'].includes(field)
    return <label key={field}>{labels[field]||'Исходное изображение'}{audio?' · WAV 16 бит, моно, до минуты':''}
      <input type="file" disabled={disabled} accept={audio?'.wav':field==='videos'?'video/mp4':'image/png,image/jpeg,image/webp'} onChange={event=>{
        readers.current.get(field)?.abort()
        const file=event.target.files?.[0]
        onChange(field,'')
        if(!file)return
        if(file.size>3150000)return onChange(field,'','Один файл может занимать до 3 МБ.')
        const reader=new FileReader()
        readers.current.set(field,reader)
        reader.onload=()=>onChange(field,String(reader.result))
        reader.onerror=()=>onChange(field,'','Не удалось прочитать файл.')
        reader.readAsDataURL(file)
      }}/>
    </label>
  })}</>
}

type Level = 'fast' | 'standard' | 'max'
export type ModelChoice = {
  id: string
  name: string
  tokens?: number | null
  price?: string
  description?: string
  manualOnly?: boolean
  pick: (level?: Level) => void
}

export type ModelPicker = {
  id: string
  rows: ModelChoice[]
  value: string
  disabled?: boolean
  level?: Level
  preferred?: Partial<Record<Level, string>>
  extra?: ReactNode
  tools?: ReactNode
  compact?: boolean
}

const levels = [['fast', 'Быстро'], ['standard', 'Стандарт'], ['max', 'Максимум']] as const

export function QualityPicker(p: ModelPicker) {
  const [pro, setPro] = useState(false)
  const [query, setQuery] = useState('')
  const [last, setLast] = useState<{ level: Level; id: string }>()
  const rows = [...p.rows].sort((a, b) => (a.tokens ?? Infinity) - (b.tokens ?? Infinity))
  const selected = rows.find(row => row.id === p.value)
  const ranked = rows.filter(row => !row.manualOnly)
  const presets = levels.map(([level], i) => ranked.find(row => row.id === p.preferred?.[level])
    ?? ranked[Math.floor((ranked.length - 1) * i / 2)])
  const current = last?.id === p.value ? last.level : p.level
  const active = presets.findIndex((row, i) => !!row && row === selected && levels[i][0] === current)
  const filtered = rows.filter(row => row.name.toLowerCase().includes(query.trim().toLowerCase()))
  const price = (row: ModelChoice) => row.price ?? (row.tokens != null ? row.tokens + ' ток.' : '')
  const pick = (row?: ModelChoice, level?: Level) => {
    if (!row || p.disabled) return
    setLast(level ? {level, id: row.id} : undefined)
    if (level || row.id !== p.value) row.pick(level)
    setQuery('')
  }
  return <div className={'studio-quality' + (p.compact ? ' sq-compact' : '')}>
    <div className="sq-title">
      <strong>Качество{rows.length===1 && !p.compact ? ' · 1 модель' : ''}</strong>
      {p.tools}
      <button type="button" className="sq-pro" aria-expanded={pro} disabled={!rows.length && !p.extra} aria-controls={p.id + '-list'}
        onClick={() => { setPro(!pro); setQuery('') }}>Профи · {rows.length}</button>
    </div>
    {!pro && <div className="sq-levels" role="group" aria-label="Качество">
      {levels.map(([level, label], i) => {
        const row = presets[i]
        const pressed = active >= 0 ? active === i : !!row && row === selected && presets.indexOf(row) === i
        return <button key={level} type="button" aria-pressed={pressed} disabled={p.disabled || !row}
          onClick={() => pick(row, level)} title={row ? [row.name, price(row)].filter(Boolean).join(' · ') : undefined}>
          <b>{label}</b>
          {!p.compact && row && <><span>{row.name}</span><em>{price(row)}</em></>}
        </button>
      })}
    </div>}
    <div id={p.id + '-list'} className="sq-list" hidden={!pro}>
      {rows.length > 6 && <input type="search" aria-label="Поиск модели" placeholder="Поиск модели" value={query} onChange={e => setQuery(e.target.value)}/>}
      {filtered.length > 0 ? <select id={p.id} aria-label="Модель" size={Math.max(2, Math.min(7, filtered.length))}
        value={filtered.some(row => row === selected) ? p.value : ''} disabled={p.disabled || (rows.length === 1 && !!selected)}
        onChange={e => pick(filtered.find(row => row.id === e.target.value))}>
        {!filtered.some(row => row === selected) && <option disabled value="">Выберите модель</option>}
        {filtered.map(row => <option key={row.id} value={row.id}>{[row.name, price(row)].filter(Boolean).join(' · ')}</option>)}
      </select> : <small>{rows.length ? 'Модель не найдена' : 'Нет доступных моделей'}</small>}
      {p.extra}
    </div>
    {selected ? <div className="sq-current" aria-live="polite">
      <span>{selected.name}</span><b>{price(selected)}</b>
      {pro && selected.description && <small>{selected.description}</small>}
    </div> : rows.length > 0 && <small role="status">Выберите модель для запуска</small>}
  </div>
}
