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
      const locked={id:'qa/locked-image',label:'QA Locked Image',provider:'openrouter',modelProfile:'qa/locked-image',tokenHint:9,supportedResolutionIds:['sq-hd']}
      const row={label:'QA Images',models:state.mobile?[]:[local],publishedModels:state.mobile?[locked]:[local,locked],presets:{fast:local.id}}
      return route.fulfill(json({ok:true,plan:'mini',modes:{text_to_image:{...row,id:'text_to_image'}}}))
    }
    if (method === 'POST' && url.pathname.includes('generate')) state.dispatches++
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
      return await page.locator('.studio-model-row').filter({hasText:'QA Locked Image'}).count()
    }
    await page.locator('.phone-image-options select').waitFor({timeout:10000})
    await page.locator('.phone-image-prompt textarea').fill('fixture only')
    assert(state.modelGets > 0, 'Phone mock catalogue not requested')
    await page.locator('.phone-image-prompt button').dispatchEvent('click')
    assert(state.dispatches === 0, 'Empty image catalogue attempted a paid or free dispatch')
    return Number(!(await page.locator('.phone-image-prompt button').isDisabled()))
  } finally { await context.close() }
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
