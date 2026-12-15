import assert from 'node:assert/strict'
import { platform } from './e2e-studio-availability.mjs'

const steps = [['image', 'image', 'Иллюстрация'], ['video', 'video', 'Кино'], ['audio', 'music', 'Маэстро'],
  ['3d', '3d', 'Скульптор'], ['chat', 'chat', 'Разговор']]
const lockedItems = steps.map(([, kind, name]) => ({ name, kind, availability: 'plan_locked',
  requiredPlans: ['plus'], requiredPlanLabels: { plus: 'Учебный Плюс' }, videoModes: ['text'] }))
const items = steps.map(([, kind, name]) => ({ name, kind, model: 'fixture/' + kind, quote: 'a'.repeat(64),
  limit: 800, metered: true, promptRequired: true, uploads: [], tokens: 5 }))
const videoModes = { text_to_video: [], image_to_video: [], first_last_frame: [], reference_to_video: [] }

export async function verifyLockedTiers(browser, origin) {
  for (const mobile of [false, true]) for (const plan of ['mini', 'plus']) {
    const page = await browser.newPage({ viewport: mobile ? { width: 390, height: 844 } : { width: 1440, height: 920 },
      isMobile: mobile, hasTouch: mobile })
    page.setDefaultTimeout(7500)
    const posts = []
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    await page.route('**/*', async route => {
      const req = route.request(), url = new URL(req.url()), path = url.pathname
      if (url.origin !== origin) return route.abort()
      if (!path.startsWith('/api/')) return route.continue()
      const send = json => route.fulfill({ json })
      if (path.endsWith('bootstrap-v2')) return send({ installation_id: 'qa', anonymous_id: 'qa' })
      if (path.endsWith('me-v2') || path.endsWith('refresh-v2')) {
        return send({ internal_user_id: 'test-' + plan, account: { role: 'user', plan, token_balance: 100 },
          profile: { display_name: 'QA' } })
      }
      if (path.endsWith('/platform')) return send(platform)
      if (path.endsWith('/model-access')) return send({ plan, modes: { text_to_image: { models: [], publishedModels: [] } } })
      if (path.endsWith('/video/config')) return send({ modes: videoModes, plan, availability: {}, videoSlots: 9, economy: { tokenRub: 2 } })
      if (path.endsWith('/chat/models')) return send({ models: [{ id: 'local:qa', name: 'Собеседник', tokenCost: 0,
        tokenKind: 'free', contextChars: 5000, provider: 'local' }], defaultModel: 'local:qa' })
      if (path.endsWith('/chat/threads')) return send({ threads: [] })
      if (path.endsWith('/studio/offers')) return send(plan === 'mini' ? { items: [], lockedItems } : { items })
      if (path.endsWith('/generate') && req.method() === 'POST' && req.headers()['x-izo-image-quote-only'] !== '1') posts.push(path)
      return send({ ok: true, items: [] })
    })
    try {
      for (const [path, , name] of steps) {
        await page.goto(origin + (mobile ? '/phone/' + path : path === 'image' ? '/' : '/' + path), { waitUntil: 'networkidle' })
        const picker = page.locator('.studio-quality').first()
        await picker.locator('.sq-pro').click()
        if (plan === 'mini') {
          const model = picker.locator('.studio-locked-models li').filter({ hasText: name })
          await model.waitFor()
          assert.equal(await model.locator('span').getAttribute('aria-disabled'), 'true')
          assert.equal(await model.getByRole('link', { name: /Учебный Плюс/ }).getAttribute('href'), '/profile/tariffs')
          assert.doesNotMatch(await model.innerText(), /ток\.|₽|signed/)
          assert.equal(await picker.locator('option').getByText(name, { exact: true }).count(), 0)
        } else {
          assert.ok((await picker.locator('option').allTextContents()).some(label => label.includes(name)), path)
          assert.equal(await picker.locator('.studio-locked-models li').count(), 0)
        }
        assert.equal(posts.length, 0)
        console.log('locked tier OK', mobile ? 'phone' : 'desktop', plan, path)
      }
      assert.deepEqual(errors, [])
    } finally {
      await page.close()
    }
  }
}
