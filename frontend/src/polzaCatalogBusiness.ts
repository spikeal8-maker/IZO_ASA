
export const GROUP_ORDER = ['text', 'image', 'video', 'audio', 'embeddings', '3d', 'music', 'classification', 'other'] as const
export type CatalogGroup = (typeof GROUP_ORDER)[number]

export const GROUP_LABELS: Record<CatalogGroup, string> = {
  text: 'Текст', image: 'Изображения', video: 'Видео',
  // Audio here is speech/transcription only; music generation has its own label.
  audio: 'Аудио · речь', embeddings: 'Эмбеддинги', '3d': '3D',
  music: 'Музыка', classification: 'Классификация', other: 'Другое',
}

// Models IZO can actually publish for image/video generation. The trusted
// backend owns these ids (polza_image_quote.MODEL_ID, polza_video_studio.MODEL);
// the admin UI only matches catalogue rows against them and never invents a
// different user-facing identity.
export const PUBLISHABLE_MEDIA_MODELS: Readonly<Record<'image' | 'video', readonly string[]>> = {
  image: ['polza:bytedance/seedream-4', 'polza:google/gemini-2.5-flash-image'],
  video: ['polza:grok-imagine-video-1-5'],
}

export const UNIT_LABELS: Record<string, string> = {
  per_request: '₽ за запрос', stt_per_minute: '₽ за минуту распознавания',
  tts_per_million_characters: '₽ за 1 млн символов', video_per_second: '₽ за секунду видео',
  image_input_per_million: '₽ за 1 млн входных изображений', audio_per_million: '₽ за 1 млн аудио-единиц',
  internal_reasoning_per_million: '₽ за 1 млн reasoning-токенов',
}

export interface QuotedUnit { unit: string; amount: string }
export interface CatalogSupplierRate extends QuotedUnit { conditions: string[] }

export interface CatalogBusinessRow {
  archived?: boolean
  archivedAt?: string
  upstreamId: string
  name: string
  supplier?: string
  modelType?: string | null
  group?: string | null
  ownedBy?: string | null
  catalogDate?: string | null
  inputPerMillionRub?: string | null
  outputPerMillionRub?: string | null
  pricingVerified?: boolean
  pricingConditional?: boolean
  quotedUnits?: QuotedUnit[] | null
  catalogSupplierRates?: CatalogSupplierRate[]
  catalogVideoDurationExample?: { route: 'mie'; mode: 'text_to_video'; refs: 0; minSeconds: number; maxSeconds: number; rates: { resolution: string; rubPerSecond: string }[] }
  catalogResolutionExample?: { route: 'mie'; mode: 'text_to_image'; refs: 0; rates: { resolution: string; amount: string }[] }
}

const SCALE = 100_000_000n

export function parseRubScaled(value: string | null | undefined): bigint | null {
  if (typeof value !== 'string') return null
  const text = value.trim()
  if (!/^(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,8})?$/.test(text)) return null
  const [whole, fraction = ''] = text.split('.')
  return BigInt(whole) * SCALE + BigInt((fraction + '00000000').slice(0, 8))
}

export function formatRubScaled(scaled: bigint): string {
  const negative = scaled < 0n
  const abs = negative ? -scaled : scaled
  const whole = abs / SCALE
  const fraction = String(abs % SCALE).padStart(8, '0').replace(/0+$/, '')
  return `${negative ? '−' : ''}${whole}${fraction ? '.' + fraction : ''}`
}

export type Direction = 'in' | 'out'

export interface DirectionEconomics {
  comparable: boolean          // provider side matches a per-million-token draft unit
  contributionScaled: bigint | null // draft contribution per 1M: IZO minus provider
  marginBps: bigint | null     // gross margin in hundredths of a percent, positive revenue only
  basis: 'estimate' | 'unavailable'
  reason: string | null
}

const NOT_COMPARABLE = 'Цена провайдера в другой единице — не сравнимо'
const NO_DRAFT = 'Цена ИЗО не задана'

// Python Decimal serializes values smaller than 0.000001 at scale 8 in this form.
export function providerRubLabel(value: string): string {
  const m = /^([0-9])(?:\.([0-9]))?E-([78])$/.exec(value)
  if (!m || (m[3] === '8' && m[2] !== undefined)) return value
  return formatRubScaled(m[3] === '8' ? BigInt(m[1]) : 10n * BigInt(m[1]) + BigInt(m[2] ?? '0'))
}

export function directionEconomics(
  row: CatalogBusinessRow, draft: string | null | undefined, direction: Direction,
): DirectionEconomics {
  if (row.pricingConditional) return { comparable: false, contributionScaled: null,
    marginBps: null, basis: 'unavailable', reason: 'Условная ставка' }
  const provider = direction === 'in' ? row.inputPerMillionRub : row.outputPerMillionRub
  const providerScaled = typeof provider === 'string' ? parseRubScaled(providerRubLabel(provider)) : null
  if (!row.pricingVerified || row.quotedUnits?.length || providerScaled === null) {
    return { comparable: false, contributionScaled: null, marginBps: null, basis: 'unavailable', reason: NOT_COMPARABLE }
  }
  const draftScaled = parseRubScaled(draft ?? null)
  if (draftScaled === null) {
    return { comparable: true, contributionScaled: null, marginBps: null, basis: 'unavailable', reason: NO_DRAFT }
  }
  const contribution = draftScaled - providerScaled
  const marginBps = draftScaled > 0n ? (contribution * 10_000n) / draftScaled : null
  return { comparable: true, contributionScaled: contribution, marginBps, basis: 'estimate', reason: null }
}

export function formatMarginBps(marginBps: bigint | null): string {
  if (marginBps === null) return '—'
  const negative = marginBps < 0n
  const abs = negative ? -marginBps : marginBps
  return `${negative ? '−' : ''}${abs / 100n}.${String(abs % 100n).padStart(2, '0')}%`
}

export function makerLabel(row: CatalogBusinessRow): string {
  if (row.ownedBy) return row.ownedBy
  if (row.supplier) return `поставщик: ${row.supplier}`
  return '—'
}

export function catalogDateLabel(row: CatalogBusinessRow): string {
  return row.catalogDate ?? '—'
}

export function quotedUnitsLabel(row: CatalogBusinessRow): string {
  const units = row.quotedUnits
  if (!Array.isArray(units) || units.length === 0) return '—'
  return units.map((entry) => `${UNIT_LABELS[entry.unit] ?? entry.unit}: ${providerRubLabel(entry.amount)}`).join('; ')
}

export interface GroupedRows { group: CatalogGroup; rows: CatalogBusinessRow[] }

export function groupRows(rows: CatalogBusinessRow[]): GroupedRows[] {
  const buckets = new Map<CatalogGroup, CatalogBusinessRow[]>()
  for (const row of rows) {
    const group = (GROUP_ORDER as readonly string[]).includes(row.group ?? '') ? (row.group as CatalogGroup) : 'other'
    const bucket = buckets.get(group)
    if (bucket) bucket.push(row)
    else buckets.set(group, [row])
  }
  return GROUP_ORDER.filter((group) => buckets.has(group)).map((group) => ({ group, rows: buckets.get(group)! }))
}

export function filterRows(rows: CatalogBusinessRow[], query: string): CatalogBusinessRow[] {
  const needle = query.trim().toLowerCase()
  if (!needle) return rows
  return rows.filter((row) =>
    (row.name ?? '').toLowerCase().includes(needle) || row.upstreamId.toLowerCase().includes(needle))
}
