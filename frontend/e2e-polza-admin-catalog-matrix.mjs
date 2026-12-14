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

const QA_RATES = [['1K', '3.00'], ['2K', '4.50'], ['4K', '6.75'], ['8K', '13.50']]

const catalogRows = [
  { id: 'polza:google/gemini-2.5-flash-image', upstreamId: 'google/gemini-2.5-flash-image', name: 'Nano Banana', group: 'image', modelType: 'image',
    pricingVerified: false, pricingConditional: false, quotedUnits: [{ unit: 'per_request', amount: '2.90' }] },
  { id: 'polza:deepseek/v4-chat', upstreamId: 'deepseek/v4-chat', name: 'DeepSeek V4', supplier: 'deepseek', modelType: 'chat', group: 'text', currency: 'RUB', ownedBy: 'DeepSeek', catalogDate: '2026-02-22', inputPerMillionRub: '7.50', outputPerMillionRub: '22.50', pricingVerified: true, quotedUnits: null, pricingConditional: false },
  { id: 'polza:acme/chat-b', upstreamId: 'acme/chat-b', name: 'Chat B', modelType: 'chat', group: 'text', currency: 'RUB', inputPerMillionRub: '3', outputPerMillionRub: '5', pricingVerified: true, quotedUnits: null, pricingConditional: false },
  { id: 'polza:deepseek/deepseek-v4.1-flash-1017', upstreamId: 'deepseek/deepseek-v4.1-flash-1017', name: 'DeepSeek V4.1 Flash 1017', modelType: 'chat', group: 'text', currency: 'RUB', inputPerMillionRub: '9.68856000', outputPerMillionRub: '12.11070000', pricingVerified: true, quotedUnits: null, pricingConditional: false },
  { id: 'polza:acme/tiny', upstreamId: 'acme/tiny', name: 'Tiny', modelType: 'chat', group: 'text', currency: 'RUB', inputPerMillionRub: '0.00000004', outputPerMillionRub: '0.00000009', pricingVerified: true, quotedUnits: null, pricingConditional: false },
  { id: 'polza:acme/bare', upstreamId: 'acme/bare', name: 'Bare', supplier: 'acme', modelType: null, group: 'other', ownedBy: null, catalogDate: null, inputPerMillionRub: null, outputPerMillionRub: null, pricingVerified: false, quotedUnits: null, pricingConditional: false },
  { id: 'polza:acme/embed', upstreamId: 'acme/embed', name: 'Embed', modelType: 'embedding', group: 'embeddings', currency: 'RUB', inputPerMillionRub: '2.40', outputPerMillionRub: null, pricingVerified: true, quotedUnits: null },
  { id: 'polza:acme/stt', upstreamId: 'acme/stt', name: 'STT', supplier: 'acme', modelType: 'stt', group: 'audio', ownedBy: 'Acme', catalogDate: '2026-01-15', inputPerMillionRub: null, outputPerMillionRub: null, pricingVerified: true, quotedUnits: [{ unit: 'stt_per_minute', amount: '1.25' }], pricingConditional: false },
  { id: 'polza:acme/vid', upstreamId: 'acme/vid', name: 'Video Gen', supplier: 'acme', modelType: 'video', group: 'video', ownedBy: 'Acme', catalogDate: '2026-03-01', inputPerMillionRub: null, outputPerMillionRub: null, pricingVerified: true, quotedUnits: [{ unit: 'video_per_second', amount: '0.5' }], pricingConditional: false },
  // Catalogue-only reference row: no IZO publishing control, only the admin price check.
  { id: 'polza:google/gemini-nano-banana-3', upstreamId: 'google/gemini-nano-banana-3', name: 'Nano Banana 3 Preview', modelType: 'image', group: 'image', currency: 'RUB', pricingVerified: false, pricingConditional: true, quotedUnits: null,
    catalogResolutionExample: { route: 'mie', mode: 'text_to_image', refs: 0, rates: QA_RATES.map(([resolution, amount]) => ({ resolution, amount })) } },
]

let pricingRevision = 3
let savedPricingRows = []
let putBodies = 0
let paidCalls = 0
let qaCalls = 0

try {
  await ready()
  const browser = await chromium.launch()
  try {
    for (const viewport of [{ width: 1880, height: 962 }, { width: 360, height: 844 }]) {
      putBodies = 0
      qaCalls = 0
      pricingRevision = 3
      savedPricingRows = []
      let targetMarginBps = 4000, rejectMargin = true, retailWrites = 0
      let currentRetail = { revision: 'rev-1', rows: { 'polza:deepseek/v4-chat': { enabled: true, plans: ['pro'], retailInRub: '12.25', retailOutRub: '30', creditRub: '0.1', maxInputTokens: 1000, maxOutputTokens: 500, maxReserveMilli: 100000 } } }
      let changedQuote = false, rejectRetail = false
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
        if (pathname === '/api/admin/polza/qa-image-estimate') {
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
        if (pathname === '/api/admin/polza/retail') {
          if (request.method() === 'PUT') {
            const {revision, modelId, entry} = request.postDataJSON()
            assert.equal(revision, currentRetail.revision)
            if (rejectRetail) return route.fulfill(json({ detail: 'POLZA_RETAIL_STALE' }, 409))
            assert.deepEqual(Object.keys(entry).sort(), ['enabled', 'plans', 'retailInRub', 'retailOutRub'])
            retailWrites++
            const technical = currentRetail.rows[modelId] ?? { creditRub: '5', maxInputTokens: 262144, maxOutputTokens: 512, maxReserveMilli: 1024 }
            currentRetail = { revision: 'rev-' + (retailWrites + 1), rows: { ...currentRetail.rows, [modelId]: { ...technical, ...entry } } }
          }
          return route.fulfill(json({ ok: true, retail: currentRetail, routedModels: ['polza:deepseek/v4-chat', 'polza:deepseek/deepseek-v4.1-flash-1017'] }))
        }
        if (pathname === '/api/admin/polza/pricing' && request.method() === 'PUT') { putBodies++ }
        if (pathname === '/api/admin/polza/image-policy' || pathname === '/api/admin/polza/video-policy') {
          const imageModel = new URL(request.url()).searchParams.get('model')
          const nano = imageModel === 'polza:google/gemini-2.5-flash-image'
          return route.fulfill(json({ ok: true, model: nano ? imageModel : 'x', revision: 'r',
            policy: { enabled: false, plans: [], retailRub: '', creditRub: '', supplierCapRub: '' },
            supplierRub: nano ? '2.90' : null, ...(nano ? {routeReady:false} : {}) }))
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
      assert.equal(await page.locator('input[aria-label*="ID модели"]').count(), 0, `${label}: no manual ID inputs`)

      // Prices are exactly two columns; directions are stacked within each cell.
      for (const header of ['Покупаем', 'Продаём']) {
        assert.equal(await page.getByRole('columnheader', { name: new RegExp('^' + header) }).count(), 1)
      }
      assert.equal(await page.getByRole('columnheader', { name: /Проект|Проекция|Рекомендация/ }).count(), 0)
      const row = page.locator('tr', { hasText: 'deepseek/v4-chat' })
      const buyIn = row.locator('td.polza-cell-buy')
      const sellIn = row.locator('td.polza-cell-sell')
      await buyIn.getByText('7.50 ₽', { exact: true }).waitFor()
      await buyIn.getByText('22.50 ₽', { exact: true }).waitFor()
      await buyIn.getByText('Вход', { exact: true }).waitFor()
      await buyIn.getByText('Выход', { exact: true }).waitFor()
      await sellIn.locator('[title="Действующая цена"]').filter({ hasText: '12.25 ₽' }).waitFor()
      const chatB = page.locator('tr', { hasText: 'acme/chat-b' })
      await chatB.locator('td.polza-cell-sell').getByText('5.00 ₽', { exact: true }).waitFor()
      await chatB.locator('td.polza-cell-sell').getByText('8.34 ₽', { exact: true }).waitFor()
      await page.getByLabel('Целевая маржа, процентов').fill('50')
      await chatB.locator('td.polza-cell-sell').getByText('6.00 ₽', { exact: true }).waitFor()
      await chatB.locator('td.polza-cell-sell').getByText('10.00 ₽', { exact: true }).waitFor()
      await sellIn.getByText('15.00 ₽ · не применено', { exact: true }).waitFor()
      assert.equal(retailWrites, 0)
      assert.equal(putBodies, 0)
      await page.getByLabel('Целевая маржа, процентов').fill('41')
      const tiny = page.locator('tr', { hasText: 'acme/tiny' })
      await tiny.locator('td.polza-cell-buy').getByText('<0,01 ₽', { exact: true }).first().waitFor()
      await tiny.locator('td.polza-cell-sell').getByText('0.01 ₽', { exact: true }).first().waitFor()
      const bare = page.locator('tr', { hasText: 'acme/bare' })
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Все/ }).click()
      await bare.getByText('цена не подтверждена').waitFor()
      assert.ok(!(await bare.locator('td.polza-cell-buy').innerText()).includes('0.00'))
      await page.getByLabel('Целевая маржа, процентов').fill('40')
      await page.getByLabel('Другие типы моделей').selectOption('embeddings')
      const embed = page.locator('tr', { hasText: 'acme/embed' })
      await embed.locator('td.polza-cell-buy').getByText('2.40 ₽', { exact: true }).waitFor()
      await embed.locator('td.polza-cell-sell').getByText('4.00 ₽', { exact: true }).waitFor()
      await embed.getByText('Не подключена к генерации в ИЗО').waitFor()
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Аудио/ }).click()
      const sttRow = page.locator('tr', { hasText: 'acme/stt' })
      await sttRow.locator('td.polza-cell-buy').getByText('1.25 ₽', { exact: true }).waitFor()
      await sttRow.locator('td.polza-cell-sell').getByText('2.09 ₽', { exact: true }).waitFor()
      await sttRow.getByText('Не подключена к генерации в ИЗО').waitFor()
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Видео/ }).click()
      const vidRow = page.locator('tr', { hasText: 'acme/vid' })
      await vidRow.locator('td.polza-cell-buy').getByText('0.50 ₽', { exact: true }).waitFor()
      await vidRow.locator('td.polza-cell-sell').getByText('0.84 ₽', { exact: true }).waitFor()
      await page.getByLabel('Целевая маржа, процентов').fill('41')

      // 8. Margin save is explicit and never republishes prices.
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Текст/ }).click()
      await page.getByLabel('Целевая маржа, процентов').fill('41')
      await page.getByRole('button', { name: 'Сохранить маржу' }).click()
      await page.getByRole('alert').getByText(/Сохранение маржи не подтверждено/).waitFor()
      assert.equal(targetMarginBps, 4000)
      rejectMargin = false
      await page.getByRole('button', { name: 'Сохранить маржу' }).click()
      await page.getByText('Маржа сохранена. Цены для пользователей не изменены.', { exact: true }).waitFor()
      assert.equal(targetMarginBps, 4100)
      await page.getByText('Сохранено: 41%').waitFor()
      await page.getByLabel('Целевая маржа, процентов').fill('40')
      await page.getByRole('button', { name: 'Сохранить маржу' }).click()
      await page.getByText('Маржа сохранена. Цены для пользователей не изменены.', { exact: true }).waitFor()
      assert.equal(putBodies, 0, `${label}: saving the margin never writes prices`)
      assert.equal(retailWrites, 0)

      await page.getByLabel('Целевая маржа, процентов').fill('40')

      // Exact fresh DeepSeek path: no conditions, manual limits or hidden setup.
      const flash = page.locator('tr', { hasText: 'deepseek/deepseek-v4.1-flash-1017' })
      const apply = flash.getByRole('button', { name: /^Применить/ })
      const margin = page.getByLabel('Целевая маржа, процентов')
      await flash.getByText('16.15 ₽', { exact: true }).waitFor()
      await flash.getByText('20.19 ₽', { exact: true }).waitFor()
      await flash.scrollIntoViewIfNeeded()
      const geometry = () => flash.evaluate(el => [el.offsetWidth, el.offsetHeight, el.getBoundingClientRect().top - el.closest('table').getBoundingClientRect().top])
      const before = await geometry()
      await flash.getByRole('checkbox', { name: /На сайте:/ }).check()
      await flash.getByText('Выберите тариф', { exact: true }).waitFor()
      assert.equal(await apply.isDisabled(), true)
      await flash.getByRole('checkbox', { name: /Тариф pro:/ }).check()
      assert.deepEqual(await geometry(), before)
      assert.equal(retailWrites, 0)
      assert.equal(await flash.getByText('Условия', { exact: true }).count(), 0)
      assert.equal(await flash.locator('input:not([type=checkbox])').count(), 0)
      await margin.fill('50')
      await flash.getByText('19.38 ₽', { exact: true }).waitFor()
      assert.equal(await row.getByRole('button', { name: 'Применить цены' }).isDisabled(), true)
      await apply.scrollIntoViewIfNeeded()
      const atApply = await geometry()
      rejectRetail = true
      await apply.click()
      await flash.getByRole('status').getByText(/изменились в другом месте/).waitFor()
      assert.equal(retailWrites, 0)
      assert.deepEqual(await geometry(), atApply)
      rejectRetail = false
      await apply.click()
      await flash.getByRole('status').getByText('Доступ и цены применены.').waitFor()
      assert.equal(retailWrites, 1)
      assert.deepEqual(currentRetail.rows['polza:deepseek/deepseek-v4.1-flash-1017'].plans, ['pro'])
      assert.equal(currentRetail.rows['polza:deepseek/deepseek-v4.1-flash-1017'].retailInRub, '19.38')
      assert.equal(currentRetail.rows['polza:deepseek/v4-chat'].retailInRub, '12.25')
      await page.reload({ waitUntil: 'networkidle' })
      await flash.locator('[title="Действующая цена"]').filter({ hasText: '19.38 ₽' }).waitFor()
      assert.equal(await flash.getByRole('checkbox', { name: /На сайте:/ }).isChecked(), true)
      assert.equal(retailWrites, 1)
      await margin.fill('ошибка')
      await flash.getByRole('checkbox', { name: /На сайте:/ }).uncheck()
      await apply.click()
      await flash.getByRole('status').getByText('Доступ и цены применены.').waitFor()
      assert.equal(retailWrites, 2)
      const withdrawn = currentRetail.rows['polza:deepseek/deepseek-v4.1-flash-1017']
      assert.equal(withdrawn.enabled, false)
      assert.equal(withdrawn.retailInRub, '19.38')
      await margin.fill('40')

      // 11. No implicit writes anywhere: refresh and catalog changes never PUT.
      await page.getByRole('button', { name: 'Обновить каталог' }).click()
      await page.getByText('Каталог обновлён без платного запроса').waitFor()
      changedQuote = true
      await page.getByRole('button', { name: 'Обновить каталог' }).click()
      assert.equal(putBodies, 0, `${label}: catalog refresh must not write`)
      assert.equal(retailWrites, 2)
      changedQuote = false

      // 12. The complete catalogue is searchable and scrollable without paging.
      paginationFixture = true
      await page.getByRole('button', { name: 'Обновить каталог' }).click()
      const last = matrix.getByText('Page model 30', { exact: true })
      await last.scrollIntoViewIfNeeded()
      assert.equal(await last.isVisible(), true)
      assert.equal(await matrix.getByRole('button', { name: 'Вперёд', exact: true }).count(),0)
      const search = matrix.getByRole('searchbox')
      await search.fill('Page model 30')
      assert.equal(await last.isVisible(),true)
      assert.equal(await matrix.getByText('Page model 29',{exact:true}).count(),0)
      await matrix.getByRole('button',{name:'Очистить поиск'}).click()

      // A verified per-request quote remains useful before an adapter is available.
      const costTabs = page.locator('nav.polza-tabs')
      await costTabs.getByRole('button', { name: /^Изображения/ }).click()
      const banana = matrix.locator('tr', { hasText: 'google/gemini-2.5-flash-image' })
      await banana.locator('.polza-cell-buy').filter({ hasText: '2.90 ₽' }).waitFor()
      await banana.locator('.polza-cell-sell').filter({ hasText: '4.84 ₽' }).waitFor()
      await banana.getByText('Генерация пока не включена', { exact: true }).waitFor()
      assert.equal(await banana.getByRole('checkbox', { name: /На сайте:/ }).isDisabled(), true)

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
      const writesBefore = retailWrites + putBodies
      await ask.click()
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
      assert.equal(retailWrites + putBodies, writesBefore, `${label}: the price check never writes settings`)
      await costTabs.getByRole('button', { name: /^Текст/ }).click()
      // 12b. Optional default-off focus filter: real routed image/video plus
      // verified text; catalogue-only, unverified and unsupported rows never pass.
      const focus = matrix.getByRole('button', { name: 'Только с настройками' })
      assert.equal(await focus.getAttribute('aria-pressed'), 'false', `${label}: focus filter starts off`)
      await focus.click()
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Аудио/ }).click()
      await matrix.getByText(/Нет моделей с настройками ИЗО/).waitFor()
      assert.equal(await matrix.locator('tr', { hasText: 'acme/stt' }).count(), 0, `${label}: unsupported audio never passes`)
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Текст/ }).click()
      await page.locator('tr', { hasText: 'deepseek/v4-chat' }).locator('input[aria-label^="На сайте:"]').waitFor()
      assert.equal(await matrix.locator('tr', { hasText: 'acme/bare' }).count(), 0, `${label}: unverified catalogue-only row is excluded`)
      await search.fill('acme/bare')
      await matrix.getByText(/Нет моделей с настройками ИЗО/).waitFor()
      await matrix.getByRole('button', { name: 'Очистить поиск' }).click()
      await matrix.getByRole('button', { name: 'Очистить поиск' }).waitFor({ state: 'detached' })
      await page.locator('nav.polza-tabs').getByRole('button', { name: /^Все/ }).click()
      assert.equal(await matrix.locator('tr', { hasText: 'acme/bare' }).count(), 0, `${label}: filter survives the category change`)
      // 12c. Wallet summary is compact two-decimal display; exact stays in detail.
      const health = page.locator('.polza-health')
      await page.route('**/api/admin/polza/health', (route) => route.fulfill(json({ configured: true, status: 'SPENDABLE_ZERO', verified: true, stale: false, keyUsageRub: { limit_remaining: null }, balanceRub: { amount: '123.45678900', available: '-1.25500000' } })))
      await page.reload({ waitUntil: 'networkidle' })
      await health.getByText('123.46 ₽', { exact: true }).waitFor()
      await health.getByText('−1.26 ₽', { exact: true }).waitFor()
      await health.locator('summary').click()
      assert.equal(await health.locator('tr').filter({ hasText: 'Баланс кошелька' }).locator('td').innerText(), '123.45678900 ₽', `${label}: detail keeps the exact amount`)
      assert.equal(await health.locator('tr').filter({ hasText: 'Доступно к трате' }).locator('td').innerText(), '-1.25500000 ₽', `${label}: detail keeps the signed amount`)
      await page.setViewportSize(viewport)
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1), true, `${label}: no horizontal overflow with wallet open`)
      assert.equal(putBodies,0)
      const old = 'polza:deepseek/v4-chat'
      await row.getByRole('checkbox', { name: /Тариф plus:/ }).check()
      await row.getByText('Цена не изменится', { exact: true }).waitFor()
      await row.getByRole('button', { name: 'Применить только доступ' }).click()
      await row.getByText('Доступ и цены применены.', { exact: true }).waitFor()
      assert.equal(currentRetail.rows[old].retailInRub, '12.25')
      assert.equal(currentRetail.rows[old].retailOutRub, '30')
      assert.deepEqual(currentRetail.rows[old].plans, ['pro','plus'])
      await row.getByRole('button', { name: 'Применить цены' }).click()
      await row.locator('[title="Действующая цена"]').filter({hasText: '12.50 ₽'}).waitFor()
      assert.equal(currentRetail.rows[old].retailInRub, '12.50')
      assert.deepEqual(currentRetail.rows[old].plans, ['pro','plus'])
      assert.equal(paidCalls, 0, label + ': no paid calls')
      await page.close()
    }
    console.log('POLZA_CATALOG_MATRIX_BROWSER_OK two-column buy sell margin dynamic explicit apply no silent repricing no paid calls')
  } finally { await browser.close() }
} finally { child.kill() }
