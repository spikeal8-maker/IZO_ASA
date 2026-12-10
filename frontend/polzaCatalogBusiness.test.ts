import test from 'node:test'
import assert from 'node:assert/strict'
import {
  directionEconomics, filterRows, formatMarginBps, formatRubScaled, groupRows,
  makerLabel, parseRubScaled, providerRubLabel, quotedUnitsLabel, type CatalogBusinessRow,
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
  for (const [wire, display, cost] of [['0E-8', '0', 0n], ['1E-8', '0.00000001', 1n], ['1.2E-7', '0.00000012', 12n]] as const) {
    assert.equal(providerRubLabel(wire), display)
    assert.equal(directionEconomics({ ...TOKEN_ROW, inputPerMillionRub: wire }, '0.00000100', 'in').contributionScaled, 100n - cost)
  }
  assert.equal(parseRubScaled(providerRubLabel('1.2E-8')), null)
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
  assert.equal(directionEconomics(TOKEN_ROW, '22.49999999', 'out').contributionScaled, -1n)
  assert.equal(directionEconomics(TOKEN_ROW, '7.50', 'in').contributionScaled, 0n)
  assert.equal(formatMarginBps(directionEconomics(TOKEN_ROW, '7.50', 'in').marginBps), '0.00%')
  const negative = directionEconomics(TOKEN_ROW, '5.00', 'in')
  assert.equal(negative.contributionScaled, -250000000n) // 5.00 - 7.50
  assert.equal(formatMarginBps(negative.marginBps), '−50.00%')
})

test('margin percent exists only over positive revenue with equal units', () => {
  const positive = directionEconomics(TOKEN_ROW, '12.25', 'in')
  assert.equal(positive.marginBps, 3877n)
  assert.equal(formatMarginBps(positive.marginBps), '38.77%')
  const zeroRevenue = directionEconomics(TOKEN_ROW, '0', 'in')
  assert.equal(zeroRevenue.contributionScaled, -750000000n)
  assert.equal(zeroRevenue.marginBps, null)
  assert.equal(formatMarginBps(null), '—')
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
  const mixed = { ...TOKEN_ROW, quotedUnits: [{ unit: 'per_request', amount: '9' }] }
  assert.equal(directionEconomics(mixed, '12.50', 'in').contributionScaled, null)
  assert.equal(directionEconomics(mixed, '12.50', 'out').marginBps, null)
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
  assert.equal(grouped.find((entry) => entry.group === 'other')!.rows.length, 2)
  assert.equal(filterRows(rows, 'img').length, 1)
  assert.equal(filterRows(rows, 'chat').length, 1)
  assert.equal(filterRows(rows, 'x/none').length, 1)
  assert.equal(filterRows(rows, '').length, 7)
  assert.equal(filterRows(rows, '   ').length, 7)
  assert.equal(makerLabel(TOKEN_ROW), 'DeepSeek')
  assert.equal(makerLabel({ upstreamId: 'acme/x', name: 'X', supplier: 'acme' }), 'поставщик: acme')
  assert.equal(makerLabel({ upstreamId: 'x', name: 'X' }), '—')
})
