// Browser acceptance for the grouped Polza catalog using a disposable local stack.
import { spawn, execFileSync } from 'node:child_process'
import { setTimeout as delay } from 'node:timers/promises'
import { mkdirSync, readFileSync, existsSync, rmSync, appendFileSync } from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import process from 'node:process'

import { chromium } from 'playwright'

const backendPort = Number(process.env.E2E_PC_BACKEND_PORT || 8440)
const fixturePort = Number(process.env.E2E_PC_FIXTURE_PORT || 8441)
const webPort = Number(process.env.E2E_PC_WEB_PORT || 5241)
const webOrigin = `http://127.0.0.1:${webPort}`
const pythonExe = process.env.E2E_PC_PYTHON
  || path.join(process.env.TEMP || 'C:\\Temp', 'opencode', 'izo-test-venv', 'Scripts', 'python.exe')
const frontendDir = import.meta.dirname
const backendDir = path.resolve(frontendDir, '..', 'backend')
const work = path.join(process.env.TEMP || 'C:\\Temp', 'opencode', `e2e-polza-catalog-001-${process.pid}`)
const evidence = path.join(process.env.TEMP || 'C:\\Temp', 'opencode', 'polza-readonly-catalog-001-evidence')
mkdirSync(path.join(work, 'media'), { recursive: true })
mkdirSync(path.join(work, 'secrets'), { recursive: true })
mkdirSync(evidence, { recursive: true })
const dbPath = path.join(work, 'polza.sqlite3')
const fixtureLog = path.join(work, 'fixture-requests.jsonl')
const TEST_EMAIL = `polza-e2e001-${Date.now()}@example.invalid`
const TEST_PASSWORD = 'Acceptance#Catalog2026x'

function assert(condition, message) { if (!condition) throw new Error(message) }
function step(name) { console.log(`[step] ${name}`) }
function fixtureEntries() {
  if (!existsSync(fixtureLog)) return []
  return readFileSync(fixtureLog, 'utf-8').split('\n').filter(Boolean).map((line) => JSON.parse(line))
}

async function waitForUrl(url, timeoutMs = 90000) {
  const deadline = Date.now() + timeoutMs
  for (;;) {
    try {
      const response = await fetch(url)
      if (response.status < 500) return
    } catch { /* still starting */ }
    if (Date.now() > deadline) throw new Error(`timeout waiting for ${url}`)
    await delay(250)
  }
}

// Loopback fixture for the pre-existing non-catalog external URLs (OpenRouter
// stub, FX). The catalog itself has no HTTP route: any /api/v1/models hit
// here would be a violation, and the JSONL log proves it never happens.
const fixture = http.createServer((request, response) => {
  const url = new URL(request.url, `http://127.0.0.1:${fixturePort}`)
  appendFileSync(fixtureLog, `${JSON.stringify({
    method: request.method, path: url.pathname, authorized: Boolean(request.headers.authorization),
  })}\n`)
  response.writeHead(404, { 'content-type': 'application/json' })
  response.end('{}')
})
await new Promise((resolve) => fixture.listen(fixturePort, '127.0.0.1', resolve))

// Hermetic backend environment: no host tokens, isolated secret/media roots,
// every external URL on loopback, and NO catalog socket: the catalog stays
// offline by default, exactly as an un-provisioned production profile must.
const backendEnv = { ...process.env, PYTHONIOENCODING: 'utf-8' }
for (const key of [
  'TELEGRAM_BOT_TOKEN', 'TELEGRAM_WEBHOOK_SECRET', 'MAX_BOT_TOKEN', 'MAX_WEBHOOK_SECRET',
  'OPENROUTER_API_KEY', 'SMTP_PASSWORD', 'UNISENDER_API_KEY', 'YOOKASSA_SECRET_KEY',
  'IZO_CLOSED_BETA', 'DATABASE_URL', 'MEDIA_DIR', 'POLZA_PRIVATE_SOCK_PATH',
  'POLZA_CATALOG_UNIX_SOCKET', 'POLZA_PUBLIC_CATALOG_URL',
]) delete backendEnv[key]
Object.assign(backendEnv, {
  DATABASE_URL: `sqlite:///${dbPath.replace(/\\/g, '/')}`,
  MEDIA_DIR: path.join(work, 'media').replace(/\\/g, '/'),
  IZO_SECRET_DIR: path.join(work, 'secrets').replace(/\\/g, '/'),
  OPENROUTER_BASE_URL: `http://127.0.0.1:${fixturePort}`,
  CBR_DAILY_XML_URL: `http://127.0.0.1:${fixturePort}/cbr-daily.xml`,
  USD_RUB_FALLBACK_URL: `http://127.0.0.1:${fixturePort}/usd-rub-fallback.json`,
})

const childOptions = { detached: process.platform !== 'win32', stdio: ['ignore', 'pipe', 'pipe'] }
const backend = spawn(pythonExe, [
  '-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', String(backendPort),
], { cwd: backendDir, ...childOptions, env: backendEnv })
let web = null
let browser = null
let settled = false

// Global hard timeout: no matter where the scenario stalls, the harness
// terminates with a non-zero receipt instead of waiting indefinitely.
const watchdog = setTimeout(() => {
  console.error('E2E_PC_EXIT=1 global watchdog: scenario exceeded 8 minutes')
  killTree(web)
  killTree(backend)
  process.exit(1)
}, 8 * 60 * 1000)
watchdog.unref()

function killTree(child) {
  if (!child?.pid) return
  try {
    if (process.platform === 'win32') execFileSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], { stdio: 'ignore' })
    else process.kill(-child.pid, 'SIGKILL')
  } catch { child.kill('SIGKILL') }
}

try {
  backend.stdout.once('data', (chunk) => console.log(String(chunk).trim()))
  backend.stderr.on('data', (chunk) => process.stderr.write(`[backend-err] ${chunk}`))
  await waitForUrl(`http://127.0.0.1:${backendPort}/api/health`)

  web = spawn(process.execPath, [path.join(frontendDir, 'node_modules/vite/bin/vite.js'), '--host', '127.0.0.1', '--strictPort'], {
    cwd: frontendDir, ...childOptions,
    env: { ...process.env, VITE_DEV_PORT: String(webPort), VITE_API_PROXY_TARGET: `http://127.0.0.1:${backendPort}` },
  })
  web.stdout.on('data', () => undefined)
  web.stderr.on('data', () => undefined)
  await waitForUrl(`${webOrigin}/`, 120000)

  browser = await chromium.launch({ headless: true })
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 } })
  const page = await context.newPage()
  page.setDefaultTimeout(30000)
  const externalRequests = []
  page.on('request', (request) => {
    let host = ''
    try { host = new URL(request.url()).host } catch { host = '' }
    if (host !== new URL(webOrigin).host) externalRequests.push(request.url())
  })

  // 0. Real registration through the real endpoint, promoted in the isolated DB.
  await page.goto(webOrigin, { waitUntil: 'domcontentloaded' })
  const reg = await page.evaluate(async (payload) => {
    const response = await fetch('/api/auth/password/register-v2', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload),
    })
    return { status: response.status, body: await response.json().catch(() => null) }
  }, {
    email: TEST_EMAIL, password: TEST_PASSWORD, password_repeat: TEST_PASSWORD,
    accepted_terms: true, accepted_privacy: true, accepted_personal_data: true,
  })
  assert(reg.status === 200 && reg.body?.ok === true, `registration failed: ${JSON.stringify(reg)}`)
  const legacyId = String(reg.body?.legacy_user_id || '')
  const internalId = String(reg.body?.internal_user_id || '')
  assert(legacyId && internalId, `registration did not return ids: ${JSON.stringify(reg.body)}`)
  const promote = execFileSync(pythonExe, ['-c', [
    'import sqlite3, sys',
    'db, legacy, internal = sys.argv[1], sys.argv[2], sys.argv[3]',
    'conn = sqlite3.connect(db)',
    'cur = conn.execute("UPDATE users SET role = ? WHERE id = ? OR internal_user_id = ?", ("admin", legacy, internal))',
    'conn.commit()',
    'print("PROMOTED_ROWS", cur.rowcount)',
    'conn.close()',
  ].join('\n'), dbPath, legacyId, internalId], { encoding: 'utf-8' })
  assert(promote.includes('PROMOTED_ROWS 1'), `admin promotion failed: ${promote.trim()}`)
  step('registered-and-promoted')

  // 1. Default-disabled: the catalog card exists and starts not-refreshed.
  await page.goto(`${webOrigin}/admin/models/polza`, { waitUntil: 'domcontentloaded' })
  const cardTitle = page.locator('h2', { hasText: 'Каталог моделей и цен Polza AI' })
  await cardTitle.waitFor({ state: 'visible', timeout: 60000 })
  await page.locator('text=Каталог ещё не обновлялся').first().waitFor()
  await page.screenshot({ path: path.join(evidence, '01-catalog-not-refreshed.png'), fullPage: true })
  step('catalog-starts-not-refreshed')

  // 2. Seeded last-good snapshot (built through the real parse_polza_models,
  //    no HTTP): the matrix renders RUB provider prices with nulls as "—" and
  //    the estimated projection over a positive draft price (full labeling —
  //    maker, catalog date, type group, exact non-comparable unit — is covered
  //    by polzaCatalogBusiness.test.ts).
  const seed = execFileSync(pythonExe, ['-c', [
    'import json, sqlite3, sys',
    'db = sys.argv[1]',
    'from app.integrations.polza import parse_polza_models',
    'catalog = {"data": [',
    '  {"id": "deepseek/v4-chat", "name": "DeepSeek V4", "type": "chat", "owned_by": "polza-ai",',
    '   "created": 1771748872,',
    '   "top_provider": {"pricing": {"currency": "RUB", "prompt_per_million": "7.50", "completion_per_million": "22.50"}}},',
    '  {"id": "acme/bare"},',
    '  {"id": "acme/mixed", "type": "chat", "pricing": {"currency": "RUB", "prompt_per_million": "0.00000001", "completion_per_million": "3", "per_request": "9"}},',
    '  {"id": "acme/stt", "type": "stt", "pricing": {"currency": "RUB", "stt_per_minute": "1.25"}},',
    ']}',
    'state = {"revision": 1, "fetchedAt": "2026-12-09T00:00:00+00:00", "lastError": None, "rows": parse_polza_models(catalog)}',
    'conn = sqlite3.connect(db)',
    'conn.execute("INSERT OR REPLACE INTO admin_settings(key, value_json, updated_at) VALUES (?, ?, ?)",',
    '             ("polza_readonly_catalog_v1", json.dumps(state, ensure_ascii=False), "2026-12-09T00:00:00+00:00"))',
    'conn.commit()',
    'print("SEEDED_ROWS", len(state["rows"]))',
    'conn.close()',
  ].join('\n'), dbPath], { encoding: 'utf-8', cwd: backendDir })
  assert(seed.includes('SEEDED_ROWS 4'), `catalog seeding failed: ${seed.trim()}`)
  await page.reload({ waitUntil: 'domcontentloaded' })
  await cardTitle.waitFor({ state: 'visible', timeout: 60000 })
  const deepseekRow = page.locator('tr', { hasText: 'deepseek/v4-chat' })
  await deepseekRow.locator('text=7.50 ₽').first().waitFor()
  await deepseekRow.locator('text=22.50 ₽').first().waitFor()
  const tabs = page.locator('nav.polza-tabs')
  await page.getByRole('columnheader', { name: 'Владелец' }).waitFor()
  await deepseekRow.getByText('polza-ai', { exact: true }).waitFor()
  await deepseekRow.getByText('2026-02-22', { exact: true }).waitFor()
  await tabs.getByRole('button', { name: /^Другое / }).click()
  assert(await deepseekRow.count() === 0, 'text must not appear in the Other tab')
  assert(await page.locator('tr', { hasText: 'acme/bare' }).locator('td').nth(3).textContent() === '—', 'unknown price is not zero')
  await tabs.getByRole('button', { name: /^Аудио / }).click()
  const stt = page.locator('tr', { hasText: 'acme/stt' })
  await stt.getByText(/за минуту распознавания.*1\.25/).waitFor()
  assert(await stt.locator('td').nth(4).textContent() === '—', 'native quote displayed only once')
  await tabs.getByRole('button', { name: /^Текст / }).click()
  const mixed = page.locator('tr', { hasText: 'acme/mixed' })
  await mixed.getByText('вход 0.00000001 ₽/млн').first().waitFor()
  await mixed.getByText(/₽ за запрос: 9/).waitFor()
  await page.screenshot({ path: path.join(evidence, '02-catalog-last-good.png'), fullPage: true })
  step('seeded-last-good-renders-provider-prices-and-nulls')

  // 2b. Estimated projection over a positive draft price renders as an estimate.
  await deepseekRow.getByLabel('Проект входа, deepseek/v4-chat').fill('12.25')
  await deepseekRow.locator('text=4.75 ₽ · 38.77%').first().waitFor()
  step('business-margin-renders-as-estimate')

  // 3. Editable IZO prices persist across a full reload (existing draft store).
  await deepseekRow.getByLabel('Проект входа, deepseek/v4-chat').fill('1.25')
  await page.locator('button', { hasText: 'Сохранить цены ИЗО' }).click()
  await page.locator('text=Цены ИЗО сохранены').first().waitFor({ timeout: 30000 })
  await page.reload({ waitUntil: 'domcontentloaded' })
  await cardTitle.waitFor({ state: 'visible', timeout: 60000 })
  const reloadedRow = page.locator('tr', { hasText: 'deepseek/v4-chat' })
  await reloadedRow.locator('text=7.50 ₽').first().waitFor()
  await page.waitForFunction(() => document.querySelector('input[aria-label="Проект входа, deepseek/v4-chat"]')?.value === '1.25')
  assert(await reloadedRow.getByLabel('Проект входа, deepseek/v4-chat').inputValue() === '1.25', 'IZO price must persist across reload')
  await page.screenshot({ path: path.join(evidence, '03-izo-persisted.png'), fullPage: true })
  step('izo-prices-persist-after-reload')

  // 3b. Manual draft grid is removed; clearing a saved draft keeps other saved fields.
  assert(await page.getByRole('button', { name: 'Сохранить проект цен', exact: true }).count() === 0, 'manual price grid must be gone')
  assert(await page.getByRole('button', { name: 'Сохранить цены ИЗО', exact: true }).count() === 0, 'unchanged drafts must not offer a write')
  await deepseekRow.getByLabel('Проект входа, deepseek/v4-chat').fill('')
  await page.locator('button', { hasText: 'Сохранить цены ИЗО' }).click()
  await page.locator('text=Цены ИЗО сохранены').first().waitFor({ timeout: 30000 })
  const readSettings = page.waitForResponse((response) =>
    new URL(response.url()).pathname === '/api/admin/polza/settings' && response.request().method() === 'GET')
  await page.reload({ waitUntil: 'domcontentloaded' })
  const savedSettings = await (await readSettings).json()
  const storedRow = savedSettings.pricing.rows.find((row) => row.modelId === 'deepseek/v4-chat')
  assert(storedRow?.priceIn == null, 'cleared draft must also be null in persisted settings')
  await cardTitle.waitFor({ state: 'visible', timeout: 60000 })
  const clearedRow = page.locator('tr', { hasText: 'deepseek/v4-chat' })
  await clearedRow.locator('text=7.50 ₽').first().waitFor()
  assert(await clearedRow.getByLabel('Проект входа, deepseek/v4-chat').inputValue() === '', 'cleared IZO price must stay empty after reload')
  await page.screenshot({ path: path.join(evidence, '03b-izo-cleared.png'), fullPage: true })
  step('cleared-draft-price-persists-as-null')

  // 4. No socket configured: the explicit refresh fails closed OFFLINE and
  //    the last good snapshot stays visible; there is no HTTP fallback.
  await page.locator('button', { hasText: 'Обновить каталог' }).click()
  await page.locator('text=Каталог выключен: приватный маршрут не настроен').first().waitFor({ timeout: 30000 })
  await page.locator('tr', { hasText: 'deepseek/v4-chat' }).locator('text=7.50 ₽').first().waitFor()
  await page.locator('text=Показан последний успешный снимок').first().waitFor()
  await page.screenshot({ path: path.join(evidence, '04-offline-keeps-last-good.png'), fullPage: true })
  step('offline-refresh-fails-closed-keeps-last-good')
  await page.setViewportSize({ width: 390, height: 844 })
  await tabs.getByRole('button', { name: /^Аудио / }).click()
  await stt.waitFor()
  assert(await page.locator('.polza-table').filter({ has: stt }).evaluate((el) => el.scrollWidth > el.clientWidth), 'mobile table needs its own horizontal scroll')
  step('mobile-tab-and-scroll-pass')


  // 5. Durable evidence: audit rows, credential-free read-only fixture, no paid calls.
  const audit = execFileSync(pythonExe, ['-c', [
    'import json, sqlite3, sys',
    'conn = sqlite3.connect(sys.argv[1])',
    'rows = conn.execute("SELECT action, after_json FROM audit_logs WHERE action LIKE ?", ("admin_polza_catalog%",)).fetchall()',
    'print(json.dumps([(row[0], json.loads(row[1])) for row in rows]))',
    'conn.close()',
  ].join('\n'), dbPath], { encoding: 'utf-8' })
  const auditRows = JSON.parse(audit.trim().split('\n').pop())
  const refreshed = auditRows.filter(([action]) => action === 'admin_polza_catalog_refreshed')
  const failed = auditRows.filter(([action]) => action === 'admin_polza_catalog_refresh_failed')
  assert(refreshed.length === 0, `no refresh may succeed without a provisioned socket: ${audit}`)
  assert(failed.length === 1 && failed[0][1].code === 'POLZA_CATALOG_OFFLINE', `failure audit mismatch: ${audit}`)
  const entries = fixtureEntries()
  const catalogHits = entries.filter((entry) => entry.path === '/api/v1/models')
  assert(catalogHits.length === 0, `the catalog must never use an HTTP route: ${JSON.stringify(catalogHits)}`)
  assert(!entries.some((entry) => entry.path.includes('chat/completions')), `no paid call may ever reach the vendor: ${JSON.stringify(entries)}`)
  // The admin shell may fetch pre-existing public FX rates client-side; nothing
  // else may leave the machine.
  const PRE_EXISTING_EXTERNAL_HOSTS = new Set(['www.cbr-xml-daily.ru', 'open.er-api.com'])
  const unexpected = externalRequests.filter((url) => !PRE_EXISTING_EXTERNAL_HOSTS.has(new URL(url).host))
  assert(unexpected.length === 0, `no request may leave the machine beyond pre-existing FX hosts: ${JSON.stringify(unexpected)}`)
  step('audit-and-credential-free-assertions-pass')

  console.log('E2E_PC_EXIT=0')
  settled = true
} catch (error) {
  console.error(`E2E_PC_EXIT=1 ${error instanceof Error ? error.stack || error.message : String(error)}`)
  process.exitCode = 1
} finally {
  clearTimeout(watchdog)
  await browser?.close().catch(() => undefined)
  killTree(web)
  killTree(backend)
  fixture.closeAllConnections?.()
  fixture.close()
  try { rmSync(work, { recursive: true, force: true, maxRetries: 5, retryDelay: 500 }) } catch { /* temp cleanup is best-effort */ }
  if (!settled) process.exit(process.exitCode || 1)
}
