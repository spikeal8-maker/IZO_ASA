// IZO-POLZA-ROW-QUOTE-REVISION-001: defect #407 regression at 390px width.
// Isolated fake admin API only: no provider, no credentials, no paid calls,
// no live network. Covers: catalog refresh re-reads the exact media policy
// without remount (supplierRub null -> 3.00, unsaved Mini/Show selection and
// focus preserved), one intentional Apply, a separate 3.00 -> 4.00 quote that
// never auto-saves the price, and the same read-only behavior under backend
// settings revision drift.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const port = '5283'
const origin = 'http://127.0.0.1:' + port
const cwd = fileURLToPath(new URL('.', import.meta.url))
const vite = fileURLToPath(new URL('./node_modules/vite/bin/vite.js', import.meta.url))
const child = spawn(process.execPath, [vite, 'preview', '--host', '127.0.0.1', '--port', port, '--strictPort'], { cwd, stdio: 'ignore' })

async function ready() {
  const end = Date.now() + 20000
  while (Date.now() < end) {
    if (child.exitCode !== null) throw Error('Vite preview exited before readiness')
    const document = await fetch(origin).then((r) => r.ok ? r.text() : '', () => '')
    const label = process.env.FRONTEND_BUILD_LABEL
    if (document && (!label || document.includes('content="' + label + '"'))) return
    await new Promise((resolve) => setTimeout(resolve, 200))
  }
  throw Error('Vite preview did not start')
}

const json = (body, status = 200) => ({ status, contentType: 'application/json', body: JSON.stringify(body) })
const me = {
  internal_user_id: 'quote-revision',
  profile: { display_name: 'Синтетика', public_user_code: 'WEB-QUOTE' },
  account: { role: 'admin', plan: 'admin', token_balance: 100 },
}

const model = 'polza:bytedance/seedream-4', upstreamId = model.replace('polza:', ''), label = 'Seedream 4'
const rowFixture = { id: model, upstreamId, name: label, supplier: 'Polza', modelType: 'image', group: 'image',
  currency: 'RUB', pricingVerified: true, pricingConditional: false }

try {
  await ready()
  const browser = await chromium.launch()
  try {
    const viewport = { width: 390, height: 844 }
    let catalogRevision = 1, policyRevision = 'a', supplier = null, settingsRevision = 1
    let writes = 0, policyReads = 0, paidCalls = 0, lastAttempt = null
    let refreshedSupplier = '3.00'
    let policy = { enabled: false, plans: [], retailRub: '' }
    const page = await browser.newPage({ viewport })
    await page.route('**/api/**', (route) => {
      const req = route.request(), path = new URL(req.url()).pathname
      const send = (body, status = 200) => route.fulfill(json(body, status))
      if (path.endsWith('/generate')) { paidCalls++; return send({}, 501) }
      if (path === '/api/auth/bootstrap-v2') return send({ installation_id: 'qa', anonymous_id: 'qa' })
      if (path === '/api/me-v2' || path === '/api/auth/session/refresh-v2') return send(me)
      if (path === '/api/admin/polza/settings') return send({ configured: true, targetMarginBps: 4000, pricing: { revision: settingsRevision, rows: [] } })
      if (path === '/api/admin/polza/catalog') return send({ catalog: { revision: catalogRevision, fetchedAt: '2026-12-13T00:00:00+00:00', lastError: null, rows: [rowFixture] } })
      if (path === '/api/admin/polza/catalog/refresh') {
        // The provider catalog changed: the exact media price becomes 3.00.
        catalogRevision++
        supplier = refreshedSupplier
        return send({ catalog: { revision: catalogRevision, fetchedAt: '2026-12-13T00:00:00+00:00', lastError: null, rows: [rowFixture] } })
      }
      if (path === '/api/admin/polza/image-policy') {
        if (req.method() === 'PUT') {
          const payload = req.postDataJSON()
          lastAttempt = payload.revision
          if (payload.revision !== policyRevision) return send({ detail: 'POLZA_IMAGE_CONFIG_STALE' }, 409)
          const { repriceSupplierRub, previewQuoteRub, ...values } = payload.policy
          if (values.enabled && !policy.supplierCapRub && Number(previewQuoteRub) !== Number(supplier)) {
            return send({ detail: 'POLZA_MEDIA_SUPPLIER_PRICE_CHANGED' }, 409)
          }
          writes++
          policy = { ...values, supplierCapRub: repriceSupplierRub || supplier }
          policyRevision = 'w' + writes
          return send({ model, policy, revision: policyRevision, supplierRub: supplier, routeReady: true })
        }
        policyReads++
        return send({ model, policy, revision: policyRevision, supplierRub: supplier, routeReady: true })
      }
      return send({ ok: true })
    })
    await page.goto(origin + '/admin/models/polza', { waitUntil: 'networkidle' })
    await page.locator('nav.polza-tabs').getByRole('button', { name: /^Изображения/ }).click()
    const row = page.locator('tr.polza-media-policy-row', { hasText: upstreamId })
    const publish = row.getByRole('checkbox', { name: /На сайте:/ })
    const mini = row.getByRole('checkbox', { name: /Тариф mini:/ })
    const apply = row.getByRole('button', { name: /Применить:/ })
    await publish.waitFor()
    const buy = row.locator('td.polza-cell-buy')

    // 1. Before refresh: supplier price is unconfirmed (null) — no invented 0.
    assert.match(await row.innerText(), /Цена не подтверждена/)

    // 2. Unsaved selection Mini + «На сайте» before the refresh.
    await mini.check()
    await publish.check()
    assert.equal(writes, 0, 'checkbox selection must not write')
    // 3. «Обновить каталог»: catalog.revision changes; the mounted row must
    //    re-read the exact media policy in place — no remount, no PUT.
    await page.getByRole('button', { name: 'Обновить каталог' }).click()
    await page.getByText('Каталог обновлён без платного запроса').waitFor()
    await buy.filter({ hasText: '3.00 ₽' }).waitFor()
    assert.equal(await writes, 0, 'catalog refresh must never PUT')
    // Draft selection survives without a remount.
    assert.ok(await mini.isChecked(), 'unsaved Mini selection lost on catalog revision')
    assert.ok(await publish.isChecked(), 'unsaved Show selection lost on catalog revision')
    // In-place re-read: the row keeps the exact same checkbox DOM node (no
    // remount), so a focused control is never destroyed by the re-read.
    // (Clicking the refresh button itself moves focus to that button by design.)
    const priorCheckbox = await publish.elementHandle()
    const repeatPolicy = page.waitForResponse((res) => new URL(res.url()).pathname.endsWith('/image-policy')
      && res.request().method() === 'GET' && res.ok())
    await page.getByRole('button', { name: 'Обновить каталог' }).click()
    await repeatPolicy
    await buy.filter({ hasText: '3.00 ₽' }).waitFor()
    assert.equal(await priorCheckbox.evaluate((node) => node === document.querySelector('input[aria-label="На сайте: Seedream 4"]')), true,
      'the row control must remain the same DOM node after the in-place policy re-read')
    assert.ok(await publish.isChecked(), 'second refresh must not touch the unsaved selection')

    // A different tab changed the catalogue without notifying this mounted row.
    supplier = '3.30'
    const supplierConflict = page.waitForResponse((res) => new URL(res.url()).pathname.endsWith('/image-policy')
      && res.request().method() === 'PUT')
    await apply.click()
    const supplierReply = await supplierConflict
    assert.equal(supplierReply.status(), 409)
    assert.equal(supplierReply.request().postDataJSON().policy.previewQuoteRub, '3.00')
    await buy.filter({ hasText: '3.30 ₽' }).waitFor()
    await row.locator('.polza-cell-sell').filter({ hasText: '5.50 ₽' }).waitFor()
    assert.ok(await mini.isChecked() && await publish.isChecked(), 'price-only conflict must retain the draft')
    assert.equal(writes, 0, 'quote conflict and recovery may not apply')
    // One fresh deliberate Apply accepts the revised 40% calculation.
    await apply.click()
    await row.getByText('Настройки сохранены.').waitFor()
    assert.equal(writes, 1)
    assert.equal(policy.enabled, true)
    assert.deepEqual(policy.plans, ['mini'])
    assert.equal(policy.retailRub, '5.50')
    assert.equal(policy.supplierCapRub, '3.30')

    // 5. Separate supplier quote 3.00 -> 4.00: the row re-reads the new cost
    //    read-only and must never auto-save the price.
    refreshedSupplier = '4.00'
    await page.getByRole('button', { name: 'Обновить каталог' }).click()
    await buy.filter({ hasText: '4.00 ₽' }).waitFor()
    assert.equal(writes, 1, 'a new supplier price must never auto-save')
    assert.equal(policy.retailRub, '5.50', 'active price must not change by itself')
    assert.ok(await publish.isChecked(), 'refresh must not touch the published state')
    // Explicit re-apply of the reprice stays available (cost 4.00 at 40% -> 6.67).
    await apply.click()
    await row.getByText('Настройки сохранены.').waitFor()
    assert.equal(writes, 2)
    assert.equal(policy.retailRub, '6.67')
    assert.equal(policy.supplierCapRub, '4.00')

    // 6. Backend settings revision drift: the row keeps reading price/routeReady
    //    without automatic writes and never blind-overwrites a dirty draft.
    await publish.uncheck()
    const draftRevision = policyRevision
    settingsRevision++
    policyRevision = 'drift'
    refreshedSupplier = '4.10'
    await page.getByRole('button', { name: 'Обновить каталог' }).click()
    await buy.filter({ hasText: '4.10 ₽' }).waitFor()
    assert.equal(writes, 2, 'settings revision drift must not trigger a PUT')
    assert.equal(policy.retailRub, '6.67', 'settings drift must not change the active price')
    assert.equal(await publish.isChecked(), false, 'dirty draft must survive catalogue changes')
    const conflict = page.waitForResponse((res) => new URL(res.url()).pathname.endsWith('/image-policy')
      && res.request().method() === 'PUT')
    await apply.click()
    const reply = await conflict
    assert.equal(lastAttempt, draftRevision, 'dirty draft must not adopt an unrelated policy revision')
    assert.equal(reply.status(), 409, 'server must refuse a stale revision')
    await row.getByText(/другой вкладке/).waitFor({ timeout: 5000 })
    assert.equal(writes, 2, 'a stale draft must surface an explicit conflict, not overwrite')
    assert.equal(await publish.isChecked(), false, 'conflict must retain the unsaved draft until the operator decides')
    await row.getByRole('button', { name: 'Сбросить черновик и обновить: Seedream 4' }).click()
    await page.waitForFunction(() => document.querySelector('input[aria-label="На сайте: Seedream 4"]').checked)
    assert.equal(await row.getByText(/другой вкладке/).count(), 0, 'reset must clear the stale message')
    assert.equal(writes, 2, 'reset must be read-only and never submit a policy')
    await publish.uncheck()
    await apply.click()
    await row.getByText('Настройки сохранены.').waitFor()
    assert.equal(lastAttempt, 'drift', 'the next intentional Apply must use the reloaded revision')
    assert.equal(writes, 3)
    assert.equal(policy.enabled, false)


    assert.equal(paidCalls, 0, 'no provider or paid calls')
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), 'no horizontal overflow at 390px')
    await page.close()
    console.log('POLZA_QUOTE_REVISION_001_OK 390px null-to-3.00 in-place draft preserved one apply separate 3-to-4 read-only settings-drift no-paid')
  } finally { await browser.close() }
} finally { child.kill() }
