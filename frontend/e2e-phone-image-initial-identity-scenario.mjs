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
    await page.getByText('Открываем ИЗО АСА',{exact:true}).waitFor()
    assert(await prompt.count()===0 && state.quotes===0, 'unverified owner must not see a draft or trigger a quote')
    const offer = page.getByRole('region', { name: 'Генерация изображений через Пользу ИИ' })
    assert(await offer.count() === 0, 'paid offer must wait for trusted identity')
    finishIdentity()
    await offer.waitFor()
    await prompt.fill('Сохранить эскиз при проверке аккаунта')
    await Promise.all([
      page.waitForResponse(resp=>resp.url().endsWith('/api/me-v2')),
      page.evaluate(()=>window.dispatchEvent(new Event('online'))),
    ])
    await page.waitForLoadState('networkidle')
    assert(await prompt.inputValue() === 'Сохранить эскиз при проверке аккаунта', 'same owner refresh must preserve the draft')
    assert(state.quotes > 0 && state.dispatches === 0, 'initial identity triggered a write')
    console.log('PHONE_INITIAL_IDENTITY_PRESERVES_LOCAL_DRAFT')
  } finally {
    finishIdentity()
    await page.close()
  }
}

export async function verifyPhoneImageOwnerTransition(browser, { webOrigin, installMocks, assert, json }) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } })
  const state = { mobile: true, paidFixture: true, modelGets: 0, dispatches: 0, quotes: 0, owner: 'first' }
  let finishJob, startedJob
  const deferred = new Promise((resolve) => { finishJob = resolve })
  const started = new Promise((resolve) => { startedJob = resolve })
  await installMocks(page, state)
  await page.route('**/api/generate', (route) => {
    if (route.request().headers()['x-izo-image-quote-only']) return route.fallback()
    state.dispatches++
    return route.fulfill(json({ id: 'existing-fixture-job', status: 'queued' }))
  })
  await page.route('**/api/phone/v1/jobs/existing-fixture-job', async (route) => {
    startedJob()
    await deferred
    await route.fulfill(json({ job: { id: 'existing-fixture-job', modality: 'image', status: 'completed', progress: 100, terminal: true, result: { type: 'image', id: 'old-fixture', url: '/phone-preview-placeholder.jpg' } } })).catch(() => undefined)
  })
  try {
    await page.goto(webOrigin + '/phone/image', { waitUntil: 'domcontentloaded' })
    const prompt = page.locator('.phone-image-prompt:not(.phone-image-paid) textarea')
    const panel = page.getByRole('region', { name: 'Генерация изображений через Пользу ИИ' })
    await panel.getByRole('button', { name: 'Изображения · Польза ИИ' }).click()
    await prompt.fill('Работа первой сессии')
    await panel.getByRole('button', { name: 'Создать через Пользу ИИ' }).click()
    await Promise.race([started, page.waitForTimeout(5000).then(() => { throw new Error('fixture job did not start') })])
    state.owner = 'second'
    await Promise.all([
      page.waitForResponse(resp => resp.url().endsWith('/api/generate') && resp.request().headers()['x-izo-image-quote-only'] === '1'),
      page.evaluate(() => window.dispatchEvent(new Event('online'))),
    ])
    await prompt.fill('Новый черновик')
    finishJob()
    await page.waitForTimeout(300)
    assert(state.dispatches === 1 && await prompt.inputValue() === 'Новый черновик', 'session transition changed the current draft or sent twice')
    assert(await page.getByAltText('Результат генерации', { exact: true }).count() === 0, 'old work appeared after normal session change')
    console.log('PHONE_OWNER_STALE_JOB_IGNORED')
  } finally {
    finishJob()
    await page.close()
  }
}
