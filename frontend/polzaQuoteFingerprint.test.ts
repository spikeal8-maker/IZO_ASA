import test from 'node:test'
import assert from 'node:assert/strict'
import { computeRecommendation, stillMatchesRecommendation } from './src/polzaQuoteFingerprint.ts'
const row = { group:'text', currency:'RUB', modelType:'chat', upstreamId:'example/chat', inputPerMillionRub:'7.50', outputPerMillionRub:'22.50', pricingVerified:true, pricingConditional:false }
test('formatting-only changes do not force reapproval, vendor cost or eligibility changes do', () => {
  const valid=computeRecommendation(row,3877n)
  assert.equal(valid.priceIn,'12.2488976')
  assert.equal(valid.priceOut,'36.7466928')
  assert.equal(stillMatchesRecommendation({...row,inputPerMillionRub:'7.5'},valid),true)
  for(const patch of [{inputPerMillionRub:'7.6'},{outputPerMillionRub:'22.51'},
    {pricingConditional:true},{pricingConditional:undefined},{pricingVerified:false},{upstreamId:'example/other'},{group:'video'}]) {
    assert.equal(stillMatchesRecommendation({...row,...patch},valid),false)
  }
  assert.equal(stillMatchesRecommendation(undefined,valid),false)
})
test('unverified zero and invalid target do not produce a candidate; explicit free input does', () => {
  assert.equal(computeRecommendation({...row,inputPerMillionRub:'0',pricingVerified:false},3000n),null)
  assert.equal(computeRecommendation({...row,inputPerMillionRub:'0'},3000n).priceIn,'0')
  assert.equal(computeRecommendation(row,10000n),null)
})
