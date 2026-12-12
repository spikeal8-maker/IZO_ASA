// Imported by the existing isolated image browser test. No external API or spend.
export async function verifyInitialPhoneImageIdentity(browser, { webOrigin, installMocks, assert }) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
  const state = { mobile: true, paidFixture: true, modelGets: 0, dispatches: 0, quotes: 0 }
  let finishIdentity
  const deferred = new Promise((resolve) => { finishIdentity = resolve })
  await installMocks(page, state)
  await page.route('**/api/me-v2', async (route) => {
    await deferred
    return route.fallback()
  })
  try {
    await page.goto(webOrigin + '/phone/image', { waitUntil: 'domcontentloaded' })
    const prompt = page.locator('.phone-image-prompt:not(.phone-image-paid) textarea')
    await prompt.fill('Эскиз вводили до ответа сервера')
    const offer = page.getByRole('region', { name: 'Генерация изображений через Пользу ИИ' })
    assert(await offer.count() === 0, 'paid offer must wait for trusted identity')
    finishIdentity()
    await offer.waitFor()
    assert(await prompt.inputValue() === 'Эскиз вводили до ответа сервера', 'initial identity must not discard the local draft')
    assert(state.quotes > 0 && state.dispatches === 0, 'initial identity triggered a write')
    console.log('PHONE_INITIAL_IDENTITY_PRESERVES_LOCAL_DRAFT')
  } finally {
    finishIdentity()
    await page.close()
  }
}
