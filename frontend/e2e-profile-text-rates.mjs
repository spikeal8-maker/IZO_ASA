export async function mockProfileTextRates(route, authState) {
  authState.chatModelGets = (authState.chatModelGets || 0) + 1
  if (authState.chatModelGets === 1) return route.fulfill({ json: { ok: true, modelsPending: true, models: [] } })
  await route.fulfill({
    json: {
      ok: true,
      defaultModel: 'local:qa-chat',
      models: [
        { id: 'local:qa-chat', name: 'QA Локальный чат', provider: 'local', tokenCost: 0, tokenKind: 'free', description: 'Локальная модель', contextChars: 60000 },
        { id: 'qa/paid-text', name: 'QA Платный текст', provider: 'api', tokenCost: 0.2, tokenKind: 'main', description: 'Облачная модель', contextChars: 60000, available: true, inputPerMillionProductTokens: 7.26, outputPerMillionProductTokens: 112.5, inputPerMillionUsd: 0.12, outputPerMillionUsd: 0.34, priceGuidance: 'QA-SUPPLIER-GUIDANCE-MUST-NOT-RENDER' },
        { id: 'qa/malformed-text', name: 'QA Битый тариф', provider: 'api', tokenCost: 0.2, tokenKind: 'main', description: 'Модель без подтверждённой цены', contextChars: 60000, available: true, inputPerMillionProductTokens: '7', outputPerMillionProductTokens: null },
        { id: 'qa/locked-text', name: 'QA Закрытый тариф', provider: 'api', tokenCost: 0.2, tokenKind: 'main', description: 'Модель другого тарифа', contextChars: 60000, available: false, requiredPlans: ['pro'], inputPerMillionProductTokens: 3, outputPerMillionProductTokens: 4 },
        { id: 'qa/untitled-text', name: '  ', provider: 'api', tokenCost: 0.2, tokenKind: 'main', description: 'Модель без названия', contextChars: 60000, available: true, inputPerMillionProductTokens: 2, outputPerMillionProductTokens: 3 },
      ],
    },
  })
}

export async function verifyProfileTextRates(page, authState, assert) {
  // IZO-PROFILE-TEXT-RATES-001: read-only text model rates in Models.
  const rates = page.locator('.profile-chat-rates')
  await rates.waitFor()
  const rateRows = rates.locator('.profile-chat-rate-list > li')
  await rateRows.nth(2).waitFor()
  assert(await rateRows.nth(0).getByText('QA Локальный чат', { exact: true }).isVisible(), 'titled available local model missing from text rates')
  assert(await rateRows.nth(0).getByText('бесплатно').first().isVisible(), 'explicit free model must render as free')
  assert(await rateRows.nth(1).getByText('7,3 ток.').isVisible(), 'paid input rate must use one decimal')
  assert(await rateRows.nth(1).getByText('112,5 ток.').isVisible(), 'paid output rate must use one decimal')
  assert(await rateRows.nth(2).getByText('0 ток.').count() === 0, 'unknown rate must never render as zero')
  assert(await rateRows.nth(2).getByText('Цена не подтверждена').first().isVisible(), 'malformed rate must stay unconfirmed, not zero')
  assert(await rateRows.count() === 3, 'only titled available models may be listed')
  const ratesText = await rates.innerText()
  assert(!ratesText.includes('QA-SUPPLIER-GUIDANCE-MUST-NOT-RENDER') && !ratesText.includes('$') && !ratesText.includes('₽'), 'supplier price or guidance leaked into text rates')
  assert(authState.chatModelGets > 1, 'text rates never requested the chat catalog')
}
