// Fixture-browser acceptance for the Polza admin catalog matrix (desktop + mobile).
// Isolated fake admin API only: no provider, no credentials, no paid calls.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const port = '5248'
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

const catalogRows = [
  { id: 'polza:deepseek/v4-chat', upstreamId: 'deepseek/v4-chat', name: 'DeepSeek V4', supplier: 'deepseek', modelType: 'chat', group: 'text', currency: 'RUB', ownedBy: 'DeepSeek', catalogDate: '2026-02-22', inputPerMillionRub: '7.50', outputPerMillionRub: '22.50', pricingVerified: true, quotedUnits: null, pricingConditional: false },
  { id: 'polza:acme/chat-b', upstreamId: 'acme/chat-b', name: 'Chat B', modelType: 'chat', group: 'text', currency: 'RUB', inputPerMillionRub: '3', outputPerMillionRub: '5', pricingVerified: true, quotedUnits: null, pricingConditional: false },
  { id: 'polza:acme/bare', upstreamId: 'acme/bare', name: 'Bare', supplier: 'acme', modelType: null, group: 'other', ownedBy: null, catalogDate: null, inputPerMillionRub: null, outputPerMillionRub: null, pricingVerified: false, quotedUnits: null, pricingConditional: false },
  { id: 'polza:acme/stt', upstreamId: 'acme/stt', name: 'STT', supplier: 'acme', modelType: 'stt', group: 'audio', ownedBy: 'Acme', catalogDate: '2026-01-15', inputPerMillionRub: null, outputPerMillionRub: null, pricingVerified: true, quotedUnits: [{ unit: 'stt_per_minute', amount: '1.25' }], pricingConditional: false },
  { id: 'polza:acme/vid', upstreamId: 'acme/vid', name: 'Video Gen', supplier: 'acme', modelType: 'video', group: 'video', ownedBy: 'Acme', catalogDate: '2026-03-01', inputPerMillionRub: null, outputPerMillionRub: null, pricingVerified: true, quotedUnits: [{ unit: 'video_per_second', amount: '0.5' }], pricingConditional: false },
]

let pricingRevision = 3
let savedPricingRows = []
const putBodies = []
let paidCalls = 0

try {
  await ready()
  const browser = await chromium.launch()
  try {
    for (const viewport of [{ width: 1440, height: 960 }, { width: 390, height: 844 }]) {
      putBodies.length = 0
      pricingRevision = 3
      savedPricingRows = []
      let targetMarginBps = 4000
      let rejectMargin = true
      let retailWrites = 0
      let currentRetail = { revision: 'rev-1', rows: { 'polza:deepseek/v4-chat': { enabled: true, plans: ['pro'], retailInRub: '12.25', retailOutRub: '30', creditRub: '0.1', maxInputTokens: 1000, maxOutputTokens: 500, maxReserveMilli: 100000 } } }
      let changedQuote = false
      let paginationFixture = false
      const pagedRows = Array.from({ length: 31 }, (_, i) => ({ ...catalogRows[1], id: 'polza:qa/page-' + i, upstreamId: 'qa/page-' + i, name: 'Page model ' + i }))
      let catalogRevision = 7
      const readCatalog = () => ({ revision: catalogRevision, fetchedAt: '2026-12-11T00:00:00+00:00', lastError: null,
        rows: (changedQuote ? catalogRows.map((row) => row.upstreamId === 'deepseek/v4-chat' ? { ...row, inputPerMillionRub: '7.51' } : row) : catalogRows)
          .concat(paginationFixture ? pagedRows : []) })
      const page = await browser.newPage({ viewport })
      await page.route('**/api/**', async (route) => {
        const request = route.request()
        const pathname = new URL(request.url()).pathname
        if (['/api/generate', '/api/video/generate', '/api/video/polza/generate'].includes(pathname)) { paidCalls++; return route.fulfill(json({}, 501)) }
        if (pathname === '/api/auth/bootstrap-v2') return route.fulfill(json({ installation_id: 'matrix-fixture', anonymous_id: 'matrix-fixture' }))
        if (['/api/me-v2', '/api/auth/session/refresh-v2'].includes(pathname)) return route.fulfill(json(me))
        if (pathname === '/api/admin/polza/settings') return route.fulfill(json({ configured: true, targetMarginBps, pricing: { revision: pricingRevision, rows: savedPricingRows } }))
        if (pathname === '/api/admin/polza/target-margin') {
          assert.equal(request.method(), 'PUT')
          if (rejectMargin) return route.fulfill(json({ detail: 'POLZA_MARGIN_UNAVAILABLE' }, 503))
          targetMarginBps = request.postDataJSON().targetMarginBps
          return route.fulfill(json({ targetMarginBps }))
        }
        if (pathname === '/api/admin/polza/catalog') return route.fulfill(json({ catalog: readCatalog() }))
        if (pathname === '/api/admin/polza/catalog/refresh') { catalogRevision++; return route.fulfill(json({ catalog: readCatalog() })) }
        if (pathname === '/api/admin/polza/retail') {
          if (request.method() === 'PUT') {
            const {revision, modelId, entry} = request.postDataJSON()
            assert.equal(revision, currentRetail.revision)
            retailWrites++
            currentRetail = { revision: 'rev-' + (retailWrites + 1), rows: { ...currentRetail.rows, [modelId]: entry } }
          }
          return route.fulfill(json({ ok: true, retail: currentRetail }))
        }
        if (pathname === '/api/admin/polza/pricing' && request.method() === 'PUT') {
          const body = request.postDataJSON()
          putBodies.push(body)
          if (body.revision !== pricingRevision) return route.fulfill(json({ detail: 'stale' }, 409))
          pricingRevision += 1
          savedPricingRows = body.rows
          return route.fulfill(json({ pricing: { revision: pricingRevision, rows: savedPricingRows } }))
        }
        if (pathname === '/api/admin/polza/image-policy' || pathname === '/api/admin/polza/video-policy') {
          return route.fulfill(json({ ok: true, model: 'x', revision: 'r', policy: { enabled: false, plans: [], retailRub: '', creditRub: '', supplierCapRub: '' }, supplierRub: null }))
        }
        return route.fulfill(json({ ok: true }))
      })
      await page.goto(origin + '/admin/models/polza', { waitUntil: 'networkidle' })
      const matrix = page.locator('.polza-matrix')
      await matrix.waitFor()
      const label = viewport.width <= 480 ? 'mobile' : 'desktop'

      // 1. Title + sync status + tabs above the fold; no manual model-ID input anywhere.
      await page.getByRole('heading', { name: 'Каталог моделей и цен Polza AI' }).waitFor()
      await page.getByText('Каталог обновлён:').first().waitFor()
      assert.equal(await page.getByLabel('Целевая маржа, процентов').inputValue(), '40')
      const tabsPosition = await page.locator('nav.polza-tabs').boundingBox()
      assert.ok(tabsPosition && tabsPosition.y < viewport.height * 0.6, 'catalogue tabs pushed below the initial viewport')
      assert.equal(await page.locator('.polza-health').getAttribute('open'), null, 'wallet details initially collapsed')
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Текст/ }).waitFor()
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Аудио/ }).waitFor()
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Видео/ }).waitFor()
      assert.equal(await page.locator('input[placeholder*="провайдер/модель"]').count(), 0, `${label}: manual model-ID input must be gone`)
      const idInputs = await page.locator('input[aria-label*="ID модели"]').count()
      assert.equal(idInputs, 0, `${label}: no manual ID inputs`)

      // 2. Connection panel collapsed behind settings; key behavior intact when opened.
      const connection = page.locator('article.polza-connection')
      await connection.getByRole('button', { name: 'настройки' }).waitFor()
      assert.equal(await connection.locator('input[type="password"]').count(), 0, `${label}: key input hidden while collapsed`)
      await connection.getByRole('button', { name: 'настройки' }).click()
      await connection.locator('input[type="password"]').waitFor()
      await connection.getByRole('button', { name: 'Сохранить ключ' }).waitFor()
      await connection.getByRole('button', { name: 'Проверить ключ' }).waitFor()
      await connection.getByRole('button', { name: 'Удалить ключ' }).waitFor()

      // 3. Compact columns: model/maker/date, verified cost in real units, active retail, state.
      const row = page.locator('tr', { hasText: 'deepseek/v4-chat' })
      await row.locator('text=DeepSeek').first().waitFor()
      await row.getByText(/2026-02-22/).waitFor()
      await row.getByText('вход 7.50 ₽/млн').first().waitFor()
      await row.getByText('выход 22.50 ₽/млн').first().waitFor()
      await row.getByText('подтверждена').waitFor()
      await row.getByText('вход: 12.5', { exact: true }).waitFor()
      assert.equal(await row.getByRole('checkbox', { name: /На сайте:/ }).isChecked(), true)
      await row.getByRole('checkbox', { name: /На сайте:/ }).uncheck()
      const toggled = page.locator('.polza-retail-editor')
      await toggled.waitFor()
      assert.equal(await row.getByRole('checkbox', { name: /На сайте:/ }).isChecked(), false)
      assert.equal(await row.getByRole('checkbox', { name: 'Тариф pro: DeepSeek V4' }).isChecked(), true)
      assert.equal(await matrix.locator('.polza-access-row, .polza-retail-editor details[open]').count(), 0)
      assert.equal(putBodies.length, 0)
      page.once('dialog', (dialog) => void dialog.accept())
      await toggled.getByRole('button', { name: 'Отмена' }).click()
      await toggled.waitFor({ state: 'detached' })
      const beforeToggle = await row.boundingBox()
      const plusToggle = row.getByRole('checkbox', { name: 'Тариф plus: DeepSeek V4' })
      await plusToggle.check()
      const afterToggle = await row.boundingBox()
      assert.ok(afterToggle.height <= beforeToggle.height + 38, 'checking a tariff must keep row compact')
      await row.getByText('Черновик · не применён', { exact: true }).waitFor()
      assert.equal(await row.getByText('включён: pro', { exact: true }).count(), 1, 'applied access stays visible while draft is checked')
      await row.locator('.polza-retail-editor summary').click()
      await row.getByLabel('Активная цена входа, ₽/млн').press('Enter')
      assert.equal(retailWrites, 0, 'an implicit submit must not apply the draft')
      await row.locator('.polza-retail-editor summary').click()
      assert.equal(retailWrites, 0, 'checkboxes are drafts until explicitly applied')
      await row.getByRole('button', { name: 'Применить доступ и цены', exact: true }).click()
      await row.locator('.polza-retail-editor').waitFor({ state: 'detached' })
      assert.equal(retailWrites, 1)
      assert.deepEqual(currentRetail.rows['polza:deepseek/v4-chat'].plans, ['plus','pro'])
      assert.equal(currentRetail.rows['polza:deepseek/v4-chat'].retailInRub, '12.25')
      const header = page.getByRole('columnheader', { name: 'Показ', exact: true })
      const headerShape = await header.evaluate((cell) => ({
        width: cell.getBoundingClientRect().width,
        height: cell.getBoundingClientRect().height,
      }))
      if (viewport.width > 600) {
        assert.ok(headerShape.width >= 84 && headerShape.height <= 72, 'display header must fit')
        assert.deepEqual(await row.locator('td').evaluateAll((cells) =>
          cells.map((cell) => getComputedStyle(cell).display)), Array(9).fill('table-cell'))
      } else {
        const card = await row.boundingBox()
        assert.ok(card && card.x >= 0 && card.x+card.width <= viewport.width+1, 'phone model card must fit viewport')
        assert.equal(await row.getByRole('checkbox').count(),6)
      }
      const sttRow = page.locator('tr', { hasText: 'acme/stt' })
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Аудио/ }).click()
      await sttRow.getByText('₽ за минуту распознавания: 1.25').waitFor()
      assert.equal(await matrix.getByRole('columnheader', { name: /Проект: вход/ }).count(), 0, 'media tabs must not reserve space for text-token price inputs')
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Видео/ }).click()
      await page.getByRole('heading', { name: 'Видео через Пользу ИИ' }).waitFor()
      assert.equal(await page.getByRole('heading', { name: 'Изображения через Пользу ИИ' }).count(), 0)
      await page.locator('tr', { hasText: 'acme/vid' }).getByText('₽ за секунду видео: 0.5').waitFor()
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Все/ }).click()
      await page.locator('tr', { hasText: 'acme/bare' }).getByText('цена не подтверждена').waitFor()

      // 4. Margin entered once; suggestions render with exact ceiling math and never invent unknown prices.
      await page.getByLabel('Целевая маржа, процентов').fill('38.77')
      await row.getByText('вход: 12.2488976').waitFor()
      await row.getByText('выход: 36.7466928').waitFor()
      await page.getByRole('button', { name: 'Сохранить маржу' }).click()
      await page.getByRole('alert').getByText(/Сохранение маржи не подтверждено/).waitFor()
      assert.equal(targetMarginBps, 4000)
      await page.getByText('Сохранено: 40%').waitFor()
      rejectMargin = false
      await page.getByRole('button', { name: 'Сохранить маржу' }).click()
      await page.getByText('Маржа сохранена. Цены для пользователей не изменены.', { exact: true }).waitFor()
      assert.equal(targetMarginBps, 3877)
      assert.equal(putBodies.length, 0)
      // media unit suggestion: 0.5 / (1 - 0.3877) = 0.8165...
      await page.locator('tr', { hasText: 'acme/vid' }).getByText('₽ за секунду видео: 0.81659318').waitFor()
      // unknown price never becomes 0 or a suggestion
      await page.locator('tr', { hasText: 'acme/bare' }).locator('.polza-cell-suggested').getByText('вход: —').waitFor()
      // Zero is a valid break-even projection; 100+ is not.
      await page.getByLabel('Целевая маржа, процентов').fill('0')
      await row.locator('.polza-cell-suggested').getByText(/^вход: 7\.5(?:0)?$/).waitFor()
      await page.getByLabel('Целевая маржа, процентов').fill('150')
      await page.getByRole('alert').filter({ hasText: 'не включая 100' }).waitFor()

      // 5. No implicit writes: edits and refresh never PUT without explicit save.
      assert.equal(putBodies.length, 0, `${label}: no writes on load/edits/refresh`)
      await page.getByRole('button', { name: 'Обновить каталог' }).click()
      await page.getByText('Каталог обновлён без платного запроса').waitFor()
      assert.equal(putBodies.length, 0, `${label}: refresh must not write`)

      // 6. Explicit save of a draft price goes through the revision endpoint; row keeps working.
      await page.getByLabel('Целевая маржа, процентов').fill('38.77')
      const applyQuote = row.getByRole('button', { name: 'Применить к проекту' })
      await applyQuote.click()
      const draftInput = row.getByLabel('Проект входа, deepseek/v4-chat')
      const draftOutput = row.getByLabel('Проект выхода, deepseek/v4-chat')
      assert.equal(await draftInput.inputValue(), '12.2488976')
      assert.equal(await draftOutput.inputValue(), '36.7466928')
      assert.equal(putBodies.length, 0)
      changedQuote = true
      await page.getByRole('button', { name: 'Обновить каталог' }).click()
      await page.getByText('Каталог изменился. Пересчитайте цены').waitFor()
      assert.equal(await draftInput.isEnabled(), false)
      assert.equal(await page.getByRole('button', { name: 'Сохранить цены ИЗО' }).count(), 0)
      await page.getByRole('button', { name: 'Сбросить устаревшие расчёты' }).click()
      assert.equal(await draftInput.inputValue(), '')
      assert.equal(putBodies.length, 0)
      changedQuote = false
      await page.getByRole('button', { name: 'Обновить каталог' }).click()
      await row.getByText('вход: 12.2488976').waitFor()
      await applyQuote.click()
      await page.getByRole('button', { name: 'Сохранить цены ИЗО' }).click()
      await page.getByText('Цены ИЗО сохранены').waitFor()
      assert.equal(putBodies.length, 1, `${label}: exactly one explicit save`)
      assert.equal(putBodies[0].revision, 3)
      assert.ok(putBodies[0].rows.some((entry) => entry.modelId === 'deepseek/v4-chat' && entry.priceIn === '12.2488976' && entry.priceOut === '36.7466928'))
      assert.deepEqual(putBodies[0].recommendations, [{ modelId:'deepseek/v4-chat', basisPoints:3877, supplierIn:'750000000', supplierOut:'2250000000' }])
      // saved value survives as projection basis after reload
      await page.reload({ waitUntil: 'networkidle' })
      await matrix.waitFor()
      assert.equal(await page.getByLabel('Целевая маржа, процентов').inputValue(), '38.77')
      const reloaded = page.locator('tr', { hasText: 'deepseek/v4-chat' })
      const savedInput = reloaded.getByLabel('Проект входа, deepseek/v4-chat')
      await page.waitForFunction(() => {
        const input = document.querySelector('input[aria-label="Проект входа, deepseek/v4-chat"]')
        return input?.value === '12.2488976'
      })
      assert.equal(await savedInput.inputValue(), '12.2488976')
      assert.equal(await page.getByRole('button', { name: 'Сохранить цены ИЗО' }).count(), 0)

      // 7. Retail access opens the existing scoped editor; unsupported rows stay visibly unavailable.
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Текст/ }).click()
      await page.locator('tr', { hasText: 'deepseek/v4-chat' }).getByRole('button', { name: 'Условия' }).click()
      await page.locator('.polza-retail-editor').waitFor()
      const editor = page.locator('.polza-retail-editor')
      await editor.getByText(/Активно:/).waitFor()
      const inputField = editor.getByLabel('Активная цена входа, ₽/млн')
      const outputField = editor.getByLabel('Активная цена выхода, ₽/млн')
      const copyDraft = editor.getByRole('button', { name: 'Скопировать из проекта цен' })
      await copyDraft.click()
      assert.equal(await inputField.inputValue(), '12.2488976', 'copy reads the saved project price after reload')
      assert.equal(await outputField.inputValue(), '36.7466928')
      await page.getByLabel('Проект входа, deepseek/v4-chat').fill('13.10')
      await copyDraft.click()
      assert.equal(await inputField.inputValue(), '13.10')
      assert.equal(await outputField.inputValue(), '36.7466928', 'untouched direction keeps its saved project price')
      assert.equal(await row.getByRole('checkbox', { name: /На сайте:/ }).isChecked(), true)
      page.once('dialog', (dialog) => void dialog.accept())
      await page.locator('tr', { hasText: 'acme/chat-b' }).getByRole('button', { name: 'Условия' }).click()
      await page.getByRole('form', { name: 'Доступ: Chat B' }).waitFor()
      assert.equal(await inputField.inputValue(), '', 'switching models clears the previous model form')
      assert.equal(await outputField.inputValue(), '')
      assert.equal(await page.locator('tr', { hasText: 'acme/chat-b' }).getByRole('checkbox', { name: /На сайте:/ }).isChecked(), false)
      await editor.getByRole('button', { name: 'Отмена' }).click()
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Аудио/ }).click()
      await page.locator('tr', { hasText: 'acme/stt' }).getByText('Только каталог').waitFor()

      // 8. Mobile: all text-model controls are reachable without horizontal scrolling.
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Текст/ }).click()
      await row.getByRole('checkbox', { name: 'Тариф business: DeepSeek V4' }).waitFor()
      if (viewport.width <= 480) {
        assert.equal(await matrix.locator('.polza-table').evaluate((el) => el.scrollWidth <= el.clientWidth + 1), true, 'phone text cards keep full controls without horizontal scrolling')
      }
      paginationFixture = true
      await page.getByRole('button', { name: 'Обновить каталог' }).click()
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Текст/ }).click()
      const pages = page.getByRole('navigation', { name: 'Страницы каталога' })
      await pages.getByRole('button', { name: 'Вперёд' }).click()
      await pages.getByText(/^Стр. 2 /).waitFor()
      await matrix.locator('tr').filter({ hasText: 'qa/page-28' }).getByRole('button', { name: 'Условия' }).click()
      await editor.getByLabel('Активная цена входа, ₽/млн').fill('42.12')
      await page.getByLabel('Целевая маржа, процентов').fill('41')
      assert.equal(await editor.getByLabel('Активная цена входа, ₽/млн').inputValue(), '42.12')
      await page.getByRole('form', { name: 'Доступ: Page model 28' }).waitFor()
      await pages.getByText(/^Стр. 2 /).waitFor()
      assert.equal(putBodies.length, 1, 'margin adjustment is not an implicit save')
      assert.equal(paidCalls, 0, label + ': no paid calls')
      await page.close()
    }
    console.log('POLZA_CATALOG_MATRIX_BROWSER_OK desktop mobile margin ceiling explicit save no implicit writes no paid calls')
  } finally { await browser.close() }
} finally { child.kill() }
