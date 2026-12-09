// Browser acceptance for LOCAL-QWEN-STREAM-001: an isolated authenticated
// desktop session against a REAL local backend (real phone-chat router, real
// lifecycle, real SQLite) whose llama.cpp upstream is a deterministic local
// fixture emitting two non-blank pieces with a delay. Proves the first piece
// is visible in the DOM before the second piece/terminal event, the identical
// answer survives reload exactly once, and an abort leaves no completed
// record. This is NOT a real reverse proxy and NOT the school Qwen.
import { spawn, spawnSync } from 'node:child_process'
import { setTimeout as delay } from 'node:timers/promises'
import path from 'node:path'
import process from 'node:process'

import { chromium } from 'playwright'

const backendPort = Number(process.env.E2E_STREAM_BACKEND_PORT || 8123)
const webPort = Number(process.env.E2E_STREAM_WEB_PORT || 5199)
// Vite binds to localhost only; the backend harness binds to 127.0.0.1.
const webOrigin = `http://localhost:${webPort}`
const pythonExe = process.env.E2E_STREAM_PYTHON
  || path.join(process.env.TEMP || 'C:\\Temp', 'opencode', 'izo-test-venv', 'Scripts', 'python.exe')
const frontendDir = import.meta.dirname
const backendDir = path.resolve(frontendDir, '..', 'backend')
const dbPath = path.join(process.env.TEMP || 'C:\\Temp', 'opencode', `e2e-stream-${process.pid}.sqlite3`)
const PIECE_ONE = 'Первая часть ответа от локального Qwen.'
const PIECE_TWO = 'Вторая часть ответа полностью собрана и сохранена.'
const FULL_REPLY = `${PIECE_ONE} ${PIECE_TWO}`
const USER_TEXT = 'Проверка инкрементального потока от локального Qwen'

function assert(condition, message) { if (!condition) throw new Error(message) }

async function waitForUrl(url, timeoutMs = 30000) {
  const deadline = Date.now() + timeoutMs
  for (;;) {
    try {
      const response = await fetch(url)
      if (response.ok) return
    } catch { /* still starting */ }
    if (Date.now() > deadline) throw new Error(`timeout waiting for ${url}`)
    await delay(250)
  }
}

const backend = spawn(
  pythonExe,
  [path.join(backendDir, 'test_phone_chat_stream_support.py'), '--port', String(backendPort), '--db', dbPath],
  { cwd: backendDir, stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, PYTHONIOENCODING: 'utf-8' } },
)
let web = null
let browser = null
try {
  await waitForUrl(`http://127.0.0.1:${backendPort}/api/auth/bootstrap-v2`)
  web = spawn('npm.cmd', ['run', 'dev'], {
    cwd: frontendDir,
    shell: true,
    stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, VITE_DEV_PORT: String(webPort), VITE_API_PROXY_TARGET: `http://127.0.0.1:${backendPort}` },
  })
  await waitForUrl(`${webOrigin}/`, 60000)

  browser = await chromium.launch({ headless: true })
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  const pageErrors = []
  page.on('pageerror', (error) => pageErrors.push(error.message))

  await page.goto(`${webOrigin}/chat`, { waitUntil: 'networkidle' })
  await page.getByRole('heading', { name: 'Что хотите сделать?' }).waitFor()

  // Select the local llama.cpp model in the ordinary model chooser.
  await page.getByRole('button', { name: /ИЗО Чат/ }).last().click()
  const sheet = page.getByRole('dialog', { name: 'Выбор модели' })
  await sheet.waitFor()
  await sheet.getByRole('button', { name: 'qwen3-35b-xl' }).click()
  // chooseModel closes the sheet itself (setModelOpen(false)).
  await sheet.waitFor({ state: 'detached', timeout: 5000 })

  // Record every assistant-text mutation with a timestamp.
  await page.evaluate(() => {
    window.__snapshots = []
    const started = performance.now()
    const container = document.querySelector('.dc-messages')
    new MutationObserver(() => {
      const bodies = [...container.querySelectorAll('.assistant-body')].map((node) => node.textContent || '')
      window.__snapshots.push({ t: performance.now() - started, text: bodies.at(-1) || '' })
    }).observe(container, { subtree: true, childList: true, characterData: true })
  })

  await page.getByPlaceholder('Сообщение…').fill(USER_TEXT)
  await page.getByRole('button', { name: 'Отправить' }).click()

  // THE decisive check: the first piece must be visible before the second.
  await page.waitForFunction(
    (piece) => [...document.querySelectorAll('.assistant-body')].some((node) => (node.textContent || '').includes(piece)),
    PIECE_ONE,
    { timeout: 20000 },
  )
  await page.waitForFunction(
    (piece) => [...document.querySelectorAll('.assistant-body')].some((node) => (node.textContent || '').includes(piece)),
    PIECE_TWO,
    { timeout: 20000 },
  )
  // The terminal done event arrives after the fixture's [DONE] and the
  // durable save; wait for the message to leave the pending status.
  await page.locator('.dc-message.turn-assistant.done').first().waitFor({ timeout: 20000 })

  const snapshots = await page.evaluate(() => window.__snapshots)
  const incremental = snapshots.find((item) => item.text.includes(PIECE_ONE) && !item.text.includes(PIECE_TWO))
  assert(incremental, 'the first piece was never visible alone before the second piece')
  const finalSnapshot = snapshots.at(-1)
  assert(finalSnapshot.text.includes(PIECE_ONE) && finalSnapshot.text.includes(PIECE_TWO), 'final streamed text is incomplete')
  assert(incremental.t < snapshots.find((item) => item.text.includes(PIECE_TWO)).t, 'first piece did not precede the second')

  // Reload: the saved answer must appear exactly once under the same identity.
  await page.reload({ waitUntil: 'networkidle' })
  // The lifecycle retitles the thread from the first user message; reopen it.
  const threadOpen = page.locator('.thread-item .thread-open').filter({ hasText: USER_TEXT.slice(0, 30) }).first()
  await threadOpen.waitFor({ timeout: 15000 })
  await threadOpen.click()
  const savedBodies = page.locator('.assistant-body').filter({ hasText: FULL_REPLY })
  await savedBodies.first().waitFor()
  assert(await savedBodies.count() === 1, `saved answer appears ${await savedBodies.count()} times, expected exactly 1`)
  assert(await page.getByText(USER_TEXT, { exact: true }).count() >= 1, 'user message missing after reload')

  // Abort scenario: a second message killed mid-stream must not complete.
  // The second piece arrives ~0.8s after the first, so closing as soon as the
  // first assistant body of the new turn appears guarantees a mid-stream kill.
  await page.getByPlaceholder('Сообщение…').fill('Второе сообщение для проверки обрыва')
  await page.getByRole('button', { name: 'Отправить' }).click()
  await page.waitForFunction(() => document.querySelectorAll('.assistant-body').length >= 2, { timeout: 20000 })
  await page.close()
  await delay(2000) // the backend notices the disconnect at its next stream yield
  const state = await (await fetch(`http://127.0.0.1:${backendPort}/e2e-state`)).json()
  const firstRequest = state.requests.find((item) => item.state === 'succeeded')
  assert(firstRequest, 'the first message never reached a succeeded lifecycle record')
  const aborted = state.requests.filter((item) => item.state !== 'succeeded')
  assert(aborted.length === 1 && aborted[0].state === 'failed', `aborted request states: ${JSON.stringify(state.requests)}`)
  assert(state.upstream.chat === 2, `expected 2 upstream chat calls, got ${state.upstream.chat}`)
  assert(pageErrors.length === 0, `page errors: ${pageErrors.join('; ')}`)

  console.log(`STREAM_E2E_OK incrementalPieces=true firstPieceBeforeSecond=true reloadPersistedOnce=true abortLeftNoCompletedRecord=true upstreamCalls=${state.upstream.chat} scope=isolated-browser+fixture-upstream (not a real proxy, not school Qwen)`)
} finally {
  if (browser) await browser.close().catch(() => undefined)
  // Kill whole process trees: a lone .kill() on the npm.cmd wrapper would
  // orphan vite, which keeps the inherited stdio pipes open and node alive.
  for (const child of [web, backend]) {
    if (!child || child.exitCode !== null) continue
    if (process.platform === 'win32') spawnSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], { stdio: 'ignore' })
    else child.kill('SIGKILL')
  }
}