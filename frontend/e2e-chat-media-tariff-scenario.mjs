// Tests shared read-only tariff navigation from the chat picker.
export async function runChatMediaScenario(browser,{webOrigin,installMocks,assert}) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
  try {
    const state = { mobile: false, modelGets: 0, videoGets: 0, dispatches: 0, cold: true }
    await installMocks(page, state)
    await page.route('**/profile/tariffs', (route) => route.fulfill({ contentType: 'text/html', body: '<h1>Tariffs</h1>' }))
    await page.goto(webOrigin + '/chat', { waitUntil: 'networkidle' })
    const picker = page.getByRole('dialog', { name: '\u0412\u044b\u0431\u043e\u0440 \u043c\u043e\u0434\u0435\u043b\u0438' })
    const scenarios = [
      ['\u0418\u0437\u043e\u0431\u0440\u0430\u0436\u0435\u043d\u0438\u0435', 'QA Allowed Image', /QA Locked Image.*Pro Studio/, 'QA Unhealthy'],
      ['\u0412\u0438\u0434\u0435\u043e', 'QA Allowed Video', /QA Locked Video.*Studio Plus/, 'QA Unhealthy Video'],
    ]
    for (const [tab, allowed, locked, hidden] of scenarios) {
      await page.getByRole('button', { name: '\u0418\u0417\u041e \u0427\u0430\u0442', exact: true }).last().click()
      await picker.getByRole('button', { name: tab, exact: true }).click()
      await picker.getByText(allowed, { exact: true }).waitFor()
      assert(await picker.getByText(hidden, { exact: true }).count() === 0, 'unhealthy provider leaked into chat')
      await Promise.all([page.waitForURL('**/profile/tariffs'), picker.getByRole('button', { name: locked }).click()])
      assert((allowed.endsWith('Image') ? state.modelGets : state.videoGets) > 1, 'pending cloud offer was not refreshed')
      if (allowed.endsWith('Image')) {
        state.videoGets = 0
        await page.goto(webOrigin + '/chat', { waitUntil: 'networkidle' })
      }
    }
    assert(state.dispatches === 0, 'tariff CTA dispatched a chat or generation action')
    console.log('CHAT_MEDIA_TARIFF_CTA_OK')
  } finally { await page.close() }
}
