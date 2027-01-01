import type { TokenVisualKind } from '../../tokenVisual.ts'
export { phoneTokenClass } from '../../tokenVisual.ts'
export type PhoneTokenKind = TokenVisualKind

export type PhoneBillingQuote = {
  tokens: number
  tokenKind: PhoneTokenKind
  label: string
}

export function phoneBillingLabel(quote: PhoneBillingQuote): string {
  const amount = Math.max(0, Math.ceil(Number(quote.tokens) || 0))
  return `${amount} ${amount === 1 ? 'ток.' : 'ток.'} · ${quote.tokenKind === 'daily' ? 'дневные' : 'основные'}`
}
