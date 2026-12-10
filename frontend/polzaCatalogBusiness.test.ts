// IZO-POLZA-CATALOG-BUSINESS-UI-002: exact fixed-point economics and
// honest labeling for the Polza catalog business grid. Pure math tests; no
// network, no DOM, no provider calls.
import test from 'node:test'
import assert from 'node:assert/strict'
import {
  directionEconomics, filterRows, formatMarginBps, formatRubScaled, groupRows,
  makerLabel, parseRubScaled, quotedUnitsLabel, type CatalogBusinessRow,
} from './src/polzaCatalogBusiness.ts'

const TOKEN_ROW: CatalogBusinessRow = {
  upstreamId: 'deepseek/v4-chat', name: 'DeepSeek V4', supplier: 'deepseek', ownedBy: 'DeepSeek',
  modelType: 'chat', group: 'text', catalogDate: '2026-02-22',
  inputPerMillionRub: '7.50', outputPerMillionRub: '22.50', pricingVerified: true, quotedUnits: null,
}

test('parseRubScaled keeps exact 8-decimal precision and rejects garbage', () => {
  assert.equal(parseRubScaled('366.29460000'), 36629460000n)
  assert.equal(parseRubScaled('7.50'), 750000000n)
  assert.equal(parseRubScaled('0'), 0n)
  assert.equal(parseRubScaled('0.00000001'), 1n)
  for (const bad of [null, undefined, '', 'abc', '-1', '1.2.3', '1e5', ' 7 . 5 ', '07.5', NaN]) {
    assert.equal(parseRubScaled(bad as string | null), null, String(bad))
  }
})

test('formatRubScaled round-trips without rounding drift', () => {
  assert.equal(formatRubScaled(parseRubScaled('366.29460000')!), '366.2946')
  assert.equal(formatRubScaled(parseRubScaled('7.50')!), '7.5')
  assert.equal(formatRubScaled(0n), '0')
  assert.equal(formatRubScaled(-750000000n), '−7.5')
})

test('contribution is exact draft minus provider per 1M in each direction', () => {
  const input = directionEconomics(TOKEN_ROW, '12.25', 'in')
  assert.equal(input.comparable, true)
  assert.equal(input.contributionScaled, 475000000n) // 12.25 - 7.50
  assert.equal(input.basis, 'estimate')
  // Exact negative at 1e-8 RUB: 22.49999999 - 22.50 = -0.00000001.
  assert.equal(directionEconomics(TOKEN_ROW, '22.49999999', 'out').contributionScaled, -1n)
  // Explicit zero stays zero, not unavailable; negative stays negative.
  assert.equal(directionEconomics(TOKEN_ROW, '7.50', 'in').contributionScaled, 0n)
  assert.equal(formatMarginBps(directionEconomics(TOKEN_ROW, '7.50', 'in').marginBps), '0.00%')
  const negative = directionEconomics(TOKEN_ROW, '5.00', 'in')
  assert.equal(negative.contributionScaled, -250000000n) // 5.00 - 7.50
  assert.equal(formatMarginBps(negative.marginBps), '−50.00%')
})

test('margin percent exists only over positive revenue with equal units', () => {
  // Revenue 12.25, contribution 4.75 => 38.7755...% => 38.77% (truncated).
  const positive = directionEconomics(TOKEN_ROW, '12.25', 'in')
  assert.equal(positive.marginBps, 3877n)
  assert.equal(formatMarginBps(positive.marginBps), '38.77%')
  // Zero revenue: contribution still shown, margin unavailable.
  const zeroRevenue = directionEconomics(TOKEN_ROW, '0', 'in')
  assert.equal(zeroRevenue.contributionScaled, -750000000n)
  assert.equal(zeroRevenue.marginBps, null)
  assert.equal(formatMarginBps(null), '—')
  // Revenue 3, contribution 1 => 33.333...% => 33.33%, never rounded up.
  const truncated = directionEconomics({ ...TOKEN_ROW, inputPerMillionRub: '2' }, '3', 'in')
  assert.equal(truncated.marginBps, 3333n)
  assert.equal(formatMarginBps(truncated.marginBps), '33.33%')
})

test('unknown draft price stays unavailable, never zero', () => {
  for (const draft of [null, undefined, '', 'abc']) {
    const result = directionEconomics(TOKEN_ROW, draft, 'in')
    assert.equal(result.contributionScaled, null, String(draft))
    assert.equal(result.marginBps, null)
    assert.equal(result.basis, 'unavailable')
  }
  // An unverified or missing provider price is not comparable either.
  const bare: CatalogBusinessRow = { upstreamId: 'a/bare', name: 'Bare', pricingVerified: false }
  const result = directionEconomics(bare, '10', 'in')
  assert.equal(result.comparable, false)
  assert.equal(result.contributionScaled, null)
  assert.equal(quotedUnitsLabel(bare), '—')
})

test('a distinct provider unit is never converted into a token price', () => {
  const sttRow: CatalogBusinessRow = {
    upstreamId: 'ai-sage/gigaam-v3', name: 'GigaAm v3', supplier: 'ai-sage', ownedBy: 'AI-Sage',
    modelType: 'stt', group: 'audio', catalogDate: null,
    inputPerMillionRub: null, outputPerMillionRub: null, pricingVerified: false,
    quotedUnits: [{ unit: 'stt_per_minute', amount: '12.50' }],
  }
  const result = directionEconomics(sttRow, '12.50', 'in')
  assert.equal(result.comparable, false)
  assert.equal(result.contributionScaled, null)
  assert.equal(result.marginBps, null)
  assert.match(result.reason ?? '', /не сравнимо/)
  assert.equal(quotedUnitsLabel(sttRow), '₽ за минуту распознавания: 12.50')
})

test('cost 6 retail 10 yields contribution 4 and margin 40%', () => {
  const row: CatalogBusinessRow = {
    upstreamId: 'example/text', name: 'Example', inputPerMillionRub: '6', outputPerMillionRub: '6', pricingVerified: true,
  }
  const economics = directionEconomics(row, '10', 'in')
  assert.equal(economics.contributionScaled, 400000000n)
  assert.equal(formatRubScaled(economics.contributionScaled), '4')
  assert.equal(economics.marginBps, 4000n)
  assert.equal(formatMarginBps(economics.marginBps), '40.00%')
})

test('conditional pricing does not imply universal contribution or margin', () => {
  const row: CatalogBusinessRow = {
    upstreamId: 'example/conditional', name: 'Example Conditional',
    inputPerMillionRub: '5', outputPerMillionRub: '5', pricingVerified: true, pricingConditional: true,
  }
  const economics = directionEconomics(row, '12.25', 'in')
  assert.equal(economics.contributionScaled, null)
  assert.equal(economics.marginBps, null)
  assert.equal(formatMarginBps(economics.marginBps), '—')
})

test('zero or non-positive revenue never yields a margin percentage', () => {
  const row: CatalogBusinessRow = {
    upstreamId: 'example/zero', name: 'Zero', inputPerMillionRub: '7.50', outputPerMillionRub: '7.50', pricingVerified: true,
  }
  const zero = directionEconomics(row, '0', 'in')
  assert.equal(zero.contributionScaled, -750000000n)
  assert.equal(zero.marginBps, null)
  assert.equal(formatMarginBps(zero.marginBps), '—')
  const negative = directionEconomics(row, '-1', 'in')
  assert.equal(negative.marginBps, null)
})

test('grouping, search and honest labels stay stable', () => {
  const rows: CatalogBusinessRow[] = [
    { upstreamId: 'x/img', name: 'Img', group: 'image' },
    { upstreamId: 'x/chat', name: 'Chat', group: 'text' },
    { upstreamId: 'x/odd', name: 'Odd', group: 'some-new-group' },
    { upstreamId: 'x/stt', name: 'Stt', group: 'audio' },
    { upstreamId: 'x/none' },
    { upstreamId: 'x/3d', name: '3D', group: '3d' },
    { upstreamId: 'x/music', name: 'Music', group: 'music' },
  ]
  const grouped = groupRows(rows)
  assert.deepEqual(grouped.map((entry) => entry.group), ['text', 'image', 'audio', '3d', 'music', 'other'])
  // Unknown and missing groups both land in other, nothing is dropped.
  assert.equal(grouped.find((entry) => entry.group === 'other')!.rows.length, 2)
  // Search filters by name or id without duplicating rows; empty keeps all.
  assert.equal(filterRows(rows, 'img').length, 1)
  assert.equal(filterRows(rows, 'chat').length, 1)
  assert.equal(filterRows(rows, 'x/none').length, 1)
  assert.equal(filterRows(rows, '').length, 7)
  assert.equal(filterRows(rows, '   ').length, 7)
  // Manufacturer uses verified owned_by, else a clearly labeled supplier fallback.
  assert.equal(makerLabel(TOKEN_ROW), 'DeepSeek')
  assert.equal(makerLabel({ upstreamId: 'acme/x', name: 'X', supplier: 'acme' }), 'поставщик: acme')
  assert.equal(makerLabel({ upstreamId: 'x', name: 'X' }), '—')
})
