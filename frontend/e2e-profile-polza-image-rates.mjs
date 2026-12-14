const seedream = 'polza:bytedance/seedream-4'
const nano = 'polza:google/gemini-2.5-flash-image'

export function mockProfilePolzaImageOffer(route, state) {
  const req = route.request()
  const body = req.postDataJSON()
  if (req.method() !== 'POST' || req.headers()['x-izo-image-quote-only'] !== '1'
    || req.headers()['x-izo-image-quote']
    || body.provider !== 'polza' || body.mode !== 'text_to_image'
    || body.prompt !== 'Quote preview' || body.width !== 1024 || body.height !== 1024) {
    state.unexpectedImageGenerations = (state.unexpectedImageGenerations || 0) + 1
    return route.fulfill({ status: 400, json: { detail: 'QUOTE_ONLY_REQUIRED' } })
  }
  state.polzaRatePreviews ??= new Set()
  state.polzaRatePreviews.add(body.modelProfile)
  if (!state.authenticated || state.polzaRatesOffline) return route.fulfill({ status: 503, json: { detail: 'UNAVAILABLE' } })
  if (body.modelProfile === seedream) return route.fulfill({ json: {
    model: seedream, unit: 'image', quote: 'b'.repeat(64), tokens: state.polzaRatesAlternate ? 15 : 9, priceRub: '4.01',
  } })
  if (body.modelProfile === nano && state.polzaRatesAlternate) return route.fulfill({ status: 503, json: { detail: 'UNAVAILABLE' } })
  if (body.modelProfile === nano) return route.fulfill({ json: {
    model: nano, unit: 'image', availability: 'plan_locked', requiredPlans: ['pro'], requiredPlanLabels: { pro: 'Профи+' },
  } })
  return route.fulfill({ status: 503, json: { detail: 'UNAVAILABLE' } })
}

export async function verifyProfilePolzaImageRates(page, state, assert) {
  const panel = page.locator('.profile-polza-image-rates')
  await panel.getByText('9 ток. / изображение',{ exact: true }).waitFor()
  const eligible = panel.locator('.profile-polza-image-rate').filter({ hasText: 'Seedream 4' })
  assert(await eligible.getByText('9 ток. / изображение',{ exact: true }).isVisible(), 'Polza offer must use exact IZO token rate')
  const locked = panel.locator('.profile-polza-image-rate').filter({ hasText: 'Nano Banana' })
  const link = locked.getByRole('link',{ name: 'Тариф: Профи+' })
  await link.waitFor()
  assert(await link.getAttribute('href') === '/profile/tariffs', 'tier link should open tariffs')
  assert(await locked.getByText(/ток\./i).count() === 0, 'plan-locked model must not display pricing')
  assert(!/(?:₽|4[,.]01|b{16})/.test(await panel.innerText()), 'supplier RUB or quote fingerprint leaked')
  assert(state.polzaRatePreviews.size === 2 && !state.unexpectedImageGenerations, 'only exact quotes, never image generation')
}

export async function verifyProfilePolzaRateAccountSwitch(page, state, assert) {
  const initial = state.me
  const panel = page.locator('.profile-polza-image-rates')
  const models = page.getByRole('button', { name: 'Модели' })
  const refresh = () => page.evaluate(async () => (await import('/src/authV2.tsx')).refreshAuthStateV2())
  try {
    state.me = { ...initial, internal_user_id: 'iuid-profile-rates-alternate', legacy_user_id: 'web_profile_rates_alternate' }
    state.polzaRatesAlternate = true
    assert((await refresh()).internal_user_id === state.me.internal_user_id, 'model rates fixture auth did not switch')
    await models.click()
    await panel.getByText('15 ток. / изображение',{ exact: true }).waitFor()
    assert(await panel.getByText('9 ток. / изображение',{ exact: true }).count() === 0, 'previous owner rate leaked after account switch')
    assert(await panel.getByText('Nano Banana',{ exact: true }).count() === 0, 'unavailable model must be hidden')
    assert(!state.unexpectedImageGenerations, 'account switch dispatched generation')
  } finally {
    state.me = initial
    state.polzaRatesAlternate = false
    await refresh()
    await models.click()
    await panel.getByText('9 ток. / изображение',{ exact: true }).waitFor()
  }
}
