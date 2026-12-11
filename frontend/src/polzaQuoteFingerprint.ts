import type { CatalogBusinessRow } from './polzaCatalogBusiness.ts'
import { simpleProviderCost, suggestedRubLabel } from './polzaAdminQuote.ts'
export function computeRecommendation(row: CatalogBusinessRow & { currency?: string }, basisPoints: bigint) {
  if (row.currency !== 'RUB' || row.group !== 'text' || row.modelType !== 'chat' || row.pricingConditional !== false) return null
  const costIn = simpleProviderCost(row, 'in')
  const costOut = simpleProviderCost(row, 'out')
  if (costIn === null || costOut === null) return null
  const priceIn = suggestedRubLabel(costIn, basisPoints)
  const priceOut = suggestedRubLabel(costOut, basisPoints)
  if (priceIn === null || priceOut === null) return null
  return { modelId:row.upstreamId, basisPoints:Number(basisPoints), supplierIn:costIn.toString(),
    supplierOut:costOut.toString(), priceIn, priceOut }
}
export function stillMatchesRecommendation(
  current: CatalogBusinessRow | undefined, recorded: NonNullable<ReturnType<typeof computeRecommendation>>,
): boolean {
  if (!current) return false
  const check=computeRecommendation(current,BigInt(recorded.basisPoints))
  return check !== null && check.modelId === recorded.modelId && check.supplierIn === recorded.supplierIn &&
    check.supplierOut === recorded.supplierOut
}
export type Recommendation = NonNullable<ReturnType<typeof computeRecommendation>>
