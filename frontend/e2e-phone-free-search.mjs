import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const origin = process.env.IZO_E2E_BASE_URL || 'http://127.0.0.1:4189'
const now = '2026-12-11T00:00:00Z'
const local = { id: 'llama:fixture', name: 'Локальная Qwen', provider: 'local', available: true, tokenCost: 0, tokenKind: 'free', description: 'Фикстура', contextChars: 60000 }
const api = { ...local, id: 'polza:fixture', name: 'Платная модель (фикстура)', provider: 'api', tokenKind: 'main' }
const result = { name: 'web_search', ok: true, sources: [
  { title: 'Проверяемый источник', url: 'https://example.test/article' },
  { title: 'Недопустимый адрес', url: 'javascript:alert(1)' },
] }
const browser = await chromium.launch({ headless: true })
try {
  for (const viewport of [{ width: 390, height: 844 }, { width: 430, height: 932 }]) {
    const context = await browser.newContext({ viewport, isMobile: true, hasTouch: true, serviceWorkers: 'block' })
    await context.route('**/*', route => new URL(route.request().url()).origin === new URL(origin).origin ? route.fallback() : route.abort())
    const page = await context.newPage()
    const failures = []
    page.on('pageerror', e => failures.push(e.message))
    const json = (route, value, status=200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(value) })
    let thread = { id: '0123456789abcdef', title: 'Проверка поиска', chatModelId: local.id, imageModelId: null, videoModelId: null, contextChars: 60000, createdAt: now, updatedAt: now }
    let history = []
    let streaming = 0
    let generic = 0
    const base = { provider: 'llama', model: local.id, chargedTokens: 0, tokenKind: 'free', createdAt: now, status: 'done' }
    await page.route('**/api/phone/v1/platform', route => json(route, {
      ok: true, apiVersion: 'v1', defaultRoute: '/phone/chat', shell: { nativeReact: true, resumeJobs: true, offlineDrafts: true, notificationHost: true },
      contracts: { capabilities: 'v1', jobs: 'v1', media: 'v1', billing: 'v1' },
      workspaces: [{ id: 'chat', label: 'Чат', shortLabel: 'Чат', route: '/phone/chat', enabled: true, stage: 'ready', navigation: 'primary', operations: [] }],
    }))
    await page.route('**/api/me-v2', route => json(route, { profile: { display_name: 'Тест' }, account: { token_balance: 0, daily_tokens_limit: 0, daily_tokens_remaining: 0 } }))
    await page.route('**/api/phone/v1/jobs?active=true', route => json(route, { ok: true, items: [] }))
    await page.route('**/api/tools/transcribe/polza/options', route => json(route, { enabled: false }))
    await page.route('**/api/phone/chat/models', route => json(route, { defaultModel: local.id, models: [local, api] }))
    await page.route('**/api/phone/chat/threads', route => json(route, { threads: [thread] }))
    await page.route('**/api/phone/chat/threads/*/messages', route => json(route, { thread, messages: history }))
    await page.route('**/api/phone/chat/threads/0123456789abcdef', route => {
      assert.equal(route.request().method(), 'PATCH')
      thread = { ...thread, ...route.request().postDataJSON() }
      return json(route, { thread })
    })
    await page.route('**/api/phone/chat', route => {
      generic += 1
      const request = route.request().postDataJSON()
      assert.equal(request.toolChoice, 'auto')
      assert.equal(request.modelId, api.id)
      return json(route, { reply: 'Обычный ответ', chargedTokens: 0, modelId: api.id, tools: [], messageId: 'other-1' })
    })
    await page.route('**/api/phone/chat/stream', route => {
      streaming += 1
      const request = route.request().postDataJSON()
      assert.equal(request.toolChoice, 'web_search')
      assert.equal(request.modelId, local.id)
      assert.equal(request.threadId, thread.id)
      assert.ok(request.requestId)
      if (streaming === 2) return json(route, { detail: 'Поиск недоступен. Повторите позже.' }, 503)
      assert.equal(request.messages[0].content, 'Найди свежий ответ')
      const reply = 'Ответ с бесплатным поиском'
      history = [
        { ...base, id: 'user-1', role: 'user', content: request.messages[0].content, tools: [] },
        { ...base, id: 'reply-1', role: 'assistant', content: reply, tools: [result] },
      ]
      const done = { reply, modelId: local.id, chargedTokens: 0, tokenKind: 'free', tools: [result], messageId: 'reply-1' }
      return route.fulfill({ contentType: 'text/event-stream; charset=utf-8', body: 'event: done\ndata: ' + JSON.stringify(done) + '\n\n' })
    })
    await page.goto(origin + '/phone/chat', { waitUntil: 'domcontentloaded' })
    const find = page.getByRole('button', { name: 'Найти в интернете' })
    const editor = page.getByPlaceholder('Сообщение…')
    const send = page.getByRole('button', { name: 'Отправить', exact: true })
    await find.waitFor()
    await find.click()
    assert.equal(await find.getAttribute('aria-pressed'), 'true')
    await editor.fill('Найди свежий ответ')
    await send.click()
    await page.getByText('Ответ с бесплатным поиском').waitFor()
    const source = page.getByRole('link', { name: 'Проверяемый источник' })
    assert.equal(await source.getAttribute('href'), 'https://example.test/article')
    assert.match(await source.getAttribute('rel'), /noopener/)
    assert.equal(await page.getByText('Недопустимый адрес').count(), 0)
    await page.reload({ waitUntil: 'domcontentloaded' })
    await source.waitFor()
    assert.equal(await find.getAttribute('aria-pressed'), 'false')
    await find.click()
    await editor.fill('Отказ поиска не должен переключить провайдера')
    await send.click()
    await page.getByRole('status').filter({ hasText: 'Поиск недоступен' }).waitFor()
    assert.equal(generic, 0)
    assert.equal(streaming, 2)
    await page.locator('.phone-chat-model').click()
    await page.getByRole('button', { name: /Платная модель/ }).click()
    await find.waitFor({ state: 'hidden' })
    await editor.fill('Обычный чат остаётся прежним')
    await send.click()
    await page.getByText('Обычный ответ').waitFor()
    assert.equal(generic, 1)
    assert.equal(streaming, 2)
    assert.deepEqual(failures, [])
    await context.close()
  }
  console.log('PHONE_FREE_SEARCH_UI_OK sources after reload; unsafe URLs hidden; no paid fallback')
} finally { await browser.close() }
