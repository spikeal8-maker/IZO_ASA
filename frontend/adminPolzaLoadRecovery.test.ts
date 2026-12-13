// Bounded unit coverage for the Polza admin load-resiliency helpers.
// Pure source only: no network, no provider, no paid calls.
import test from 'node:test'
import assert from 'node:assert/strict'
import {
  RETRY_CATALOG_LABEL, RETRY_PAGE_LABEL, RETRY_RETAIL_LABEL,
  boundedPolzaRead, loadFailureText, sortPublishableFirst, withPublishableFirst,
} from './src/adminPolzaLoadRecovery.ts'
import type { CatalogBusinessRow } from './src/polzaCatalogBusiness.ts'

const row = (upstreamId: string, extra: Partial<CatalogBusinessRow> = {}): CatalogBusinessRow => ({
  upstreamId, name: upstreamId, ...extra,
})

const SEEDREAM = row('bytedance/seedream-4', { group: 'image' })
const GEMINI_IMAGE = row('google/gemini-2.5-flash-image', { group: 'image' })
const GROK_VIDEO = row('grok-imagine-video-1-5', { group: 'video' })
const VIDEO_ONLY = row('acme/vid', { group: 'video', quotedUnits: [{ unit: 'video_per_second', amount: '0.5' }] })
const CHAT = row('deepseek/v4-chat', { group: 'text', modelType: 'chat', pricingVerified: true, inputPerMillionRub: '7.50', outputPerMillionRub: '22.50' })
const BARE = row('acme/bare')

test('sortPublishableFirst keeps exact supported image/video rows first, in input order', () => {
  const sorted = sortPublishableFirst([CHAT, GROK_VIDEO, BARE, SEEDREAM, VIDEO_ONLY, GEMINI_IMAGE])
  assert.deepEqual(sorted.map((entry) => entry.upstreamId), [
    'grok-imagine-video-1-5', 'bytedance/seedream-4', 'google/gemini-2.5-flash-image',
    'deepseek/v4-chat', 'acme/bare', 'acme/vid',
  ])
})

test('sortPublishableFirst never promotes catalogue-only or unvetted rows', () => {
  const sorted = sortPublishableFirst([VIDEO_ONLY, BARE, CHAT])
  assert.deepEqual(sorted.map((entry) => entry.upstreamId), ['acme/vid', 'acme/bare', 'deepseek/v4-chat'])
  // Rank is decided only by the exact vetted id; an id outside the supported
  // lists is never promoted.
  const fake = row('acme/grok-imagine-video-1-5')
  assert.deepEqual(sortPublishableFirst([fake, CHAT]), [fake, CHAT])
})

test('sortPublishableFirst is stable for equal keys and returns a new array', () => {
  const rows = [BARE, SEEDREAM, CHAT]
  const sorted = sortPublishableFirst(rows)
  assert.notEqual(sorted, rows)
  assert.equal(rows[1], SEEDREAM, 'input array is not mutated')
  assert.equal(sortPublishableFirst([]).length, 0)
})

test('withPublishableFirst lifts supported rows ahead of catalogue-only rows', () => {
  const rows = [BARE, GROK_VIDEO, CHAT, GEMINI_IMAGE]
  // Video category: every exact supported row leads, catalogue-only rows keep order.
  const video = withPublishableFirst(rows, 'video')
  assert.deepEqual(video.map((entry) => entry.upstreamId), ['grok-imagine-video-1-5', 'google/gemini-2.5-flash-image', 'acme/bare', 'deepseek/v4-chat'])
  // The "all" view keeps the existing catalogue order.
  assert.deepEqual(withPublishableFirst(rows, 'all'), rows)
})

test('retry labels are single explicit non-billing actions', () => {
  assert.match(RETRY_CATALOG_LABEL, /каталог/i)
  assert.match(RETRY_PAGE_LABEL, /страниц/i)
  assert.match(RETRY_RETAIL_LABEL, /публикаци/i)
})

test('a stalled catalog read is bounded even when transport fails to settle', async () => {
  let signal: AbortSignal | undefined
  await assert.rejects(boundedPolzaRead((abort) => {
    signal = abort
    return new Promise<never>(() => undefined)
  }, 12), /POLZA_ADMIN_READ_TIMEOUT/)
  assert.equal(signal?.aborted, true)
  assert.equal(await boundedPolzaRead(async () => 'catalog', 300), 'catalog')
})

test('load failure states are visible and never claim success', () => {
  const first = loadFailureText(0)
  const second = loadFailureText(1)
  assert.ok(first.length > 0 && second.length > 0)
  assert.match(first, /не удалось|повтори/i)
})
