import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { preparePolzaVoice, polzaVoiceNotice } from './publicVoicePolza.ts'

type Capture = { blob: Blob; durationMs: number; model: string; language: 'ru' | 'en' }
type Props = {
  threadId: string; enabled: boolean; offline?: boolean
  onTranscript(text: string, costRub: string | null): void
  onReject(message: string): void
  onError(message: string): void
}

export function usePolzaVoiceDraft(props: Props) {
  const { threadId, enabled, offline } = props
  const [pending, setPending] = useState(false)
  const latest = useRef(props)
  const generation = useRef(0)
  const active = useRef<{ attempt: ReturnType<typeof preparePolzaVoice>; threadId: string } | null>(null)
  useLayoutEffect(() => { latest.current = props }, [props])

  const invalidate = useCallback(() => {
    generation.current++
    active.current?.attempt.cancel()
    active.current = null
  }, [])

  const cancel = useCallback(() => {
    invalidate()
    setPending(false)
  }, [invalidate])

  useEffect(() => {
    let alive = true
    queueMicrotask(() => { if (alive) setPending(false) })
    return () => { alive = false; invalidate() }
  }, [threadId, enabled, offline, invalidate])

  const capture = useCallback((input: Capture) => {
    const current = latest.current
    if (!current.enabled || current.offline || current.threadId !== threadId || active.current) return false
    active.current = { attempt: preparePolzaVoice(input), threadId }
    setPending(true)
    return true
  }, [threadId])

  const confirm = useCallback(async () => {
    const entry = active.current
    if (!entry) return
    if (!latest.current.enabled || latest.current.offline || latest.current.threadId !== entry.threadId) return cancel()
    const ticket = ++generation.current
    active.current = null
    setPending(false)
    const result = await entry.attempt.confirm()
    const current = latest.current
    if (generation.current !== ticket || current.threadId !== entry.threadId || !current.enabled || current.offline) return
    if (result.status === 'transcript') current.onTranscript(result.text, result.costRub)
    else if (result.status === 'rejected') current.onReject(result.message)
    else if (result.status === 'unknown') current.onError('Результат и стоимость неизвестны. Запись не будет отправлена повторно.')
  }, [cancel])

  return { pending: pending && enabled && !offline, notice: polzaVoiceNotice, capture, confirm, cancel }
}