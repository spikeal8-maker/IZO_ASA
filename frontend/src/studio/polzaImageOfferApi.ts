import { normalizeGeneration } from '../runtimeContracts'
import { apiFetch } from './studioApi'

export const POLZA_IMAGE_MODELS = {
  'polza:bytedance/seedream-4': 'Seedream 4',
  'polza:google/gemini-2.5-flash-image': 'Nano Banana',
} as const
export type PolzaImageModel = keyof typeof POLZA_IMAGE_MODELS
export const DEFAULT_POLZA_IMAGE: PolzaImageModel = 'polza:bytedance/seedream-4'

export function isPolzaImageModel(value: unknown): value is PolzaImageModel {
  return typeof value === 'string' && Object.hasOwn(POLZA_IMAGE_MODELS, value)
}
const SHA = /^[a-f0-9]{64}$/
const MONEY = /^(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,8})?$/
export type PolzaQuote = { quote: string; priceRub: string; tokens: number }
export type LockedPolzaOffer = { requiredPlans: string[]; requiredPlanLabels: Record<string, string> }
const PUBLIC_PLANS = new Set(["free", "mini", "plus", "pro", "business"])

function parseLockedOffer(value: unknown, model: PolzaImageModel): LockedPolzaOffer | null {
  if (!value || typeof value !== 'object') return null
  const row = value as Record<string, unknown>
  const plans = row.requiredPlans
  const labels = row.requiredPlanLabels
  if (row.availability !== 'plan_locked' || row.model !== model || row.unit !== 'image' ||
      !Array.isArray(plans) || plans.length < 1 || plans.length > PUBLIC_PLANS.size ||
      new Set(plans).size !== plans.length || !labels || typeof labels !== 'object' ||
      'quote' in row || 'priceRub' in row || 'tokens' in row) return null
  const named: Record<string, string> = {}
  for (const plan of plans) {
    if (typeof plan !== 'string' || !PUBLIC_PLANS.has(plan)) return null
    const label = (labels as Record<string, unknown>)[plan]
    if (typeof label !== 'string' || !label.trim() || label.trim().length > 100) return null
    named[plan] = label.trim()
  }
  return { requiredPlans: plans, requiredPlanLabels: named }
}
export type ImageAttempt = { id: string; quote: string; promptHash: string; model?: PolzaImageModel }

function body(prompt: string, model: PolzaImageModel) {
  return JSON.stringify({ provider: 'polza', mode: 'text_to_image', modelProfile: model, prompt, width: 1024, height: 1024 })
}

export async function fetchPolzaQuote(signal?: AbortSignal, model: PolzaImageModel = DEFAULT_POLZA_IMAGE): Promise<PolzaQuote | LockedPolzaOffer | null> {
  const response = await apiFetch('/generate', { method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', 'X-IZO-Image-Quote-Only': '1' }, body: body('Quote preview', model) })
  if (!response.ok) return null
  const value = await response.json()
  if (value?.availability === 'plan_locked') return parseLockedOffer(value, model)
  if (value?.availability !== undefined) return null
  return value?.model === model && value.unit === 'image' && typeof value.quote === 'string' && SHA.test(value.quote)
    && typeof value.priceRub === 'string' && MONEY.test(value.priceRub) && Number(value.priceRub) > 0
    && Number.isSafeInteger(value.tokens) && value.tokens >= 1 && value.tokens <= 10000
    ? { quote: value.quote, priceRub: value.priceRub, tokens: value.tokens } : null
}

function storageKey(account: string) { return 'izo:polza-image:attempt:v1:' + account }

export function readPolzaAttempt(account: string): ImageAttempt | null {
  const raw = sessionStorage.getItem(storageKey(account))
  if (raw === null) return null
  const item: ImageAttempt = JSON.parse(raw)
  if (typeof item?.id !== 'string' || !/^pza-[a-f0-9-]{36}$/.test(item.id)
      || typeof item.quote !== 'string' || !SHA.test(item.quote)
      || typeof item.promptHash !== 'string' || !SHA.test(item.promptHash)
      || (item.model !== undefined && !isPolzaImageModel(item.model))) throw new Error('Invalid attempt')
  return item
}

export function forgetPolzaAttempt(account: string, attempt: ImageAttempt) {
  if (readPolzaAttempt(account)?.id === attempt.id) sessionStorage.removeItem(storageKey(account))
}

export async function reservePolzaAttempt(account: string, prompt: string, quote: PolzaQuote | null, signal?: AbortSignal,
                                          model: PolzaImageModel = DEFAULT_POLZA_IMAGE) {
  const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(body(prompt, model)))
  if (signal?.aborted) return null
  const promptHash = Array.from(new Uint8Array(hash), (byte) => byte.toString(16).padStart(2, '0')).join('')
  const existing = readPolzaAttempt(account)
  if (existing) return existing.promptHash === promptHash && (existing.model ?? DEFAULT_POLZA_IMAGE) === model ? existing : null
  if (!quote) return null
  const item = { id: 'pza-' + crypto.randomUUID(), quote: quote.quote, promptHash, model }
  sessionStorage.setItem(storageKey(account), JSON.stringify(item))
  return item
}

export async function submitPolzaImage(prompt: string, item: ImageAttempt) {
  const response = await apiFetch('/generate', { method: 'POST', headers: { 'Content-Type': 'application/json',
    'Idempotency-Key': item.id, 'X-IZO-Image-Quote': item.quote }, body: body(prompt, item.model ?? DEFAULT_POLZA_IMAGE) })
  if (response.ok) return { state: 'accepted' as const, job: normalizeGeneration(await response.json()) }
  const value = await response.json().catch(() => null)
  if (response.status === 409 && value?.detail === 'POLZA_IMAGE_QUOTE_CHANGED') return { state: 'price' as const }
  if (response.status === 402 && value?.detail === 'Not enough tokens.') return { state: 'balance' as const }
  // Only this exact backend result proves pre-admission prompt rejection.
  if (response.status === 422 && value?.detail === 'POLZA_IMAGE_INVALID_REQUEST') return { state: 'invalid' as const }
  return { state: 'unconfirmed' as const }
}
