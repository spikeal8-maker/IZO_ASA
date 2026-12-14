import { useEffect, useRef, useState } from 'react'
import { FileAudio, ImagePlus, X } from 'lucide-react'

const labels: Record<string, string> = {
  front_image_url: 'Вид спереди', left_image_url: 'Вид слева', back_image_url: 'Вид сзади',
  recording: 'Запись речи', audio1: 'Первая дорожка', audio2: 'Вторая дорожка',
}
type Props = { field: string; disabled: boolean; preview: string; upload: (name: string, value: string) => void }

function validWave(view: DataView) {
  if (view.byteLength < 44 || view.getUint32(0) !== 0x52494646 || view.getUint32(8) !== 0x57415645) return false
  let rate = 0
  for (let p = 12; p + 8 <= view.byteLength;) {
    const tag = view.getUint32(p)
    const size = view.getUint32(p + 4, true)
    if (p + 8 + size > view.byteLength) return false
    if (tag === 0x666d7420 && size >= 16) {
      if (view.getUint16(p+8, true) !== 1 || view.getUint16(p+10, true) !== 1 || view.getUint16(p+22, true) !== 16) return false
      rate = view.getUint32(p+12, true)
    }
    if (tag === 0x64617461) return size > 0 && size <= rate * 120 && size % 2 === 0
    p += 8 + size + size % 2
  }
  return false
}

export default function WorkspaceInputs({ field, disabled, upload, preview }: Props) {
  const [name, setName] = useState('')
  const [message, setMessage] = useState('')
  const seq = useRef(0)
  useEffect(() => () => { seq.current++ }, [])
  const audio = ['audio1', 'audio2', 'recording'].includes(field)
  const Icon = audio ? FileAudio : ImagePlus
  const label = labels[field] || 'Исходное изображение'
  async function pick(file?: File) {
    if (disabled) return
    const id = ++seq.current
    upload(field, '')
    setMessage('')
    if (!file) return
    const mime = audio ? 'audio/wav' : file.type
    if (file.size > 3150000 || !file.size) return setMessage('Выберите непустой файл до 3 МБ.')
    if (!audio && !['image/png', 'image/jpeg', 'image/webp'].includes(mime)) return setMessage('Нужен файл PNG, JPEG или WebP.')
    setMessage('Читаем файл…')
    try {
      if (audio && !validWave(new DataView(await file.arrayBuffer()))) throw Error()
      const reader = new FileReader()
      const url = await new Promise<string>((resolve, reject) => {
        reader.onload = () => resolve(String(reader.result))
        reader.onerror = reject
        reader.readAsDataURL(file.slice(0, file.size, mime))
      })
      if (!audio) {
        const image = new Image()
        image.src = url
        await image.decode()
        if (image.naturalWidth * image.naturalHeight > 16777216) {
          if (id === seq.current) setMessage('Выберите изображение до 16 мегапикселей.')
          return
        }
      }
      if (id !== seq.current) return
      setMessage('')
      setName(file.name)
      upload(field, url)
    } catch {
      if (id === seq.current) setMessage(audio ? 'Нужен WAV PCM, 16 бит, моно, до минуты.' : 'Не удалось прочитать изображение.')
    }
  }

  return <div className="cr-upload" onDragOver={e => e.preventDefault()} onDrop={e => {
    e.preventDefault()
    if (e.dataTransfer.files[0]) void pick(e.dataTransfer.files[0])
  }}>
    <label>
      <input type="file" aria-label={label} disabled={disabled} accept={audio ? '.wav' : 'image/png,image/jpeg,image/webp'}
        onChange={e => {
          if (e.target.files?.[0]) void pick(e.target.files[0])
          e.target.value = ''
        }}/>
      {preview && !audio ? <img src={preview} alt=""/> : <Icon/>}
      <span>{label}<small>{preview ? name || 'Файл выбран' : audio ? 'WAV · 16 бит, моно · до 60 c · 3 МБ' : 'PNG, JPEG или WebP · до 3 МБ'}</small></span>
    </label>
    {preview && <button type="button" disabled={disabled} aria-label={'Убрать файл · ' + label} onClick={() => void pick()}><X/></button>}
    {preview && audio && <audio src={preview} controls preload="metadata"/>}
    {message && <small role="alert">{message}</small>}
  </div>
}
