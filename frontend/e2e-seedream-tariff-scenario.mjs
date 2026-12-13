// Invoked by the existing isolated browser suite; never run as a duplicate suite.
export async function verifySeedreamTariffBadge(browser, { webOrigin, installMocks, assert }) {
  async function check(mobile, invalidLocked = false, recovering = false) {
    const page = await browser.newPage({ viewport: mobile ? { width: 390, height: 844 } : { width: 1400, height: 900 } })
    const state = { mobile, paidFixture: true, planLocked: true, invalidLocked, modelGets: 0, dispatches: 0, quotes: 0 }
    await installMocks(page, state)
    if (recovering) {
      await page.addInitScript(() => sessionStorage.setItem('izo:polza-image:attempt:v1:fresh-default',
        JSON.stringify({ id: 'pza-00000000-0000-4000-8000-000000000001', quote: 'a'.repeat(64), promptHash: 'b'.repeat(64) })))
    }
    await page.route('**/profile/tariffs', route => route.fulfill({ contentType: 'text/html', body: '<h1>Тарифы</h1>' }))
    try {
      await page.goto(webOrigin + (mobile ? '/phone/image' : '/#text-to-image'), { waitUntil: 'networkidle' })
      if (invalidLocked) {
        assert(await page.getByText('Seedream 4').count() === 0, 'malformed restricted offer must stay hidden')
      } else {
        const panel = page.getByRole('region', { name: 'Изображения через Пользу ИИ: другой тариф' })
        const link = panel.getByRole('link', { name: /Seedream 4.*ИЗО Плюс/ })
        await link.waitFor()
        assert(await link.getAttribute('href') === '/profile/tariffs', 'actual tariff link missing')
        assert(await panel.getByRole('button').count() === 0, 'locked offer displayed a paid send control')
        if (recovering) {
          await page.getByRole('region', { name: 'Проверка предыдущего запроса через Пользу ИИ' }).waitFor()
        }
        await Promise.all([page.waitForURL('**/profile/tariffs'), link.click()])
      }
      assert(state.quotes > 0 && state.dispatches === 0, 'tariff visibility or CTA dispatched a generation')
      console.log('SEEDREAM_TARIFF_BADGE_OK', mobile ? 'phone' : 'desktop', invalidLocked ? 'invalid hidden' : 'named lock')
    } finally { await page.close() }
  }
  await Promise.all([check(false), check(true), check(true, true), check(true, false, true)])
}
