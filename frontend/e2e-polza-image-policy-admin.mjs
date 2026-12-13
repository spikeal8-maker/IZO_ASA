// UI-level acceptance with an isolated fake admin API. No provider or real credentials.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const port = '5236'
const origin = 'http://127.0.0.1:' + port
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

const model = 'polza:bytedance/seedream-4'
const initial = { enabled: false, plans: [], retailRub: '', creditRub: '', supplierCapRub: '' }
let policy = initial
let revision = 'a'.repeat(64)
const requests = []
let paidCalls = 0

try {
  await ready()
  const browser = await chromium.launch()
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
    await page.route('**/api/**', async (route) => {
      const request = route.request()
      const pathname = new URL(request.url()).pathname
      if (pathname === '/api/generate') { paidCalls++; return route.fulfill({ status: 501, json: {} }) }
      if (pathname === '/api/auth/bootstrap-v2') {
        return route.fulfill({ json: { installation_id: 'pza-admin-fixture', anonymous_id: 'pza-admin-fixture' } })
      }
      if (['/api/me-v2', '/api/auth/session/refresh-v2'].includes(pathname)) {
        return route.fulfill({ json: { internal_user_id: 'admin-fixture', profile: { display_name: 'Synthetic IZO' }, account: { role: 'admin', plan: 'business', token_balance: 100 } } })
      }
      if (pathname === '/api/admin/polza/settings') return route.fulfill({ json: { configured: true, pricing: { revision: 0, rows: [] } } })
      if (pathname === '/api/admin/polza/catalog') return route.fulfill({ json: { catalog: { revision: 1, rows: [], lastError: null } } })
      if (pathname !== '/api/admin/polza/image-policy') return route.fulfill({ json: { ok: true, items: [] } })
      if (request.method() === 'PUT') {
        const payload = request.postDataJSON()
        requests.push(payload)
        if (payload.revision !== revision) return route.fulfill({ status: 409, json: { detail: 'POLZA_IMAGE_CONFIG_STALE' } })
        policy = payload.policy
        revision = (revision[0] === 'a' ? 'b' : 'c').repeat(64)
      } else assert.equal(request.method(), 'GET')
      return route.fulfill({ json: { model, policy, revision, supplierRub: '3', catalogRevision: 1, pricingObservedAt: '2026-12-11T16:00:00Z' } })
    })
    await page.goto(origin + '/admin/models/polza', { waitUntil: 'networkidle' })
    await page.locator('nav.polza-tabs').getByRole('button', { name: /^Изображения/ }).click()
    const card = page.locator('article.polza-media-access').filter({ has: page.getByRole('heading', { name: /Seedream|\u0438\u0437\u043e\u0431\u0440\u0430\u0436\u0435\u043d\u0438\u044f \u0447\u0435\u0440\u0435\u0437 \u043f\u043e\u043b\u044c\u0437\u0443/i }) }).first()
    await card.waitFor()
    await card.getByText(/Seedream 4/).waitFor()
    const active = card.getByRole('checkbox', { name: /\u043f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u0432\u044b\u0431\u0440\u0430\u043d\u043d\u044b\u043c/i })
    await card.getByText('При марже 40%:', { exact: false }).waitFor()
    await card.getByRole('button', { name: 'Подставить расчёт' }).click()
    assert.equal(requests.length, 0, 'margin proposal must not publish the offer')
    const plus = card.getByRole('checkbox', { name: /\u043f\u043b\u044e\u0441/i })
    const retail = card.getByRole('textbox', { name: /\u0446\u0435\u043d\u0430 \u0438\u0437\u043e\u0431\u0440\u0430\u0436\u0435\u043d\u0438\u044f/i })
    assert.equal(await retail.inputValue(), '5.00', '3 ₽ at 40% margin must recommend exactly 5.00 ₽ (two decimals, kopeck ceiling)')
    const credit = card.getByRole('textbox', { name: /\u0446\u0435\u043d\u0430 \u043e\u0434\u043d\u043e\u0433\u043e \u043a\u0440\u0435\u0434\u0438\u0442\u0430/i })
    const cap = card.getByRole('textbox', { name: /\u043c\u0430\u043a\u0441\u0438\u043c\u0430\u043b\u044c\u043d\u0430\u044f \u0446\u0435\u043d\u0430 \u043f\u043e\u0441\u0442\u0430\u0432\u0449\u0438\u043a\u0430/i })
    assert.equal(await active.isChecked(), false)
    await active.check()
    await plus.check()
    await retail.fill('4.01')
    page.once('dialog', (dialog) => void dialog.dismiss())
    await page.locator('nav.polza-tabs').getByRole('button', { name: /^Текст/ }).click()
    assert.equal(await retail.inputValue(), '4.01', 'declining navigation must preserve the draft')
    assert.match(page.url(), /polzaType=image/)
    assert.equal(await card.locator('details[open]').count(),0,'visibility and tariff must not open the terms')
    await card.locator('details.polza-media-terms > summary').click()
    await credit.fill('0.5')
    await cap.fill('3')
    assert.equal(requests.length, 0)
    await card.getByText('Черновик · не применён', {exact:true}).waitFor()
    await card.getByText('Сохранено: показ выключен', {exact:true}).waitFor()
    await retail.press('Enter')
    await page.waitForTimeout(260)
    assert.equal(requests.length, 0, 'Enter must not publish a media policy')
    await retail.fill('bad-price')
    await card.getByRole('button', {name: 'Сохранить и включить', exact:true}).click()
    assert.equal(requests.length, 0, 'invalid retail input must not dispatch')
    await retail.fill('4.01')
    await card.getByRole('button', { name: /\u0441\u043e\u0445\u0440\u0430\u043d\u0438\u0442\u044c \u0438 \u0432\u043a\u043b\u044e\u0447\u0438\u0442\u044c/i }).click()
    await card.getByRole('status').filter({ hasText: /\u0441\u043e\u0445\u0440\u0430\u043d/iu }).waitFor()
    assert.deepEqual(requests[0], { revision: 'a'.repeat(64), policy: { enabled: true, plans: ['plus'], retailRub: '4.01', creditRub: '0.5', supplierCapRub: '3' } })

    await page.reload({ waitUntil: 'networkidle' })
    assert.equal(await active.isChecked(), true)
    await card.getByText('Сохранено: показ включён', {exact:true}).waitFor()
    assert.equal(await card.getByText('Черновик · не применён', {exact:true}).count(), 0)
    assert.equal(await retail.inputValue(), '4.01')
    assert.equal(await plus.isChecked(), true)
    revision = 'd'.repeat(64)
    await active.uncheck()
    await card.getByRole('button', { name: /\u0441\u043e\u0445\u0440\u0430\u043d\u0438\u0442\u044c \u043d\u0430\u0441\u0442\u0440\u043e\u0439\u043a\u0438/i }).click()
    await card.getByRole('status').filter({ hasText: /\u0434\u0440\u0443\u0433\u043e\u0439 \u0432\u043a\u043b\u0430\u0434\u043a\u0435/i }).waitFor()
    assert.equal(policy.enabled, true)
    await card.locator('details.polza-media-terms > summary').click()
    await card.getByRole('button', { name: /\u0437\u0430\u0433\u0440\u0443\u0437\u0438\u0442\u044c \u043d\u0430\u0441\u0442\u0440\u043e\u0439\u043a\u0438 \u0441\u043d\u043e\u0432\u0430/i }).click()
    await card.getByRole('status').waitFor({ state: 'hidden' })
    assert.equal(await active.isChecked(), true)
    await active.uncheck()
    await card.getByRole('button', { name: /\u0441\u043e\u0445\u0440\u0430\u043d\u0438\u0442\u044c \u043d\u0430\u0441\u0442\u0440\u043e\u0439\u043a\u0438/i }).click()
    await card.getByRole('status').filter({ hasText: /\u0432\u044b\u043a\u043b\u044e\u0447\u0435\u043d\u044b/i }).waitFor()
    assert.equal(policy.enabled, false)
    assert.equal(requests.length, 3)
    assert.equal(paidCalls, 0)
    console.log('POLZA_IMAGE_ADMIN_BROWSER_OK prices plans default off stale revision disable no generation')
  } finally { await browser.close() }
} finally { child.kill() }
