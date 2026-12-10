// Browser acceptance for IZO-CHAT-LOCAL-DEFAULT-001: the actual discovered
// local Qwen model must be selectable AND savable as the admin default. REAL
// backend (trusted-admin boundary, field-scoped chat settings route, phone-chat
// router, SQLite) + REAL frontend over Vite against fake loopback upstreams
// (llama.cpp streaming, unavailable Ollama, public OpenRouter catalog). Two
// automatic backend starts share ONE isolated database and prove the owner
// loop: admin default = the real llama registry row, save and restart, a
// fresh chat streams on that model WITHOUT explicit selection, an alternative
// stays explicitly selectable, the saved private prompt reaches the upstream
// exactly once as the single system message, old history is retained and
// prices/tariffs/other settings are untouched. No real proxy, no school Qwen,
// no network providers, no real keys.
import { spawn, spawnSync } from 'node:child_process'
import { readFileSync, rmSync } from 'node:fs'
import { setTimeout as delay } from 'node:timers/promises'
import path from 'node:path'
import process from 'node:process'

import { chromium } from 'playwright'

const backendPort = Number(process.env.E2E_IZOCHAT_BACKEND_PORT || 8131)
const webPort = Number(process.env.E2E_IZOCHAT_WEB_PORT || 5197)
const webOrigin = `http://localhost:${webPort}`
const pythonExe = process.env.E2E_IZOCHAT_PYTHON
  || path.join(process.env.TEMP || 'C:\\Temp', 'opencode', 'izo-test-venv', 'Scripts', 'python.exe')
const frontendDir = import.meta.dirname
const backendDir = path.resolve(frontendDir, '..', 'backend')
const harnessPath = path.join(backendDir, 'test_izo_chat_admin_ui_support.py')
const dbPath = path.join(process.env.TEMP || 'C:\\Temp', 'opencode', `e2e-izochat-admin-${process.pid}.sqlite3`)
const statePath = path.join(process.env.TEMP || 'C:\\Temp', 'opencode', `e2e-izochat-admin-${process.pid}-state.json`)
const lastChatPath = `${statePath}.lastchat.json`
const PROMPT = 'E2E-PRIVAT-ПРОМПТ-42'
const OLD_USER_TEXT = 'E2E старое сообщение до рестарта'
const NEW_USER_TEXT = 'E2E новое сообщение после рестарта'
const LLAMA_MODEL = 'qwen3-35b-xl'
const LLAMA_DEFAULT = `llama:${LLAMA_MODEL}`
const ALT_CHOICE = 'deepseek/deepseek-v4-flash'
const ALT_NAME = 'DeepSeek V4 Flash'

function assert(condition, message) { if (!condition) throw new Error(message) }

async function waitForUrl(url, timeoutMs = 120000) {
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

function startBackend() {
  return spawn(
    pythonExe,
    [harnessPath, '--port', String(backendPort), '--db', dbPath, '--state', statePath, '--web-origin', webOrigin],
    { cwd: backendDir, stdio: ['ignore', 'ignore', 'pipe'], env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' } },
  )
}

async function readSessionToken() {
  for (let attempt = 0; attempt < 40; attempt += 1) {
    try {
      const state = JSON.parse(readFileSync(statePath, 'utf8'))
      if (state.sessionToken) return state
    } catch { /* harness still seeding */ }
    await delay(250)
  }
  throw new Error('harness never wrote the session state file')
}

async function apiJson(browserPage, apiPath, init) {
  const raw = await browserPage.evaluate(async ({ apiPath, init }) => {
    const response = await fetch(`/api${apiPath}`, init)
    return { status: response.status, body: await response.text() }
  }, { apiPath, init: init ? { method: init.method, headers: init.headers } : undefined })
  assert(raw.status < 400, `API ${apiPath} -> HTTP ${raw.status}: ${raw.body.slice(0, 200)}`)
  return JSON.parse(raw.body)
}

async function loginAsAdmin(browser, state) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  await context.addCookies([{ name: state.cookieName, value: state.sessionToken, url: webOrigin }])
  return context
}

async function chooseChatModel(page, rowName) {
  await page.locator('.dc-model-button').click()
  const sheet = page.getByRole('dialog', { name: 'Выбор модели' })
  await sheet.waitFor()
  await sheet.getByRole('button', { name: rowName }).click()
  await sheet.waitFor({ state: 'detached', timeout: 5000 })
}

async function sendChatMessage(page, text, pieceOne, pieceTwo) {
  await page.getByPlaceholder('Сообщение…').fill(text)
  await page.getByRole('button', { name: 'Отправить' }).click()
  await page.waitForFunction(
    (piece) => [...document.querySelectorAll('.assistant-body')].some((node) => (node.textContent || '').includes(piece)),
    pieceOne, { timeout: 30000 },
  )
  await page.waitForFunction(
    (piece) => [...document.querySelectorAll('.assistant-body')].some((node) => (node.textContent || '').includes(piece)),
    pieceTwo, { timeout: 30000 },
  )
  await page.locator('.dc-message.turn-assistant.done').first().waitFor({ timeout: 30000 })
}

let web = null
let backend = null
let browser = null
try {
  backend = startBackend()
  await waitForUrl(`http://127.0.0.1:${backendPort}/api/auth/bootstrap-v2`)
  web = spawn('npm.cmd', ['run', 'dev'], {
    cwd: frontendDir,
    shell: true,
    stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...process.env, VITE_DEV_PORT: String(webPort), VITE_API_PROXY_TARGET: `http://127.0.0.1:${backendPort}` },
  })
  await waitForUrl(`${webOrigin}/`, 90000)

  const firstState = await readSessionToken()
  const pieceOne = firstState.pieceOne
  const pieceTwo = firstState.pieceTwo
  const fullReply = `${pieceOne} ${pieceTwo}`
  browser = await chromium.launch({ headless: true })

  // ---- Process #1: admin saves the real llama row as default + private prompt.
  let context = await loginAsAdmin(browser, firstState)
  let page = await context.newPage()
  const pageErrors = []
  page.on('pageerror', (error) => pageErrors.push(error.message))

  await page.goto(`${webOrigin}/admin/models/izochat`, { waitUntil: 'networkidle' })
  await page.getByRole('heading', { name: 'Модель по умолчанию', exact: true }).waitFor()
  // The effective catalog lists the real registry rows; the legacy alias row
  // is deduplicated away while real llama rows exist (no history rewrite).
  const catalogCodes = await page.locator('.aicz-table code').allTextContents()
  assert(catalogCodes.includes(LLAMA_DEFAULT), `catalog table missing ${LLAMA_DEFAULT}`)
  assert(catalogCodes.includes(ALT_CHOICE), `catalog table missing ${ALT_CHOICE}`)
  assert(!catalogCodes.includes('local:izo-chat'), 'the legacy alias row was not deduplicated from the catalog')
  // The real llama row IS offered as a default candidate with its exact id.
  const optionValues = await page.locator('select[aria-label="Модель по умолчанию"] option').evaluateAll(
    (options) => options.map((option) => option.value),
  )
  assert(optionValues.includes(LLAMA_DEFAULT), 'the real llama row is not offered as the default model')

  const before = await apiJson(page, '/admin/assistants')
  const beforeChat = { ...before.config.chat }
  await page.locator('select[aria-label="Модель по умолчанию"]').selectOption(LLAMA_DEFAULT)
  await page.getByRole('textbox', { name: 'Системный промпт' }).fill(PROMPT)
  await page.getByRole('button', { name: 'Сохранить' }).click()
  await page.getByText('Сохранено:', { exact: false }).waitFor()

  const afterSave = await apiJson(page, '/admin/assistants')
  assert(afterSave.config.chat.defaultModel === LLAMA_DEFAULT, `llama default not persisted: ${afterSave.config.chat.defaultModel}`)
  assert(afterSave.config.chat.systemPrompt === PROMPT, 'system prompt not persisted')
  for (const key of ['publishedApiModels', 'enabledApiModels', 'apiTokenCosts', 'apiTierAccess', 'contextChars', 'localNumCtx']) {
    assert(JSON.stringify(afterSave.config.chat[key]) === JSON.stringify(beforeChat[key]), `save overwrote current setting ${key}`)
  }
  assert(JSON.stringify(afterSave.config.voice) === JSON.stringify(before.config.voice), 'save overwrote voice settings')
  assert(JSON.stringify(afterSave.config.improve) === JSON.stringify(before.config.improve), 'save overwrote improve settings')
  const catalogRaw = await page.evaluate(async () => (await fetch('/api/phone/chat/models')).text())
  assert(!catalogRaw.includes(PROMPT), 'the private prompt leaked into the public catalog')
  await context.close()

  // Old history + default routing before restart: a fresh session has no
  // explicit pick, so the chat must run on the saved llama default.
  context = await loginAsAdmin(browser, firstState)
  page = await context.newPage()
  page.on('pageerror', (error) => pageErrors.push(error.message))
  await page.goto(`${webOrigin}/chat`, { waitUntil: 'networkidle' })
  await page.getByRole('heading', { name: 'Что хотите сделать?' }).waitFor()
  assert((await page.locator('.dc-model-button').textContent())?.includes(LLAMA_MODEL), 'the chat did not adopt the saved llama default')
  await sendChatMessage(page, OLD_USER_TEXT, pieceOne, pieceTwo)
  // An alternative model stays explicitly selectable in the picker.
  await chooseChatModel(page, ALT_NAME)
  assert((await page.locator('.dc-model-button').textContent())?.includes('DeepSeek'), 'the alternative model could not be explicitly selected')
  await context.close()

  // ---- Process #2: same isolated database, restarted automatically.
  backend.kill()
  await delay(1500)
  rmSync(statePath, { force: true })
  rmSync(lastChatPath, { force: true })
  backend = startBackend()
  await waitForUrl(`http://127.0.0.1:${backendPort}/api/auth/bootstrap-v2`)
  const secondState = await readSessionToken()

  context = await loginAsAdmin(browser, secondState)
  page = await context.newPage()
  page.on('pageerror', (error) => pageErrors.push(error.message))
  await page.goto(`${webOrigin}/admin/models/izochat`, { waitUntil: 'networkidle' })
  await page.getByRole('heading', { name: 'Модель по умолчанию', exact: true }).waitFor()
  const persistedDefault = await page.locator('select[aria-label="Модель по умолчанию"]').inputValue()
  assert(persistedDefault === LLAMA_DEFAULT, `llama default lost after restart: ${persistedDefault}`)
  const persistedPrompt = await page.getByRole('textbox', { name: 'Системный промпт' }).inputValue()
  assert(persistedPrompt === PROMPT, 'prompt lost after restart')

  // Old history renders after the restart, exactly once.
  await page.goto(`${webOrigin}/chat`, { waitUntil: 'networkidle' })
  const threadOpen = page.locator('.thread-item .thread-open').filter({ hasText: OLD_USER_TEXT.slice(0, 20) }).first()
  await threadOpen.waitFor({ timeout: 20000 })
  await threadOpen.click()
  const savedBodies = page.locator('.assistant-body').filter({ hasText: fullReply })
  await savedBodies.first().waitFor({ timeout: 20000 })
  assert(await savedBodies.count() === 1, `old answer appears ${await savedBodies.count()} times after restart`)
  assert((await page.getByText(OLD_USER_TEXT, { exact: true }).count()) >= 1, 'old user message missing after restart')

  // Default-routed streaming after the restart, with no explicit selection.
  // The user already has threads, so start a fresh one via «Новый чат».
  await page.goto(`${webOrigin}/chat`, { waitUntil: 'networkidle' })
  await page.locator('.dc-new-chat').click()
  await page.getByPlaceholder('Сообщение…').waitFor({ timeout: 20000 })
  await page.waitForFunction(
    (model) => (document.querySelector('.dc-model-button')?.textContent || '').includes(model),
    LLAMA_MODEL, { timeout: 20000 },
  ).catch(() => { throw new Error('the restarted chat did not adopt the llama default') })
  await sendChatMessage(page, NEW_USER_TEXT, pieceOne, pieceTwo)

  // The saved prompt reached the llama upstream exactly once, on the real model.
  const lastChat = JSON.parse(readFileSync(lastChatPath, 'utf8'))
  assert(lastChat.model === LLAMA_MODEL, `the streamed answer did not run on the llama default: ${lastChat.model}`)
  const systemMessages = (lastChat.messages || []).filter((message) => message.role === 'system')
  assert(systemMessages.length === 1, `expected exactly one system message, got ${systemMessages.length}`)
  assert(systemMessages[0].content.includes(PROMPT), 'the saved prompt is missing from the single system message')

  assert(pageErrors.length === 0, `page errors: ${pageErrors.join('; ')}`)
  console.log('IZOCHAT_LOCAL_DEFAULT_E2E_OK adminDefaultIsRealLlamaRow=true defaultPersistedThroughRestart=true defaultRoutedStreamingBeforeAndAfterRestart=true alternativeExplicitlySelectable=true legacyAliasDeduplicated=true promptAppliedExactlyOnceAsSingleSystemMessage=true promptPrivateInCatalog=true oldHistoryRetained=true pricesTariffsAndOtherSettingsUntouched=true processes=2 sameIsolatedDb=true scope=isolated-browser+fake-loopback-upstreams (not a real proxy, not school Qwen, no real keys)')
} finally {
  if (browser) await browser.close().catch(() => undefined)
  for (const child of [web, backend]) {
    if (!child || child.exitCode !== null) continue
    if (process.platform === 'win32') spawnSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], { stdio: 'ignore' })
    else child.kill('SIGKILL')
  }
}
