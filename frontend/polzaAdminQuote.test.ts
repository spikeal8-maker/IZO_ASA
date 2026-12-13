import test from 'node:test'
import assert from 'node:assert/strict'
import {
  costTwoDecimalLabel,
  formatRubTwoDecimals,
  isSimplePerMillionPair,
  mediaEstimate,
  pageSlice,
  parseMarginPercent,
  projectionFor,
  projectionLabel,
  proposedKopecks,
  simpleProviderCost,
  suggestedKopeckLabel,
  suggestedPriceScaled,
  suggestedRubLabel,
} from './src/polzaAdminQuote.ts'

import type { CatalogBusinessRow } from './src/polzaCatalogBusiness.ts'

const TOKEN_ROW: CatalogBusinessRow = {
  upstreamId: 'deepseek/v4-chat', name: 'DeepSeek V4', modelType: 'chat', group: 'text',
  inputPerMillionRub: '7.50', outputPerMillionRub: '22.50', pricingVerified: true, quotedUnits: null,
}

const STT_ROW: CatalogBusinessRow = {
  upstreamId: 'ai-sage/gigaam-v3', name: 'GigaAm v3', modelType: 'stt', group: 'audio',
  pricingVerified: true, quotedUnits: [{ unit: 'stt_per_minute', amount: '12.50' }],
}

test('target margin percent parses once, exact, 0 <= margin < 100 only', () => {
  assert.equal(parseMarginPercent('12'), 1200n)
  assert.equal(parseMarginPercent('12.34'), 1234n)
  assert.equal(parseMarginPercent('12,34'), 1234n)
  assert.equal(parseMarginPercent('99.99'), 9999n)
  assert.equal(parseMarginPercent('0'), 0n)
  assert.equal(parseMarginPercent('0.0'), 0n)
  for (const bad of ['', '100', '100.0', '101', '-1', 'abc', '1.234', '1e3', ' 7 . 5 ', '.5']) {
    assert.equal(parseMarginPercent(bad), null, JSON.stringify(bad))
  }
})

test('suggested price is cost / (1 − margin/100) rounded UP to 8 decimals', () => {
  // 7.5 / (1 − 0.3877) = 12.2488976... exact ceiling at scale 8.
  assert.equal(suggestedPriceScaled(750_000_000n, 3877n), 1_224_889_760n)
  assert.equal(suggestedRubLabel(750_000_000n, 3877n), '12.2488976')
  // exact division stays exact: 1 / (1 − 0.5) = 2
  assert.equal(suggestedPriceScaled(100_000_000n, 5000n), 200_000_000n)
  assert.equal(suggestedRubLabel(300_000_000n, 3000n), '4.28571429')
  // ceiling always rounds up: 0.00000001 at 99% -> 0.000001
  assert.equal(suggestedPriceScaled(1n, 9900n), 100n)
  // Break-even keeps cost exact; out-of-range and runaway prices never quote
  assert.equal(suggestedPriceScaled(750_000_000n, 0n), 750_000_000n)
  assert.equal(suggestedPriceScaled(750_000_000n, 10000n), null)
  assert.equal(suggestedPriceScaled(-1n, 3877n), null)
  assert.equal(suggestedPriceScaled(999_999_999n * 100_000_000n, 3877n), null)
  assert.equal(suggestedRubLabel(750_000_000n, null), null)
})

test('proposed kopeck price is integer ceil math: 3 ₽ at 40% is exactly 5 ₽', () => {
  // 3 / 0.6 = 5 exactly.
  assert.equal(proposedKopecks(300_000_000n, 4000n), 500n)
  assert.equal(formatRubTwoDecimals(500n * 1_000_000n), '5.00 ₽')
  // 0.1 / 0.6 = 0.1666... -> ceil to 0.17 ₽, never 0 for a tiny positive cost.
  assert.equal(proposedKopecks(10_000_000n, 4000n), 17n)
  assert.equal(suggestedKopeckLabel(10_000_000n, 4000n), '0.17 ₽')
  // Break-even keeps the cost; a positive amount below one kopeck never displays 0.
  assert.equal(proposedKopecks(750_000_000n, 0n), 750n)
  assert.equal(formatRubTwoDecimals(500_000n), '<0,01 ₽')
  assert.equal(costTwoDecimalLabel(1n), '<0,01 ₽')
  assert.equal(costTwoDecimalLabel(12_345_678n), '0.12 ₽')
  assert.equal(costTwoDecimalLabel(null), null)
  assert.equal(costTwoDecimalLabel(300_000_000n), '3.00 ₽')
  // Out-of-range inputs never produce a price.
  assert.equal(proposedKopecks(-1n, 4000n), null)
  assert.equal(proposedKopecks(300_000_000n, 10000n), null)
  assert.equal(proposedKopecks(999_999_999n * 100_000_000n, 4000n), null)
  assert.equal(suggestedKopeckLabel(300_000_000n, null), null)
})

test('projection keeps contribution and gross margin separate, zero revenue undefined', () => {
  const cost = 750_000_000n // 7.50 provider
  const positive = projectionFor(cost, 1_225_000_000n) // draft 12.25
  assert.equal(positive?.contribution, 475_000_000n) // 4.75
  assert.equal(projectionLabel(positive), '4.75 ₽ · 38.77%')
  const breakEven = projectionFor(cost, cost)
  assert.equal(projectionLabel(breakEven), '0 ₽ · 0.00%')
  const negative = projectionFor(cost, 500_000_000n)
  assert.equal(negative?.contribution, -250_000_000n)
  assert.equal(projectionLabel(negative), '−2.5 ₽ · −50.00%')
  const zero = projectionFor(cost, 0n)
  assert.equal(zero?.undefinedMargin, true)
  assert.equal(projectionLabel(zero), 'убыток 7.5 · маржа не определена')
  assert.equal(projectionLabel(projectionFor(cost, null)), '—')
})

test('only verified unconditional single-unit RUB pairs are per-million comparable', () => {
  assert.equal(isSimplePerMillionPair(TOKEN_ROW, 'in'), true)
  assert.equal(simpleProviderCost(TOKEN_ROW, 'in'), 750_000_000n)
  assert.equal(isSimplePerMillionPair({ ...TOKEN_ROW, pricingConditional: true }, 'in'), false)
  assert.equal(isSimplePerMillionPair({ ...TOKEN_ROW, pricingVerified: false }, 'out'), false)
  assert.equal(isSimplePerMillionPair({ ...TOKEN_ROW, quotedUnits: [{ unit: 'per_request', amount: '9' }] }, 'in'), false)
  assert.equal(simpleProviderCost(STT_ROW, 'in'), null)
  // Python-style scientific notation stays exact.
  assert.equal(simpleProviderCost({ ...TOKEN_ROW, inputPerMillionRub: '1.2E-7' }, 'in'), 12n)
})

test('media estimate only for the exact quoted unit, never conflated or defaulted', () => {
  const estimate = mediaEstimate(STT_ROW, 'stt_per_minute', 2500n)
  assert.equal(estimate?.costScaled, 1_250_000_000n)
  // Kopeck ceiling: 12.5 / 0.75 = 16.666... -> 16.67 ₽, never a rounded-down 16.66.
  assert.equal(estimate?.suggested, '16.67 ₽')
  assert.equal(estimate?.suggestedExact, '16.66666667')
  assert.equal(mediaEstimate(STT_ROW, 'per_request', 2500n), null)
  assert.equal(mediaEstimate(STT_ROW, 'stt_per_minute', null)?.suggested, null)
  assert.equal(mediaEstimate({ ...STT_ROW, pricingVerified: false }, 'stt_per_minute', 2500n)?.suggested, '16.67 ₽')
  const banana = { upstreamId: 'google/gemini-2.5-flash-image', name: 'Nano Banana', pricingVerified: false,
    quotedUnits: [{ unit: 'per_request', amount: '2.90' }], pricingConditional: false }
  assert.equal(mediaEstimate(banana, 'per_request', 4000n)?.suggested, '4.84 ₽')
  assert.equal(mediaEstimate({ ...banana, quotedUnits: null }, 'per_request', 4000n), null)
  assert.equal(mediaEstimate({ ...banana, quotedUnits: [...banana.quotedUnits, ...banana.quotedUnits] }, 'per_request', 4000n), null)
  assert.equal(mediaEstimate({ ...STT_ROW, pricingConditional: true }, 'stt_per_minute', 2500n), null)
})

test('table render is bounded to 30 rows per page with clamping', () => {
  const rows: CatalogBusinessRow[] = Array.from({ length: 65 }, (_, i) => ({ upstreamId: `x/m${i}`, name: `m${i}` }))
  const first = pageSlice(rows, 1)
  assert.equal(first.visible.length, 30)
  assert.equal(first.pages, 3)
  assert.equal(first.page, 1)
  const last = pageSlice(rows, 3)
  assert.equal(last.visible.length, 5)
  // a filter that shrinks the set clamps instead of showing an empty page
  const clamped = pageSlice(rows.slice(0, 35), 3)
  assert.equal(clamped.pages, 2)
  assert.equal(clamped.page, 2)
  assert.equal(pageSlice([], 1).visible.length, 0)
  assert.equal(pageSlice([], 1).pages, 1)
})
