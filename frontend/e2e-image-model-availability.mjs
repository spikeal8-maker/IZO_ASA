// Ordinary-user image catalogue tests with a mocked same-origin API. No provider or paid calls.
import { spawn, spawnSync } from 'node:child_process'
import { setTimeout as delay } from 'node:timers/promises'
import process from 'node:process'
import { join } from 'node:path'

import { chromium } from 'playwright'

const webPort = Number(process.env.E2E_IMAGE_AVAILABILITY_WEB_PORT || 5248)
const webOrigin = `http://127.0.0.1:${webPort}`
const frontendDir = import.meta.dirname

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
    if (url.pathname === '/api/model-access') {
      state.modelGets++
      const local={id:'server:local_flux_klein',label:'QA Allowed Image',provider:'comfyui',modelProfile:'local_flux_klein',tokenHint:1,supportedResolutionIds:['sq-hd']}
      const locked={id:'qa/locked-image',label:'QA Locked Image',provider:'openrouter',modelProfile:'qa/locked-image',tokenHint:9,supportedResolutionIds:['sq-hd'],available:false,requiredPlans:['pro'],requiredPlanLabels:{pro:'Pro Studio'}}
      const unhealthy={...locked,id:'qa/unhealthy',label:'QA Unhealthy',requiredPlans:[]}
      const row={label:'QA Images',models:state.mobile?[]:[local],publishedModels:state.mobile?[locked,unhealthy]:[local,locked,unhealthy],presets:{fast:local.id}}
      if (state.cold && state.modelGets === 1) {
        return route.fulfill(json({ok:true,plan:'mini',providerCataloguePending:true,modes:{text_to_image:{...row,publishedModels:[local],id:'text_to_image'}}}))
      }
      return route.fulfill(json({ok:true,plan:'mini',modes:{text_to_image:{...row,id:'text_to_image'}}}))
    }
    if (url.pathname === '/api/phone/chat/models') {
      const row = { id: 'local:izo-chat', name: '\u0418\u0417\u041e \u0427\u0430\u0442', provider: 'local', available: true, tokenCost: 0, tokenKind: 'free', description: 'QA chat', contextChars: 60000 }
      return route.fulfill(json({ ok: true, defaultModel: row.id, models: [row] }))
    }
    if (url.pathname === '/api/phone/chat/threads') return route.fulfill(json({ ok: true, threads: [] }))
    if (url.pathname === '/api/video/config') {
      const available = { id: 'qa/video', name: 'QA Allowed Video', provider: 'openrouter', available: true, publicPricing: { fromTokens: 3 } }
      const locked = { ...available, id: 'qa/video-plus', name: 'QA Locked Video', available: false, requiredPlans: ['plus'], requiredPlanLabels: { plus: 'Studio Plus' } }
      const hidden = { ...locked, id: 'qa/outage', name: 'QA Unhealthy Video', requiredPlans: [] }
      state.videoGets = (state.videoGets || 0) + 1
      if (state.cold && state.videoGets === 1) {
        return route.fulfill(json({ modes: { text_to_video: [available] }, videoSlots: 1, providerCataloguePending: true }))
      }
      return route.fulfill(json({ modes: { text_to_video: [available, locked, hidden] }, videoSlots: 1 }))
    }
    if (method !== 'GET' && /(?:^\/api\/generate$|\/api\/video\/generate|\/api\/phone\/chat)/.test(url.pathname)) state.dispatches++
    return route.fulfill(json({ok:true,items:[]}))
  })
}

async function runScenario(browser, { viewport, mobile }) {
  const context = await browser.newContext({ viewport, isMobile: mobile, hasTouch: mobile })
  try {
    const page = await context.newPage()
    const state = { mobile, modelGets:0, dispatches:0 }
    await installMocks(page, state)
    await page.goto(webOrigin + (mobile ? '/phone/image' : '/'), {waitUntil:'domcontentloaded'})
    if (!mobile) {
      await page.locator('.quality-pro-toggle').click()
      await page.locator('.studio-model-row').filter({hasText:'QA Allowed Image'}).waitFor({timeout:10000})
      const locked=page.locator('.studio-model-row').filter({hasText:'QA Locked Image'})
      assert((await locked.innerText()).includes('Pro Studio'), 'desktop actual tariff name missing')
      assert(await page.getByText('QA Unhealthy').count()===0, 'unhealthy paid row visible on desktop')
      await page.route('**/profile/tariffs', (route) => route.fulfill({ contentType: 'text/html', body: '<h1>Тарифы</h1>' }))
      const before = state.dispatches
      await Promise.all([page.waitForURL('**/profile/tariffs'), locked.click()])
      return state.dispatches - before
    }
    await page.locator('.phone-image-options select').waitFor({timeout:10000})
    await page.locator('.phone-image-prompt textarea').fill('fixture only')
    assert(state.modelGets > 0, 'Phone mock catalogue not requested')
    await page.locator('.phone-image-prompt button').dispatchEvent('click')
    assert(state.dispatches === 0, 'Empty image catalogue attempted a paid or free dispatch')
    assert(await page.locator('.phone-image-prompt button').isDisabled(), 'locked phone model became selectable')
    const locked=page.getByRole('link',{name:/QA Locked Image.*Pro Studio/})
    assert(await page.getByText('QA Unhealthy').count()===0, 'unhealthy paid row visible on phone')
    await page.route('**/profile/tariffs', (route) => route.fulfill({ contentType: 'text/html', body: '<h1>Тарифы</h1>' }))
    await Promise.all([page.waitForURL('**/profile/tariffs'), locked.click()])
    return state.dispatches
  } finally { await context.close() }
}

async function runChatMediaScenario(browser) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
  try {
    const state = { mobile: false, modelGets: 0, videoGets: 0, dispatches: 0, cold: true }
    await installMocks(page, state)
    await page.route('**/profile/tariffs', (route) => route.fulfill({ contentType: 'text/html', body: '<h1>Tariffs</h1>' }))
    await page.goto(webOrigin + '/chat', { waitUntil: 'networkidle' })
    const picker = page.getByRole('dialog', { name: '\u0412\u044b\u0431\u043e\u0440 \u043c\u043e\u0434\u0435\u043b\u0438' })
    const scenarios = [
      ['\u0418\u0437\u043e\u0431\u0440\u0430\u0436\u0435\u043d\u0438\u0435', 'QA Allowed Image', /QA Locked Image.*Pro Studio/, 'QA Unhealthy'],
      ['\u0412\u0438\u0434\u0435\u043e', 'QA Allowed Video', /QA Locked Video.*Studio Plus/, 'QA Unhealthy Video'],
    ]
    for (const [tab, allowed, locked, hidden] of scenarios) {
      await page.getByRole('button', { name: '\u0418\u0417\u041e \u0427\u0430\u0442', exact: true }).last().click()
      await picker.getByRole('button', { name: tab, exact: true }).click()
      await picker.getByText(allowed, { exact: true }).waitFor()
      assert(await picker.getByText(hidden, { exact: true }).count() === 0, 'unhealthy provider leaked into chat')
      await Promise.all([page.waitForURL('**/profile/tariffs'), picker.getByRole('button', { name: locked }).click()])
      assert((allowed.endsWith('Image') ? state.modelGets : state.videoGets) > 1, 'pending cloud offer was not refreshed')
      if (allowed.endsWith('Image')) {
        state.videoGets = 0
        await page.goto(webOrigin + '/chat', { waitUntil: 'networkidle' })
      }
    }
    assert(state.dispatches === 0, 'tariff CTA dispatched a chat or generation action')
    console.log('CHAT_MEDIA_TARIFF_CTA_OK')
  } finally { await page.close() }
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
const counts=[]
let browser = null
try {
  await waitForUrl(`${webOrigin}/`)
  browser = await chromium.launch({ headless: true })
  counts.push(await runScenario(browser, { label: 'desktop', viewport: { width: 1440, height: 900 }, path: '/chat', mobile: false }))
  counts.push(await runScenario(browser, { label: 'phone', viewport: { width: 390, height: 844 }, path: '/phone/chat', mobile: true }))
  await runChatMediaScenario(browser)
  console.log('IMAGE_DESKTOP_LOCKED_AND_PHONE_EMPTY_ENABLED '+counts.join(','))
  assert(counts.every(count => count === 0), 'Unavailable image model or no-catalog action is visible')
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
