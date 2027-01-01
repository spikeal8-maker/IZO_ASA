import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { loadImageModels, selectTextImageModel, textImageChoices } from './src/phone/core/imageCatalogue.ts'
import { phoneTokenClass } from './src/tokenVisual.ts'

import { runChatImageTool, sendChatMessage } from './src/phone/features/chat/api.ts'
import { cleanAssistantText } from './src/phone/features/chat/format.ts'


test('hides technical image tool envelopes from the conversation', () => {
  const value = cleanAssistantText('{"action":"generate_image","action_input":{"prompt":"кот"}}', [{ name: 'generate_image', status: 'requested' }])
  assert.equal(value, '')
  assert.equal(cleanAssistantText('Короткий ответ.', []), 'Короткий ответ.')
})

test('sends only the current user turn and durable thread id', async () => {
  const previousFetch = globalThis.fetch
  let captured: Record<string, unknown> = {}
  globalThis.fetch = async (_input, init) => {
    captured = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>
    return new Response(JSON.stringify({ reply: 'Ответ', modelId: 'local:izo-chat', chargedTokens: 1, tokenKind: 'daily', tools: [] }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
  try {
    const answer = await sendChatMessage({ threadId: '0123456789abcdef', content: 'Привет', modelId: 'local:izo-chat', images: [], requestId: 'request-1234' })
    assert.equal(answer.reply, 'Ответ')
    assert.equal(captured.threadId, '0123456789abcdef')
    assert.deepEqual(captured.messages, [{ role: 'user', content: 'Привет' }])
  } finally { globalThis.fetch = previousFetch }
})

test('runs requested image tool through the real generation job contract', async () => {
  const previousFetch = globalThis.fetch
  globalThis.fetch = async (input) => {
    const path = String(input)
    if (path === '/api/model-access') return new Response(JSON.stringify({ modes: { text_to_image: { models: [{ id: 'server:local_flux_klein', provider: 'comfyui', modelProfile: 'local_flux_klein' }], presets: { fast: 'server:local_flux_klein' } } } }), { status: 200 })
    if (path === '/api/generate') return new Response(JSON.stringify({ id: 'job-image-1' }), { status: 200 })
    if (path.endsWith('/api/phone/v1/jobs/job-image-1')) return new Response(JSON.stringify({ job: { id: 'job-image-1', modality: 'image', operation: 'text_to_image', status: 'completed', phase: 'terminal', progress: 100, message: '', createdAt: null, startedAt: null, completedAt: null, terminal: true, result: { id: 'image-1', type: 'image', url: '/api/media/result.webp', thumbnailUrl: null, width: 1024, height: 1024, durationSeconds: null, aspectRatio: '1:1' }, billing: { chargedTokens: 1, tokenKind: 'daily', refunded: false } } }), { status: 200 })
    return new Response('{}', { status: 404 })
  }
  try {
    const states: string[] = []
    const result = await runChatImageTool({ name: 'generate_image', status: 'requested', prompt: 'красная кружка', aspectRatio: '1:1' }, (tool) => states.push(String(tool.status)))
    assert.equal(result.resultUrl, '/api/media/result.webp')
    assert.deepEqual(states, ['running', 'done'])
  } finally { globalThis.fetch = previousFetch }
})

test('chat uses read-only shared contracts, without importing submission or payment features', () => {
  for (const path of ['desktopChat/DesktopChatWorkspace.tsx', 'phone/features/chat/PhoneChatWorkspace.tsx',
    'phone/features/chat/api.ts', 'phone/core/imageCatalogue.ts', 'tokenVisual.ts']) {
    const source = readFileSync(new URL('./src/' + path, import.meta.url), 'utf8')
    assert.doesNotMatch(source, /(?:features\/image\/api|core\/billing)\.ts/)
  }
  assert.equal(phoneTokenClass('daily'), 'phone-token phone-token--daily')
  assert.equal(phoneTokenClass('main'), 'phone-token phone-token--main')
})

test('only eligible text models run, revoked and edit-only choices never submit', async () => {
  const previous = globalThis.fetch
  const model = (id: string) => ({ id, modelProfile: 'profile/' + id, provider: 'openrouter', available: true })
  const locked = { ...model('locked'), available: false }
  const eligible = [model('first'), model('fast'), locked]
  const posts: Record<string, unknown>[] = []
  const controller = new AbortController()
  let observed: AbortSignal | undefined
  globalThis.fetch = async (input, init) => {
    if (String(input) === '/api/model-access') {
      observed = init?.signal || undefined
      return Response.json({ modes: {
        text_to_image: { models: eligible, publishedModels: [locked], presets: { fast: 'fast' } },
        edit: { models: [model('edit')] },
      } })
    }
    if (init?.method === 'POST') {
      posts.push(JSON.parse(String(init.body)))
      return Response.json({ detail: 'test stop' }, { status: 400 })
    }
    throw new Error('unexpected request')
  }
  const run = (id?: string) => runChatImageTool({ name: 'generate_image', prompt: 'тест', status: 'requested' }, () => {}, id)
  try {
    const catalogue = await loadImageModels(controller.signal)
    assert.equal(observed, controller.signal)
    assert.deepEqual(textImageChoices(catalogue).models.map(m => m.id), ['first', 'fast'])
    assert.equal(textImageChoices(catalogue).published[0].id, 'locked')
    assert.equal(selectTextImageModel(catalogue).id, 'fast')
    for (const id of ['locked', 'edit', 'removed']) await assert.rejects(run(id), /недоступна/)
    assert.equal(posts.length, 0)
    await assert.rejects(run('first'), /test stop/)
    assert.equal(posts.length, 1)
    assert.equal(posts[0].mode, 'text_to_image')
    assert.equal(posts[0].provider, 'openrouter')
    assert.equal(posts[0].modelProfile, 'profile/first')
    eligible.splice(0, 1)
    await assert.rejects(run('first'), /недоступна/)
    eligible.splice(0)
    await assert.rejects(run(), /Нет доступных моделей/)
    assert.equal(posts.length, 1)
  } finally { globalThis.fetch = previous }
})
