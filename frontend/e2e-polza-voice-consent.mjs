import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const origin = new URL(process.env.IZO_E2E_BASE_URL || 'http://127.0.0.1:4178')
assert.ok(['127.0.0.1', 'localhost'].includes(origin.hostname), 'synthetic browser test must stay on loopback')
const routeBase = '/api/tools/transcribe/polza'
const transcript = 'Черновик '.repeat(510) + 'КОНЕЦ ЗАПИСИ'
const token = 'pvc_' + 't'.repeat(32)
const account = { role: 'user', plan: 'mini', token_balance: 20, daily_tokens_remaining: 24 }
const thread = { id: 'fixture-thread', title: 'Проверка', chatModelId: 'local:izo-chat', imageModelId: null,
  videoModelId: null, contextChars: 60000, createdAt: '2026-01-01T00:00:00Z', updatedAt: '2026-01-01T00:00:00Z' }
const model = { id: 'local:izo-chat', name: 'ИЗО Чат', provider: 'local', tokenCost: 0, tokenKind: 'free',
  description: 'Тест', contextChars: 60000, available: true }

const browser = await chromium.launch({ headless: true })
try {
  for (const [path, width] of [['/chat', 1440], ['/phone/chat', 400]]) {
    const page = await browser.newPage({ viewport: { width, height: 900 } })
    let allow = false
    const requests = { challenge: 0, dispatch: 0, legacy: 0, chat: 0 }
    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: {
        getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }),
      } })
      class MockRecorder extends EventTarget {
        static isTypeSupported() { return true }
        state = 'inactive'
        mimeType = 'audio/webm'
        start() { this.state = 'recording' }
        stop() {
          this.state = 'inactive'
          const frame = new Event('dataavailable')
          Object.defineProperty(frame, 'data', { value: new Blob(['synthetic marker'], { type: this.mimeType }) })
          this.dispatchEvent(frame)
          this.dispatchEvent(new Event('stop'))
        }
      }
      Object.defineProperty(window, 'MediaRecorder', { configurable: true, value: MockRecorder })
    })
    await page.route('**/*', async route => {
      const url = new URL(route.request().url())
      if (url.origin !== origin.origin) return route.abort()
      if (!url.pathname.startsWith('/api/')) return route.continue()
      const json = (body, status = 200) => route.fulfill({ json: body, status })
      if (url.pathname === routeBase + '/options') return json({ enabled: allow, models: allow ? ['ai-sage/gigaam-v3'] : [] })
      if (url.pathname === routeBase + '/challenge') {
        requests.challenge++
        assert.equal(route.request().headers()['x-izo-voice-consent'], undefined)
        return json({ consentId: token })
      }
      if (url.pathname === routeBase) {
        requests.dispatch++
        assert.equal(route.request().headers()['x-izo-voice-consent'], token)
        assert.equal(url.search.includes(token), false)
        return json({ status: 'transcript', text: transcript, costRub: '0.0123' })
      }
      if (url.pathname === '/api/tools/transcribe') { requests.legacy++; return json({ text: 'legacy' }) }
      if (url.pathname === '/api/phone/chat') { requests.chat++; return json({ ok: true, reply: 'unexpected' }) }
      if (url.pathname === '/api/phone/v1/platform') return json({ ok: true, apiVersion: 'v1', defaultRoute: '/phone/chat',
        shell: { nativeReact: true }, contracts: { capabilities: 'v1' },
        workspaces: [{ id: 'chat', label: 'Чат', shortLabel: 'Чат', route: '/phone/chat', enabled: true,
          stage: 'ready', navigation: 'primary', operations: [] }] })
      if (url.pathname === '/api/auth/bootstrap-v2') return json({ installation_id: 'test', anonymous_id: 'test' })
      if (url.pathname === '/api/me-v2' || url.pathname === '/api/auth/session/refresh-v2') return json({
        internal_user_id: 'test-user', profile: { display_name: 'Тест' }, account })
      if (url.pathname === '/api/auth/capabilities-v2') return json({ password_login_available: true })
      if (url.pathname === '/api/phone/chat/threads') return json({ ok: true, threads: [thread], thread })
      if (/\/api\/phone\/chat\/threads\/[^/]+\/messages$/.test(url.pathname)) return json({ ok: true, thread, messages: [] })
      if (url.pathname === '/api/phone/chat/models') return json({ ok: true, defaultModel: model.id, models: [model] })
      return json({ ok: true, items: [], modes: {} })
    })
    const toggle = page.getByLabel('Распознавать через Polza AI')
    const options = () => page.waitForResponse(response => response.url().endsWith(routeBase + '/options'))
    await Promise.all([options(), page.goto(origin.origin + path)])
    assert.equal(await toggle.count(), 0, path + ' disabled')
    allow = true
    await Promise.all([options(), page.reload()])
    await toggle.check()
    const mic = page.getByRole('button', { name: /Удерживайте, чтобы/ })
    const dialog = page.getByRole('dialog', { name: 'Подтверждение отправки записи' })
    async function record() {
      const pos = await mic.boundingBox()
      assert.ok(pos, path + ' mic visible')
      await page.mouse.move(pos.x + pos.width / 2, pos.y + pos.height / 2)
      await page.mouse.down()
      await page.waitForTimeout(1100)
      await page.mouse.up()
      await dialog.waitFor()
    }
    await record()
    await dialog.getByRole('button', { name: 'Отмена' }).click()
    assert.deepEqual(requests, { challenge: 0, dispatch: 0, legacy: 0, chat: 0 })
    await record()
    const send = dialog.getByRole('button', { name: 'Отправить' })
    await send.evaluate(button => { button.click(); button.click() })
    try {
      await page.waitForFunction(tail => [...document.querySelectorAll('textarea', { timeout: 8000 })].some(element => element.value.endsWith(tail)), 'КОНЕЦ ЗАПИСИ', { timeout: 8000 })
    } catch (error) {
      console.error(path, JSON.stringify(requests), (await page.locator('body').innerText()).slice(-500))
      throw error
    }
    assert.equal(await page.getByPlaceholder('Сообщение…').inputValue(), transcript)
    assert.deepEqual(requests, { challenge: 1, dispatch: 1, legacy: 0, chat: 0 })
    await page.getByText('Черновик сохранён целиком.', { exact: false }).waitFor()
    console.log(path, 'PASS: hidden by default, cancel zero, double click one, full draft, no chat send')
    await page.close()
  }
} finally {
  await browser.close()
}