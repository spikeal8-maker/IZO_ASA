import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const base = process.env.QA_ADMIN_BASE_URL || 'http://127.0.0.1:5275'
assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/u)
const time = new Date('2026-12-10T21:15:00Z')
const recent = { sampled_at: '2026-12-10T23:30:00+03:00', average_watts: 185 }
const stale = { sampled_at: '2026-12-10T18:00:00+03:00', average_watts: 189 }
const json = (route, payload) => route.fulfill({ json: payload })
const report = (rows) => ({
  ok: true, settings: { rub_per_kwh: 6 },
  measurement: { realtime_interval_seconds: 3, realtime_source: 'fixture', billing_source: 'PowerPanel', billing_resolution: '1 hour' },
  actual_hourly: rows, current: null, realtime: [], daily: [],
  totals: { today_kwh: 0, today_cost_rub: 0, month_kwh: 1.24, month_cost_rub: 7.44,
    period_days: 30, period_kwh: 1.24, period_cost_rub: 7.44, idle_today_estimated_kwh: 0,
    generation_today_estimated_kwh: 0, measured_samples_today: 0 },
  generations: [],
})

const browser = await chromium.launch({ headless: true })
try {
  const page = await browser.newPage()
  await page.clock.install({ time })
  let rows = []
  let energyGets = 0
  let energyWrites = 0
  await page.route('**/*', (route) => new URL(route.request().url()).origin === base ? route.continue() : route.abort())
  await page.route('**/api/**', (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/auth/bootstrap-v2') return json(route, { installation_id: 'energy-fixture', anonymous_id: 'fixture' })
    if (path === '/api/me-v2') return json(route, {
      internal_user_id: 'fixture-admin',
      account: { role: 'admin', plan: 'admin', token_balance: 0 },
      profile: { display_name: 'fixture', public_user_code: 'FIXTURE' },
    })
    if (path === '/api/admin/energy') {
      energyGets += 1
      return json(route, report(rows))
    }
    if (path.startsWith('/api/admin/settings')) energyWrites += 1
    return json(route, {})
  })
  await page.goto(`${base}/admin/models/energy`, { waitUntil: 'domcontentloaded' })
  const noMeter = page.getByText('Нет свежих показаний счётчика', { exact: true })
  await noMeter.waitFor()
  await page.waitForFunction(() => document.querySelector('.energy-toolbar button')?.disabled === false)
  assert.equal(await page.getByText('Экономика электроэнергии', { exact: true }).count(), 0)
  assert.equal(await page.getByText('Сохранить тариф', { exact: true }).count(), 0)
  const firstGet = energyGets
  assert.equal(firstGet,1)
  await page.clock.runFor(7000)
  assert.equal(energyGets, firstGet)
  rows = [stale]
  await page.getByRole('button', { name: 'Проверить ещё раз' }).click()
  await page.getByText(/Последний замер:/).waitFor()
  assert.equal(energyGets, firstGet + 1)
  await page.clock.runFor(7000)
  assert.equal(energyGets, firstGet + 1)
  rows = [recent]
  await page.getByRole('button', { name: 'Проверить ещё раз' }).click()
  await page.getByText('Экономика электроэнергии', { exact: true }).waitFor()
  assert.match(await page.locator('.energy-metrics').innerText(), /185,0 Вт/)
  assert.match(await page.locator('.energy-metric').filter({ hasText: /^Сегодня/ }).innerText(), /Нет замеров за сегодня/)
  const freshGet = energyGets
  const isEnergy = (response) => new URL(response.url()).pathname === '/api/admin/energy'
  await page.waitForResponse(isEnergy, { timeout: 8000 })
  assert(energyGets > freshGet)
  rows = []
  await page.waitForResponse(isEnergy, { timeout: 8000 })
  await noMeter.waitFor()
  const gone = energyGets
  await page.clock.runFor(7000)
  assert.equal(energyGets, gone)
  assert.equal(energyWrites, 0)
  console.log('ENERGY_METER_BROWSER_PASS')
} finally {
  await browser.close()
}
