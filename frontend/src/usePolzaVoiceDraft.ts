import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { preparePolzaVoice, polzaVoiceNotice } from './publicVoicePolza.ts'

type Capture = { blob: Blob; durationMs: number; model: string; language: 'ru' | 'en' }
type Props = {
  threadId: string; enabled: boolean; offline?: boolean
  onTranscript(text: string, costRub: string | null): void
  onReject(message: string): void
  onError(message: string): void
}
type Phase = 'idle' | 'awaiting' | 'sending'

export function usePolzaVoiceDraft(props: Props) {
  const { threadId, enabled, offline } = props
  const [phase, setPhase] = useState<Phase>('idle')
  const latest = useRef(props)
  const phaseRef = useRef<Phase>('idle')
  const generation = useRef(0)
  const active = useRef<{ attempt: ReturnType<typeof preparePolzaVoice>; threadId: string } | null>(null)
  useLayoutEffect(() => { latest.current = props }, [props])

  const move = useCallback((next: Phase) => {
    phaseRef.current = next
    setPhase(next)
  }, [])

  const invalidate = useCallback(() => {
    generation.current++
    active.current?.attempt.cancel()
    active.current = null
    phaseRef.current = 'idle'
  }, [])

  // Cancel is only meaningful while awaiting consent. Once confirmed the request
  // is already on the wire (possibly paid), so cancel can no longer unsend it and
  // must not discard the result.
  const cancel = useCallback(() => {
    if (phaseRef.current !== 'awaiting') return
    invalidate()
    move('idle')
  }, [invalidate, move])

  useEffect(() => {
    let alive = true
    queueMicrotask(() => { if (alive && !active.current) move('idle') })
    return () => { alive = false; invalidate() }
  }, [threadId, enabled, offline, invalidate, move])

  const capture = useCallback((input: Capture) => {
    const current = latest.current
    if (!current.enabled || current.offline || current.threadId !== threadId) {
      current.onError('Распознавание сейчас недоступно. Попробуйте позже.')
      return false
    }
    if (active.current) {
      current.onError('Предыдущая запись ещё отправляется. Дождитесь результата.')
      return false
    }
    active.current = { attempt: preparePolzaVoice(input), threadId }
    move('awaiting')
    return true
  }, [threadId, move])

  const confirm = useCallback(async () => {
    const entry = active.current
    if (!entry || phaseRef.current !== 'awaiting') return
    if (!latest.current.enabled || latest.current.offline || latest.current.threadId !== entry.threadId) return cancel()
    const ticket = ++generation.current
    // Keep the entry in active.current until the response is settled: a second
    // capture or cancel must not invalidate the request that is already sent.
    move('sending')
    const result = await entry.attempt.confirm()
    if (generation.current !== ticket || active.current !== entry) return
    active.current = null
    move('idle')
    const current = latest.current
    if (current.threadId !== entry.threadId || !current.enabled || current.offline) return
    if (result.status === 'transcript') current.onTranscript(result.text, result.costRub)
    else if (result.status === 'rejected') current.onReject(result.message)
    else if (result.status === 'unknown') current.onError('Результат и стоимость неизвестны. Запись не будет отправлена повторно.')
  }, [cancel, move])

  return {
    pending: phase === 'awaiting' && enabled && !offline,
    busy: phase !== 'idle',
    transcribing: phase === 'sending',
    notice: polzaVoiceNotice,
    capture, confirm, cancel,
  }
}
