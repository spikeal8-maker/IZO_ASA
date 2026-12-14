// Browser acceptance for IZO-NEW-CHAT-FRESH-DEFAULT-001: isolated desktop and
// phone chat workspaces against a fully mocked catalog. The admin default
// changes while the workspace stays open; a deliberate New chat must POST the
// fresh Qwen id from one fresh catalog read, never the default cached at
// workspace load. The open conversation keeps its explicit model (New chat
// sends no PATCH and no message, history reopening does not reselect), an
// ordinary send adds no catalog GET, and an absent default stops with a
// visible message instead of creating. No real backend, no provider calls.
import { spawn, spawnSync } from 'node:child_process'
import { setTimeout as delay } from 'node:timers/promises'
import process from 'node:process'
import { join } from 'node:path'

import { chromium } from 'playwright'

const webPort = Number(process.env.E2E_FRESH_DEFAULT_WEB_PORT || 5197)
const webOrigin = `http://127.0.0.1:${webPort}`
const frontendDir = import.meta.dirname

const OLD_DEFAULT = 'local:izo-chat'
const OLD_DEFAULT_NAME = 'ИЗО Чат'
const FRESH_QWEN = 'llama:qwen4:35b-a3b-xl'
const FRESH_QWEN_NAME = 'Qwen 35B XL'
const STOP_MESSAGE = 'Модель по умолчанию недоступна'
const NEW_THREAD_TITLE = 'Свежий чат'
const OLD_MESSAGE_TEXT = 'Проверочное сообщение открытого чата'
const REPLY_TEXT = 'Ответ проверочного чата.'
const OLD_THREAD = { id: 'thread-old', title: 'Открытый чат', chatModelId: OLD_DEFAULT, imageModelId: null, videoModelId: null, contextChars: 60000, createdAt: '2026-12-10T00:00:00Z', updatedAt: '2026-12-10T00:00:00Z' }
const LATE_THREAD = { ...OLD_THREAD, id: 'thread-late', title: 'Другой диалог' }
const OLD_MESSAGE = { id: 'msg-old', role: 'user', content: OLD_MESSAGE_TEXT, provider: 'local', model: OLD_DEFAULT, tools: [], chargedTokens: 0, tokenKind: 'free', createdAt: '2026-12-10T00:00:00Z', status: 'done' }
const platform = {
  ok: true,
  apiVersion: 'v1',
  defaultRoute: '/phone/image',
  shell: { nativeReact: true, resumeJobs: true, offlineDrafts: true, notificationHost: true },
  contracts: { capabilities: 'v1', jobs: 'v1', media: 'v1', billing: 'v1' },
  workspaces: [
    { id: 'image', label: 'Картинка', shortLabel: 'Фото', route: '/phone/image', enabled: true, stage: 'ready', navigation: 'primary', operations: [] },
    { id: 'video', label: 'Видео', shortLabel: 'Видео', route: '/phone/video', enabled: true, stage: 'ready', navigation: 'primary', operations: [] },
    { id: 'chat', label: 'Чат', shortLabel: 'Чат', route: '/phone/chat', enabled: true, stage: 'ready', navigation: 'primary', operations: [] },
    { id: 'audio', label: 'Звук', shortLabel: 'Звук', route: '/phone/audio', enabled: true, stage: 'partial', navigation: 'primary', operations: [] },
    { id: '3d', label: '3D-модель', shortLabel: '3D', route: '/phone/3d', enabled: false, stage: 'planned', navigation: 'menu', operations: [] },
  ],
}

const json = (body, status = 200) => ({ status, contentType: 'application/json', body: JSON.stringify(body) })

function assert(condition, message) { if (!condition) throw new Error(message) }

async function waitForUrl(url, timeoutMs = 60000) {
  const deadline = Date.now() + timeoutMs
  for (;;) {
    try {
      const response = await fetch(url)
      if (response.ok) return
    } catch { /* still starting */ }
    if (Date.now() > deadline) throw new Error(`timeout waiting for ${url}`)
    await delay(250)
  }
}

function catalogModels(state) {
  return [
    { id: OLD_DEFAULT, name: OLD_DEFAULT_NAME, provider: 'local', tokenCost: 0, tokenKind: 'free', description: 'Базовая модель', contextChars: 60000, available: !state.lockOld },
    { id: 'qa:locked-total', name: 'QA Locked Chat', provider: 'openrouter', tokenCost: 9, tokenKind: 'main', description: 'QA Locked Chat', contextChars: 60000, available: false, requiredPlans: ['pro'], requiredPlanLabels: { pro: 'Pro Studio' } },
    { id: 'qa:removed', name: 'QA Removed Chat', provider: 'openrouter', tokenCost: 9, tokenKind: 'main', description: 'QA Removed Chat', contextChars: 60000, available: false },
    { id: FRESH_QWEN, name: FRESH_QWEN_NAME, provider: 'local', tokenCost: 0, tokenKind: 'free', description: 'QA Запасная цена', priceGuidance: 'QA Цена модели', contextChars: 60000, available: true },
  ]
}

function installMocks(page, state) {
  return page.route('**/*', async (route) => {
    const url = new URL(route.request().url())
    if (url.origin !== webOrigin) return route.abort()
    if (!url.pathname.startsWith('/api/')) return route.continue()
    const method = route.request().method()
    if (url.pathname === '/api/auth/bootstrap-v2') return route.fulfill(json({ installation_id: 'fresh-default', anonymous_id: 'fresh-default' }))
    if (url.pathname === '/api/me-v2' || url.pathname === '/api/auth/session/refresh-v2') return route.fulfill(json({ internal_user_id: 'fresh-default', profile: { display_name: 'Тестовый пользователь' }, account: { role: 'user', plan: 'mini', token_balance: 20, daily_tokens_limit: 25, daily_tokens_remaining: 24, social_verification: { social_verification_pending: true, trial_generations_remaining: 4, trial_generation_limit: 5 } } }))
    if (url.pathname === '/api/auth/capabilities-v2') return route.fulfill(json({ password_login_available: true }))
    if (url.pathname === '/api/phone/v1/platform') return route.fulfill(json(platform))
    if (url.pathname === '/api/phone/v1/jobs') return route.fulfill(json({ ok: true, items: [] }))
    if (url.pathname === '/api/phone/chat/models') {
      state.modelGets += 1
      if (state.cold && state.releaseHealth && state.transientAfterReady) {
        state.transientAfterReady=false
        return route.fulfill(json({detail:'fixture transport outage'},503))
      }
      const models = catalogModels(state)
      if (state.cold && state.releaseHealth) models.push(state.openRouterLock
        ? {id:'qa/recovered-openrouter',name:'QA Recovered OpenRouter',provider:'api',available:false,requiredPlans:['pro'],requiredPlanLabels:{pro:'Recovery Pro'},
           tokenCost:1,tokenKind:'main',description:'Fixture only',contextChars:12000}
        : {id:'polza:qa/chat',name:'QA Recovered Polza',provider:'polza',available:true,
           tokenCost:1,tokenKind:'main',description:'Fixture only',contextChars:12000})
      return route.fulfill(json({ ok:true,defaultModel:state.defaultModel,models,modelsPending:state.cold && !state.releaseHealth }))
    }
    if (url.pathname === '/api/phone/chat/threads' && method === 'GET') {
      const rows = ['send', 'refresh'].includes(state.hydration?.kind) && !state.createdThread
        ? [{ ...OLD_THREAD, chatModelId: FRESH_QWEN }, LATE_THREAD]
        : state.createdThread ? [state.createdThread, OLD_THREAD] : [OLD_THREAD]
      if (state.hydration?.kind === 'list' || (state.hydration?.kind === 'refresh' && state.sends.length === 1)) {
        state.hydration.seen = true
        await state.hydration.wait
      }
      return route.fulfill(json({ ok: true, threads: rows }))
    }
    if (url.pathname === '/api/phone/chat/threads' && method === 'POST') {
      const body = route.request().postDataJSON() || {}
      state.creates.push(body)
      const thread = { ...OLD_THREAD, id: `thread-new-${state.creates.length}`, title: NEW_THREAD_TITLE, chatModelId: String(body.chatModelId || '') }
      if (state.hydration) {
        await state.hydration.create.wait
        state.createdThread = thread
      }
      return route.fulfill(json({ ok: true, thread }))
    }
    if (method === 'PATCH') {
      state.patches.push(url.pathname)
      return route.fulfill(json({ ok: true, thread: OLD_THREAD }))
    }
    const messages = /^\/api\/phone\/chat\/threads\/([^/]+)\/messages$/.exec(url.pathname)
    if (messages) {
      if (messages[1] === LATE_THREAD.id && state.hydration?.kind === 'send') {
        state.hydration.seen = true
        await state.hydration.wait
        return route.fulfill(json({ thread: LATE_THREAD, messages: [{ ...OLD_MESSAGE, content: 'Late dialogue fixture' }] }))
      }
      const isOld = messages[1] === OLD_THREAD.id
      if (isOld && state.hydration?.kind === 'messages') {
        state.hydration.seen = true
        await state.hydration.wait
      }
      return route.fulfill(json({ ok: true, thread: { ...OLD_THREAD, id: messages[1] }, messages: isOld ? [OLD_MESSAGE] : [] }))
    }
    if (state.hydration && url.pathname === '/api/phone/chat/stream' && method === 'POST') {
      const body = route.request().postDataJSON() || {}
      state.sends.push(body)
      const reply = { reply: REPLY_TEXT, modelId: body.modelId, chargedTokens: 0, tokenKind: 'free', messageId: 'assistant-1', tools: [] }
      return route.fulfill({ contentType: 'text/event-stream', body: 'event: done\ndata: ' + JSON.stringify(reply) + '\n\n' })
    }
    if (url.pathname === '/api/phone/chat' && method === 'POST') {
      const body = route.request().postDataJSON() || {}
      state.sends.push(body)
      return route.fulfill(json({ ok: true, reply: REPLY_TEXT, modelId: String(body.modelId || ''), chargedTokens: 0, tokenKind: 'free', messageId: 'assistant-1', tools: [] }))
    }
    return route.fulfill(json({ ok: true, items: [] }))
  })
}

async function runScenario(browser, { label, viewport, path, mobile }) {
  const context = await browser.newContext({ viewport, isMobile: mobile, hasTouch: mobile })
  const page = await context.newPage()
  const pageErrors = []
  page.on('pageerror', (error) => pageErrors.push(error.message))
  const state = { defaultModel: OLD_DEFAULT, modelGets: 0, creates: [], sends: [], patches: [] }
  await installMocks(page, state)

  const modelButton = page.locator(mobile ? '.phone-chat-model' : '.dc-model-button')
  const errorBanner = page.locator(mobile ? '.phone-chat-error' : '.dc-composer-status.is-error')
  const composer = page.getByPlaceholder('Сообщение…')
  const sendButton = page.getByRole('button', { name: 'Отправить' })
  const newChatButton = mobile ? page.getByRole('button', { name: 'Новый чат' }) : page.locator('.dc-new-chat')
  const oldThreadButton = mobile
    ? page.locator('.phone-chat-tabs span', { hasText: 'Открытый чат' }).getByRole('button').first()
    : page.locator('.thread-item', { hasText: 'Открытый чат' }).locator('.thread-open')

  // The workspace opens on the saved thread with the old default cached.
  await page.goto(`${webOrigin}${path}`, { waitUntil: 'domcontentloaded' })
  await page.getByText(OLD_MESSAGE_TEXT).first().waitFor()
  await modelButton.filter({ hasText: OLD_DEFAULT_NAME }).waitFor()
  await modelButton.click()
  const choices = page.locator(mobile ? '.phone-chat-model-sheet button' : '.model-item')
  await choices.filter({ hasText: FRESH_QWEN_NAME }).first().waitFor()
  if (mobile) {
    assert(await choices.locator('em').count() === 0, 'phone chooser leaked a rate badge')
    const selected = await choices.filter({ hasText: FRESH_QWEN_NAME }).first().innerText()
    assert(selected.includes('Доступна') && !/QA Цена модели|QA Запасная цена/.test(selected), 'phone chooser leaked catalogue pricing text')
  }
  const locked = choices.filter({ hasText: 'QA Locked Chat' })
  assert(await locked.count() === 1 && await locked.isEnabled() && (await locked.innerText()).includes('Pro Studio'), 'tariff locked row must offer the actual plan')
  assert(await choices.filter({ hasText: 'QA Removed Chat' }).count() === 0, 'unhealthy locked-looking row leaked without a published plan')
  await (mobile ? page.locator('.phone-chat-model-sheet header button') : page.getByRole('button', { name: 'Закрыть', exact: true })).click()
  const getsAtLoad = state.modelGets

  // The admin changes the default while the workspace stays open.
  state.defaultModel = FRESH_QWEN

  // 1. A deliberate New chat re-reads the catalog once and posts the fresh Qwen.
  await newChatButton.evaluate((button) => { button.click(); button.click() })
  await page.getByText(NEW_THREAD_TITLE).first().waitFor()
  assert(state.creates.length === 1, `${label}: expected exactly one create, got ${state.creates.length}`)
  assert(state.creates[0].chatModelId === FRESH_QWEN, `${label}: posted thread used stale model ${state.creates[0].chatModelId}`)
  assert(state.modelGets === getsAtLoad + 1, `${label}: New chat must re-read the catalog exactly once (was ${getsAtLoad}, now ${state.modelGets})`)
  assert(state.patches.length === 0, `${label}: New chat patched a thread: ${state.patches.join('; ')}`)
  assert(state.sends.length === 0, `${label}: New chat sent a message`)
  await modelButton.filter({ hasText: FRESH_QWEN_NAME }).waitFor()

  // 2. Reopening history keeps the thread's explicit model (no reselect).
  await oldThreadButton.click()
  await page.getByText(OLD_MESSAGE_TEXT).first().waitFor()
  await modelButton.filter({ hasText: OLD_DEFAULT_NAME }).waitFor()

  // 3. An absent default stops with a visible message and creates nothing.
  state.defaultModel = ''
  await newChatButton.click()
  await errorBanner.filter({ hasText: STOP_MESSAGE }).waitFor()
  assert(state.creates.length === 1, `${label}: absent default must not create a thread`)
  assert(state.patches.length === 0, `${label}: failed New chat patched the open thread`)
  await page.getByText(OLD_MESSAGE_TEXT).first().waitFor()
  await modelButton.filter({ hasText: OLD_DEFAULT_NAME }).waitFor()

  // 4. An ordinary send keeps the explicit model and adds no catalog GET.
  const getsBeforeSend = state.modelGets
  await composer.fill('Проверка отправки в открытый чат')
  await sendButton.click()
  await page.getByText(REPLY_TEXT).first().waitFor()
  assert(state.sends.length === 1, `${label}: expected one send, got ${state.sends.length}`)
  assert(state.sends[0].threadId === OLD_THREAD.id, `${label}: send went to the wrong thread`)
  assert(state.sends[0].modelId === OLD_DEFAULT, `${label}: send rerouted to ${state.sends[0].modelId}`)
  assert(state.modelGets === getsBeforeSend, `${label}: ordinary send re-read the catalog`)
  state.lockOld = true
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.getByText(OLD_MESSAGE_TEXT).first().waitFor()
  await composer.fill('fixture must not send this draft')
  assert(await sendButton.isDisabled(), 'old conversation with unavailable model still permits dispatch')
  await composer.press('Enter')
  assert(state.sends.length === 1 && state.patches.length === 0, 'unavailable old model triggered a request or changed the saved selection')
  await modelButton.click()
  await page.route('**/profile/tariffs', (route) => route.fulfill({ contentType: 'text/html', body: '<h1>Тарифы</h1>' }))
  await Promise.all([page.waitForURL('**/profile/tariffs'), locked.click()])
  assert(state.sends.length === 1 && state.patches.length === 0 && state.creates.length === 1, 'tariff CTA executed an application mutation')
  assert(pageErrors.length === 0, `${label}: page errors: ${pageErrors.join('; ')}`)
  await context.close()
}

async function runColdScenario(browser, mobile, newThread = false, openRouterLock = false) {
  const recoveredName = openRouterLock ? 'QA Recovered OpenRouter' : 'QA Recovered Polza'
  const page=await browser.newPage({viewport:mobile?{width:390,height:844}:{width:1440,height:900}})
  const state={cold:true,openRouterLock,releaseHealth:false,defaultModel:OLD_DEFAULT,modelGets:0,creates:[],sends:[],patches:[]}
  await installMocks(page,state)
  await page.goto(webOrigin+(mobile?'/phone/chat':'/chat'))
  await page.getByText(OLD_MESSAGE_TEXT).first().waitFor()
  const button=page.locator(mobile?'.phone-chat-model':'.dc-model-button')
  await button.filter({hasText:OLD_DEFAULT_NAME}).waitFor()
  await button.click()
  const choices=page.locator(mobile?'.phone-chat-model-sheet button':'.model-item')
  await choices.filter({hasText:FRESH_QWEN_NAME}).first().waitFor()
  assert(await choices.filter({hasText:recoveredName}).count()===0, 'Unconfirmed offer leaked')
  if (newThread) {
    await (mobile ? page.locator('.phone-chat-model-sheet header button') : page.getByRole('button',{name:'Закрыть',exact:true})).click()
    await (mobile ? page.getByRole('button',{name:'Новый чат'}) : page.locator('.dc-new-chat')).click()
    await page.getByText(NEW_THREAD_TITLE).first().waitFor()
    await button.filter({hasText:OLD_DEFAULT_NAME}).click()
  }
  state.transientAfterReady=newThread
  state.releaseHealth=true
  await choices.filter({hasText:recoveredName}).first().waitFor({timeout:15000})
  if (openRouterLock) assert((await choices.filter({hasText:recoveredName}).first().innerText()).includes('Recovery Pro'), 'Recovered tariff title missing')
  assert(state.modelGets>1&&state.creates.length===(newThread?1:0)&&state.sends.length===0&&state.patches.length===0,
    'Auto-recovery reloaded chat, sent a request or changed saved model')
  await page.close()
}

function deferred() {
  let release
  const wait = new Promise((resolve) => { release = resolve })
  return { wait, release }
}

async function runDesktopHydrationRace(browser, kind) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  const hydration = { kind, ...deferred(), create: deferred(), seen: false }
  const state = { defaultModel: FRESH_QWEN, modelGets: 0, creates: [], sends: [], patches: [], hydration }
  try {
    await installMocks(page, state)
    await page.goto(`${webOrigin}/chat`, { waitUntil: 'domcontentloaded' })
    await page.waitForFunction(() => !!document.querySelector('.dc-model-button')?.textContent?.includes('Qwen 35B XL'))
    const active = page.locator('.thread-item.active')
    const previousSends = Number(kind === 'refresh')
    if (previousSends) {
      await active.filter({ hasText: OLD_THREAD.title }).waitFor()
      await page.getByPlaceholder('Сообщение…').fill('Отправка перед новым чатом')
      await page.getByRole('button', { name: 'Отправить' }).click()
      await page.getByText(REPLY_TEXT).first().waitFor()
    }
    if (kind === 'send') {
      await active.filter({ hasText: OLD_THREAD.title }).waitFor()
      await page.locator('.thread-item', { hasText: LATE_THREAD.title }).locator('.thread-open').click()
    }
    for (let attempt = 0; !hydration.seen && attempt < 100; attempt += 1) await delay(25)
    assert(hydration.seen, `history ${kind} did not reach the deferred fixture`)
    if (kind === 'send') {
      await page.getByPlaceholder('Сообщение…').fill('Отправка в видимый диалог')
      await page.getByRole('button', { name: 'Отправить' }).click()
      await page.getByText(REPLY_TEXT).first().waitFor()
      assert(state.sends.length === 1 && state.sends[0].threadId === OLD_THREAD.id
        && state.sends[0].modelId === FRESH_QWEN && !state.creates.length, 'accepted send changed target')
      const pending = page.waitForResponse((response) =>
        new URL(response.url()).pathname === '/api/phone/chat/threads/thread-late/messages')
      hydration.release()
      await (await pending).finished()
      await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))))
      assert((await active.innerText()).includes(OLD_THREAD.title), 'pending navigation took over after send')
      assert(await page.getByText(REPLY_TEXT).first().isVisible(), 'late history replaced the reply')
      return
    }
    await page.locator('.dc-new-chat').click()
    for (let attempt = 0; !state.creates.length && attempt < 100; attempt += 1) await delay(25)
    assert(state.creates.length === 1, 'expected exactly one in-flight new thread create')
    const composer = page.getByPlaceholder('Сообщение…')
    const prompt = 'Найди свежий результат для нового чата'
    await composer.fill(prompt)
    assert(await page.getByRole('button', { name: 'Отправить' }).isDisabled(), 'send remained enabled during explicit create')
    await composer.press('Enter')
    assert(state.sends.length === previousSends && state.creates.length === 1, 'send escaped during create')
    hydration.create.release()
    await active.filter({ hasText: NEW_THREAD_TITLE }).waitFor()
    const pending = page.waitForResponse((response) =>
      new URL(response.url()).pathname === (kind !== 'messages' ? '/api/phone/chat/threads' : '/api/phone/chat/threads/thread-old/messages'))
    hydration.release()
    await (await pending).finished()
    await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))))
    assert((await active.innerText()).includes(NEW_THREAD_TITLE), `late ${kind} replaced the new selection`)
    assert(state.creates.length === 1, 'submitting during create started a second thread')
    assert(await page.getByText(OLD_MESSAGE_TEXT, { exact: true }).count() === 0, 'old history leaked into the new chat')
    assert(await page.getByText(OLD_THREAD.title, { exact: true }).count() === 1, 'old row lost from sidebar')
    assert(await composer.inputValue() === prompt, 'draft changed while history loaded')
    await page.getByRole('button', { name: 'Добавить файл или выбрать инструмент' }).click()
    await page.getByRole('menuitem', { name: /Найти в интернете/ }).click()
    await page.getByRole('button', { name: 'Отправить' }).click()
    await page.getByText(REPLY_TEXT).first().waitFor()
    const sent = state.sends[previousSends]
    assert(state.creates.length === 1 && state.sends.length === previousSends + 1
      && sent.threadId === state.createdThread.id && sent.modelId === FRESH_QWEN && sent.toolChoice === 'web_search',
    `late ${kind} redirected the search to another chat or model`)
  } finally {
    hydration.create.release()
    hydration.release()
    await page.close()
  }
}

// Vite binds to localhost only.
const windows = process.platform === 'win32'
const web = spawn(process.execPath, [
  join(frontendDir, 'node_modules', 'vite', 'bin', 'vite.js'), '--host', '127.0.0.1', '--port', String(webPort), '--strictPort',
], {
  cwd: frontendDir,
  detached: !windows,
  stdio: 'ignore',
  env: { ...process.env, VITE_API_PROXY_TARGET: 'http://127.0.0.1:1' },
})
const webClosed = new Promise(resolve => { web.once('close', resolve); web.once('error', resolve) })
let browser = null
try {
  await waitForUrl(`${webOrigin}/`)
  browser = await chromium.launch({ headless: true })
  await runScenario(browser, { label: 'desktop', viewport: { width: 1440, height: 900 }, path: '/chat', mobile: false })
  await runScenario(browser, { label: 'phone', viewport: { width: 390, height: 844 }, path: '/phone/chat', mobile: true })
  await runColdScenario(browser,false)
  await runColdScenario(browser,true)
  await runColdScenario(browser,false,true)
  await runColdScenario(browser,false,false,true)
  await runColdScenario(browser,true,false,true)
  await runDesktopHydrationRace(browser, 'list')
  await runDesktopHydrationRace(browser, 'messages')
  await runDesktopHydrationRace(browser, 'send')
  await runDesktopHydrationRace(browser, 'refresh')
  console.log('FRESH_DEFAULT_E2E_OK freshQwenCreate=true oneCatalogReadPerNewChat=true duplicateClickBlocked=true noPatchNoSendOnNewChat=true historyKeepsExplicitModel=true absentDefaultStopsCreate=true sendWithoutCatalogGet=true scope=isolated-browser-mocks (no backend, no providers)')
} finally {
  if (browser) await browser.close().catch(() => undefined)
  // The directly launched Vite process may itself own build-tool descendants.
  if (web.pid && web.exitCode === null && web.signalCode === null) {
    if (windows) spawnSync('taskkill', ['/pid', String(web.pid), '/T', '/F'], { stdio: 'ignore' })
    else {
      try { process.kill(-web.pid, 'SIGKILL') } catch (error) { if (error.code !== 'ESRCH') throw error }
    }
  }
  await webClosed
}
