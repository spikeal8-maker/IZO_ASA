import test from 'node:test'
import assert from 'node:assert/strict'
import {
  PLANS, buildRetailEntry, draftFromEntry, emptyRetailDraft, draftPricesLabel,
  loadRetail, publicPolzaId, retailActiveLabel, retailActivePricesLabel, retailControl,
  retailEntryError, retailUnavailableReason, saveRetailEntry,
  type Fetcher, type RetailDraft, type RetailEntry, type RetailState,
} from './src/polzaRetailPolicy.ts'
import { parseRubScaled, type CatalogBusinessRow } from './src/polzaCatalogBusiness.ts'

const TEXT_ROW: CatalogBusinessRow & { currency: string } = {
  upstreamId: 'deepseek/v4-chat', name: 'DeepSeek V4', modelType: 'chat', group: 'text',
  inputPerMillionRub: '7.50', outputPerMillionRub: '22.50', currency: 'RUB', pricingVerified: true, pricingConditional: false, quotedUnits: null,
}

const ROUTED: RetailState = { revision: '8', rows: {}, routed: new Set(['polza:deepseek/v4-chat']) }

const VALID_DRAFT: RetailDraft = {
  enabled: true, plans: ['pro', 'mini'], retailInRub: '12.25', retailOutRub: '22.50', creditRub: '0.00000010',
  maxInputTokens: '1000', maxOutputTokens: '500', maxReserveMilli: '1000000000',
}

function callsFetcher(): { calls: Array<{ path: string; init?: RequestInit }>; fetcher: Fetcher; respond: (r: Response) => void } {
  const calls: Array<{ path: string; init?: RequestInit }> = []
  let next: Response | null = null
  return {
    calls,
    fetcher: async (path, init) => { calls.push({ path, init }); return next ?? Response.json({ ok: true, routedModels: ['polza:deepseek/v4-chat'], retail: { revision: '8', rows: { 'polza:deepseek/v4-chat': buildRetailEntry(VALID_DRAFT)! } } }) },
    respond: (r) => { next = r },
  }
}

const reply = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

test('public id is the direct polza vendor/model string', () => {
  assert.equal(publicPolzaId('deepseek/v4-chat'), 'polza:deepseek/v4-chat')
})

test('control needs an exact routed id plus local simple RUB pricing', () => {
  assert.equal(retailControl(TEXT_ROW, ROUTED), 'full')
  for (const invalid of [{ currency: 'USD' }, { pricingConditional: undefined }, { inputPerMillionRub: 'garbage' }]) {
    assert.equal(retailControl({ ...TEXT_ROW, ...invalid }, ROUTED), 'none')
  }
  assert.equal(retailControl(TEXT_ROW, null), 'none')
  assert.equal(retailControl({ ...TEXT_ROW, group: 'image' }, ROUTED), 'none')
  assert.equal(retailControl({ ...TEXT_ROW, group: 'audio' }, ROUTED), 'none')
  assert.equal(retailControl({ ...TEXT_ROW, pricingVerified: false }, ROUTED), 'none')
  assert.equal(retailControl({ ...TEXT_ROW, pricingConditional: true }, ROUTED), 'none')
  assert.equal(retailControl({ ...TEXT_ROW, quotedUnits: [{ unit: 'per_request', amount: '9' }] }, ROUTED), 'none')
  assert.equal(retailControl({ ...TEXT_ROW, inputPerMillionRub: null }, ROUTED), 'none')
  // Priced and verified but absent from the server routed list: no control at all.
  assert.equal(retailControl(TEXT_ROW, { ...ROUTED, routed: new Set(['polza:other/model']) }), 'none')
})

test('a previously enabled row keeps a disable-only control when route or price is lost', () => {
  const enabled: RetailState = { ...ROUTED, rows: { 'polza:deepseek/v4-chat': { ...buildRetailEntry(VALID_DRAFT)!, enabled: true } } }
  const offRoute = { ...enabled, routed: new Set<string>() }
  assert.equal(retailControl(TEXT_ROW, offRoute), 'disable-only')
  assert.equal(retailControl({ ...TEXT_ROW, pricingConditional: true }, enabled), 'disable-only')
  // A disabled or never-configured row on a lost route offers nothing to sell or disable.
  const disabled = { ...enabled, rows: { ...enabled.rows, 'polza:deepseek/v4-chat': { ...enabled.rows['polza:deepseek/v4-chat'], enabled: false } } }
  assert.equal(retailControl(TEXT_ROW, { ...disabled, routed: new Set<string>() }), 'none')
  assert.equal(retailControl(TEXT_ROW, { ...ROUTED, routed: new Set<string>() }), 'none')
})

test('the unavailable reason stays short, Russian and specific', () => {
  assert.equal(retailUnavailableReason(TEXT_ROW, { ...ROUTED, routed: new Set() }), 'Модель не подключена к ИЗО')
  assert.equal(retailUnavailableReason({ ...TEXT_ROW, pricingConditional: true }, ROUTED), 'Ставки есть, расчёт продажи не настроен')
  assert.equal(retailUnavailableReason({ ...TEXT_ROW, pricingConditional: true }, { ...ROUTED, routed: new Set() }), 'Модель не подключена к ИЗО')
  assert.equal(retailUnavailableReason({ ...TEXT_ROW, pricingVerified: false }, ROUTED), 'Цена не подтверждена каталогом')
  assert.equal(retailUnavailableReason(TEXT_ROW, ROUTED).length < 60, true)
})

test('publish DTO carries exact plan strings, plain RUB strings and integer caps', () => {
  const entry = buildRetailEntry(VALID_DRAFT)
  assert.ok(entry)
  assert.deepEqual(entry, {
    enabled: true, plans: ['mini', 'pro'],
    retailInRub: '12.25', retailOutRub: '22.50', creditRub: '0.00000010',
    maxInputTokens: 1000, maxOutputTokens: 500, maxReserveMilli: 1000000000,
  })
  assert.equal(PLANS.join(','), 'mini,plus,pro,business,admin')
})

test('incomplete or malformed publish data yields no entry, never defaults', () => {
  assert.equal(buildRetailEntry(emptyRetailDraft()), null)
  for (const bad of ['abc', '-1', '1.2.3', '1e5', '07.5', '12.25.5', '']) {
    assert.equal(buildRetailEntry({ ...VALID_DRAFT, retailInRub: bad }), null, JSON.stringify(bad))
    assert.equal(buildRetailEntry({ ...VALID_DRAFT, creditRub: bad }), null, JSON.stringify(bad))
  }
  for (const badCap of ['', '1.5', '1e3', '-5', '1,0']) {
    assert.equal(buildRetailEntry({ ...VALID_DRAFT, maxOutputTokens: badCap }), null, JSON.stringify(badCap))
    assert.equal(buildRetailEntry({ ...VALID_DRAFT, maxReserveMilli: badCap }), null, JSON.stringify(badCap))
  }
  assert.equal(buildRetailEntry({ ...VALID_DRAFT, plans: ['boss'] as RetailDraft['plans'] }), null)
  assert.equal(parseRubScaled(buildRetailEntry(VALID_DRAFT)!.retailInRub), 1225000000n)
})

test('PUT body is exactly revision, public modelId and the entry with string RUB', async () => {
  const { calls, fetcher } = callsFetcher()
  const outcome = await saveRetailEntry(fetcher, '7', publicPolzaId(TEXT_ROW.upstreamId), buildRetailEntry(VALID_DRAFT)!)
  assert.equal(outcome.status, 'saved')
  assert.equal(calls[0].path, '/admin/polza/retail')
  assert.deepEqual(JSON.parse(String(calls[0].init?.body)), {
    revision: '7', modelId: 'polza:deepseek/v4-chat',
    entry: {
      enabled: true, plans: ['mini', 'pro'],
      retailInRub: '12.25', retailOutRub: '22.50', creditRub: '0.00000010',
      maxInputTokens: 1000, maxOutputTokens: 500, maxReserveMilli: 1000000000,
    },
  })
  const body = JSON.parse(String(calls[0].init?.body))
  assert.equal(typeof body.entry.retailInRub, 'string')
  assert.equal(outcome.retail.revision, '8')
})

test('invalid entry is rejected locally and sends nothing', async () => {
  const { calls, fetcher } = callsFetcher()
  const broken: RetailEntry = { ...buildRetailEntry(VALID_DRAFT)!, retailInRub: 'abc' }
  assert.notEqual(retailEntryError(broken), null)
  const outcome = await saveRetailEntry(fetcher, '7', 'polza:deepseek/v4-chat', broken)
  assert.equal(outcome.status, 'failed')
  assert.equal(calls.length, 0)
})

test('409 conflict never claims saved, carries no new state and allows refresh', async () => {
  const { calls, fetcher, respond } = callsFetcher()
  respond(reply(409, { detail: 'conflict' }))
  const outcome = await saveRetailEntry(fetcher, '7', 'polza:deepseek/v4-chat', buildRetailEntry(VALID_DRAFT)!)
  assert.equal(outcome.status, 'conflict')
  assert.equal('retail' in outcome, false)
  assert.match(outcome.message, /обнови/i)
  assert.equal(calls.length, 1)
  const retry = callsFetcher()
  const after = await saveRetailEntry(retry.fetcher, '7', 'polza:deepseek/v4-chat', buildRetailEntry(VALID_DRAFT)!)
  assert.equal(after.status, 'saved')
})

test('failed, malformed and network outcomes never claim success', async () => {
  const http = callsFetcher()
  http.respond(reply(502, { detail: 'x' }))
  assert.equal((await saveRetailEntry(http.fetcher, '7', 'polza:a/b', buildRetailEntry(VALID_DRAFT)!)).status, 'failed')
  http.respond(reply(422, { detail: 'POLZA_RETAIL_BELOW_SUPPLIER' }))
  assert.match((await saveRetailEntry(http.fetcher, '7', 'polza:a/b', buildRetailEntry(VALID_DRAFT)!)).message, /Polza/)
  const malformed = callsFetcher()
  malformed.respond(reply(200, { ok: true }))
  assert.equal((await saveRetailEntry(malformed.fetcher, '7', 'polza:a/b', buildRetailEntry(VALID_DRAFT)!)).status, 'failed')
  const offline: Fetcher = async () => { throw new Error('offline') }
  const down = await saveRetailEntry(offline, '7', 'polza:a/b', buildRetailEntry(VALID_DRAFT)!)
  assert.equal(down.status, 'failed')
  assert.match(down.message, /состояние не изменено/i)
})

test('load reads only the retail endpoint and never falls back to pricing', async () => {
  const ok = callsFetcher()
  ok.respond(reply(200, { ok: true, routedModels: ['polza:deepseek/v4-chat'], retail: { revision: '12', rows: { 'polza:deepseek/v4-chat': buildRetailEntry(VALID_DRAFT)! } } }))
  const loaded = await loadRetail(ok.fetcher)
  assert.equal(loaded.status, 'loaded')
  assert.equal(ok.calls.every((call) => call.path === '/admin/polza/retail' && call.init?.method === 'GET'), true)
  if (loaded.status === 'loaded') assert.equal(loaded.retail.routed.has('polza:deepseek/v4-chat'), true)
  for (const bad of [reply(404, { detail: 'no backend yet' }), reply(200, { ok: false }),
    reply(200, { ok: true, retail: { revision: 5, rows: {} } }),
    // A response without the server-derived routed list is not trustworthy.
    reply(200, { ok: true, retail: { revision: '1', rows: {} } }),
    reply(200, { ok: true, routedModels: 'deepseek/v4-chat', retail: { revision: '1', rows: {} } }),
    reply(200, { ok: true, routedModels: ['deepseek/v4-chat'], retail: { revision: '1', rows: {} } })]) {
    const probe = callsFetcher()
    probe.respond(bad)
    const outcome = await loadRetail(probe.fetcher)
    assert.equal(outcome.status, 'unavailable')
    assert.match(outcome.message, /изменения не применяются/i)
  }
  const offline: Fetcher = async () => { throw new Error('offline') }
  assert.equal((await loadRetail(offline)).status, 'unavailable')
})

test('active and draft labels stay distinct with exact RUB units', () => {
  const entry = buildRetailEntry(VALID_DRAFT)!
  assert.equal(retailActiveLabel(undefined), 'не задан')
  assert.equal(retailActiveLabel({ ...entry, enabled: false }), 'выключен')
  assert.equal(retailActiveLabel({ ...entry, enabled: false, plans: [] }), 'выключен')
  assert.equal(retailActiveLabel(entry), 'включён: mini, pro')
  assert.equal(retailActiveLabel({ ...entry, plans: [] }), 'включён: без тарифов')
  assert.equal(retailActivePricesLabel(entry), 'вход 12.25 ₽/млн · выход 22.50 ₽/млн')
  assert.equal(retailActivePricesLabel(undefined), '—')
  assert.equal(draftPricesLabel('12.25', '22.5'), 'проект: вход 12.25 · выход 22.5')
  assert.equal(draftPricesLabel(null, undefined), 'проект: вход — · выход —')
  const draft = draftFromEntry(entry)
  assert.equal(draft.maxInputTokens, '1000')
  assert.deepEqual(buildRetailEntry(draft), entry)
})
