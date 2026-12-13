import type { PhoneChatModel } from './phone/features/chat/api.ts'

// IZO-PROFILE-TEXT-RATES-001: read-only projection of the trusted chat
// catalog into Profile / Models per-million product-token rates. The fetch
// lives in the chat API module and is scoped to the trusted session; the
// rendering component is keyed by the authenticated internal_user_id in
// ProfilePage, so rates never cross accounts. Missing or malformed values
// stay unconfirmed here; retail/aggregate cost and supplier prices are
// never substituted for a per-million rate.

export type TextModelRate = { value: unknown; free: boolean }
export type TextModelRow = {
  id: string
  name: string
  tokenKind: PhoneChatModel['tokenKind']
  input: TextModelRate
  output: TextModelRate
}

// A free model must say so explicitly: tokenKind=free and tokenCost=0.
// Anything else keeps its raw values, which the existing display formatter
// renders as "Цена не подтверждена" when missing or malformed.
function modelRate(value: unknown, model: PhoneChatModel): TextModelRate {
  return { value, free: model.tokenKind === 'free' && model.tokenCost === 0 }
}

// Only titled models the trusted catalog marks available are listed.
export function textModelRateRows(models: PhoneChatModel[]): TextModelRow[] {
  if (!Array.isArray(models)) return []
  return models
    .filter((model) => Boolean(model) && typeof model.name === 'string' && model.name.trim() !== '' && model.available !== false)
    .map((model) => ({
      id: String(model.id ?? ''),
      name: model.name.trim(),
      tokenKind: model.tokenKind,
      input: modelRate(model.inputPerMillionProductTokens, model),
      output: modelRate(model.outputPerMillionProductTokens, model),
    }))
}
