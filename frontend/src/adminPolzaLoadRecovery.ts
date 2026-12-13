// Bounded load-resiliency helpers for the Polza admin route.
// Pure logic only: no network, no provider calls, no billing side effects.
// The exact publishable ids come from the vetted backend-owned catalogue
// (PUBLISHABLE_MEDIA_MODELS); this module never invents or reclassifies ids.
import {
  PUBLISHABLE_MEDIA_MODELS, type CatalogBusinessRow, type CatalogGroup,
} from './polzaCatalogBusiness.ts'

/** One explicit, non-billing retry per operator failure state. */
export const RETRY_PAGE_LABEL = 'Повторить загрузку страницы'
export const RETRY_CATALOG_LABEL = 'Повторить загрузку каталога'
export const RETRY_RETAIL_LABEL = 'Повторить загрузку публикации'

export function boundedPolzaRead<T>(read: (signal: AbortSignal) => Promise<T>, ms = 8_000): Promise<T> {
  const controller = new AbortController()
  let timer: ReturnType<typeof setTimeout>
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => { reject(new Error('POLZA_ADMIN_READ_TIMEOUT')); controller.abort() }, ms)
  })
  return Promise.race([Promise.resolve().then(() => read(controller.signal)), timeout]).finally(() => clearTimeout(timer))
}

const PUBLISHABLE_IDS: ReadonlySet<string> = new Set([
  ...PUBLISHABLE_MEDIA_MODELS.image,
  ...PUBLISHABLE_MEDIA_MODELS.video,
].map((id) => id.slice('polza:'.length)))

function publishableRank(row: CatalogBusinessRow): number {
  return PUBLISHABLE_IDS.has(row.upstreamId) ? 0 : 1
}

/**
 * Exact supported image/video publishing rows first, everything else keeps
 * its input order. Stable and non-mutating; never promotes catalogue-only
 * rows, so no false checkboxes appear for unsupported models.
 */
export function sortPublishableFirst<T extends CatalogBusinessRow>(rows: readonly T[]): T[] {
  return [...rows].sort((a, b) => publishableRank(a) - publishableRank(b))
}

/**
 * Rows of one rendered category with exact supported publishable rows moved
 * before catalogue-only rows. The "all" view keeps the catalogue order.
 */
export function withPublishableFirst(
  rows: readonly CatalogBusinessRow[], group: CatalogGroup | 'all',
): CatalogBusinessRow[] {
  return group === 'all' ? [...rows] : sortPublishableFirst(rows)
}

/**
 * One visible recovery state for a failed operator load: never an infinite
 * silent spinner and never a swallowed GET failure.
 */
export function loadFailureText(retryCount: number): string {
  if (retryCount === 0) return 'Не удалось загрузить данные. Повтори попытку — это не платный запрос.'
  return 'Повторная загрузка не удалась. Проверь соединение с сервером и повтори ещё раз.'
}
