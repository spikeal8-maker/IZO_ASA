// Fixture-browser acceptance for the Polza admin route load resiliency and
// publishable-row prominence (desktop + 390px). Isolated fake admin API only:
// no provider, no credentials, no paid calls.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { setTimeout as delay } from 'node:timers/promises'
import { chromium } from 'playwright'

const port = '5253'
const origin = 'http://127.0.0.1:' + port
const cwd = fileURLToPath(new URL('.', import.meta.url))
const vite = fileURLToPath(new URL('./node_modules/vite/bin/vite.js', import.meta.url))
const child = spawn(process.execPath, [vite, 'preview', '--host', '127.0.0.1', '--port', port, '--strictPort'], { cwd, stdio: 'ignore' })

async function ready() {
  const end = Date.now() + 20000
  while (Date.now() < end) {
    if (await fetch(origin).then((r) => r.ok, () => false)) return
    await delay(200)
  }
  throw Error('Vite preview did not start')
}

const json = (body, status = 200) => ({ status, contentType: 'application/json', body: JSON.stringify(body) })
const me = {
  internal_user_id: 'load-fixture',
  profile: { display_name: 'Синтетика', public_user_code: 'WEB-LOAD' },
  account: { role: 'admin', plan: 'admin', token_balance: 100 },
}

const catalogRows = [
  // Exact supported publishing rows (vetted backend ids) plus catalogue-only rows.
  { id: 'polza:bytedance/seedream-4', upstreamId: 'bytedance/seedream-4', name: 'Seedream 4', supplier: 'bytedance', modelType: 'image', group: 'image', pricingVerified: false, quotedUnits: [{ unit: 'per_request', amount: '3.40' }] },
  { id: 'polza:google/gemini-2.5-flash-image', upstreamId: 'google/gemini-2.5-flash-image', name: 'Nano Banana', supplier: 'google', modelType: 'image', group: 'image', pricingVerified: false, quotedUnits: [{ unit: 'per_request', amount: '2.90' }] },
  { id: 'polza:grok-imagine-video-1-5', upstreamId: 'grok-imagine-video-1-5', name: 'Grok Imagine Video', supplier: 'xai', modelType: 'video', group: 'video', pricingVerified: true, quotedUnits: [{ unit: 'video_per_second', amount: '0.4' }], catalogVideoDurationExample: { route:'mie', mode:'text_to_video', refs:0, minSeconds:1, maxSeconds:15,
    rates:[{resolution:'480p',rubPerSecond:'1.62'},{resolution:'720p',rubPerSecond:'3.0375'}] } },
  { id: 'polza:acme/vid', upstreamId: 'acme/vid', name: 'Acme Video', supplier: 'acme', modelType: 'video', group: 'video', pricingVerified: true, quotedUnits: [{ unit: 'video_per_second', amount: '0.5' }] },
  { id: 'polza:deepseek/v4-chat', upstreamId: 'deepseek/v4-chat', name: 'DeepSeek V4', supplier: 'deepseek', modelType: 'chat', group: 'text', pricingConditional: false, currency: 'RUB', inputPerMillionRub: '7.50', outputPerMillionRub: '22.50', pricingVerified: true, quotedUnits: null },
  { id: 'polza:acme/unrouted', upstreamId: 'acme/unrouted', name: 'Unrouted', modelType: 'chat', group: 'text', currency: 'RUB', inputPerMillionRub: '3', outputPerMillionRub: '5', pricingVerified: true, pricingConditional: false },
  { id: 'polza:openai/gpt-6-luna', upstreamId: 'openai/gpt-6-luna', name: 'GPT-6 Luna', modelType: 'chat', group: 'text', currency: 'RUB', inputPerMillionRub: '6.26', outputPerMillionRub: '31.32', pricingVerified: true, pricingConditional: true },
  { id: 'polza:acme/tiers', upstreamId: 'acme/tiers', name: 'Fixture Tier Image', modelType: 'image', group: 'image', currency: 'RUB', pricingConditional: true, catalogSupplierRates: [
    { unit: 'tier_parameter', amount: '3.00', conditions: ['image_resolution=1K'] },
    { unit: 'tier_parameter', amount: '13.50', conditions: ['image_resolution=8K'] },
  ] },
  { id: 'polza:google/gemini-nano-banana-3', upstreamId: 'google/gemini-nano-banana-3', name: 'Nano Banana 3 Preview', modelType: 'image', group: 'image', currency: 'RUB', pricingConditional: true,
    catalogResolutionExample: { route: 'mie', mode: 'text_to_image', refs: 0,
      rates: ['1K','2K','4K','8K'].map((resolution, index) => ({ resolution, amount: ['3.00','4.50','6.75','13.50'][index] })) } },
  { id: 'polza:acme/bare', upstreamId: 'acme/bare', name: 'Bare', supplier: 'acme', modelType: null, group: 'other', pricingVerified: false },
]

let paidCalls = 0
let catalogCalls = 0
let catalogMode = 'ok' // 'ok' | 'hang'
let retailMode = 'ok'

try {
  await ready()
  const browser = await chromium.launch()
  try {
    for (const viewport of [{ width: 1440, height: 960 }, { width: 390, height: 844 }]) {
      const label = viewport.width <= 480 ? 'mobile' : 'desktop'
      catalogMode = 'ok'
      retailMode = 'ok'
      catalogCalls = 0
      const page = await browser.newPage({ viewport })
      let slowNext = false, settingsDown = false, providerRefreshes = 0
      const seed = 'polza:bytedance/seedream-4'
      const deepseek = 'polza:deepseek/v4-chat'
      const savedText = { enabled: true, plans: ['pro'], retailInRub: '12.25', retailOutRub: '30', creditRub: '0.1', maxInputTokens: 1000, maxOutputTokens: 500, maxReserveMilli: 100000 }
      let textPolicy = savedText, textWrites = 0, routeGone = false
      let seedReady = false, seedWrites = 0
      let seedPolicy = { enabled: false, plans: [], retailRub: '' }
      await page.route('**/api/**', async (route) => {
        const request = route.request()
        const pathname = new URL(request.url()).pathname
        if (['/api/generate', '/api/video/generate', '/api/video/polza/generate', '/api/admin/polza/key/check'].includes(pathname)) { paidCalls++; return route.fulfill(json({}, 501)) }
        if (pathname === '/api/auth/bootstrap-v2') return route.fulfill(json({ installation_id: 'load-fixture', anonymous_id: 'load-fixture' }))
        if (['/api/me-v2', '/api/auth/session/refresh-v2'].includes(pathname)) return route.fulfill(json(me))
        if (pathname === '/api/admin/polza/settings') return route.fulfill(settingsDown ? json({ detail: 'QA_SETTINGS_DOWN' }, 503) : json({ configured: true, targetMarginBps: 4000, pricing: { revision: 1, rows: [] } }))
        if (pathname === '/api/admin/polza/health') return route.fulfill(json({ configured: true, status: 'OK', checkedAt: '2026-12-13T00:00:00+00:00', stale: false, verified: true, balanceRub: { amount: '100.00000000', available: '100.00000000' } }))
        if (pathname === '/api/admin/polza/catalog' && request.method() === 'GET') {
          catalogCalls++
          if (slowNext) { slowNext = false; await delay(1500); return route.fulfill(json({ catalog: { revision: 3, fetchedAt: '2026-12-13T00:00:00+00:00', lastError: null, rows: catalogRows } })) }
          if (catalogMode === 'hang') return
          return route.fulfill(json({ catalog: { revision: 3, fetchedAt: '2026-12-13T00:00:00+00:00', lastError: null, rows: catalogRows } }))
        }
        if (pathname === '/api/admin/polza/catalog/refresh') { providerRefreshes++; return }
        if (pathname === '/api/admin/polza/retail') {
          if (retailMode === 'reject') return route.fulfill(json({ detail: 'boom' }, 500))
          if (request.method() === 'PUT') {
            assert.deepEqual(request.postDataJSON(), { revision: 'rev-0', modelId: deepseek,
              entry: { enabled: false, plans: savedText.plans, retailInRub: savedText.retailInRub, retailOutRub: savedText.retailOutRub } })
            textPolicy = { ...savedText, enabled: false }
            textWrites++
          }
          return route.fulfill(json({ ok: true, routedModels: routeGone ? [] : [deepseek, 'polza:openai/gpt-6-luna'],
            retail: { revision: 'rev-' + textWrites, rows: { [deepseek]: textPolicy } } }))
        }
        if (pathname.includes('-policy')) {
          const model = new URL(request.url()).searchParams.get('model') || (pathname.endsWith('/image-policy') ? seed : 'polza:grok-imagine-video-1-5')
          if (model === seed) {
            if (request.method() === 'PUT') {
              const { revision, policy } = request.postDataJSON()
              assert.equal(revision, 'seed-0')
              const { previewQuoteRub, ...stored } = policy
              assert.equal(previewQuoteRub, '3.00')
              assert.deepEqual(stored, { enabled: true, plans: ['mini'], retailRub: '5.00' })
              seedPolicy = stored
              seedWrites++
            } else if (!seedReady) return route.fulfill(json({ detail: 'FIXTURE_ROW_OFFLINE' }, 503))
            return route.fulfill(json({ ok: true, model, revision: 'seed-' + seedWrites, policy: seedPolicy, supplierRub: '3.00', routeReady: true }))
          }
          return route.fulfill(json({ ok: true, model, revision: 'r', policy: { enabled: false, plans: [], retailRub: '' }, supplierRub: '0.40', maximumKnownRub: '0.40' }))
        }
        return route.fulfill(json({ ok: true }))
      })

      await page.goto(origin + '/admin/models/polza', { waitUntil: 'domcontentloaded' })

      // 1. The route never sticks on the outer Suspense fallback forever:
      //    either the page renders or a visible recovery state appears.
      const heading = page.getByRole('heading', { name: 'Каталог моделей и цен Polza AI' })
      await heading.waitFor({ timeout: 15000 })
      const stuck = await page.getByText('Загружаем модели...', { exact: false }).count()
      assert.equal(stuck, 0, `${label}: forced Polza route stayed on the generic lazy fallback`)

      // 2. Supported publishing rows lead their category; catalogue-only rows
      //    stay noninteractive.
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Видео/ }).click()
      const videoTable = page.locator('.polza-matrix tbody').first()
      const videoIds = await videoTable.locator('td.polza-cell-model small').allInnerTexts()
      const firstDataRow = videoTable.locator('tr').filter({ has: page.locator('td.polza-cell-model') }).first()
      assert.ok((await firstDataRow.innerText()).includes('grok-imagine-video-1-5'), `${label}: supported video row is not first in its tab`)
      const exampleVideo = firstDataRow.locator('.polza-video-duration-preview')
      await exampleVideo.locator('summary').click()
      await exampleVideo.locator('select').selectOption('5')
      const video480 = exampleVideo.locator('div').filter({ hasText: '480p' })
      const video720 = exampleVideo.locator('div').filter({ hasText: '720p' })
      assert.match(await video480.innerText(), /8\.10 ₽[\s\S]*13\.50 ₽/)
      assert.match(await video720.innerText(), /15\.19 ₽[\s\S]*25\.32 ₽/)
      assert.equal(paidCalls, 0)
      void videoIds
      const acmeVideo = page.locator('tr', { hasText: 'acme/vid' })
      await acmeVideo.waitFor()
      assert.equal(await acmeVideo.locator('input[type="checkbox"]').count(), 0, `${label}: catalogue-only video row must not offer checkboxes`)
      await acmeVideo.getByText('Не подключена к генерации в ИЗО').first().waitFor()
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Изображения/ }).click()
      const imageFirst = page.locator('.polza-matrix tbody').first().locator('tr').filter({ has: page.locator('td.polza-cell-model') }).first()
      assert.ok(/(seedream|gemini)/.test(await imageFirst.innerText()), `${label}: supported image row is not first in its tab`)
      const example = page.locator('tr', { hasText: 'Nano Banana 3 Preview' })
      await example.locator('.polza-image-resolution-preview summary').click()
      for (const [resolution, retail] of [['1K','5.00'],['2K','7.50'],['4K','11.25'],['8K','22.50']]) {
        assert.match(await example.locator('.polza-image-resolution-preview > div:not(.polza-qa-estimate)').filter({ hasText: resolution }).innerText(), new RegExp(retail.replace('.', '\\.')))
      }
      const exampleMargin = page.getByRole('textbox', { name: 'Целевая маржа, процентов' })
      await exampleMargin.fill('50')
      await example.locator('.polza-image-resolution-preview').getByText('9.00', { exact: false }).waitFor()
      await exampleMargin.fill('40')
      assert.equal(await example.locator('input[type="checkbox"]').count(), 0)
      assert.equal(paidCalls, 0)
      const seedRow = page.locator('tr.polza-media-policy-row', { hasText: 'bytedance/seedream-4' })
      const retryRow = seedRow.getByRole('button', { name: /^Повторить загрузку настроек:/ })
      await retryRow.waitFor({ timeout: 12000 })
      const publish = seedRow.getByRole('checkbox', { name: /^На сайте:/ })
      const mini = seedRow.getByRole('checkbox', { name: /^Тариф mini:/ })
      const apply = seedRow.getByRole('button', { name: /^Применить:/ })
      assert.equal(await publish.count(), 0, `${label}: failed policy must not imply saved settings`)
      seedReady = true
      await retryRow.click()
      await publish.waitFor()
      await mini.check()
      await publish.check()
      assert.equal(seedWrites, 0, `${label}: selecting checkboxes must not save yet`)
      await apply.click()
      await seedRow.getByText('Настройки сохранены.', { exact: true }).waitFor()
      assert.equal(seedWrites, 1, `${label}: exact Seedream row must save only once`)
      await page.reload({ waitUntil: 'domcontentloaded' })
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Изображения/ }).click()
      await publish.waitFor()
      assert.ok(await publish.isChecked() && await mini.isChecked() && await apply.isDisabled(), `${label}: exact Seedream settings lost on reload`)
      console.log('POLZA_EXACT_SEEDREAM_ROW_FIXTURE_PASS ' + label)


      // 3. Slow catalogue: a visible loading state, then the matrix.
      slowNext = true
      await page.reload({ waitUntil: 'domcontentloaded' })
      await page.getByText('Загружаем каталог моделей Polza AI…').waitFor({ timeout: 5000 })
      await page.locator('nav.polza-tabs').waitFor({ timeout: 15000 })
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Текст/ }).click()
      await page.locator('tr', { hasText: 'deepseek/v4-chat' }).waitFor()

      // 4. Stalled catalogue GET: bounded visible failure with a single explicit
      //    non-billing retry; retry recovers to the real matrix.
      catalogMode = 'hang'
      await page.reload({ waitUntil: 'domcontentloaded' })
      const failure = page.locator('.polza-load-failure')
      await failure.waitFor({ timeout: 15000 })
      assert.equal(await failure.getAttribute('role'), 'alert')
      await failure.getByRole('button', { name: 'Повторить загрузку страницы' }).waitFor()
      assert.ok(!(await page.locator('.polza-matrix').count()), `${label}: failed catalog must not silently render an empty matrix`)
      await page.screenshot({ path: `visual-out/polza-load-failure-${viewport.width}.png`, fullPage: true })
      catalogMode = 'ok'
      await page.locator('.polza-catalog-sync').getByRole('button', { name: 'Повторить загрузку каталога' }).click()
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Текст/ }).click()
      assert.equal(providerRefreshes, 0, `${label}: catalog retry must use only GET`)
      await page.locator('tr', { hasText: 'deepseek/v4-chat' }).waitFor({ timeout: 15000 })
      assert.equal(await failure.count(), 0, `${label}: retry did not clear the failure state`)

      settingsDown = true
      await page.reload({ waitUntil: 'domcontentloaded' })
      await failure.getByRole('button', { name: 'Повторить загрузку страницы' }).waitFor()
      const margin = page.getByRole('textbox', { name: 'Целевая маржа, процентов' })
      await margin.fill('37')
      settingsDown = false
      await failure.getByRole('button', { name: 'Повторить загрузку страницы' }).click()
      await failure.waitFor({ state: 'detached' })
      assert.equal(await margin.inputValue(), '37', `${label}: settings retry must preserve unsaved margin`)

      // 5. Rejected retail GET keeps the catalog usable and shows the
      //    controls failure with its own explicit retry.
      retailMode = 'reject'
      await page.reload({ waitUntil: 'domcontentloaded' })
      await page.locator('tr', { hasText: 'deepseek/v4-chat' }).waitFor({ timeout: 15000 })
      await failure.waitFor({ timeout: 15000 })
      const retailRetry = failure.getByRole('button', { name: /публикаци/ })
      await retailRetry.waitFor()
      retailMode = 'ok'
      await retailRetry.click()
      await failure.waitFor({ state: 'detached', timeout: 15000 })
      await page.locator('tr', { hasText: 'deepseek/v4-chat' }).locator('input[aria-label^="На сайте:"]').waitFor({ timeout: 15000 })

      // Verify routing and purchase state through real DOM controls without a paid request.
      const plain = page.locator('tr', { hasText: 'acme/unrouted' })
      const luna = page.locator('tr', { hasText: 'openai/gpt-6-luna' })
      await plain.getByText('Модель не подключена к ИЗО', { exact: true }).waitFor()
      await luna.getByText('Расчёт продажи не настроен', { exact: true }).waitFor()
      const buying = luna.locator('.polza-cell-buy')
      await buying.getByTitle('6.26 ₽ · базовая ставка каталога').waitFor()
      assert.match(await buying.innerText(), /31\.32 ₽/)
      assert.match(await buying.innerText(), /базовая/)
      assert.doesNotMatch(await luna.locator('.polza-cell-sell').innerText(), /₽/)
      assert.equal(await plain.getByRole('checkbox').count(), 0)
      assert.equal(await luna.getByRole('checkbox').count(), 0)
      await page.getByRole('button', { name: /^Изображения/ }).click()
      const tiers = page.locator('tr', { hasText: 'acme/tiers' })
      const schedule = tiers.locator('.polza-cell-buy details')
      await schedule.getByText(/3\.00 ₽.*13\.50 ₽/).click()
      await schedule.getByText(/image_resolution=1K/).waitFor()
      assert.match(await schedule.innerText(), /image_resolution=8K/)
      assert.doesNotMatch(await tiers.locator('.polza-cell-sell').innerText(), /₽/)
      assert.equal(await tiers.getByRole('checkbox').count(), 0)
      await page.getByRole('button', { name: /^Текст/ }).click()
      routeGone = true
      await page.reload({ waitUntil: 'domcontentloaded' })
      const stale = page.locator('tr', { hasText: 'deepseek/v4-chat' })
      await luna.getByText('Модель не подключена к ИЗО', { exact: true }).waitFor()
      const check = stale.getByRole('checkbox', { name: 'На сайте: DeepSeek V4' })
      await check.waitFor()
      assert.equal(await check.isChecked(), true)
      assert.equal(await stale.getByRole('checkbox').count(), 1)
      const staleSale = stale.locator('.polza-cell-sell')
      assert.equal(await staleSale.getByTitle('Действующая цена', { exact: true }).count(), 0)
      assert.equal(await staleSale.getByText('Сохранена, не действует', { exact: true }).count(), 2)
      assert.equal(await stale.getByRole('button', { name: /^Применить/ }).count(), 0)
      await check.uncheck()
      assert.equal(textWrites, 0)
      await stale.getByRole('button', { name: 'Применить только доступ' }).click()
      await check.waitFor({ state: 'detached' })
      assert.equal(textWrites, 1)
      assert.deepEqual(textPolicy, { ...savedText, enabled: false })

      // 6. No overflow and no paid calls at either viewport.
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true, `${label}: horizontal overflow`)
      assert.equal(paidCalls, 0, `${label}: no paid or external calls`)
      assert.ok(catalogCalls > 0, `${label}: catalog was never requested`)
      await page.close()
    }
    console.log('POLZA_ADMIN_LOAD_RECOVERY_OK visible-failure single-retry publishable-first desktop-mobile no-paid-calls')
  } finally { await browser.close() }
} finally { child.kill() }
