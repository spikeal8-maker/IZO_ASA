// Candidate shared client contract for desktop and phone; no actual endpoint used here.
export const MODEL = 'polza:grok-imagine-video-1-5'
const SHA = /^[a-f0-9]{64}$/
const ATTEMPT = /^pzv-[a-f0-9-]{36}$/
const JOB = /^[A-Za-z0-9_-]{1,120}$/
function containsControl(text: string) {
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i)
    if (code < 32 || code === 127) return true
  }
  return false
}
type Quote = { model: string; fingerprint: string; priceRub: string; credits: number }
type Purchase =
  | { id: string; requestHash: string; quote: string; state: 'pending' }
  | { id: string; requestHash: string; quote: string; state: 'accepted'; jobId: string }
type Dependencies = {
  storage: Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>
  exclusive: <T>(key: string, operation: () => T | Promise<T>) => Promise<T>
  digest: (text: string) => Promise<string>
  uuid: () => string
  send: (body: string, headers: HeadersInit) => Promise<Response>
}
const failClosed = new Set(['POLZA_VIDEO_QUOTE_CHANGED','POLZA_VIDEO_INVALID_REQUEST','POLZA_VIDEO_INSUFFICIENT_BALANCE','POLZA_VIDEO_STORAGE_FULL'])

function key(account: string) {
  if (!JOB.test(account)) throw new Error('Invalid video account')
  return 'izo:video-purchase:v1:' + account
}
function body(prompt: string) {
  const clean = prompt.trim()
  if (!clean || prompt.length > 1200 || containsControl(prompt)) throw new Error('Invalid video description')
  return JSON.stringify({ model: MODEL, mode: 'text_to_video', duration: 1, resolution: '480p', aspectRatio: '16:9', generateAudio: false, prompt: clean })
}
function parse(raw: string | null): Purchase | null {
  if (raw === null) return null
  const p = JSON.parse(raw)
  if (typeof p?.id !== 'string' || !ATTEMPT.test(p.id) || typeof p.requestHash !== 'string' || !SHA.test(p.requestHash)
      || typeof p.quote !== 'string' || !SHA.test(p.quote)) throw new Error('Invalid persisted video attempt')
  if (p.state === 'pending') return { id: p.id, requestHash: p.requestHash, quote: p.quote, state: 'pending' }
  if (p.state === 'accepted' && typeof p.jobId === 'string' && JOB.test(p.jobId)) {
    return { id: p.id, requestHash: p.requestHash, quote: p.quote, state: 'accepted', jobId: p.jobId }
  }
  throw new Error('Invalid persisted video attempt')
}

export function videoPurchases(d: Dependencies) {
  const active = new Set<string>()
  const read = (account: string) => parse(d.storage.getItem(key(account)))
  async function submit(account: string, prompt: string, quote?: Quote, replayOnly = false) {
    const k = key(account)
    if (active.has(k)) return { state: 'busy' as const }
    active.add(k)
    try {
      const serialized = body(prompt)
      const requestHash = await d.digest(serialized)
      if (!SHA.test(requestHash)) throw new Error('Invalid video request fingerprint')
      return await d.exclusive(k, async () => {
        let p = read(account)
        if (p?.state === 'accepted') return { state: 'accepted' as const, jobId: p.jobId }
        if (p && p.requestHash !== requestHash) return { state: 'restore_prompt' as const }
        if (!p) {
          if (replayOnly) return { state: 'quote_required' as const }
          if (!quote || quote.model !== MODEL || !SHA.test(quote.fingerprint)
              || !/^(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,8})?$/.test(quote.priceRub) || Number(quote.priceRub) <= 0
              || !Number.isSafeInteger(quote.credits) || quote.credits < 1 || quote.credits > 10000) {
            return { state: 'quote_required' as const }
          }
          p = { id: 'pzv-' + d.uuid(), requestHash, quote: quote.fingerprint, state: 'pending' }
          if (!ATTEMPT.test(p.id)) throw new Error('Invalid new video attempt')
          d.storage.setItem(k, JSON.stringify(p))
        }
        let response: Response
        try {
          response = await d.send(serialized, { 'Content-Type': 'application/json', 'Idempotency-Key': p.id, 'X-IZO-Video-Quote': p.quote })
          const value = await response.json()
          if (response.ok && typeof value?.id === 'string' && JOB.test(value.id)) {
            const jobId = value.id
            d.storage.setItem(k, JSON.stringify({ ...p, state: 'accepted', jobId }))
            return { state: 'accepted' as const, jobId }
          }
          const detail = value?.detail
          if (((response.status === 409 && (detail === 'POLZA_VIDEO_QUOTE_CHANGED' || detail === 'POLZA_VIDEO_STORAGE_FULL'))
            || (response.status === 422 && detail === 'POLZA_VIDEO_INVALID_REQUEST')
            || (response.status === 402 && detail === 'POLZA_VIDEO_INSUFFICIENT_BALANCE')) && failClosed.has(detail)) {
            d.storage.removeItem(k)
            return { state: 'rejected' as const, reason: detail }
          }
        } catch { /* Invalid response or transport loss must keep the original attempt. */ }
        return { state: 'unknown' as const }
      })
    } finally { active.delete(k) }
  }
  // An explicit new purchase is allowed only after the prior job was identified.
  async function clearAccepted(account: string) {
    const k = key(account)
    return d.exclusive(k, () => {
      if (read(account)?.state !== 'accepted') return false
      d.storage.removeItem(k)
      return true
    })
  }
  return { submit, read, clearAccepted }
}


export function browserVideoPurchases(send: Dependencies['send']) {
  try {
    if (!window.isSecureContext || !navigator.locks || !crypto.subtle || !crypto.randomUUID) return null
    const storage = window.localStorage
    return videoPurchases({
      storage, send,
      uuid: () => crypto.randomUUID(),
      exclusive: (k, operation) => navigator.locks.request(k, operation),
      digest: async text => Array.from(
        new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))),
        byte => byte.toString(16).padStart(2, '0'),
      ).join(''),
    })
  } catch {
    return null
  }
}


export async function fetchPolzaVideoOffer(signal?: AbortSignal): Promise<Quote | null> {
  try {
    const response = await fetch('/api/video/polza/offer', { credentials: 'include', signal, cache: 'no-store' })
    if (!response.ok) return null
    const q = await response.json() as Partial<Quote>
    if (q.model !== MODEL || typeof q.fingerprint !== 'string' || !SHA.test(q.fingerprint)
        || typeof q.priceRub !== 'string' || !/^(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,8})?$/.test(q.priceRub)
        || Number(q.priceRub) <= 0 || !Number.isSafeInteger(q.credits) || Number(q.credits) < 1 || Number(q.credits) > 10000) return null
    return { model: MODEL, fingerprint: q.fingerprint, priceRub: q.priceRub, credits: Number(q.credits) }
  } catch {
    return null
  }
}

export function postPolzaVideoPurchase(body: string, headers: HeadersInit) {
  return fetch('/api/video/polza/generate', { method: 'POST', credentials: 'include', body, headers })
}

export function polzaVideoModel(quote: Quote | null | undefined) {
  return { id: MODEL, provider: 'polza', name: 'Grok',
    description: '1 \u0441, 480p, 16:9', supportedDurations: [1], supportedResolutions: ['480p'],
    supportedAspectRatios: ['16:9'], generateAudio: false, available: true, publicPricing: { fromTokens: quote?.credits ?? null } }
}
