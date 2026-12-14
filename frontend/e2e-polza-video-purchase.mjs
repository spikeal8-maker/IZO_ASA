// Actual desktop and native phone UI, fake paid API only. No live provider.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const port = '5249', base = 'http://127.0.0.1:' + port
const cwd = fileURLToPath(new URL('.',import.meta.url))
const vite = fileURLToPath(new URL('./node_modules/vite/bin/vite.js',import.meta.url))
const mp4 = await readFile(process.env.IZO_VIDEO_SMOKE_MP4)
const child = spawn(process.execPath,[vite,'preview','--host','127.0.0.1','--port',port,'--strictPort'],{cwd,stdio:'ignore'})
const id='video_fixture_polza', model='polza:grok-imagine-video-1-5', media='/api/video/media/'+id
const quote={model,fingerprint:'a'.repeat(64),priceRub:'3.50',credits:7,duration:1,resolution:'480p',aspectRatio:'16:9'}
const legacy={id:'legacy-fixture-video',name:'Обычное тестовое видео',provider:'openrouter',available:true,
  supportedDurations:[4],supportedResolutions:['480p'],supportedAspectRatios:['16:9'],
  supportedFrameImages:[],generateAudio:false,publicPricing:{fromTokens:2}}
const locked={id:'locked-fixture-model',name:'Скрытая тестовая модель',provider:'openrouter',available:false,unavailableReason:'Скрытая модель не должна отображаться.',
  supportedDurations:[4],supportedResolutions:['480p'],supportedAspectRatios:['16:9'],
  supportedFrameImages:[],generateAudio:false,publicPricing:{fromTokens:3}}
const planLocked={...locked,id:'fixture-plan-only-video',name:'Видео для Pro',requiredPlans:['pro'],requiredPlanLabels:{pro:'Creator Pro'}}
const lockedImage={...locked,id:'locked-image-fixture-model',name:'Скрытая модель кадров'}
const planLockedImage={...planLocked,id:'fixture-plan-image-video',name:'Pro image-to-video'}
const updated={...quote,fingerprint:'b'.repeat(64),priceRub:'4.25',credits:9}
const platform={ok:true,apiVersion:'v1',defaultRoute:'/phone/video',shell:{nativeReact:true,resumeJobs:true,offlineDrafts:true,notificationHost:true},
  contracts:{capabilities:'v1',jobs:'v1',media:'v1',billing:'v1'},workspaces:[{id:'video',label:'Video',shortLabel:'Video',route:'/phone/video',enabled:true,stage:'ready',navigation:'primary',operations:[]}]}
const me={internal_user_id:'qa-polza-owner',legacy_user_id:'qa-polza-owner',status:'active',
  account:{role:'user',plan:'business',token_balance:100,daily_tokens_limit:500,daily_tokens_remaining:500,gallery_access:true},
  session:{provider:'web_email',platform:'web_desktop',expires_at:'2099-01-01T00:00:00Z',refresh_expires_at:'2099-02-01T00:00:00Z'},
  identities:[],profile:{display_name:'Video QA',language_code:'ru',providers:['web_email']}}
const history={id,mode:'text_to_video',status:'completed',progress:100,prompt:'blue ocean',createdAt:'2026-12-11T00:00:00Z',
  completedAt:'2026-12-11T00:00:10Z',duration:1,resolution:'480p',aspectRatio:'16:9',model,videoUrl:media,galleryVideoId:'gallery_polza_clip',tokenCost:7}
const donePhone={...history,modality:'video',operation:'text_to_video',phase:'terminal',terminal:true,message:'',
  result:{id:'gallery_polza_clip',type:'video',url:media,width:64,height:64,durationSeconds:1,aspectRatio:'16:9'},
  billing:{chargedTokens:7,tokenKind:'main',refunded:false}}

async function ready() {
  const end=Date.now()+15000
  while(Date.now()<end) {
    if(await fetch(base).then(r=>r.ok,()=>false)) return
    await new Promise(r=>setTimeout(r,150))
  }
  throw Error('Vite preview did not start')
}

async function setup(ctx, {off=false, guest=false, mixed=false, stale=false, review=false, lockedMix=false, lockedImageMode=false, verifiedLockedOnly=false}={}) {
  let releaseRequote
  const holdRequote = new Promise(resolve => { releaseRequote = resolve })
  const state={releaseRequote,requests:[],debits:new Set(),accepted:false,oldRouteCalls:0,phonePolls:0,off,stale,configBroken:false}
  await ctx.route('**/api/**', route=>{
    const req=route.request(), p=new URL(req.url()).pathname
    if(p==='/api/auth/bootstrap-v2') return route.fulfill({json:{installation_id:'qa',anonymous_id:'qa'}})
    if(p==='/api/auth/capabilities-v2') return route.fulfill({json:{password_login_available:true,email_otp_available:true,bot_login:{}}})
    if(p==='/api/me-v2'||p==='/api/auth/session/refresh-v2') return guest
      ? route.fulfill({status:401,json:{detail:'guest'}}):route.fulfill({json:me})
    if(p==='/api/phone/v1/platform') return route.fulfill({json:platform})
    if(p==='/api/video/config' && state.configBroken) return route.fulfill({status:500,json:{detail:'fixture'}})
    if(p==='/api/video/config') return route.fulfill({json:{modes:{text_to_video:mixed?(lockedMix?[locked,legacy,planLocked]:[legacy]):[],image_to_video:lockedImageMode?(verifiedLockedOnly?[lockedImage,planLockedImage]:[lockedImage]):[],first_last_frame:[],reference_to_video:[]},plan:'business',videoSlots:9,economy:{tokenRub:1,minMarginPercent:0},availability:{}}})
    if(p==='/api/video/polza/offer' && state.stale==='updated') return holdRequote.then(()=>route.fulfill({json:updated}))
    if(p==='/api/video/polza/offer') return state.off||guest?route.fulfill({status:503,json:{detail:'unavailable'}}):route.fulfill({json:quote})
    if(p==='/api/video/polza/generate') {
      const body=req.postDataJSON(), key=req.headers()['idempotency-key']
      state.requests.push({body,key,quote:req.headers()['x-izo-video-quote']})
      assert.equal(body.model,model); assert.equal(body.duration,1); assert.equal(body.prompt,'blue ocean')
      if(stale && state.stale===true){state.stale='updated';return route.fulfill({status:409,json:{detail:'POLZA_VIDEO_QUOTE_CHANGED'}})}
      if(!state.debits.has(key)){state.debits.add(key);if(!stale)return route.fulfill({status:503,json:{detail:'unconfirmed'}})}
      state.accepted=true
      return route.fulfill({json:{id,status:'completed',progress:100}})
    }
    if(p==='/api/video/generate') {state.oldRouteCalls++;return route.fulfill({status:503,json:{detail:'old route not tested here'}})}
    if(p==='/api/video/history') return route.fulfill({json:{items:review?[{...history,status:'queued',videoUrl:null,reviewRequired:true,error:'Не запускайте его повторно: списание ещё сверяется.'}]:state.accepted?[history]:[]}})
    if(p==='/api/phone/v1/jobs/'+id) {state.phonePolls++;return route.fulfill({json:{job:donePhone}})}
    if(p===media) return route.fulfill({status:200,contentType:'video/mp4',body:mp4})
    return route.fulfill({json:{ok:true,items:[],models:[],profiles:[],tariffs:{}}})
  })
  return state
}

async function selectPolza(p,phone) {
  if(phone) await p.locator('.phone-video-model select').selectOption(model)
  else {
    const chooser = p.getByRole('button',{name:/Выбрать модель/})
    const priceHint = /ток\.\/с|расчёт после выбора/
    assert.doesNotMatch(await chooser.innerText(),priceHint)
    await chooser.click()
    const rows = p.locator('.video-model-list')
    const option = rows.getByRole('button',{name:/Grok/})
    await option.waitFor()
    assert.doesNotMatch(await rows.innerText(),priceHint)
    await option.click()
    assert.doesNotMatch(await chooser.innerText(),priceHint)
  }
}
async function scenario(browser, phone) {
  const ctx=await browser.newContext(phone?{viewport:{width:390,height:844},isMobile:true,hasTouch:true}:{viewport:{width:1440,height:930}})
  const state=await setup(ctx,{mixed:true})
  const p=await ctx.newPage(),path=phone?'/phone/video':'/video'
  const prompt=p.locator(phone?'.phone-video-prompt textarea':'.video-studio textarea').first()
  const buy=p.locator(phone?'.phone-video-prompt button':'.video-studio button.video-generate')
  await p.goto(base+path,{waitUntil:'domcontentloaded'})
  await selectPolza(p,phone)
  await p.getByText('Модель доступна · 1 с · 480p',{exact:true}).waitFor()
  assert.equal(await p.getByText(/(?:3\.50|4\.25)\s*₽|1 с · 480p ·/).count(),0)
  await prompt.fill('blue ocean');await buy.click()
  await p.getByText(/\u041f\u043e\u0434\u0442\u0432\u0435\u0440\u0436\u0434\u0435\u043d\u0438\u044f \u043f\u043e\u043a\u0430 \u043d\u0435\u0442/).waitFor()
  assert.equal(state.requests.length,1)
  state.off=true
  await p.reload({waitUntil:'domcontentloaded'})
  const recovery=p.getByRole('button',{name:'Проверить исходный запрос'})
  await recovery.waitFor()
  if(phone) await p.locator('.phone-video-model select').selectOption(legacy.id)
  else {
    await p.getByRole('button',{name:/Выбрать модель/}).click()
    await p.locator('.video-model-list button').filter({hasText:legacy.name}).click()
  }
  await prompt.fill('wrong draft')
  await p.waitForFunction(phone=>Boolean(document.querySelector(phone?'.phone-video-prompt button':'.video-studio button.video-generate')?.disabled),phone)
  await recovery.click()
  await p.getByText(/\u0412\u0435\u0440\u043d\u0438\u0442\u0435 \u0438\u0441\u0445\u043e\u0434\u043d\u043e\u0435/).waitFor()
  assert.equal(state.requests.length,1)
  state.configBroken=true
  await p.reload({waitUntil:'domcontentloaded'})
  await recovery.waitFor()
  await prompt.fill('blue ocean');await recovery.click()
  await p.waitForFunction(()=>Array.from(document.querySelectorAll('video')).some(v=>v.src.includes('video_fixture_polza')&&v.videoWidth===64))
  assert.equal(state.requests.length,2)
  assert.deepEqual(state.requests[0],state.requests[1]);assert.equal(state.debits.size,1);assert.equal(state.oldRouteCalls,0)
  state.configBroken=true
  await p.reload({waitUntil:'domcontentloaded'})
  await p.waitForFunction(()=>Array.from(document.querySelectorAll('video')).some(v=>v.src.includes('video_fixture_polza')&&v.videoWidth===64))
  await p.getByText('Список моделей временно недоступен. Сохранённые видео можно открыть.',{exact:true}).waitFor()
  if(phone) await prompt.fill('another scene')
  else {
    assert.equal(await p.locator('.video-model-list button').count(),0)
    await p.locator('.video-empty-models').waitFor()
    assert.equal(await prompt.count(),0)
  }
  assert.equal(await buy.isDisabled(),true)
  assert.equal(state.requests.length,2)
  assert.equal(state.oldRouteCalls,0)
  await ctx.close()
}

async function staleScenario(browser,phone) {
  const ctx=await browser.newContext(phone?{viewport:{width:390,height:844},isMobile:true,hasTouch:true}:{viewport:{width:1440,height:930}})
  const state=await setup(ctx,{mixed:true,stale:true})
  const p=await ctx.newPage(),path=phone?'/phone/video':'/video'
  const prompt=p.locator(phone?'.phone-video-prompt textarea':'.video-studio textarea').first()
  const buy=p.locator(phone?'.phone-video-prompt button':'.video-studio button.video-generate')
  await p.goto(base+path,{waitUntil:'domcontentloaded'})
  await selectPolza(p,phone)
  await prompt.fill('blue ocean')
  await p.getByText('Модель доступна · 1 с · 480p',{exact:true}).waitFor()
  assert.equal(await p.getByText(/(?:3\.50|4\.25)\s*₽|1 с · 480p ·/).count(),0)
  await buy.click()
  await p.getByText(/Цена изменилась/).waitFor()
  try {
    assert.equal(await buy.isDisabled(),true,'create remains disabled while the replacement quote is held')
    assert.equal(state.requests.length,1);assert.equal(state.debits.size,0)
  } finally { state.releaseRequote() }
  await p.getByText('Модель доступна · 1 с · 480p',{exact:true}).waitFor()
  assert.equal(await p.getByText(/(?:3\.50|4\.25)\s*₽|1 с · 480p ·/).count(),0)
  assert.equal(state.requests.length,1);assert.equal(state.debits.size,0)
  await buy.click()
  await p.waitForFunction(()=>Array.from(document.querySelectorAll('video')).some(v=>v.src.includes('video_fixture_polza')&&v.videoWidth===64))
  assert.equal(state.requests.length,2)
  assert.notEqual(state.requests[0].key,state.requests[1].key)
  assert.equal(state.requests[1].quote,updated.fingerprint)
  assert.equal(state.debits.size,1);assert.equal(state.oldRouteCalls,0)
  await ctx.close()
}

async function reviewScenario(browser,phone) {
  const ctx=await browser.newContext(phone?{viewport:{width:390,height:844},isMobile:true,hasTouch:true}:{viewport:{width:1440,height:930}})
  const state=await setup(ctx,{off:true,mixed:true,review:true})
  const p=await ctx.newPage(),path=phone?'/phone/video':'/video'
  await p.goto(base+path,{waitUntil:'domcontentloaded'})
  await p.getByText('Запрос на проверке',{exact:true}).waitFor()
  await p.getByText('Не запускайте его повторно: списание ещё сверяется.',{exact:true}).waitFor()
  assert.equal(await p.getByText('Попробовать снова',{exact:true}).count(),0)
  assert.equal(state.phonePolls,0)
  assert.equal(state.requests.length,0);assert.equal(state.debits.size,0);assert.equal(state.oldRouteCalls,0)
  await ctx.close()
}

async function visibilityScenario(browser) {
  const ctx=await browser.newContext({viewport:{width:390,height:844},isMobile:true,hasTouch:true})
  const state=await setup(ctx,{mixed:true,lockedMix:true,lockedImageMode:true,off:true})
  const p=await ctx.newPage()
  const prompt=p.locator('.phone-video-prompt textarea').first()
  const buy=p.locator('.phone-video-prompt button')
  const select=p.locator('.phone-video-model select')
  const attemptKey='izo:video-purchase:v1:qa-polza-owner'
  await p.goto(base+'/phone/video',{waitUntil:'domcontentloaded'})
  // locked first + allowed: only the allowed model is rendered and auto-selected; a failed quote hides Polza entirely
  await p.waitForFunction(()=>document.querySelector('.phone-video-model select')?.value==='legacy-fixture-video')
  assert.deepEqual(await select.locator('option').allTextContents(),[legacy.name])
  assert.equal(await select.inputValue(),legacy.id)
  assert.equal(await p.getByText('Скрытая').count(),0)
  // locked-only on mode change: no selection, generic empty state, disabled CTA, no dispatch
  await p.locator('.phone-video-modes button').filter({hasText:'Изображение'}).click()
  await p.waitForFunction(()=>document.querySelector('.phone-video-model select')?.value==='')
  assert.deepEqual(await select.locator('option').allTextContents(),['Нет доступных моделей'])
  assert.equal(await p.getByText('Скрытая').count(),0)
  await prompt.fill('locked scene')
  assert.equal(await buy.isDisabled(),true)
  await buy.click({force:true})
  assert.equal(state.oldRouteCalls,0);assert.equal(state.requests.length,0)
  // restored allowed without selection leak
  await p.locator('.phone-video-modes button').filter({hasText:'Текст'}).click()
  await p.waitForFunction(()=>document.querySelector('.phone-video-model select')?.value==='legacy-fixture-video')
  assert.deepEqual(await select.locator('option').allTextContents(),[legacy.name])
  assert.equal(await select.inputValue(),legacy.id)
  assert.equal(await p.getByText('Скрытая').count(),0)
  // pending control stays reachable with a failed quote: recovery runs without a new dispatch
  await p.evaluate(k=>localStorage.setItem(k,JSON.stringify({id:'pzv-12345678-1234-4123-8123-123456789abc',requestHash:'a'.repeat(64),quote:'b'.repeat(64),state:'pending'})),attemptKey)
  await p.reload({waitUntil:'domcontentloaded'})
  const recovery=p.getByRole('button',{name:'Проверить исходный запрос'})
  await recovery.waitFor()
  assert.equal(await buy.isDisabled(),true)
  await recovery.click()
  await p.getByText(/Верните исходное/).waitFor()
  assert.equal(state.requests.length,0);assert.equal(state.oldRouteCalls,0)
  // accepted control stays reachable independently of a nonexistent offer/selection
  await p.evaluate(k=>localStorage.setItem(k,JSON.stringify({id:'pzv-12345678-1234-4123-8123-123456789abc',requestHash:'a'.repeat(64),quote:'b'.repeat(64),state:'accepted',jobId:'video_fixture_polza'})),attemptKey)
  await p.reload({waitUntil:'domcontentloaded'})
  const fresh=p.getByRole('button',{name:'Новый запуск'})
  await fresh.waitFor()
  assert.equal(await fresh.isDisabled(),false)
  assert.deepEqual(await select.locator('option').allTextContents(),[legacy.name])
  await fresh.click()
  await fresh.waitFor({state:'detached'})
  assert.equal(await p.evaluate(k=>localStorage.getItem(k),attemptKey),null)
  assert.equal(state.requests.length,0);assert.equal(state.debits.size,0);assert.equal(state.oldRouteCalls,0)
  await ctx.close()
}

async function actualTariffLink(browser, mobile) {
  const ctx=await browser.newContext({viewport:mobile?{width:390,height:844}:{width:1440,height:930},isMobile:mobile,hasTouch:mobile})
  try {
    const state=await setup(ctx,{mixed:true,lockedMix:true,off:true})
    const p=await ctx.newPage()
    await p.goto(base+(mobile?'/phone/video':'/video'),{waitUntil:'domcontentloaded'})
    if(!mobile) await p.locator('button.video-pro').click()
    const locked=p.getByRole('link',{name:/Видео для Pro.*Creator Pro/})
    await locked.waitFor()
    assert.equal(await p.getByText('Скрытая тестовая модель').count(),0)
    if(mobile) assert.equal(await p.locator('.phone-video-model select').inputValue(),legacy.id)
    await p.route('**/profile/tariffs', route=>route.fulfill({contentType:'text/html',body:'<h1>Тарифы</h1>'}))
    await Promise.all([p.waitForURL('**/profile/tariffs'),locked.click()])
    assert.equal(state.oldRouteCalls+state.requests.length+state.debits.size,0)
  } finally {await ctx.close()}
}

async function desktopVisibilityScenario(browser) {
  const ctx=await browser.newContext({viewport:{width:1440,height:930}})
  try {
    const state=await setup(ctx,{mixed:true,lockedMix:true,lockedImageMode:true,verifiedLockedOnly:true,off:true})
    const p=await ctx.newPage()
    const advanced=p.locator('button.video-pro')
    const choices=p.locator('.video-model-list button')
    const tabs=p.locator('.video-mode-tabs button')
    const buy=p.locator('button.video-generate')
    const key='izo:video-purchase:v1:qa-polza-owner'
    await p.goto(base+'/video',{waitUntil:'domcontentloaded'})
    await advanced.click()
    await choices.filter({hasText:legacy.name}).waitFor()
    assert.equal(await choices.count(),1)
    assert.equal(await choices.filter({hasText:locked.name}).count(),0)
    await tabs.nth(1).click()
    const lockedOnly = p.locator('.video-empty-models')
    await lockedOnly.waitFor()
    const upgrade = lockedOnly.getByRole('link').filter({ hasText: planLockedImage.name })
    assert.equal(await upgrade.count(), 1, 'a mode with only locked models must expose the tariff upgrade')
    assert.equal(await upgrade.getAttribute('href'), '/profile/tariffs')
    assert.equal(await lockedOnly.getByText(lockedImage.name).count(),0)
    assert.equal(await choices.count(),0)
    assert.equal(await buy.isDisabled(),true)
    await tabs.first().click()
    await advanced.waitFor()
    if (!(await choices.count())) await advanced.click()
    await choices.filter({hasText:legacy.name}).waitFor()
    assert.equal(await choices.count(),1)
    const attempt={id:'pzv-12345678-1234-4123-8123-123456789abc',requestHash:'a'.repeat(64),quote:'b'.repeat(64),state:'accepted',jobId:id}
    await p.evaluate(([key,attempt])=>localStorage.setItem(key,JSON.stringify(attempt)),[key,attempt])
    await p.reload({waitUntil:'domcontentloaded'})
    const reset=p.getByRole('button',{name:'Новый запуск'})
    await reset.waitFor()
    await advanced.click()
    await choices.filter({hasText:legacy.name}).waitFor()
    assert.equal(await choices.count(),1)
    await reset.click()
    await reset.waitFor({state:'detached'})
    assert.equal(await p.evaluate(key=>localStorage.getItem(key),key),null)
    assert.equal(state.oldRouteCalls+state.requests.length+state.debits.size,0)
  } finally {await ctx.close()}
}

try {
  await ready()
  const browser=await chromium.launch()
  try {
    await scenario(browser,false)
    await scenario(browser,true)
    await staleScenario(browser,false)
    await staleScenario(browser,true)
    await reviewScenario(browser,false)
    await reviewScenario(browser,true)
    await visibilityScenario(browser)
    await desktopVisibilityScenario(browser)
    await actualTariffLink(browser, false)
    await actualTariffLink(browser, true)
    const off=await browser.newContext()
    const blocked=await setup(off,{off:true})
    const pg=await off.newPage()
    await pg.goto(base+'/video',{waitUntil:'domcontentloaded'})
    assert.equal(await pg.getByText(/3\.50/).count(),0)
    assert.equal(blocked.requests.length,0)
    await off.close()
    console.log('POLZA_VIDEO_DESKTOP_PHONE_OK one synthetic debit, mixed-catalog original request recovery, quote reconfirmation, held review visible, real clip persists, off hidden, locked models hidden with no dispatch, pending and accepted controls independent of offer')
  } finally {await browser.close()}
} finally {child.kill()}
