import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const port = '5211'
const origin = 'http://127.0.0.1:' + port
const start = new Date('2026-01-01T12:00:00Z')
const model = {
  id: 'video/poll-test', name: 'Poll Test', supportedResolutions: ['720p'],
  supportedAspectRatios: ['16:9'], supportedDurations: [5], supportedFrameImages: [], generateAudio: false,
}
const job = {
  mode: 'text_to_video', createdAt: start.toISOString(), model: model.id, progress: 10,
  duration: 5, resolution: '720p', aspectRatio: '16:9', prompt: 'Video polling fixture',
}
const ongoing = { ...job, id: 'running', status: 'processing' }
const published = { ...job, id: 'complete', status: 'completed', progress: 100 }
const preparing = { ...published, publicationId: 'pub', publicationStatus: 'preparing' }

async function waitForPreview(preview) {
  const end = Date.now() + 15000
  while (Date.now() < end) {
    if (preview.exitCode !== null) throw new Error('Owned preview exited')
    try { if ((await fetch(origin, { signal: AbortSignal.timeout(1000) })).ok) return } catch {}
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  throw new Error('Owned preview did not start')
}

async function scenario(browser, name, items, steps) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' })
  let first = true
  let release
  const gate = new Promise(resolve => { release = resolve })
  try {
    await page.clock.install({ time: start })
    await page.clock.pauseAt(new Date(start.getTime() + 1000))
    await page.addInitScript(() => {
      const original = window.fetch
      window.__historyPollReads = 0
      window.fetch = function (input, ...args) {
        const url = new URL(input instanceof Request ? input.url : String(input), location.href)
        if (url.pathname === '/api/video/history') window.__historyPollReads++
        return original.call(this, input, ...args)
      }
    })
    await page.route('**/*', async route => {
      const url = new URL(route.request().url())
      if (url.origin !== origin) return route.abort()
      if (!url.pathname.startsWith('/api/')) return route.continue()
      switch (url.pathname) {
        case '/api/auth/bootstrap-v2':
          return route.fulfill({ json: { installation_id: 'poll-test', anonymous_id: 'poll-test' } })
        case '/api/me-v2':
          return route.fulfill({ json: {
            internal_user_id: 'poll-test', status: 'active', identities: [],
            account: { role: 'user', plan: 'business', token_balance: 500, gallery_access: true },
            session: { provider: 'web_email', platform: 'web_desktop', expires_at: '2099-01-01T00:00:00Z' },
          } })
        case '/api/video/config':
          return route.fulfill({ json: { modes: { text_to_video: [model] }, availability: {} } })
        case '/api/video/history':
          if (first) first = false
          else await gate // Do not let a response reset the old active-job timer before measurement.
          return route.fulfill({ json: { items } })
        default:
          return route.fulfill({ json: { ok: true, items: [] } })
      }
    })
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await page.goto(origin + '/video', { waitUntil: 'domcontentloaded' })
    const ready = page.locator(items.includes(ongoing) ? '.video-generate.is-generating' : '.video-generate')
    for (let attempt = 0; attempt < 20 && !(await ready.count()); attempt++) {
      await page.clock.runFor(50)
    }
    assert.ok(await ready.count(), name + ': video did not boot: ' + JSON.stringify(errors))
    assert.equal(await page.evaluate(() => window.__historyPollReads), 1, name + ': initial fetch')
    let time = 0
    for (const [advance, expected] of steps) {
      time += advance
      await page.clock.runFor(advance)
      const count = await page.evaluate(() => window.__historyPollReads - 1)
      assert.equal(count, expected, name + ': periodic history GETs at ' + time + 'ms')
    }
    console.log('PASS ' + name)
  } finally {
    release()
    await page.close()
  }
}

const cwd = fileURLToPath(new URL('.', import.meta.url))
const vite = fileURLToPath(new URL('./node_modules/vite/bin/vite.js', import.meta.url))
const preview = spawn(process.execPath, [vite, 'preview', '--host', '127.0.0.1', '--port', port, '--strictPort'], { cwd })
let browser
try {
  await waitForPreview(preview)
  browser = await chromium.launch()
  await scenario(browser, 'active + preparing', [ongoing, preparing], [[2400, 0], [200, 1], [500, 1]])
  await scenario(browser, 'preparing only', [preparing], [[2400, 0], [200, 1]])
  await scenario(browser, 'active only', [ongoing], [[2800, 0], [300, 1]])
  await scenario(browser, 'idle', [published], [[4000, 0]])
} finally {
  if (browser) await browser.close()
  if (preview.exitCode === null) preview.kill()
}
