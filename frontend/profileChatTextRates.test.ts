// IZO-PROFILE-TEXT-RATES-001 regression: the Profile / Models text-rate
// projection and its formatter contract. Unknown versus zero must stay
// distinct; explicit free needs tokenKind=free AND tokenCost=0; supplier
// prices never feed the display.
import assert from 'node:assert/strict'
import test from 'node:test'

import { textModelRateRows } from './src/profileChatRates.ts'
import { profileModelRate } from './src/tokenVisual.ts'
import type { PhoneChatModel } from './src/phone/features/chat/api.ts'

const model = (overrides: Partial<PhoneChatModel>): PhoneChatModel => ({
  id: 'provider/model', name: 'QA Text', provider: 'api', tokenCost: 0.2, tokenKind: 'main',
  description: 'QA', contextChars: 60000, available: true, ...overrides,
})

test('lists only titled, available models', () => {
  const rows = textModelRateRows([
    model({ id: 'a/one', name: 'One', inputPerMillionProductTokens: 1.25, outputPerMillionProductTokens: 2.5 }),
    model({ id: 'local:izo-chat', name: 'Local', available: undefined, tokenKind: 'free', tokenCost: 0 }),
    model({ id: 'b/two', name: '   ', inputPerMillionProductTokens: 9 }),
    model({ id: 'c/three', available: false, inputPerMillionProductTokens: 9 }),
    { id: 'd/four', provider: 'api' } as PhoneChatModel,
  ])
  assert.deepEqual(rows.map((row) => row.id), ['a/one', 'local:izo-chat'])
  assert.equal(rows[0].name, 'One')
  assert.equal(rows[1].input.free, true)
  assert.deepEqual(textModelRateRows([]), [])
  assert.deepEqual(textModelRateRows(undefined as never), [])
})

test('unknown rates never become zero and are not replaced by other prices', () => {
  const [row] = textModelRateRows([model({
    id: 'x/unknown',
    // Only supplier and aggregate numbers exist; per-million product rates are missing.
    inputPerMillionUsd: 0.12, outputPerMillionUsd: 0.34, retailPerMillionProductTokens: 6.63,
  })])
  assert.equal(row.input.value, undefined)
  assert.equal(row.output.value, undefined)
  assert.equal(profileModelRate(row.input.value), 'Цена не подтверждена')
  assert.equal(profileModelRate(row.output.value), 'Цена не подтверждена')

  const [malformed] = textModelRateRows([model({ id: 'x/malformed', inputPerMillionProductTokens: '7' as never, outputPerMillionProductTokens: -1 })])
  assert.equal(profileModelRate(malformed.input.value), 'Цена не подтверждена')
  assert.equal(profileModelRate(malformed.output.value), 'Цена не подтверждена')
})

test('zero stays a real zero and differs from unknown', () => {
  const [row] = textModelRateRows([model({ id: 'x/zero', inputPerMillionProductTokens: 0, outputPerMillionProductTokens: 0 })])
  assert.equal(profileModelRate(row.input.value), '0 ток.')
  assert.notEqual(profileModelRate(row.input.value), profileModelRate(undefined))
})

test('explicit free requires tokenKind=free and tokenCost=0', () => {
  const explicit = model({ id: 'f/explicit', tokenKind: 'free', tokenCost: 0 })
  const wrongKind = model({ id: 'f/wrong-kind', tokenKind: 'main', tokenCost: 0 })
  const wrongCost = model({ id: 'f/wrong-cost', tokenKind: 'free', tokenCost: 0.1 })
  const [explicitRow, kindRow, costRow] = textModelRateRows([explicit, wrongKind, wrongCost])
  assert.equal(explicitRow.input.free, true)
  assert.equal(kindRow.input.free, false)
  assert.equal(costRow.input.free, false)
  assert.equal(costRow.output.free, false)
})

test('display keeps at most one decimal through the existing formatter', () => {
  const [row] = textModelRateRows([model({ id: 'p/round', inputPerMillionProductTokens: 7.26, outputPerMillionProductTokens: 112.5 })])
  assert.equal(profileModelRate(row.input.value), '7,3 ток.')
  assert.equal(profileModelRate(row.output.value), '112,5 ток.')
})
