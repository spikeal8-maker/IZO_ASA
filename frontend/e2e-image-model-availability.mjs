// Ordinary-user image catalogue tests with a mocked same-origin API. No provider or paid calls.
import { spawn, spawnSync } from 'node:child_process'
import { setTimeout as delay } from 'node:timers/promises'
import process from 'node:process'
import { join } from 'node:path'

import { chromium } from 'playwright'
import { verifySeedreamTariffBadge } from './e2e-seedream-tariff-scenario.mjs'
import { verifyInitialPhoneImageIdentity, verifyPhoneImageOwnerTransition } from './e2e-phone-image-initial-identity-scenario.mjs'

const webPort = Number(process.env.E2E_IMAGE_AVAILABILITY_WEB_PORT || 5248)
const webOrigin = `http://127.0.0.1:${webPort}`
const frontendDir = import.meta.dirname

const platform = {
  ok: true,
  apiVersion: 'v1',
  defaultRoute: '/phone/image',
  shell: { nativeReact: true, resumeJobs: true, offlineDrafts: true, notificationHost: true },
  contracts: { capabilities: 'v1', jobs: 'v1', media: 'v1', billing: 'v1' },
  workspaces: [
    { id: 'image', label: 'Картинка', shortLabel: 'Фото', route: '/phone/image', enabled: true, stage: 'ready', navigation: 'primary', operations: [] },
    { id: 'video', label: 'Видео', shortLabel: 'Видео', route: '/phone/video', enabled: true, stage: 'ready', navigation: 'primary', operations: [] },
    { id: 'chat', label: 'Чат', shortLabel: 'Чат', route: '/phone/chat', enabled: true, stage: 'ready', navigation: 'primary', operations: [] },
    { id: 'audio', label: 'Звук', shortLabel: 'Звук', route: '/phone/audio', enabled: true, stage: 'partial', navigation: 'primary', operations: [] },
    { id: '3d', label: '3D-модель', shortLabel: '3D', route: '/phone/3d', enabled: false, stage: 'planned', navigation: 'menu', operations: [] },
  ],
}

const json = (body, status = 200) => ({ status, contentType: 'application/json', body: JSON.stringify(body) })

function assert(condition, message) { if (!condition) throw new Error(message) }

async function waitForUrl(url, timeoutMs = 60000) {
  const deadline = Date.now() + timeoutMs
  for (;;) {
    try {
      const response = await fetch(url)
      if (response.ok) return
    } catch { /* still starting */ }
    if (Date.now() > deadline) throw new Error(`timeout waiting for ${url}`)
    await delay(250)
  }
}

function installMocks(page, state) {
  return page.route('**/*', async (route) => {
    const url = new URL(route.request().url())
    if (url.origin !== webOrigin) return route.abort()
    if (!url.pathname.startsWith('/api/')) return route.continue()
    const method = route.request().method()
    if (url.pathname === '/api/auth/bootstrap-v2') return route.fulfill(json({ installation_id: 'fresh-default', anonymous_id: 'fresh-default' }))
    if (url.pathname === '/api/me-v2' || url.pathname === '/api/auth/session/refresh-v2') return route.fulfill(json({ internal_user_id: state.owner || 'fresh-default', profile: { display_name: state.owner || 'Тестовый пользователь' }, account: { role: 'user', plan: 'mini', token_balance: 20, daily_tokens_limit: 25, daily_tokens_remaining: 24, social_verification: { social_verification_pending: true, trial_generations_remaining: 4, trial_generation_limit: 5 } } }))
    if (url.pathname === '/api/auth/capabilities-v2') return route.fulfill(json({ password_login_available: true }))
    if (url.pathname === '/api/phone/v1/platform') return route.fulfill(json(platform))
    if (url.pathname === '/api/phone/v1/jobs') return route.fulfill(json({ ok: true, items: [] }))
    if (url.pathname === '/api/model-access') {
      state.modelGets++
      const local={id:'server:local_flux_klein',label:'QA Allowed Image',provider:'comfyui',modelProfile:'local_flux_klein',tokenHint:1,supportedResolutionIds:['sq-hd']}
      const locked={id:'qa/locked-image',label:'QA Locked Image',provider:'openrouter',modelProfile:'qa/locked-image',tokenHint:9,supportedResolutionIds:['sq-hd'],available:false,requiredPlans:['pro'],requiredPlanLabels:{pro:'Pro Studio'}}
      const unhealthy={...locked,id:'qa/unhealthy',label:'QA Unhealthy',requiredPlans:[]}
      const row={label:'QA Images',models:state.mobile && !state.localEnabled?[]:[local],publishedModels:state.mobile?[locked,unhealthy]:[local,locked,unhealthy],presets:{fast:local.id}}
      if (state.cold && state.modelGets === 1) {
        return route.fulfill(json({ok:true,plan:'mini',providerCataloguePending:true,modes:{text_to_image:{...row,publishedModels:[local],id:'text_to_image'}}}))
      }
      return route.fulfill(json({ok:true,plan:'mini',modes:{text_to_image:{...row,id:'text_to_image'}}}))
    }
    if (url.pathname === '/api/phone/chat/models') {
      const row = { id: 'local:izo-chat', name: '\u0418\u0417\u041e \u0427\u0430\u0442', provider: 'local', available: true, tokenCost: 0, tokenKind: 'free', description: 'QA chat', contextChars: 60000 }
      return route.fulfill(json({ ok: true, defaultModel: row.id, models: [row] }))
    }
    if (url.pathname === '/api/phone/chat/threads') return route.fulfill(json({ ok: true, threads: [] }))
    if (url.pathname === '/api/video/config') {
      const available = { id: 'qa/video', name: 'QA Allowed Video', provider: 'openrouter', available: true, publicPricing: { fromTokens: 3 } }
      const locked = { ...available, id: 'qa/video-plus', name: 'QA Locked Video', available: false, requiredPlans: ['plus'], requiredPlanLabels: { plus: 'Studio Plus' } }
      const hidden = { ...locked, id: 'qa/outage', name: 'QA Unhealthy Video', requiredPlans: [] }
      state.videoGets = (state.videoGets || 0) + 1
      if (state.cold && state.videoGets === 1) {
        return route.fulfill(json({ modes: { text_to_video: [available] }, videoSlots: 1, providerCataloguePending: true }))
      }
      return route.fulfill(json({ modes: { text_to_video: [available, locked, hidden] }, videoSlots: 1 }))
    }
    if (url.pathname === '/api/phone/v1/jobs/qa-local-image') {
      state.localJobs=(state.localJobs||0)+1
      return route.fulfill(json({job:{id:'qa-local-image',modality:'image',status:'completed',progress:100,terminal:true,result:{type:'image',id:'qa-local-result',url:'/phone-preview-placeholder.jpg'}}}))
    }
    if (url.pathname === '/api/phone/v1/jobs/qa-paid-image') {
      state.jobs=(state.jobs||0)+1
      return route.fulfill(json({job:{id:'qa-paid-image', modality:'image', status:'completed', progress:100, terminal:true,result:{type:'image',id:'qa-image-result',url:'/phone-preview-placeholder.jpg'}}}))
    }
    if (state.targetedResult && url.pathname === '/api/jobs/qa-local-image') {
      state.localJobs=(state.localJobs||0)+1
      if (state.targetedResult==='missing-job') return route.fulfill(json({detail:'Not found'},404))
      return route.fulfill(json({id:'qa-local-image',status:'completed',progress:100,resultImageId:'qa-target-image'}))
    }
    if (state.targetedResult && url.pathname === '/api/gallery/items') {
      if (state.localJobs && state.targetedResult==='stalled-gallery') {
        state.galleryHeld=true
        await new Promise(resolve=>{state.releaseGallery=resolve})
        return route.abort().catch(()=>undefined)
      }
      const old = {id:'qa-unrelated-image',url:'/phone-preview-placeholder.jpg?old=1', width:1024,height:1024,promptOriginal:'Unrelated prior work'}
      const fresh = {...old,id:'qa-target-image',url:'/phone-preview-placeholder.jpg?target=1',promptOriginal:'Current QA image'}
      return route.fulfill(json({items:state.localJobs&&state.targetedResult==='exact-history'?[old,fresh]:[old]}))
    }
    if (url.pathname === '/api/gallery/items' && state.reservations===1) return route.fulfill(json({items:[{id:'qa-image-result',url:'/phone-preview-placeholder.jpg',width:1024,height:1024}]}))
    if (url.pathname === '/api/generate' && method === 'POST' && !route.request().headers()['x-izo-image-quote-only']) {
      const body=route.request().postDataJSON()
      if (body.provider==='comfyui' && state.localEnabled) {
        state.localDispatches=(state.localDispatches||0)+1
        await new Promise(resolve=>setTimeout(resolve,300))
        return route.fulfill(json({id:'qa-local-image',status:'queued'}))
      }
      if (body.provider==='polza' && state.paidFixture) {
        state.dispatches++
        const requestId=route.request().headers()['idempotency-key']
        assert(requestId && requestId.startsWith('pza-') && body.width===1024 && body.height===1024, 'expected explicit fixed image contract')
        assert(route.request().headers()['x-izo-image-quote']==='a'.repeat(64), 'missing bound quote')
        state.seen=state.seen||[]
        state.seen.push(requestId)
        if (state.seen.length===1) {
          state.reservations=1
          return route.fulfill({...json({detail:'Unconfirmed fixture'}),status:503})
        }
        assert(state.seen[0]===requestId,'retry changed id; could create second charge')
        return route.fulfill(json({id:'qa-paid-image',status:'queued'}))
      }
    }
    if (url.pathname === '/api/generate' && method === 'POST' && route.request().headers()['x-izo-image-quote-only']==='1') {
      if (!state.paidFixture) return route.fulfill({...json({detail:'Unavailable'}),status:503})
      state.quotes = (state.quotes || 0) + 1
      if (state.planLocked) return route.fulfill(json({ model:'polza:bytedance/seedream-4', unit:'image', availability:'plan_locked', requiredPlans:[state.invalidLocked?'admin':'plus'], requiredPlanLabels:state.invalidLocked?{admin:'Администратор'}:{plus:'ИЗО Плюс'}, ...(state.invalidLocked ? {quote:'a'.repeat(64),priceRub:'3.00',tokens:5} : {}) }))
      if (state.unavailable) return route.fulfill({...json({detail:'Unavailable'}),status:503})
      return route.fulfill(json({ model:'polza:bytedance/seedream-4', unit:'image', quote:'a'.repeat(64), priceRub:'3.00', tokens:5 }))
    }
    if (method !== 'GET' && /(?:^\/api\/generate$|\/api\/video\/generate|\/api\/phone\/chat)/.test(url.pathname)) state.dispatches++
    return route.fulfill(json({ok:true,items:[]}))
  })
}

async function runScenario(browser, { viewport, mobile }) {
  const context = await browser.newContext({ viewport, isMobile: mobile, hasTouch: mobile })
  try {
    const page = await context.newPage()
    const state = { mobile, modelGets:0, dispatches:0 }
    await installMocks(page, state)
    const catalogueResponse = mobile ? page.waitForResponse(response => new URL(response.url()).pathname === '/api/model-access' && response.ok()) : null
    await page.goto(webOrigin + (mobile ? '/phone/image' : '/'), {waitUntil:'domcontentloaded'})
    if (catalogueResponse) await catalogueResponse
    if (!mobile) {
      await page.locator('.quality-pro-toggle').click()
      await page.locator('.studio-model-row').filter({hasText:'QA Allowed Image'}).waitFor({timeout:10000})
      const locked=page.locator('.studio-model-row').filter({hasText:'QA Locked Image'})
      assert((await locked.innerText()).includes('Pro Studio'), 'desktop actual tariff name missing')
      assert(await page.getByText('QA Unhealthy').count()===0, 'unhealthy paid row visible on desktop')
      await page.route('**/profile/tariffs', (route) => route.fulfill({ contentType: 'text/html', body: '<h1>Тарифы</h1>' }))
      const before = state.dispatches
      await Promise.all([page.waitForURL('**/profile/tariffs'), locked.click()])
      return state.dispatches - before
    }
    await page.locator('.phone-image-options select').waitFor({timeout:10000})
    await page.locator('.phone-image-prompt textarea').fill('fixture only')
    assert(state.modelGets > 0, 'Phone mock catalogue not requested')
    await page.locator('.phone-image-prompt button').dispatchEvent('click')
    assert(state.dispatches === 0, 'Empty image catalogue attempted a paid or free dispatch')
    assert(await page.locator('.phone-image-prompt button').isDisabled(), 'locked phone model became selectable')
    const locked=page.getByRole('link',{name:/QA Locked Image.*Pro Studio/})
    assert(await page.getByText('QA Unhealthy').count()===0, 'unhealthy paid row visible on phone')
    await page.route('**/profile/tariffs', (route) => route.fulfill({ contentType: 'text/html', body: '<h1>Тарифы</h1>' }))
    await Promise.all([page.waitForURL('**/profile/tariffs'), locked.click()])
    return state.dispatches
  } finally { await context.close() }
}

async function runChatMediaScenario(browser) {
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

async function eligibleOfferVisibility(browser,mobile) {
  const page=await browser.newPage({viewport:mobile?{width:320,height:740}:{width:1400,height:900}})
  const state={mobile,paidFixture:true,modelGets:0,dispatches:0,quotes:0}
  await installMocks(page,state)
  try {
    await page.goto(webOrigin+(mobile?'/phone/image':'/#text-to-image'), {waitUntil:'networkidle'})
    await page.locator('section[aria-label="Генерация изображений через Пользу ИИ"]').waitFor({timeout:8000})
    const offer=page.locator('section[aria-label="Генерация изображений через Пользу ИИ"]')
    const count=await offer.count()
    if (mobile) {
      const button=await offer.getByRole('button').boundingBox()
      assert(button && button.height>=44 && button.x>=0 && button.x+button.width<=320,'narrow phone offer must fit with a 44px tap target')
    }
    assert(state.dispatches===0,'baseline visibility generated an image')
    console.log(`ELIGIBLE_OFFER_OK ${mobile?'phone':'desktop'} panel=${count} quoteOnly=${state.quotes} submit=${state.dispatches}`)
    return count
  } finally { await page.close() }
}

async function runPolzaPhoneScenario(browser) {
  const [desktop,phone]=await Promise.all([eligibleOfferVisibility(browser,false),eligibleOfferVisibility(browser,true)])
  const tab=await browser.newPage({viewport:{width:390,height:844}})
  const state={mobile:true,paidFixture:true,dispatches:0,quotes:0,modelGets:0}
  await installMocks(tab,state)
  await tab.goto(webOrigin+'/phone/image',{waitUntil:'networkidle'})
  const fill=tab.locator('.phone-image-prompt textarea')
  const panel=tab.locator('section[aria-label="Генерация изображений через Пользу ИИ"]')
  await panel.getByRole('button',{name:'Изображения · Польза ИИ'}).click()
  assert(/Seedream 4.*₽/.test(await panel.innerText()) && !(await panel.innerText()).includes('Flux2'), 'public branding or verified price incorrect')
  await fill.fill('bad\nprompt')
  await panel.getByRole('button',{name:'Создать через Пользу ИИ'}).click()
  await panel.getByRole('status').waitFor()
  assert(state.dispatches===0,'invalid description submitted')
  await fill.fill('Лесная сова')
  await panel.getByRole('button',{name:'Создать через Пользу ИИ'}).click()
  await panel.getByRole('button',{name:'Проверить тот же запрос'}).waitFor()
  await panel.getByRole('button',{name:'Проверить тот же запрос'}).click()
  await tab.getByAltText('Результат генерации',{exact:true}).waitFor()
  assert(state.dispatches===2 && state.reservations===1 && state.jobs===1,'wrong retry, reservation or job result')
  await tab.reload({waitUntil:'networkidle'})
  await tab.getByAltText('Открыть изображение из истории').waitFor()
  assert(state.dispatches===2,'reloading dispatched a generation')
  console.log('PHONE_RETRY_OK one synthetic reservation, same key, rendered result, history after reload, zero real spend')
  await tab.close()
  const down=await browser.newPage({viewport:{width:390,height:844}})
  const blocked={mobile:true,paidFixture:true,dispatches:0,quotes:0,modelGets:0,unavailable:true}
  await installMocks(down,blocked)
  await down.goto(webOrigin+'/phone/image',{waitUntil:'networkidle'})
  assert(blocked.quotes>0 && blocked.dispatches===0 && await down.locator('section[aria-label="Генерация изображений через Пользу ИИ"]').count()===0,'unavailable provider must be hidden')
  await down.close()
  const changing=await browser.newPage({viewport:{width:390,height:844}})
  const switched={mobile:true,paidFixture:true,dispatches:0,quotes:0,modelGets:0}
  await installMocks(changing,switched)
  await changing.addInitScript(() => {
    const real=crypto.subtle.digest.bind(crypto.subtle)
    crypto.subtle.digest=(...args)=>new Promise((resolve,reject)=>{
      window.finishHash=()=>real(...args).then(resolve,reject)
    })
  })
  await changing.goto(webOrigin+'/phone/image',{waitUntil:'networkidle'})
  const changingPanel=changing.locator('section[aria-label="Генерация изображений через Пользу ИИ"]')
  await changingPanel.getByRole('button',{name:'Изображения · Польза ИИ'}).click()
  await changing.locator('.phone-image-prompt textarea').fill('Лесная сова')
  await changingPanel.getByRole('button',{name:'Создать через Пользу ИИ'}).click()
  await changing.waitForFunction(()=>typeof window.finishHash==='function')
  assert(await changing.getByRole('button',{name:'Нарисовать',exact:true}).isDisabled(),'editing tab must not change in-flight paid request')
  await changing.evaluate(()=>{history.pushState({},'','/phone/chat'); window.dispatchEvent(new PopStateEvent('popstate'))})
  await changing.locator('[data-phone-workspace="image"]').waitFor({state:'detached'})
  await changing.evaluate(()=>window.finishHash())
  await changing.waitForTimeout(300)
  assert(switched.dispatches===0 && await changing.evaluate(()=>Object.keys(sessionStorage).every(key=>!key.startsWith('izo:polza-image:attempt:'))),'unmounted confirmation caused POST or kept unsubmitted attempt')
  await changing.close()
  console.log('PHONE_NAVIGATION_OK interrupted hash did not write or submit; paid mode switch locked')
  const owner=await browser.newPage({viewport:{width:390,height:844}})
  const accounts={mobile:true,paidFixture:true,dispatches:0,quotes:0,modelGets:0,owner:'owner-a'}
  await installMocks(owner,accounts)
  await owner.addInitScript(() => {
    const real=crypto.subtle.digest.bind(crypto.subtle)
    crypto.subtle.digest=(...args)=>new Promise((resolve,reject)=>{
      window.finishHash=()=>real(...args).then(resolve,reject)
    })
  })
  await owner.goto(webOrigin+'/phone/image',{waitUntil:'networkidle'})
  const ownerPanel=owner.locator('section[aria-label="Генерация изображений через Пользу ИИ"]')
  await ownerPanel.getByRole('button',{name:'Изображения · Польза ИИ'}).click()
  await owner.locator('.phone-image-prompt textarea').fill('Лесная сова')
  await ownerPanel.getByRole('button',{name:'Создать через Пользу ИИ'}).click()
  await owner.waitForFunction(()=>typeof window.finishHash==='function')
  const previousQuotes=accounts.quotes
  accounts.owner='owner-b'
  await owner.evaluate(()=>window.dispatchEvent(new Event('online')))
  await owner.waitForResponse(resp=>resp.url().endsWith('/api/generate') && resp.request().headers()['x-izo-image-quote-only']==='1')
  await owner.locator('.phone-image-prompt textarea').waitFor()
  assert(await owner.locator('.phone-image-prompt textarea').inputValue()==='', 'old account prompt survived switch')
  await owner.evaluate(()=>window.finishHash())
  await owner.waitForTimeout(300)
  assert(accounts.quotes>previousQuotes && accounts.dispatches===0 && await owner.evaluate(()=>Object.keys(sessionStorage).every(key=>!key.startsWith('izo:polza-image:attempt:'))),'switched account caused stale POST or unsubmitted attempt')
  await owner.close()
  console.log('PHONE_OWNER_OK old account unmounted and queued request never submitted')
  const local=await browser.newPage({viewport:{width:390,height:844}})
  const localState={mobile:true,paidFixture:true,dispatches:0,quotes:0,modelGets:0,localEnabled:true}
  await installMocks(local,localState)
  await local.goto(webOrigin+'/phone/image',{waitUntil:'networkidle'})
  const localPanel=local.locator('section[aria-label="Генерация изображений через Пользу ИИ"]')
  const localSubmit=local.locator('.phone-image-prompt:not(.phone-image-paid) button')
  const card=local.getByRole('link',{name:/QA Locked Image/})
  assert((await card.innerText()).includes('Pro Studio') && await card.getAttribute('href') === '/profile/tariffs','configured locked tariff cue or CTA lost')
  assert(await local.getByText('QA Unhealthy',{exact:true}).count()===0,'unhealthy model visible')
  const option = local.locator('.phone-image-options select option').filter({hasText: 'QA Allowed Image'})
  await option.waitFor({state:'attached'})
  assert((await option.textContent())?.trim() === 'QA Allowed Image', 'phone model option exposes a price')
  await localPanel.getByRole('button',{name:'Изображения · Польза ИИ'}).click()
  await local.locator('.phone-image-prompt textarea').fill('Лесная сова')
  await localSubmit.click()
  const paidSubmit=localPanel.getByRole('button',{name:'Создать через Пользу ИИ'})
  assert(await paidSubmit.isDisabled(),'local and paid sends allowed concurrently')
  await local.getByAltText('Результат генерации',{exact:true}).waitFor()
  assert(localState.localDispatches===1 && localState.localJobs===1 && localState.dispatches===0,'existing Comfy workflow changed or paid fallback ran')
  await local.close()
  console.log('PHONE_LOCAL_OK local Comfy result and real tariff CTA preserved; no concurrent paid dispatch')
  assert(desktop===1 && phone===1,'eligible panel must be present in both browsers')
}

async function runDesktopExactImageScenario(browser, targetedResult) {
  const page=await browser.newPage({viewport:{width:1440,height:900}})
  const state={mobile:false,localEnabled:true,modelGets:0,dispatches:0,targetedResult}
  try {
    await installMocks(page,state)
    await page.goto(webOrigin+'/#text-to-image',{waitUntil:'networkidle'})
    await page.locator('.prompt-section textarea').first().fill('Current QA image')
    await page.getByRole('button',{name:/^Сгенерировать/}).click()
    if(targetedResult==='exact-history') {
      await page.getByRole('img',{name:'Результат генерации'}).and(page.locator('img[src*="target=1"]')).waitFor()
      assert(await page.locator('.preview-panel img[src*="old=1"]').count()===0,'latest unrelated history incorrectly shown as fresh result')
    } else {
      const error = targetedResult==='missing-job' ? 'Задача не найдена. Проверьте историю перед новым запуском.'
        : 'Задача завершилась, но файл пока не найден. Проверьте этот результат в истории.'
      await page.getByRole('alert').filter({hasText:error}).waitFor({timeout:9000})
      assert(await page.getByRole('button',{name:/^Сгенерировать/}).isEnabled(),'terminal failure or gallery timeout did not release the user')
      assert(await page.locator('.preview-panel img[src*="old=1"]').count()===0,'missing current file substituted an unrelated old image')
      if(targetedResult==='missing-job') assert(state.localJobs===1,'404 resumed status poll')
      if(targetedResult==='stalled-gallery') assert(state.galleryHeld,'fixture did not actually stall the gallery')
    }
    assert(state.localDispatches===1 && state.localJobs>=1,'single user request and owned status expected')
    console.log('DESKTOP_EXACT_IMAGE_RESULT_OK '+targetedResult)
  } finally { state.releaseGallery?.(); await page.close() }
}

// Vite binds to localhost only.
const windows = process.platform === 'win32'
const web = spawn(process.execPath, [
  join(frontendDir, 'node_modules', 'vite', 'bin', 'vite.js'), '--host', '127.0.0.1', '--port', String(webPort), '--strictPort',
], {
  cwd: frontendDir,
  detached: !windows,
  stdio: 'ignore',
  env: { ...process.env, VITE_API_PROXY_TARGET: 'http://127.0.0.1:1' },
})
const webClosed = new Promise(resolve => { web.once('close', resolve); web.once('error', resolve) })
const counts=[]
let browser = null
try {
  await waitForUrl(`${webOrigin}/`)
  browser = await chromium.launch({ headless: true })
  counts.push(await runScenario(browser, { label: 'desktop', viewport: { width: 1440, height: 900 }, path: '/chat', mobile: false }))
  counts.push(await runScenario(browser, { label: 'phone', viewport: { width: 390, height: 844 }, path: '/phone/chat', mobile: true }))
  await runChatMediaScenario(browser)
  await runDesktopExactImageScenario(browser, 'wrong-history')
  await runDesktopExactImageScenario(browser, 'exact-history')
  await runDesktopExactImageScenario(browser, 'missing-job')
  await runDesktopExactImageScenario(browser, 'stalled-gallery')
  await runPolzaPhoneScenario(browser)
  await verifySeedreamTariffBadge(browser, { webOrigin, installMocks, assert })
  await verifyInitialPhoneImageIdentity(browser,{webOrigin,installMocks,assert})
  await verifyPhoneImageOwnerTransition(browser,{webOrigin,installMocks,assert,json})
  console.log('IMAGE_DESKTOP_LOCKED_AND_PHONE_EMPTY_ENABLED '+counts.join(','))
  assert(counts.every(count => count === 0), 'Unavailable image model or no-catalog action is visible')
} finally {
  if (browser) await browser.close().catch(() => undefined)
  // The directly launched Vite process may itself own build-tool descendants.
  if (web.pid && web.exitCode === null && web.signalCode === null) {
    if (windows) spawnSync('taskkill', ['/pid', String(web.pid), '/T', '/F'], { stdio: 'ignore' })
    else {
      try { process.kill(-web.pid, 'SIGKILL') } catch (error) { if (error.code !== 'ESRCH') throw error }
    }
  }
  await webClosed
}
