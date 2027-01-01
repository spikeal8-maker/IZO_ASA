import type { ModelOption } from './profileSupport'

export type TokenVisualKind = 'daily' | 'main'

export function imageTokenVisualKind(model: Pick<ModelOption, 'id' | 'provider'>): TokenVisualKind {
  return model.provider === 'comfyui' || model.id.startsWith('server:') ? 'daily' : 'main'
}

export function videoTokenVisualKind(model: { id?: string | null; provider?: string | null } | null | undefined): TokenVisualKind {
  return model?.provider === 'local_ltx' || String(model?.id || '').startsWith('local/ltx-') ? 'daily' : 'main'
}

export function phoneTokenClass(kind: TokenVisualKind): string {
  return kind === 'daily' ? 'phone-token phone-token--daily' : 'phone-token phone-token--main'
}

export function tokenVisualClass(kind: TokenVisualKind): string {
  return `token-cost token-cost--${kind}`
}

export function tokenVisualLabel(kind: TokenVisualKind): string {
  return kind === 'daily' ? 'Дневные токены' : 'Основные токены'
}

const profileRate = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 })
export function profileModelRate(value: unknown, from = false): string {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0) return 'Цена не подтверждена'
  if (value > 0 && value < 0.05) return '<0,1 ток.'
  return (from && value > 0 ? 'от ' : '') + profileRate.format(value) + ' ток.'
}
