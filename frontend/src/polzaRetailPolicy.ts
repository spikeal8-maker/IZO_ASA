import { parseRubScaled, type CatalogBusinessRow } from './polzaCatalogBusiness.ts'

export type RetailPlan = 'free' | 'mini' | 'plus' | 'pro' | 'business' | 'admin'
export const PLANS: readonly RetailPlan[] = ['free', 'mini', 'plus', 'pro', 'business', 'admin']

export interface RetailEntry {
  enabled: boolean
  plans: RetailPlan[]
  retailInRub: string
  retailOutRub: string
  creditRub: string
  maxInputTokens: number
  maxOutputTokens: number
  maxReserveMilli: number
}

export interface RetailDraft {
  enabled: boolean
  plans: RetailPlan[]
  retailInRub: string
  retailOutRub: string
  creditRub: string
  maxInputTokens: string
  maxOutputTokens: string
  maxReserveMilli: string
}

export interface RetailState { revision: string; rows: Record<string, RetailEntry>; routed: Set<string> }

export type Fetcher = (path: string, init?: RequestInit) => Promise<Response>

export type RetailSaveOutcome =
  | { status: 'saved'; retail: RetailState; message: string }
  | { status: 'conflict'; message: string }
  | { status: 'failed'; message: string }

export type RetailLoadOutcome =
  | { status: 'loaded'; retail: RetailState }
  | { status: 'unavailable'; message: string }

const RETAIL_PATH = '/admin/polza/retail'

export function publicPolzaId(upstreamId: string): string {
  return `polza:${upstreamId}`
}

export function hasRetailPrice(row: CatalogBusinessRow): boolean {
  return 'currency' in row && row.currency === 'RUB' &&
    row.pricingVerified === true && row.pricingConditional === false && !row.quotedUnits?.length &&
    [row.inputPerMillionRub, row.outputPerMillionRub].every((rate) => typeof rate === 'string' && parseRubScaled(rate) !== null)
}

export type RetailControl = 'full' | 'disable-only' | 'none'

/**
 * The backend publishes the exact routed ids from its own validated env list;
 * eligibility additionally requires local simple RUB pricing and a loaded
 * state. A previously enabled row keeps only a disable control when the route
 * or pricing is unavailable, so it can still be switched off.
 */
export function retailControl(row: CatalogBusinessRow, retail: RetailState | null): RetailControl {
  if (row.group !== 'text' || row.modelType !== 'chat') return 'none'
  if (retail === null) return 'none'
  const id = publicPolzaId(row.upstreamId)
  if (retail.routed.has(id) && hasRetailPrice(row)) return 'full'
  return retail.rows[id]?.enabled === true ? 'disable-only' : 'none'
}

/** One short user-facing reason for a row without a working checkbox. */
export function retailUnavailableReason(row: CatalogBusinessRow, retail: RetailState | null): string {
  if (retail === null) return 'Настройки недоступны'
  if (!retail.routed.has(publicPolzaId(row.upstreamId))) return 'Модель не подключена к ИЗО'
  if (row.pricingConditional === true) return 'Расчёт продажи не настроен'
  if (row.pricingVerified !== true) return 'Цена не подтверждена каталогом'
  if (row.quotedUnits?.length) return 'Цена в другой единице — публикация недоступна'
  return 'Цены в рублях недоступны'
}

export function emptyRetailDraft(): RetailDraft {
  return { enabled: false, plans: [], retailInRub: '', retailOutRub: '', creditRub: '', maxInputTokens: '', maxOutputTokens: '', maxReserveMilli: '' }
}

export function draftFromEntry(entry: RetailEntry): RetailDraft {
  return {
    enabled: entry.enabled, plans: [...entry.plans],
    retailInRub: entry.retailInRub, retailOutRub: entry.retailOutRub, creditRub: entry.creditRub,
    maxInputTokens: String(entry.maxInputTokens), maxOutputTokens: String(entry.maxOutputTokens), maxReserveMilli: String(entry.maxReserveMilli),
  }
}

function parseCapTokens(value: string): number | null {
  return /^[0-9]{1,10}$/.test(value.trim()) ? Number(value.trim()) : null
}

export function retailEntryError(entry: RetailEntry): string | null {
  const [ri, ro, credit] = [entry.retailInRub, entry.retailOutRub, entry.creditRub].map(parseRubScaled)
  if (ri == null || ro == null || credit == null || credit <= 0n) return 'Укажите точные цены в рублях и положительную цену кредита.'
  if (![entry.maxInputTokens, entry.maxOutputTokens, entry.maxReserveMilli].every((n, i) =>
    Number.isInteger(n) && n > 0 && n <= [262144, 512, 1000000000][i])) return 'Проверьте пределы токенов и резерва.'
  const required = ri * BigInt(entry.maxInputTokens) + ro * BigInt(entry.maxOutputTokens)
  if (required <= 0n || required > BigInt(entry.maxReserveMilli) * credit * 1000n) return 'Резерв не покрывает максимальный запрос.'
  if (!entry.plans.every((plan) => PLANS.includes(plan)) || (entry.enabled && !entry.plans.length)) return 'Выберите тарифы для доступа.'
  return null
}

export function buildRetailEntry(draft: RetailDraft): RetailEntry | null {
  if (!draft.plans.every((plan) => PLANS.includes(plan))) return null
  const input = parseCapTokens(draft.maxInputTokens)
  const output = parseCapTokens(draft.maxOutputTokens)
  const reserve = parseCapTokens(draft.maxReserveMilli)
  if (input === null || output === null || reserve === null) return null
  const entry: RetailEntry = {
    enabled: draft.enabled === true, plans: PLANS.filter((plan) => draft.plans.includes(plan)),
    retailInRub: draft.retailInRub.trim(), retailOutRub: draft.retailOutRub.trim(), creditRub: draft.creditRub.trim(),
    maxInputTokens: input, maxOutputTokens: output, maxReserveMilli: reserve,
  }
  return retailEntryError(entry) === null ? entry : null
}

function routedIdsFromJson(value: unknown): Set<string> | null {
  if (!Array.isArray(value) || value.length > 3000) return null
  const ids = value as unknown[]
  if (!ids.every((id) => typeof id === 'string' && /^polza:[A-Za-z0-9][A-Za-z0-9._-]{0,63}\/[A-Za-z0-9][A-Za-z0-9._-]{0,199}$/.test(id)) || new Set(ids).size !== ids.length) return null
  return new Set(ids as string[])
}

function retailStateFromJson(value: unknown): RetailState | null {
  if (!value || typeof value !== 'object') return null
  const { ok, retail, routedModels } = value as { ok?: unknown; retail?: unknown; routedModels?: unknown }
  if (ok !== true || !retail || typeof retail !== 'object') return null
  const routed = routedIdsFromJson(routedModels)
  if (routed === null) return null
  const { revision, rows } = retail as { revision?: unknown; rows?: unknown }
  if (typeof revision !== 'string' || !rows || typeof rows !== 'object' || Array.isArray(rows)) return null
  for (const entry of Object.values(rows as Record<string, RetailEntry>)) {
    if (!entry || typeof entry.enabled !== 'boolean' || !Array.isArray(entry.plans) ||
      typeof entry.retailInRub !== 'string' || typeof entry.retailOutRub !== 'string' || typeof entry.creditRub !== 'string' ||
      !Number.isInteger(entry.maxInputTokens) || !Number.isInteger(entry.maxOutputTokens) || !Number.isInteger(entry.maxReserveMilli)) return null
  }
  return { revision, rows: rows as Record<string, RetailEntry>, routed }
}

export async function loadRetail(fetcher: Fetcher): Promise<RetailLoadOutcome> {
  try {
    const response = await fetcher(RETAIL_PATH, { method: 'GET', cache: 'no-store' })
    if (!response.ok) return { status: 'unavailable', message: 'Контроль активной публикации недоступен. Изменения не применяются.' }
    const state = retailStateFromJson(await response.json().catch(() => null))
    return state ? { status: 'loaded', retail: state }
      : { status: 'unavailable', message: 'Контроль активной публикации вернул неожиданный формат. Изменения не применяются.' }
  } catch {
    return { status: 'unavailable', message: 'Контроль активной публикации недоступен. Изменения не применяются.' }
  }
}

type QuickRetailEntry = Pick<RetailEntry, "enabled" | "plans" | "retailInRub" | "retailOutRub">
export async function saveRetailEntry(fetcher: Fetcher, revision: string, modelId: string, entry: RetailEntry | QuickRetailEntry): Promise<RetailSaveOutcome> {
  const bad = 'creditRub' in entry ? retailEntryError(entry) :
    [entry.retailInRub, entry.retailOutRub].some((price) => parseRubScaled(price) === null) || (entry.enabled && !entry.plans.length)
  if (bad) return { status: 'failed', message: 'Проверьте цену и тариф перед применением.' }
  try {
    const response = await fetcher(RETAIL_PATH, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ revision, modelId, entry }),
    })
    if (response.status === 409) {
      return { status: 'conflict', message: 'Доступ или цены изменились в другом месте. Обнови состояние перед повторным сохранением.' }
    }
    if (!response.ok) {
      const error = await response.json().catch(() => null)
      if (error?.detail === 'POLZA_RETAIL_ECONOMY_UNAVAILABLE') return { status: 'failed', message: 'Курс токена ИЗО не подтверждён.' }
      if (error?.detail === 'POLZA_RETAIL_RESERVE_OUTSIDE_BUDGET') return { status: 'failed', message: 'Цена превышает резерв этой модели.' }
      if (error?.detail === 'POLZA_RETAIL_MODEL_NOT_ROUTED') return { status: 'failed', message: 'Эта модель пока не подключена к платному маршруту на сервере.' }
      return { status: 'failed', message: error?.detail === 'POLZA_RETAIL_BELOW_SUPPLIER'
        ? 'Не опубликовано: цена ИЗО ниже цены Polza. Увеличьте цену входа или выхода.'
        : 'Не удалось сохранить. Обновите состояние и проверьте цены.' }
    }
    const state = retailStateFromJson(await response.json().catch(() => null))
    if (!state?.rows[modelId]) return { status: 'failed', message: 'Сервер вернул неожиданный формат. Состояние не изменено.' }
    return { status: 'saved', retail: state, message: 'Доступ и цены применены.' }
  } catch {
    return { status: 'failed', message: 'Не удалось связаться с сервером. Состояние не изменено.' }
  }
}

export function retailActiveLabel(entry: RetailEntry | undefined): string {
  if (!entry) return 'не задан'
  return entry.enabled ? `включён: ${entry.plans.join(', ') || 'без тарифов'}` : 'выключен'
}

export function retailActivePricesLabel(entry: RetailEntry | undefined): string {
  if (!entry || !entry.enabled) return '—'
  return `вход ${entry.retailInRub} ₽/млн · выход ${entry.retailOutRub} ₽/млн`
}

export function draftPricesLabel(priceIn: string | null | undefined, priceOut: string | null | undefined): string {
  return `проект: вход ${priceIn || '—'} · выход ${priceOut || '—'}`
}
