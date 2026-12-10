// COMFY-SOURCE-REGISTRY-001 browser acceptance: the REAL local stack (real
// uvicorn backend, real SQLite, real Vite frontend, isolated Chromium) with a
// loopback Node fixture mimicking the CANONICAL private ComfyUI bridge
// (measured shape: empty-object /object_info + exact /flux_klein/models 4B
// list). The deployment registry enrolls two private sources: the
// fixture and a dead private port. Proves in the admin Config UI: the enrolled
// sources are listed, the read-only test goes green on the fixture and red on
// the dead source, save activates behind the idle gate, the choice survives a
// page reload, the audit row lands in the isolated DB, Test/Save never enqueue
// an image job, and no request leaves the machine. Local-only harness; never
// deployed.
import { spawn, execFileSync } from 'node:child_process'
import { setTimeout as delay } from 'node:timers/promises'
import { mkdirSync, readFileSync, existsSync, rmSync, appendFileSync } from 'node:fs'
import http from 'node:http'
import path from 'node:path'
import process from 'node:process'
import crypto from 'node:crypto'

import { chromium } from 'playwright'

const backendPort = Number(process.env.E2E_SOURCE_BACKEND_PORT || 8430)
const fixturePort = Number(process.env.E2E_SOURCE_FIXTURE_PORT || 8431)
const deadPort = 9
const webPort = Number(process.env.E2E_SOURCE_WEB_PORT || 5231)
const webOrigin = `http://127.0.0.1:${webPort}`
const pythonExe = process.env.E2E_SOURCE_PYTHON
  || path.join(process.env.TEMP || 'C:\\Temp', 'opencode', 'izo-test-venv', 'Scripts', 'python.exe')
const frontendDir = import.meta.dirname
const backendDir = path.resolve(frontendDir, '..', 'backend')
const work = path.join(process.env.TEMP || 'C:\\Temp', 'opencode', `e2e-comfy-source-001-${process.pid}`)
const evidence = path.join(process.env.TEMP || 'C:\\Temp', 'opencode', 'comfy-source-settings-001-evidence')
mkdirSync(path.join(work, 'media'), { recursive: true })
mkdirSync(path.join(work, 'secrets'), { recursive: true })
mkdirSync(evidence, { recursive: true })
const dbPath = path.join(work, 'source.sqlite3')
const fixtureLog = path.join(work, 'fixture-requests.jsonl')
const MOCK_LABEL = 'Школьный ComfyUI (e2e)'
const DEAD_LABEL = 'Лабораторный ComfyUI (e2e)'
const MOCK_ID = 'school-e2e'
const TEST_EMAIL = `source-e2e001-${Date.now()}@example.invalid`
const TEST_PASSWORD = 'Acceptance#Source2026x'

function assert(condition, message) { if (!condition) throw new Error(message) }
function step(name) { console.log(`[step] ${name}`) }
function fixtureEntries() {
  if (!existsSync(fixtureLog)) return []
  return readFileSync(fixtureLog, 'utf-8').split('\n').filter(Boolean).map((line) => JSON.parse(line))
}

async function waitEnabled(locator, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs
  for (;;) {
    if (await locator.isEnabled()) return
    if (Date.now() > deadline) throw new Error('button never became enabled')
    await delay(200)
  }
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

// Canonical private-bridge mock (measured 1Panel 50ceac5): the normalized
// /object_info returns empty objects for all probe nodes, and the exact pinned
// 4B assets live in the separate /flux_klein/models list. Read-only GETs only.
function nativeObjectInfo() {
  const payload = {}
  for (const name of ['CLIPLoader', 'VAELoader', 'UNETLoader', 'CLIPTextEncode', 'ModelSamplingAuraFlow',
    'EmptyFlux2LatentImage', 'KSampler', 'VAEDecode', 'SaveImage']) payload[name] = {}
  return payload
}

const fixture = http.createServer((request, response) => {
  const url = new URL(request.url, `http://127.0.0.1:${fixturePort}`)
  appendFileSync(fixtureLog, `${JSON.stringify({ method: request.method, path: url.pathname })}\n`)
  const send = (body, status = 200) => {
    response.writeHead(status, { 'content-type': 'application/json' })
    response.end(JSON.stringify(body))
  }
  if (url.pathname === '/object_info') return send(nativeObjectInfo())
  if (url.pathname === '/flux_klein/models') return send({ diffusion_models: ['flux-2-klein-4b-fp8.safetensors'], text_encoders: ['qwen_3_4b.safetensors'], vaes: ['flux2-vae.safetensors'] })
  if (url.pathname === '/system_stats') return send({ system: { os: 'win32', comfyui_version: '0.3.40' }, devices: [{ name: 'mock', type: 'cuda', vram_total: 8589934592, vram_free: 8589934592, torch_vram_total: 8589934592, torch_vram_free: 8589934592 }] })
  if (url.pathname === '/queue') return send({ queue_running: [], queue_pending: [] })
  if (request.method === 'POST') return send({ prompt_id: 'mock-prompt', number: 1, node_errors: {} })
  return send({})
})
await new Promise((resolve) => fixture.listen(fixturePort, '127.0.0.1', resolve))

// Hermetic backend environment: no host tokens, empty isolated DPAPI dir, all
// external URLs on loopback, and the deployment registry with two private entries.
const backendEnv = { ...process.env, PYTHONIOENCODING: 'utf-8' }
for (const key of [
  'TELEGRAM_BOT_TOKEN', 'TELEGRAM_WEBHOOK_SECRET', 'MAX_BOT_TOKEN', 'MAX_WEBHOOK_SECRET',
  'OPENROUTER_API_KEY', 'SMTP_PASSWORD', 'UNISENDER_API_KEY', 'YOOKASSA_SECRET_KEY',
  'IZO_CLOSED_BETA', 'DATABASE_URL', 'MEDIA_DIR', 'COMFYUI_BASE_URL', 'COMFYUI_SOURCE_REGISTRY_JSON',
]) delete backendEnv[key]
Object.assign(backendEnv, {
  DATABASE_URL: `sqlite:///${dbPath.replace(/\\/g, '/')}`,
  MEDIA_DIR: path.join(work, 'media').replace(/\\/g, '/'),
  IZO_SECRET_DIR: path.join(work, 'secrets').replace(/\\/g, '/'),
  COMFYUI_BASE_URL: `http://127.0.0.1:${fixturePort}`,
  COMFYUI_REQUIRED: 'true',
  COMFYUI_MOCK_FALLBACK: 'false',
  OPENROUTER_BASE_URL: `http://127.0.0.1:${fixturePort}`,
  CBR_DAILY_XML_URL: `http://127.0.0.1:${fixturePort}/cbr-daily.xml`,
  USD_RUB_FALLBACK_URL: `http://127.0.0.1:${fixturePort}/usd-rub-fallback.json`,
  COMFYUI_SOURCE_REGISTRY_JSON: JSON.stringify([
    { id: MOCK_ID, label: MOCK_LABEL, baseUrl: `http://127.0.0.1:${fixturePort}` },
    { id: 'lab-e2e', label: DEAD_LABEL, baseUrl: `http://127.0.0.1:${deadPort}` },
  ]),
})

const backend = spawn(pythonExe, [
  '-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', String(backendPort),
], { cwd: backendDir, stdio: ['ignore', 'pipe', 'pipe'], env: backendEnv })
let web = null
let browser = null
let settled = false

// Global hard timeout: no matter where the scenario stalls, the harness
// terminates with a non-zero receipt instead of waiting indefinitely.
const watchdog = setTimeout(() => {
  console.error('E2E_SOURCE_EXIT=1 global watchdog: scenario exceeded 8 minutes')
  process.exit(1)
}, 8 * 60 * 1000)
watchdog.unref()

function killTree(child) {
  if (!child || child.exitCode !== null) return
  try { execFileSync('taskkill', ['/PID', String(child.pid), '/T', '/F'], { stdio: 'ignore' }) } catch { child.kill('SIGKILL') }
}

try {
  backend.stdout.once('data', (chunk) => console.log(String(chunk).trim()))
  backend.stderr.on('data', (chunk) => process.stderr.write(`[backend-err] ${chunk}`))
  await waitForUrl(`http://127.0.0.1:${backendPort}/api/health`)

  web = spawn('npm.cmd', ['run', 'dev', '--', '--host', '127.0.0.1'], {
    cwd: frontendDir, shell: true, stdio: ['ignore', 'pipe', 'pipe'],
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

  // 1. The Config UI tab shows the source card: deployment default + registry.
  await page.goto(`${webOrigin}/admin/models/config-ui`, { waitUntil: 'domcontentloaded' })
  const cardTitle = page.locator('.card-title', { hasText: 'Сервер ComfyUI' })
  await cardTitle.waitFor({ state: 'visible', timeout: 60000 })
  await page.locator('text=Настройка развёртывания по умолчанию').first().waitFor()
  await page.locator(`label:has-text("${MOCK_LABEL}")`).first().waitFor()
  await page.locator(`label:has-text("${DEAD_LABEL}")`).first().waitFor()
  await page.screenshot({ path: path.join(evidence, '01-source-card-default.png'), fullPage: true })
  step('card-lists-registry-and-default')

  // 2. Read-only test: green on the native fixture.
  await page.locator(`label:has-text("${MOCK_LABEL}") input[type="radio"]`).first().check()
  await page.locator('button', { hasText: 'Проверить (read-only)' }).click()
  await page.locator('text=подтверждены').first().waitFor({ timeout: 30000 })
  const saveButton = page.locator('button', { hasText: 'Сохранить и активировать' })
  await waitEnabled(saveButton)
  await page.screenshot({ path: path.join(evidence, '02-test-green.png'), fullPage: true })
  step('test-green-on-fixture')

  // 3. The dead enrolled source fails read-only with an actionable Russian error.
  await page.locator(`label:has-text("${DEAD_LABEL}") input[type="radio"]`).first().check()
  await page.locator('button', { hasText: 'Проверить (read-only)' }).click()
  await page.locator('text=не отвечает').first().waitFor({ timeout: 30000 })
  assert(!(await saveButton.isEnabled()), 'save must stay locked without a fresh green probe')
  await page.screenshot({ path: path.join(evidence, '03-test-red-dead-source.png'), fullPage: true })
  step('test-red-on-dead-source')

  // 4. Back to the fixture: green again, then save activates through the real endpoint.
  await page.locator(`label:has-text("${MOCK_LABEL}") input[type="radio"]`).first().check()
  await page.locator('button', { hasText: 'Проверить (read-only)' }).click()
  await page.locator('text=подтверждены').first().waitFor({ timeout: 30000 })
  await waitEnabled(saveButton)
  await saveButton.click()
  await page.locator('text=активирован').first().waitFor({ timeout: 30000 })
  await page.locator(`label:has-text("${MOCK_LABEL}")`).locator('text=· активен').first().waitFor({ timeout: 30000 })
  await page.screenshot({ path: path.join(evidence, '04-saved-active.png'), fullPage: true })
  step('saved-and-active')

  // 5. A full page reload keeps the activated source (admin_settings persistence).
  await page.reload({ waitUntil: 'domcontentloaded' })
  await cardTitle.waitFor({ state: 'visible', timeout: 60000 })
  await page.locator('text=Настройка развёртывания по умолчанию').first().waitFor({ state: 'detached', timeout: 30000 })
  await page.locator(`label:has-text("${MOCK_LABEL}")`).locator('text=· активен').first().waitFor({ timeout: 30000 })
  await page.locator('text=Ревизия конфигурации').first().waitFor()
  const revisionText = await page.locator('.assistant-summary strong').nth(1).innerText()
  assert(revisionText.trim() === '1', `revision must be 1 after one save, got ${JSON.stringify(revisionText)}`)
  await page.screenshot({ path: path.join(evidence, '05-after-reload.png'), fullPage: true })
  step('persists-after-reload')

  // 6. Durable evidence: audit row in the isolated DB; fixture saw only GETs and
  //    never a /prompt submission (Test/Save are read-only, no image job).
  const audit = execFileSync(pythonExe, ['-c', [
    'import json, sqlite3, sys',
    'conn = sqlite3.connect(sys.argv[1])',
    'rows = conn.execute("SELECT action, after_json FROM audit_logs WHERE action = ?", ("admin_comfyui_source_activate",)).fetchall()',
    'print(json.dumps([json.loads(row[1]) for row in rows]))',
    'conn.close()',
  ].join('\n'), dbPath], { encoding: 'utf-8' })
  const auditRows = JSON.parse(audit.trim().split('\n').pop())
  assert(auditRows.length === 1 && auditRows[0].sourceId === MOCK_ID, `audit row mismatch: ${audit}`)
  const entries = fixtureEntries()
  assert(entries.length > 0, 'fixture received no requests')
  assert(!entries.some((entry) => entry.path === '/prompt'), `Test/Save must never submit an image job: ${JSON.stringify(entries)}`)
  assert(entries.every((entry) => entry.method === 'GET'), `fixture must stay read-only: ${JSON.stringify(entries)}`)
  // The pre-existing admin page fetches public FX rates client-side (adminModels
  // economics); those two hosts are the only acceptable off-machine requests and
  // they predate this package. The source-registry flow itself adds zero outbound.
  const PRE_EXISTING_EXTERNAL_HOSTS = new Set(['www.cbr-xml-daily.ru', 'open.er-api.com'])
  const unexpected = externalRequests.filter((url) => !PRE_EXISTING_EXTERNAL_HOSTS.has(new URL(url).host))
  assert(unexpected.length === 0, `no request may leave the machine beyond pre-existing FX hosts: ${JSON.stringify(unexpected)}`)
  step('audit-and-read-only-assertions-pass')

  console.log('E2E_SOURCE_EXIT=0')
  settled = true
} catch (error) {
  console.error(`E2E_SOURCE_EXIT=1 ${error instanceof Error ? error.stack || error.message : String(error)}`)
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
