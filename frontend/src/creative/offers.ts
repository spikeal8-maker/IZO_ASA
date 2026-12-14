import { AudioLines, Box, Combine, Images, Music2, Speech } from 'lucide-react'
import type { Job, Offer } from '../PolzaStudio'

export const modes = {
  music: { icon: Music2, title: 'Музыка', label: 'Описание трека', sample: 'Спокойный хип-хоп, тёплое пианино и лёгкий шум винила, 85 BPM, без вокала' },
  mix: { icon: Combine, title: 'Микс', label: 'Описание микса', sample: 'Мягкий переход от первой дорожки ко второй с нарастающим ритмом' },
  tts: { icon: Speech, title: 'Озвучка', label: 'Текст для озвучки', sample: 'В этот вечер город впервые услышал, как поют звёзды.' },
  stt: { icon: AudioLines, title: 'В текст', label: 'Запись речи', sample: '' },
  text: { icon: Box, title: 'По тексту', label: 'Описание модели', sample: 'Кресло в форме ракушки из зелёного бархата с округлыми подлокотниками и латунными ножками' },
  photo: { icon: Images, title: 'По фото', label: 'Описание модели', sample: 'Повтори форму и цвет объекта на фото, сохрани мелкие детали' },
}

export type Mode = keyof typeof modes
export function modeOf(item: Offer): Mode {
  if (item.kind === '3d') return item.uploads?.length ? 'photo' : 'text'
  if (item.kind === 'stt' || item.kind === 'tts') return item.kind
  return item.uploads?.length ? 'mix' : 'music'
}

export function jobTitle(job: Job) {
  const text = job.prompt || job.answer
  if (text) return text
  if (job.kind === 'stt') return 'Распознавание речи'
  return job.kind === '3d' ? 'Модель по фото' : 'Микс дорожек'
}

export function jobState(job: Job) {
  switch (job.status) {
    case 'completed': return (job.settled ? 'Списано ' : '') + job.tokens + ' ток.'
    case 'failed': return 'Отказ · резерв возвращён'
    case 'review': return 'На сверке'
    default: return 'В работе'
  }
}

export function mediaUrl(file: string) {
  return /^[a-z0-9_-]+\.(glb|mp3|wav)$/i.test(file) ? '/api/polza/studio/file/' + encodeURIComponent(file) : ''
}
