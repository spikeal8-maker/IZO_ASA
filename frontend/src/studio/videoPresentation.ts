export function statusLabel(status: string) {
  if (status === 'completed') return 'Готово'
  if (['failed', 'cancelled', 'expired'].includes(status)) return 'Не завершено'
  if (status === 'submitting') return 'Запускаем видео'
  if (status === 'in_progress') return 'Создаём видео'
  if (status === 'saving' || status === 'finalizing') return 'Сохраняем видео'
  if (status === 'queued' || status === 'pending') return 'Подготавливаем модель'
  return 'Подготовка'
}
export function aspectStyle(value: string | undefined) {
  const [width, height] = String(value || '16:9').split(':').map(Number)
  return `${width || 16} / ${height || 9}`
}
export function aspectPreviewWidth(value: string) {
  const [width, height] = value.split(':').map(Number)
  const ratio = width > 0 && height > 0 ? width / height : 16 / 9
  return `${Math.round(Math.min(40, Math.max(14, 23 * ratio)))}px`
}
export function secondsLabel(value: number) {
  const total = Math.max(0, Math.round(Number(value) || 0))
  const lastTwo = total % 100
  const last = total % 10
  const word = lastTwo >= 11 && lastTwo <= 14 ? 'секунд' : last === 1 ? 'секунда' : last >= 2 && last <= 4 ? 'секунды' : 'секунд'
  return `${total} ${word}`
}
export function formatElapsed(createdAt?: string | null, completedAt?: string | null, now = Date.now()) {
  const started = Date.parse(String(createdAt || ''))
  const finished = completedAt ? Date.parse(completedAt) : now
  if (!Number.isFinite(started) || !Number.isFinite(finished) || finished < started) return ''
  const total = Math.max(0, Math.round((finished - started) / 1000))
  if (total < 60) return secondsLabel(total)
  const minutes = Math.floor(total / 60)
  const seconds = total % 60
  return `${minutes} мин. ${secondsLabel(seconds)}`
}
