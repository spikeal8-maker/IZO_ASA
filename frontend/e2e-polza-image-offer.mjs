import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const port = '5227'
const origin = 'http://127.0.0.1:' + port
const model = 'polza:bytedance/seedream-4'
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
  const invalidPrompt = mode === 'long' ? 'x'.repeat(1201) : 'Green\nsquare'
  const rejectedPrompt = mode === 'multiline' || mode === 'long'
  const uncertain = mode === 'lost' || mode === 'unknown422'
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
      assert.equal(body.modelProfile, model)
      if (headers['x-izo-image-quote-only']) {
        observed.previews++
        if (mode === 'offline') return route.fulfill({ status: 503, json: { detail: 'POLZA_IMAGE_DISABLED' } })
        return route.fulfill({ json: { model, unit: 'image', quote: priceRevision.repeat(64), priceRub: priceRevision === 'a' ? '4.01' : '5.01', tokens: priceRevision === 'a' ? 9 : 11 } })
      }
      observed.submissions.push({ body, id: headers['idempotency-key'], quote: headers['x-izo-image-quote'] })
      if (mode === 'price' && observed.submissions.length === 1) {
        priceRevision = 'b'
        return route.fulfill({ status: 409, json: { detail: 'POLZA_IMAGE_QUOTE_CHANGED' } })
      }
      if (rejectedPrompt && observed.submissions.length === 1) {
        assert.equal(body.prompt, invalidPrompt)
        return route.fulfill({ status: 422, json: { detail: 'POLZA_IMAGE_INVALID_REQUEST' } })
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
    assert.equal(observed.previews, mode === 'guest' ? 0 : 1)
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
  await page.getByText(/4,01/).waitFor()
  assert.equal(observed.submissions.length, 0)
  await page.getByRole('button', { name: 'Создать через Пользу ИИ' }).click()
  if (rejectedPrompt) {
    await page.getByRole('status').filter({ hasText: /1200/ }).waitFor()
    assert.equal(observed.submissions.length, 1)
    if (mode === 'multiline') {
      await page.reload({ waitUntil: 'networkidle' })
      await offer.click()
    }
    await prompt.fill('Green square')
    await page.getByRole('button', { name: 'Создать через Пользу ШИ' }).click()
  } else if (uncertain) {
    await page.getByText(/Не получено подтверждение/).waitFor()
    await page.reload({ waitUntil: 'networkidle' })
    await offer.click()
    await prompt.fill('Changed description')
    const retry = page.getByRole('button', { name: 'Проверить тот же запрос' })
    await retry.click()
    await page.getByText(/Верните исходное описание/).waitFor()
    assert.equal(observed.submissions.length, 1)
    await prompt.fill('Green square')
    await retry.click()
  } else {
    await page.getByText(/Цена изменилась/).waitFor()
    await page.getByText(/5,01/).waitFor()
    assert.equal(observed.submissions.length, 1)
    await page.getByRole('button', { name: 'Создать через Пользу ИИ' }).click()
  }
  await page.waitForFunction(() => Array.from(document.querySelectorAll('.preview-panel img')).some((img) => img.complete && img.naturalWidth && img.src.startsWith('data:image/png')))
  assert.equal(observed.submissions.length, 2)
  assert.ok(observed.polls >= 1)
  assert.equal(await page.locator('.iv3-history-video-preview').count(), 0)
  assert.equal(observed.submissions[0].body.prompt, rejectedPrompt ? invalidPrompt : 'Green square')
  assert.equal(observed.submissions[1].body.prompt, 'Green square')
  if (uncertain) {
    assert.equal(observed.submissions[1].id, observed.submissions[0].id)
    assert.deepEqual(observed.submissions[1].body, observed.submissions[0].body)
  } else {
    assert.notEqual(observed.submissions[1].id, observed.submissions[0].id)
    assert.equal(observed.submissions[1].quote, (mode === 'price' ? 'b' : 'a').repeat(64))
  }
  await page.close()
}

try {
  await ready()
  const browser = await chromium.launch()
  try {
    for (const mode of ['guest', 'offline', 'lost', 'unknown422', 'price', 'multiline', 'long']) await scenario(browser, mode)
    console.log('POLZA_IMAGE_STUDIO_BROWSER_OK guest offline durable retry unknown 422 changed quote invalid multiline and long corrected gallery preview')
  } finally { await browser.close() }
} finally { child.kill() }
