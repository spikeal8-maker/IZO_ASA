import {
  formatMarginBps,
  formatRubScaled,
  parseRubScaled,
  providerRubLabel,
  type CatalogBusinessRow,
  type Direction,
} from './polzaCatalogBusiness.ts'

const SCALE = 100_000_000n
const KOPECK = 1_000_000n // 0.01 ₽ in scale-8 units: proposed prices round UP to the kopeck
const PERCENT = 10_000n // basis points of revenue: 10000 = 100%
const MAX_RETAIL = 999_999_999n

/**
 * Target margin percent ("12", "12.34", "12,34") parsed once into basis
 * points of revenue (10000 bps = 100%). Requires 0 <= margin < 100 with at
 * most two decimals; anything else is rejected, never guessed.
 */
export function parseMarginPercent(input: string | null | undefined): bigint | null {
  const text = (input ?? '').trim().replace(',', '.')
  if (!/^(?:[0-9]{1,2})(?:\.[0-9]{1,2})?$/.test(text)) return null
  const [whole, fraction = ''] = text.split('.')
  const bps = BigInt(whole) * 100n + BigInt((fraction + '00').slice(0, 2))
  return bps >= 0n && bps < PERCENT ? bps : null
}

/**
 * Exact suggested retail for one confirmed unit cost, documented formula:
 * suggested = cost / (1 − margin/100), rounded UP to the 8-decimal RUB
 * precision the price store accepts. Returns null for negative costs, a
 * margin outside [0, 100), or a result above the sane retail ceiling —
 * never an overflowed or invented price.
 */
export function suggestedPriceScaled(costScaled: bigint, marginBps: bigint): bigint | null {
  if (costScaled < 0n || costScaled > MAX_RETAIL * SCALE) return null
  if (marginBps < 0n || marginBps >= PERCENT) return null
  const numerator = costScaled * PERCENT
  const denominator = PERCENT - marginBps
  const suggested = (numerator + denominator - 1n) / denominator
  return suggested > MAX_RETAIL * SCALE ? null : suggested
}

export function suggestedRubLabel(costScaled: bigint, marginBps: bigint | null): string | null {
  if (marginBps === null) return null
  const suggested = suggestedPriceScaled(costScaled, marginBps)
  return suggested === null ? null : formatRubScaled(suggested)
}

/**
 * Proposed retail in whole kopecks (integer arithmetic only): cost scaled by
 * 10⁸, divided by (1 − margin/100), rounded UP to the kopeck so a markup can
 * never round a sale below cost (3 ₽ at 40% → 5 ₽; 0.10 ₽ at 40% → 0.17 ₽,
 * never 0). Returns null for negative costs, a margin outside [0, 100) or a
 * result above the sane retail ceiling.
 */
export function proposedKopecks(costScaled: bigint, marginBps: bigint): bigint | null {
  if (costScaled < 0n || costScaled > MAX_RETAIL * SCALE) return null
  if (marginBps < 0n || marginBps >= PERCENT) return null
  const numerator = costScaled * PERCENT
  const denominator = (PERCENT - marginBps) * KOPECK
  const kopecks = (numerator + denominator - 1n) / denominator
  return kopecks > MAX_RETAIL * 100n ? null : kopecks
}

/**
 * Two-decimal display of a proposed price. Positive amounts below one kopeck
 * show "<0,01 ₽" — never a fabricated 0 — while the full supplier precision
 * stays untouched in storage and is only revealed by the hover title.
 */
export function formatRubTwoDecimals(scaled: bigint): string {
  if (scaled > 0n && scaled < KOPECK) return '<0,01 ₽'
  const kopecks = (scaled + KOPECK / 2n) / KOPECK
  const whole = kopecks / 100n
  const fraction = String(kopecks % 100n).padStart(2, '0')
  return `${whole}.${fraction} ₽`
}

/** Proposed kopeck price as a two-decimal label, or null when not computable. */
export function suggestedKopeckLabel(costScaled: bigint, marginBps: bigint | null): string | null {
  if (marginBps === null) return null
  const kopecks = proposedKopecks(costScaled, marginBps)
  return kopecks === null ? null : formatRubTwoDecimals(kopecks * KOPECK)
}

/**
 * Full supplier cost as a two-decimal label for the "Покупаем" column. Exact
 * precision is preserved via the caller-provided title; a positive cost that
 * rounds below one kopeck shows "<0,01 ₽" instead of a misleading 0.
 */
export function costTwoDecimalLabel(costScaled: bigint | null): string | null {
  return costScaled === null ? null : formatRubTwoDecimals(costScaled)
}

/**
 * Projected unit economics for one direction: draft contribution over the
 * confirmed provider cost plus the realized gross margin percent of revenue.
 * Effective margin differs from markup; over zero (or negative) revenue the
 * percent stays undefined — never 0.
 */
export function projectionFor(
  costScaled: bigint | null,
  draftScaled: bigint | null,
): { contribution: bigint; marginBps: bigint | null; undefinedMargin: boolean } | null {
  if (costScaled === null || draftScaled === null) return null
  const contribution = draftScaled - costScaled
  if (draftScaled <= 0n) return { contribution, marginBps: null, undefinedMargin: true }
  return { contribution, marginBps: contribution * PERCENT / draftScaled, undefinedMargin: false }
}

export function projectionLabel(projection: ReturnType<typeof projectionFor>): string {
  if (!projection) return '—'
  if (projection.undefinedMargin) {
    return projection.contribution < 0n
      ? `убыток ${formatRubScaled(-projection.contribution)} · маржа не определена`
      : 'нулевая цена · маржа не определена'
  }
  return `${formatRubScaled(projection.contribution)} ₽ · ${formatMarginBps(projection.marginBps)}`
}

/** A per-million token quote only when the provider side is a verified, unconditional, single-unit RUB pair. */
export function isSimplePerMillionPair(row: CatalogBusinessRow, direction: Direction): boolean {
  if (!row.pricingVerified || row.pricingConditional || row.quotedUnits?.length) return false
  const price = direction === 'in' ? row.inputPerMillionRub : row.outputPerMillionRub
  return parseRubScaled(typeof price === 'string' ? providerRubLabel(price) : null) !== null
}

export function simpleProviderCost(row: CatalogBusinessRow, direction: Direction): bigint | null {
  if (!isSimplePerMillionPair(row, direction)) return null
  const price = direction === 'in' ? row.inputPerMillionRub : row.outputPerMillionRub
  return parseRubScaled(providerRubLabel(String(price)))
}

/**
 * Media catalogue estimate for one explicit quoted unit. Only a verified,
 * unconditional quote in the exact unit produces a suggestion; the estimate
 * never binds a sale and never mixes units (a per-second quote never becomes
 * a per-clip price or vice versa). Suggestions are kopeck-rounded for the
 * two-decimal display while the exact 8-decimal cost stays untouched.
 */
export function mediaEstimate(
  row: CatalogBusinessRow,
  unit: string,
  marginBps: bigint | null,
): { costScaled: bigint; suggested: string | null; suggestedExact: string | null } | null {
  // pricingVerified describes token prices, not normalized RUB media quotes.
  // quotedUnits is produced by the backend only from consistent supplier RUB prices.
  if (row.pricingConditional === true) return null
  const quotes = row.quotedUnits?.filter((entry) => entry.unit === unit)
  const quote = quotes?.length === 1 ? quotes[0] : null
  if (!quote) return null
  const costScaled = parseRubScaled(providerRubLabel(quote.amount))
  if (costScaled === null) return null
  return {
    costScaled,
    suggested: suggestedKopeckLabel(costScaled, marginBps),
    suggestedExact: suggestedRubLabel(costScaled, marginBps),
  }
}

/**
 * The page is bounded to this many rows per page (contract: 25–40). Filters
 * or tabs reset to page 1; the page clamps when the filtered set shrinks.
 */
export const PAGE_SIZE = 30

export function pageSlice(rows: CatalogBusinessRow[], page: number): { visible: CatalogBusinessRow[]; pages: number; page: number } {
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE))
  const current = Math.min(Math.max(1, page), pages)
  return { visible: rows.slice((current - 1) * PAGE_SIZE, current * PAGE_SIZE), pages, page: current }
}
