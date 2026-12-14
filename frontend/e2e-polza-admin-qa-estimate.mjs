// Fixture-browser acceptance for the Polza admin catalog matrix (desktop + mobile).
// Isolated fake admin API only: no provider, no credentials, no paid calls.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const port = '5292'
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

const json = (body, status = 200) => ({ status, contentType: 'application/json', body: JSON.stringify(body) })
const me = {
  internal_user_id: 'matrix-fixture',
  profile: { display_name: 'Синтетика', public_user_code: 'WEB-MATRIX' },
  account: { role: 'admin', plan: 'admin', token_balance: 100 },
}

const QA_RATES = [['1K', '3.00'], ['2K', '4.50'], ['4K', '6.75'], ['8K', '13.50']]

const catalogRows = [
  // Catalogue-only reference row: no IZO publishing control, only the admin price check.
  { id: 'polza:google/gemini-nano-banana-3', upstreamId: 'google/gemini-nano-banana-3', name: 'Nano Banana 3 Preview', modelType: 'image', group: 'image', currency: 'RUB', pricingVerified: false, pricingConditional: true, quotedUnits: null,
    catalogResolutionExample: { route: 'mie', mode: 'text_to_image', refs: 0, rates: QA_RATES.map(([resolution, amount]) => ({ resolution, amount })) } },
]

try {
  await ready()
  const browser = await chromium.launch({ headless: true })
  try {
    for (const viewport of [{ width: 1440, height: 962 }, { width: 390, height: 844 }]) {
      const label = String(viewport.width)
      let qaCalls = 0, writeCalls = 0, paidCalls = 0
      const catalogRevision = 7
      const readCatalog = () => ({ revision: catalogRevision, fetchedAt: '2026-12-14T00:00:00+00:00', lastError: null, rows: catalogRows })
      const page = await browser.newPage({ viewport })
      await page.route('**/api/**', async (route) => {
        const request = route.request()
        const path = new URL(request.url()).pathname
        if (['/api/generate', '/api/video/generate', '/api/video/polza/generate'].includes(path)) paidCalls++
        if (!['GET', 'HEAD'].includes(request.method()) && !path.includes('/auth/')) writeCalls++
        if (path === '/api/auth/bootstrap-v2') return route.fulfill(json({ installation_id: 'matrix-fixture', anonymous_id: 'matrix-fixture' }))
        if (['/api/me-v2', '/api/auth/session/refresh-v2'].includes(path)) return route.fulfill(json(me))
        if (path === '/api/admin/polza/settings') return route.fulfill(json({ configured: true, targetMarginBps: 4000, pricing: { revision: 1, rows: [] } }))
        if (path === '/api/admin/polza/catalog') return route.fulfill(json({ catalog: readCatalog() }))
        if (path === '/api/admin/polza/retail') return route.fulfill(json({ ok: true, retail: { revision: 'r', rows: {} }, routedModels: [] }))
        if (path === '/api/admin/polza/qa-image-estimate') {
          qaCalls++
          const query = new URL(request.url()).searchParams
          assert.deepEqual([...query.keys()].sort(), ['budgetRub', 'resolution', 'revision'])
          const rate = QA_RATES.find(([resolution]) => resolution === query.get('resolution'))
          assert.ok(rate, `unknown resolution ${query.get('resolution')}`)
          const stale = Number(query.get('revision')) !== catalogRevision
          const over = Number(rate[1]) > Number(query.get('budgetRub'))
          const ok = !stale && !over
          return route.fulfill(json({ canEstimate: ok, estimatedCostRub: rate[1], canDispatch: false,
            blocker: stale ? 'POLZA_QA_CATALOG_REVISION_STALE' : over ? 'POLZA_QA_OVER_BUDGET'
              : 'POLZA_QA_VENDOR_HARD_CAP_UNVERIFIED', catalogRevision }, stale ? 409 : 200))
        }
        return route.fulfill(json({ ok: true }))
      })
      await page.goto(origin + '/admin/models/polza', { waitUntil: 'networkidle' })
      const matrix = page.locator('.polza-matrix')
      await matrix.waitFor()
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Изображения/ }).click()
      // 12a. Admin price check lives inside the existing Nano Banana 3 row only.
      const qaRow = matrix.locator('tr', { hasText: 'google/gemini-nano-banana-3' })
      await qaRow.locator('.polza-image-resolution-preview summary').click()
      const qa = qaRow.locator('.polza-qa-estimate')
      const ask = qa.getByRole('button', { name: 'Проверить цену теста' })
      await ask.waitFor()
      assert.equal(await qaRow.getByRole('checkbox').count(), 0, `${label}: the reference row stays non-publishable`)
      assert.equal(await qa.getByRole('button', { name: /Платный|запуск/ }).count(), 0, `${label}: no faux paid launch button`)
      assert.match(await qa.getByText('не списание', { exact: false }).innerText(), /предел/i)
      assert.equal(qaCalls, 0, `${label}: no background estimate request`)
      const writesBefore = writeCalls
      await ask.focus()
      await ask.press('Enter')
      await qa.getByText('3.00 ₽', { exact: false }).waitFor()
      await qa.getByText('Платный запуск пока недоступен', { exact: true }).waitFor()
      assert.equal(qaCalls, 1, `${label}: exactly one explicit request`)
      // Changing size invalidates the shown answer instead of leaving it stale.
      await qa.getByRole('combobox', { name: 'Размер для проверки цены теста' }).selectOption('4K')
      await qa.getByText('3.00 ₽', { exact: false }).waitFor({ state: 'detached' })
      assert.equal(qaCalls, 1, `${label}: a size change never fires a request by itself`)
      await ask.click()
      await qa.getByText('6.75 ₽', { exact: false }).waitFor()
      // A budget below the exact price is a closed answer, never a charge.
      await qa.getByRole('textbox', { name: 'Предел расчёта цены теста, рублей' }).fill('5,00')
      await ask.click()
      await qa.getByText('6.75 ₽', { exact: false }).waitFor()
      await qa.getByText(/выше указанного предела/).waitFor()
      assert.equal(qaCalls, 3)
      // A changed revision is a conflict, not a silent success. The component
      // re-renders with the live revision, so staleness is an API contract here.
      const stale = await page.evaluate(async () => {
        const res = await fetch('/api/admin/polza/qa-image-estimate?revision=99&resolution=1K&budgetRub=100', { credentials: 'include' })
        const body = await res.json()
        return [res.status, body.blocker, body.canDispatch, body.canEstimate]
      })
      assert.deepEqual(stale, [409, 'POLZA_QA_CATALOG_REVISION_STALE', false, false])
      assert.equal(paidCalls, 0, `${label}: the price check never calls a provider`)
      assert.equal(writeCalls, writesBefore, `${label}: the price check never writes settings`)
      await page.close()
    }
    console.log('POLZA_ADMIN_QA_BROWSER_OK 1440/390 keyboard, exact rates, no writes or charges')
  } finally { await browser.close() }
} finally { child.kill() }
