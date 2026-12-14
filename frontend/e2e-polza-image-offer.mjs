import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const port = '5227'
const origin = 'http://127.0.0.1:' + port
const model = 'polza:bytedance/seedream-4'
const nano = 'polza:google/gemini-2.5-flash-image'
const px = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2n0kAAAAASUVORK5CYII='
const historyVideo = { id: 'pre-existing-video', mediaType: 'video', videoUrl: 'data:video/mp4;base64,AAAA',
  thumbnailUrl: px, promptOriginal: 'Fixture video from history', width: 1280, height: 720, mode: 'text_to_video' }
const cwd = fileURLToPath(new URL('.', import.meta.url))
const vite = fileURLToPath(new URL('./node_modules/vite/bin/vite.js', import.meta.url))
const child = spawn(process.execPath, [vite, 'preview', '--host', '127.0.0.1', '--port', port, '--strictPort'], { cwd, stdio: 'ignore' })

async function ready() {
  const end = Date.now() + 20000
  while (Date.now() < end) {
    if (await fetch(origin).then((r) => r.ok, () => false)) return
    await new Promise((resolve) => setTimeout(resolve, 200))
  }
  throw Error('Vite preview did not start')
}

async function scenario(browser, mode) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  const observed = { previews: 0, submissions: [], polls: 0 }
  let accepted = false
  let priceRevision = 'a'
  let releaseRequote
  const heldRequote = new Promise(resolve => { releaseRequote = resolve })
  const invalidPrompt = mode === 'long' ? 'x'.repeat(1201) : 'Green\nsquare'
  const rejectedPrompt = mode === 'multiline' || mode === 'long'
  const uncertain = mode === 'lost' || mode === 'unknown422' || mode === 'nano-lost'
  await page.route('**/api/**', async (route) => {
    const req = route.request()
    const { pathname } = new URL(req.url())
    if (pathname === '/api/auth/bootstrap-v2') return route.fulfill({ json: { installation_id: 'pza-test', anonymous_id: 'pza-test' } })
    if (['/api/me-v2', '/api/auth/session/refresh-v2'].includes(pathname)) {
      if (mode === 'guest') return route.fulfill({ status: 401, json: { detail: 'guest' } })
      return route.fulfill({ json: { internal_user_id: 'pza-test-account', profile: { display_name: 'Synthetic IZO' }, account: { role: 'user', plan: 'plus', token_balance: 100 } } })
    }
    if (pathname === '/api/generate') {
      const body = req.postDataJSON()
      const headers = req.headers()
      assert.equal(body.provider, 'polza')
      assert.ok([model, nano].includes(body.modelProfile))
      if (headers['x-izo-image-quote-only']) {
        observed.previews++
        if (mode === 'offline' || (body.modelProfile === nano && (!['nano-lost','nano-locked','price'].includes(mode) || (mode === 'nano-lost' && observed.submissions.length > 0)))) return route.fulfill({ status: 503, json: { detail: 'POLZA_IMAGE_DISABLED' } })
        if (body.modelProfile === nano && mode === 'nano-locked') return route.fulfill({ json: { model: nano, unit: 'image',
          availability: 'plan_locked', requiredPlans: ['pro'], requiredPlanLabels: {pro: 'Профи+'} } })
        if (body.modelProfile === nano) return route.fulfill({ json: { model: nano, unit: 'image', quote: 'c'.repeat(64), priceRub: '4.84', tokens: 10 } })
        if (mode === 'price' && priceRevision === 'b') await heldRequote
        return route.fulfill({ json: { model, unit: 'image', quote: priceRevision.repeat(64), priceRub: priceRevision === 'a' ? '4.01' : '5.01', tokens: priceRevision === 'a' ? 9 : 11 } })
      }
      assert.equal(body.modelProfile, mode === 'nano-lost' ? nano : model)
      observed.submissions.push({ body, id: headers['idempotency-key'], quote: headers['x-izo-image-quote'] })
      if (mode === 'price' && observed.submissions.length === 1) {
        priceRevision = 'b'
        return route.fulfill({ status: 409, json: { detail: 'POLZA_IMAGE_QUOTE_CHANGED' } })
      }
      accepted = true
      if (uncertain && observed.submissions.length === 1) return route.fulfill({ status: mode === 'lost' ? 503 : 422, json: { detail: 'unconfirmed' } })
      return route.fulfill({ json: { id: 'job_pza_browser', status: 'queued', progress: 10 } })
    }
    if (pathname === '/api/jobs/job_pza_browser') {
      observed.polls++
      return route.fulfill({ json: { id: 'job_pza_browser', status: 'completed', resultUrl: px, resultImageId: 'image_pza_browser', width: 1024, height: 1024 } })
    }
    if (pathname === '/api/gallery/items' && mode === 'price' && !observed.polls) return route.fulfill({ json: { items: [historyVideo] } })
    if (pathname === '/api/gallery/items' && accepted && observed.polls > 0) return route.fulfill({ json: { items: [{ id: 'image_pza_browser', url: px, thumbnailUrl: px, promptOriginal: 'Green square', width: 1024, height: 1024 }] } })
    return route.fulfill({ json: { ok: true, items: [] } })
  })

  await page.goto(origin + '/#text-to-image', { waitUntil: 'networkidle' })
  const prompt = page.locator('.prompt-section textarea').first()
  await prompt.waitFor()
  const offer = page.getByRole('button', { name: 'Изображения · Польза ИИ' })
  if (mode === 'guest' || mode === 'offline') {
    assert.equal(await offer.count(), 0)
    assert.equal(observed.previews, mode === 'guest' ? 0 : 2)
    assert.equal(observed.submissions.length, 0)
    await page.close()
    return
  }

  await prompt.fill(rejectedPrompt ? invalidPrompt : 'Green square')
  if (mode === 'price') {
    await page.locator('.history-strip .history-item.video').click()
    await page.locator('.iv3-history-video-preview').waitFor()
  }
  await offer.click()
  if (mode === 'nano-locked') {
    const upgrade = page.getByRole('link',{name:/Nano Banana.*Профи\+/})
    assert.equal(await upgrade.getAttribute('href'), '/profile/tariffs')
    await page.getByText('Модель: Seedream 4', { exact: true }).waitFor()
    assert.equal(await page.getByLabel('Модель изображения').count(), 0)
    assert.equal(await page.getByRole('button',{name:'Создать через Пользу ИИ'}).isEnabled(), true)
    await upgrade.click()
    await page.waitForURL(origin + '/profile/tariffs')
    assert.equal(observed.submissions.length,0)
    await page.close()
    return
  }
  if (mode === 'nano-lost') {
    await page.getByLabel('Модель изображения').selectOption(nano)
    assert.equal(await page.getByLabel('Модель изображения').inputValue(), nano)
  } else if (mode === 'price') {
    await page.getByLabel('Модель изображения').selectOption(model)
  } else {
    await page.getByText('Модель: Seedream 4', { exact: true }).waitFor()
    assert.equal(await page.getByText(/4,01|4,84/).count(), 0)
  }
  assert.equal(observed.submissions.length, 0)
  await page.getByRole('button', { name: 'Создать через Пользу ИИ' }).click()
  if (rejectedPrompt) {
    await page.getByRole('status').filter({ hasText: /1200/ }).waitFor()
    assert.equal(observed.submissions.length, 0)
    if (mode === 'multiline') {
      await page.reload({ waitUntil: 'networkidle' })
      await offer.click()
    }
    await prompt.fill('Green square')
    await page.getByRole('button', { name: 'Создать через Пользу ИИ' }).click()
  } else if (uncertain) {
    await page.getByText(/Не получено подтверждение/).waitFor()
    await page.reload({ waitUntil: 'networkidle' })
    await offer.click()
    if (mode === 'nano-lost') {
      await page.getByText('Модель: Nano Banana', { exact: true }).waitFor()
      assert.equal(await page.getByLabel('Модель изображения').count(), 0)
    }
    await prompt.fill('Changed description')
    const retry = page.getByRole('button', { name: 'Проверить тот же запрос' })
    await retry.click()
    await page.getByText(/Верните исходное описание/).waitFor()
    assert.equal(observed.submissions.length, 1)
    await prompt.fill('Green square')
    await retry.click()
  } else {
    await page.getByText(/Цена изменилась/).waitFor()
    const waiting = page.getByLabel('Модель изображения')
    await waiting.waitFor()
    const purchase = page.getByRole('button', { name: 'Создать через Пользу ИИ' })
    try {
      assert.equal(await waiting.inputValue(), '', 'the second eligible model is not silently selected')
      assert.equal(await purchase.isDisabled(), true)
      assert.equal(observed.submissions.length, 1)
    } finally { releaseRequote() }
    await page.getByRole('button', { name: 'Создать через Пользу ИИ' }).click()
  }
  await page.waitForFunction(() => Array.from(document.querySelectorAll('.preview-panel img')).some((img) => img.complete && img.naturalWidth && img.src.startsWith('data:image/png')))
  assert.equal(observed.submissions.length, rejectedPrompt ? 1 : 2)
  assert.ok(observed.polls >= 1)
  assert.equal(await page.locator('.iv3-history-video-preview').count(), 0)
  assert.ok(observed.submissions.every(item => item.body.prompt === 'Green square'))
  if (rejectedPrompt) {
    assert.equal(observed.submissions[0].quote, 'a'.repeat(64))
  } else if (uncertain) {
    assert.equal(observed.submissions[1].id, observed.submissions[0].id)
    assert.deepEqual(observed.submissions[1].body, observed.submissions[0].body)
  } else {
    assert.notEqual(observed.submissions[1].id, observed.submissions[0].id)
    assert.equal(observed.submissions[1].quote, (mode === 'price' ? 'b' : 'a').repeat(64))
  }
  await page.close()
}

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

async function independentQuote(browser, slowModel) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true })
  let release
  const held = new Promise(resolve => { release = resolve })
  const requests = new Set()
  let sends = 0
  const fast = slowModel === nano ? model : nano
  await page.route('**/api/**', async route => {
    const req = route.request()
    const { pathname } = new URL(req.url())
    if (pathname === '/api/auth/bootstrap-v2') return route.fulfill({ json: { installation_id: 'pza-quote-test', anonymous_id: 'pza-quote-test' } })
    if (['/api/me-v2', '/api/auth/session/refresh-v2'].includes(pathname)) return route.fulfill({ json: {
      internal_user_id: 'pza-quote-account', profile: { display_name: 'Synthetic IZO' }, account: { role: 'user', plan: 'plus', token_balance: 100 },
    } })
    if (pathname === '/api/phone/v1/platform') return route.fulfill({ json: platform })
    if (pathname === '/api/generate') {
      if (!req.headers()['x-izo-image-quote-only']) { sends++; return route.fulfill({ status: 500, json: {} }) }
      const id = req.postDataJSON().modelProfile
      requests.add(id)
      if (id === slowModel) await held
      return route.fulfill({ json: { model: id, unit: 'image', quote: 'f'.repeat(64), priceRub: id === nano ? '4.84' : '4.01', tokens: 9 } })
    }
    return route.fulfill({ json: { ok: true, items: [] } })
  })
  try {
    await page.goto(origin + '/phone/image', { waitUntil: 'domcontentloaded' })
    const button = page.getByRole('button', { name: 'Изображения · Польза ИИ' })
    await button.click({ timeout: 5000 })
    await page.getByText('Модель: ' + (fast === nano ? 'Nano Banana' : 'Seedream 4'), { exact: true }).waitFor({ timeout: 2000 })
    assert.deepEqual(requests, new Set([model, nano]))
    assert.equal(await page.getByLabel('Модель изображения').count(), 0)
    release()
    const picker = page.getByLabel('Модель изображения')
    await picker.waitFor({ timeout: 2000 })
    assert.equal(await picker.inputValue(), fast, 'later quote must not replace the visible chosen model')
    assert.equal(await page.getByText(/4,01|4,84/).count(), 0)
    assert.equal(sends, 0)
    console.log('INDEPENDENT_PHONE_QUOTE_OK', slowModel)
  } finally { release(); await page.close() }
}

try {
  await ready()
  const browser = await chromium.launch()
  try {
    for (const mode of ['guest', 'offline', 'lost', 'unknown422', 'price', 'multiline', 'long', 'nano-lost', 'nano-locked']) await scenario(browser, mode)
    await independentQuote(browser, nano)
    await independentQuote(browser, model)
    console.log('POLZA_IMAGE_STUDIO_BROWSER_OK guest offline durable retry unknown 422 changed quote invalid multiline and long corrected gallery preview')
  } finally { await browser.close() }
} finally { child.kill() }
