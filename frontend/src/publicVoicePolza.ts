export const polzaVoiceModels = ['ai-sage/gigaam-v3', 'openai/whisper-large-v3-turbo'] as const
export const polzaVoiceNotice = 'Для распознавания запись будет передана внешнему сервису. За распознавание может взиматься плата.'

type VoiceDraft =
  | { status: 'transcript'; text: string; costRub: string | null }
  | { status: 'unknown' }
  | { status: 'canceled' }
  | { status: 'rejected'; message: string }

type Options = { blob: Blob; model: string; durationMs: number; language: 'ru' | 'en'; fetcher?: typeof fetch }
const unknown = (): VoiceDraft => ({ status: 'unknown' })
const rejected = (message: string): VoiceDraft => ({ status: 'rejected', message })
const base = '/api/tools/transcribe/polza'
const sizeLimit = 8 * 1024 * 1024

function failure(response: Response): VoiceDraft {
  if (response.status === 413) return rejected('Запись больше 8 МиБ. Сделайте более короткую запись.')
  if (response.status === 401) return rejected('Войдите в ИЗО, чтобы распознать запись.')
  if (response.status === 403) return rejected('Распознавание речи сейчас недоступно.')
  return rejected('Не удалось подготовить запись для распознавания.')
}

export function preparePolzaVoice({ blob, model, durationMs, language, fetcher = fetch }: Options) {
  let decision: 'pending' | 'confirm' | 'cancel' = 'pending'
  const form = () => {
    const data = new FormData()
    const mime = blob.type.split(';')[0]
    const extension = ({ 'audio/wav': 'wav', 'audio/x-wav': 'wav', 'audio/ogg': 'ogg',
      'audio/webm': 'webm', 'audio/mp4': 'm4a' } as Record<string, string>)[mime] || 'webm'
    data.set('file', blob, 'recording.' + extension)
    return data
  }
  const query = new URLSearchParams({ model, language, duration_ms: String(Math.round(durationMs)) })
  return {
    notice: polzaVoiceNotice,
    cancel() { if (decision === 'pending') decision = 'cancel' },
    async confirm(): Promise<VoiceDraft> {
      // Flip before awaiting; concurrent clicks cannot send two attempts or append two drafts.
      if (decision !== 'pending') return { status: 'canceled' }
      decision = 'confirm'
      if (!Number.isFinite(durationMs) || durationMs <= 0 || !blob.size) return rejected('Запись пуста.')
      if (durationMs > 120_000) return rejected('Длительность записи должна быть не больше двух минут.')
      if (blob.size > sizeLimit) return rejected('Запись больше 8 МиБ. Сделайте более короткую запись.')
      if (!polzaVoiceModels.some(id => id === model) || !['ru', 'en'].includes(language)) {
        return rejected('Выберите доступную модель распознавания речи.')
      }
      const request: RequestInit = { method: 'POST', credentials: 'same-origin', cache: 'no-store', redirect: 'error' }
      let consentId: string
      try {
        const challenge = await fetcher(base + '/challenge?' + query, { ...request, body: form() })
        if (!challenge.ok) return failure(challenge)
        const data = await challenge.json()
        consentId = data?.consentId
        if (typeof consentId !== 'string' || !/^pvc_[A-Za-z0-9_-]{16,60}$/.test(consentId)) {
          return rejected('Не удалось подтвердить отправку записи.')
        }
      } catch {
        return rejected('Не удалось подготовить запись для распознавания.')
      }
      try {
        const response = await fetcher(base + '?' + query, { ...request, body: form(),
          headers: { 'X-IZO-Voice-Consent': consentId } })
        if (!response.ok) return [400, 401, 403, 413, 415].includes(response.status) ? failure(response) : unknown()
        const data = await response.json()
        if (data?.status !== 'transcript' || typeof data.text !== 'string' || !data.text.trim()) return unknown()
        const amount = data.costRub
        const costRub = typeof amount === 'string' && /^\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(amount)
          && Number.isFinite(Number(amount)) ? amount : null
        return { status: 'transcript', text: data.text, costRub }
      } catch {
        return unknown() // Request may have reached provider. Never send again here.
      }
    },
  }
}