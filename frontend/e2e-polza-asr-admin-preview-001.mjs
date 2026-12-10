import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const base = process.env.QA_ADMIN_BASE_URL || 'http://127.0.0.1:5280'
assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/u)
const browser = await chromium.launch({ headless: true, args: ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'] })
try {
  const page = await browser.newPage()
  let relayReady = false
  let previewCalls = 0
  let writes = 0
  const mockStatus = { ok: true, baseUrl: '', models: [] }
  await page.context().grantPermissions(['microphone'], { origin: base })
  await page.route('**/*', (route) => new URL(route.request().url()).origin === base ? route.continue() : route.abort())
  await page.route('**/api/**', (route) => {
    const raw = route.request()
    const url = new URL(raw.url())
    if (url.pathname === '/api/auth/bootstrap-v2') return route.fulfill({ json: { installation_id: 'asr-fixture', anonymous_id: 'fixture' } })
    if (url.pathname === '/api/me-v2') return route.fulfill({ json: {
      internal_user_id: 'fixture-admin', profile: { display_name: 'fixture', public_user_code: 'FIXTURE' },
      account: { role: 'admin', plan: 'admin', token_balance: 0 },
    } })
    if (url.pathname === '/api/admin/assistants') return route.fulfill({ json: {
      ok: true, config: { voice: { localModel: 'local', qwenModel: 'qwen', qwenBaseUrl: '', apiModel: '',
        route: 'local', queueTimeoutSeconds: 1, requestTimeoutSeconds: 45, minRecordingSeconds: 1,
        transcriptionPublished: true, speechPublished: false }, improve: {} },
      ollama: mockStatus, qwen: mockStatus, openrouterConfigured: false, openrouterAudioModels: [],
      polzaASR: { ready: relayReady, socketReady: relayReady, keyConfigured: relayReady,
        models: ['ai-sage/gigaam-v3', 'openai/whisper-large-v3-turbo'] },
      usage: { totals: {}, recent: [] },
    } })
    if (url.pathname === '/api/admin/assistants/voice-test') {
      previewCalls += 1
      assert.equal(raw.method(), 'POST')
      assert.equal(url.searchParams.get('provider'), 'polza')
      assert.equal(url.searchParams.get('polza_confirmed'), 'true')
      assert.equal(url.searchParams.get('polza_model'), 'openai/whisper-large-v3-turbo')
      assert.match(raw.headers()['content-type'], /^multipart\/form-data; boundary=/u)
      return route.fulfill({ json: { ok: true, provider: 'polza', model: 'openai/whisper-large-v3-turbo',
        text: 'Тестовая расшифровка', latencyMs: 120, usage: {} } })
    }
    if (raw.method() !== 'GET' && url.pathname.startsWith('/api/admin/')) writes += 1
    return route.fulfill({ json: {} })
  })
  const at = `${base}/admin/models/voice-input`
  await page.goto(at, { waitUntil: 'domcontentloaded' })
  const picker = page.locator('select').filter({ has: page.locator('option[value="polza"]') })
  await picker.waitFor()
  assert.equal(await picker.locator('option[value="polza"]').isDisabled(), true)
  relayReady = true
  await page.reload({ waitUntil: 'domcontentloaded' })
  await picker.selectOption('polza')
  await page.getByLabel('Модель Polza AI для теста').selectOption('openai/whisper-large-v3-turbo')
  await page.getByRole('button', { name: 'Начать запись' }).click()
  await page.getByRole('button', { name: 'Стоп' }).waitFor()
  await page.waitForTimeout(1250)
  await page.getByRole('button', { name: 'Стоп' }).click()
  const send = page.getByRole('button', { name: 'Отправить запись в Polza AI', exact: true })
  await send.waitFor()
  assert.equal(previewCalls, 0)
  await send.click()
  await page.getByText('Тестовая расшифровка', { exact: true }).waitFor()
  assert.equal(previewCalls, 1)
  assert.equal(writes, 0)
  console.log('POLZA_ASR_ADMIN_CONSENT_BROWSER_PASS')
} finally {
  await browser.close()
}
