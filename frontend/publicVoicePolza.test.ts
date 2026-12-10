import test from 'node:test'
import assert from 'node:assert/strict'
import { preparePolzaVoice } from './src/publicVoicePolza.ts'

const blob = new Blob(['synthetic audio'], { type: 'audio/webm' })
const consent = 'pvc_' + 'a'.repeat(32)
const challenge = () => Response.json({ consentId: consent })
const opts = { blob, model: 'ai-sage/gigaam-v3', durationMs: 2000, language: 'ru' as const }

test('cancel sends nothing', async () => {
  let calls = 0
  const attempt = preparePolzaVoice({ ...opts, fetcher: async () => { calls++; return challenge() } })
  attempt.cancel()
  assert.deepEqual(await attempt.confirm(), { status: 'canceled' })
  assert.equal(calls, 0)
})

test('confirmation is one header-only post, draft and actual cost unchanged', async () => {
  const calls: string[] = []
  const text = 'word '.repeat(450) + 'sentinel tail'
  const attempt = preparePolzaVoice({ ...opts, fetcher: async (target, init) => {
    const url = String(target)
    calls.push(url)
    assert.equal(await (init?.body as FormData).get('file')!.text(), 'synthetic audio')
    assert.equal(url.includes(consent), false)
    const header = new Headers(init?.headers).get('X-IZO-Voice-Consent')
    assert.equal(header, calls.length === 1 ? null : consent)
    return calls.length === 1 ? challenge() : Response.json({ status: 'transcript', text, costRub: '0.0123' })
  } })
  const results = await Promise.all([attempt.confirm(), attempt.confirm()])
  assert.deepEqual(results, [{ status: 'transcript', text, costRub: '0.0123' }, { status: 'canceled' }])
  assert.equal(calls.length, 2)
  assert.match(calls[0], /\/challenge\?/)
  assert.match(calls[1], /\/polza\?/)
})

for (const dropped of [true, false]) test('ambiguous outcome is unknown and never retried: ' + dropped, async () => {
  let calls = 0
  const attempt = preparePolzaVoice({ ...opts, fetcher: async () => {
    if (++calls === 1) return challenge()
    if (dropped) throw new TypeError('response lost')
    return Response.json({ status: 'unknown', text: null, costRub: null })
  } })
  assert.deepEqual(await attempt.confirm(), { status: 'unknown' })
  assert.deepEqual(await attempt.confirm(), { status: 'canceled' })
  assert.equal(calls, 2)
})

test('missing price is not zero', async () => {
  let calls = 0
  const attempt = preparePolzaVoice({ ...opts, fetcher: async () => ++calls === 1 ? challenge()
    : Response.json({ status: 'transcript', text: 'ready', costRub: null }) })
  assert.deepEqual(await attempt.confirm(), { status: 'transcript', text: 'ready', costRub: null })
})