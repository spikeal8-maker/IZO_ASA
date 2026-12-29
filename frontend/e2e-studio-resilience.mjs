import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { verifyVideoRefresh } from './e2e-polza-video-refresh.mjs'
import { verifyQuality } from './e2e-studio-quality.mjs'
import { platform, verifyAvailability } from './e2e-studio-availability.mjs'

const localPort = 5198
const localOrigin = `http://127.0.0.1:${localPort}`
const baseUrl = process.env.IZO_E2E_BASE_URL || `${localOrigin}/#text-to-image`
const pixel = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2n0kAAAAASUVORK5CYII='

function assert(condition, message) {
  if (!condition) throw new Error(message)
}

async function waitForPreview(url) {
  const deadline = Date.now() + 20_000
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url)
      if (response.ok) return
    } catch {
      // Preview is still starting.
    }
    await new Promise((resolve) => setTimeout(resolve, 200))
  }
  throw new Error(`preview did not start at ${url}`)
}

function galleryPayload(kind) {
  if (kind === 'malformed') return { items: [null, 7, {}, { id: 'missing-media' }] }
  return {
    items: [
      {
        id: 'new-contract',
        viewerSrc: pixel,
        downloadUrl: pixel,
        thumbnailUrl: pixel,
        promptOriginal: 'Новый контракт галереи',
        width: 1024,
        height: 1024,
      },
      {
        id: 'legacy-contract',
        url: pixel,
        thumbnailUrl: pixel,
        promptOriginal: 'Старый контракт галереи',
        width: 1024,
        height: 768,
      },
      {
        thumbnailUrl: pixel,
        prompt: 'Запись без идентификатора',
        width: 768,
        height: 1024,
      },
      null,
      { id: 'broken-without-media' },
    ],
  }
}

async function installApiFixtures(context, kind) {
  await context.route('**/api/**', async (route) => {
    const url = new URL(route.request().url())
    if (kind === 'backend-unavailable') {
      await route.abort('connectionrefused')
      return
    }
    if (url.pathname === '/api/gallery/items') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(galleryPayload(kind)) })
      return
    }
    if (url.pathname === '/api/feed') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: [] }) })
      return
    }
    if (url.pathname === '/api/auth/capabilities-v2') {
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ capabilities_loaded: true }) })
      return
    }
    await route.fulfill({ status: 401, contentType: 'application/json', body: JSON.stringify({ detail: 'test guest' }) })
  })
}

async function openStudio(browser, kind) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  await installApiFixtures(context, kind)
  const pageErrors = []
  const page = await context.newPage()
  page.on('pageerror', (error) => pageErrors.push(String(error)))
  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' })
  await page.locator('.prompt-section textarea').waitFor({ state: 'visible' })
  assert(!await page.getByText('Студия временно остановлена').count(), `${kind}: root ErrorBoundary is visible`)
  assert(pageErrors.length === 0, `${kind}: page errors: ${pageErrors.join(' | ')}`)
  return { context, page, pageErrors }
}

async function verifyIsolatedFailure(browser, region, survivingSelector) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
  await installApiFixtures(context, 'mixed')
  await context.addInitScript((failedRegion) => {
    window.sessionStorage.setItem('izo:e2e:fail-region', failedRegion)
  }, region)
  const page = await context.newPage()
  await page.goto(baseUrl, { waitUntil: 'domcontentloaded' })
  const fallback = page.locator(`[data-runtime-region="${region}"]`).filter({ hasText: 'временно недоступен' })
  await fallback.waitFor({ state: 'visible' })
  assert(!await page.getByText('Студия временно остановлена').count(), `${region}: local failure reached root ErrorBoundary`)
  await page.locator(survivingSelector).waitFor({ state: 'visible' })
  await fallback.getByRole('button', { name: 'Повторить' }).click()
  await page.locator(`[data-studio-region="${region}"]`).waitFor({ state: 'visible' })
  assert(!await page.getByText('Студия временно остановлена').count(), `${region}: retry reached root ErrorBoundary`)
  await context.close()
}

let previewProcess
if (!process.env.IZO_E2E_BASE_URL) {
  const viteBin = fileURLToPath(new URL('./node_modules/vite/bin/vite.js', import.meta.url))
  previewProcess = spawn(process.execPath, [viteBin, 'preview', '--host', '127.0.0.1', '--port', String(localPort), '--strictPort'], {
    cwd: fileURLToPath(new URL('.', import.meta.url)),
    stdio: ['ignore', 'pipe', 'pipe'],
  })
  await waitForPreview(localOrigin)
}

// Persist the exact checkbox payload across the admin and user pages.
// Backend tests separately exercise this policy against the real admission and ledger.
async function verifyMediaPublication(browser, origin) {
  for (const tier of ['free','plus']) for (const width of [1440,390]) {
    const mobile = width === 390
    const page = await browser.newPage({viewport:{width,height:900},isMobile:mobile})
    page.setDefaultTimeout(12000)
    const seed = 'polza:bytedance/seedream-4'
    const extra = 'fixture/watercolor'
    const catalog = [
      {id:seed,upstreamId:seed.slice(6),name:'Seedream 4',supplier:'bytedance',modelType:'image',group:'image',
        pricingVerified:false,quotedUnits:[{unit:'per_request',amount:'3.00'}]},
      {id:'polza:'+extra,upstreamId:extra,name:'Акварель',modelType:'image',group:'image',currency:'RUB'},
    ]
    let inAdmin=true, concurrent=false
    const changes=[], errors=[]
    const off={enabled:false,plans:[]}
    let image={...off,retailRub:''}
    let studio={...off,revision:'s0',current:false,quote:{kind:'image',cost:'3',retail:'5',tokens:1,margin:4000}}
    page.on('pageerror',err=>errors.push(err.message))
    await page.route('**/*',async r=>{
      const req=r.request(),url=new URL(req.url()),p=url.pathname
      if(url.origin!==origin)return r.abort()
      if(!p.startsWith('/api/'))return r.continue()
      const send=json=>r.fulfill({json})
      if(p.endsWith('bootstrap-v2'))return send({installation_id:'qa',anonymous_id:'qa'})
      if(p.endsWith('me-v2')||p.endsWith('refresh-v2'))return send({internal_user_id:inAdmin?'qa-operator':'qa-user',
        account:{role:inAdmin?'admin':'user',plan:inAdmin?'free':tier,token_balance:100},profile:{display_name:'QA'}})
      if(p.endsWith('/platform'))return send(platform)
      if(p.endsWith('/model-access'))return send({plan:'free',modes:{text_to_image:{models:[],publishedModels:[],presets:{}}}})
      if(p.endsWith('/polza/health'))return send({configured:true,status:'OK',verified:true,stale:false})
      if(p.endsWith('/polza/settings'))return send({configured:true,targetMarginBps:4000,pricing:{revision:1,rows:[]}})
      if(p.endsWith('/polza/retail'))return send({ok:true,routedModels:[],retail:{revision:'r0',rows:{}}})
      if(p.endsWith('/polza/catalog'))return send({catalog:{revision:1,rows:catalog,fetchedAt:new Date().toISOString(),lastError:null}})
      if(p.endsWith('/polza/catalog-access'))return send({selections:{},archive:[],catalogRevision:1})
      if(p.endsWith('/polza/image-policy')){
        if(req.method()==='PUT'){
          image=req.postDataJSON().policy
          changes.push(image)
        }
        return send({model:seed,revision:'im'+changes.length,policy:image,supplierRub:'3.00',runtimeState:'ready'})
      }
      if(p.endsWith('/polza/studio-policy')){
        if(req.method()==='PUT'){
          const {model,enabled,plans}=req.postDataJSON()
          if(model!==extra)errors.push('unexpected studio model')
          changes.push({enabled,plans})
          studio={...studio,enabled,plans,revision:'s1',current:true}
          return send(studio)
        }
        if(concurrent){
          concurrent=false
          studio={...studio,enabled:true,plans:[tier],revision:'s3',current:true}
        }
        return send({models:{[extra]:studio},runtime:studio.enabled?'ready':'disabled'})
      }
      if(p.endsWith('/studio/offers'))return send({items:studio.enabled&&studio.plans.includes(tier)
        ?[{kind:'image',name:'Акварель',model:extra,tokens:1,quote:'q',limit:1024}]:[]})
      if(p.endsWith('/generate')){
        if(req.headers()['x-izo-image-quote-only']!=='1')errors.push('generation during publication')
        return send(image.enabled&&image.plans.includes(tier)&&req.postDataJSON().modelProfile===seed
          ?{model:seed,unit:'image',quote:'a'.repeat(64),priceRub:'5.00',tokens:1}:{})
      }
      return send({ok:true,items:[]})
    })
    try{
      await page.goto(origin+'/admin/models/polza?polzaType=image',{waitUntil:'networkidle'})
      for(const name of ['Seedream 4','Акварель']){
        const count=changes.length
        if(tier==='free' && mobile && name==='Акварель'){
          await page.getByLabel('В группу · '+name,{exact:true}).check()
          const group=page.locator('.pz-batch')
          await group.getByLabel('Для выбранных · free',{exact:true}).check()
          await group.getByRole('button',{name:'Проверить изменения (1)'}).click()
          await group.getByRole('button',{name:'Применить к 1'}).click()
          await group.getByText('Сохранено 1 из 1 · с ограничениями или без подтверждения 0 · ошибок 0').waitFor()
          assert(changes.length===count+1&&studio.enabled&&studio.plans.join()===tier,'batch Free access')
          continue
        }
        await page.getByLabel('Тариф '+tier+': '+name,{exact:true}).check()
        assert(changes.length===count,'incomplete row was published')
        await page.getByLabel('На сайте: '+name,{exact:true}).check()
        const row=page.locator('.polza-text-table tr').filter({hasText:name})
        await row.getByRole('button',{name:'Применить: '+name,exact:true}).filter({hasText:'Сохранено'}).waitFor()
        const saved=changes[count]
        assert(changes.length===count+1&&saved.enabled&&saved.plans.join()===tier,'wrong checkbox payload')
      }
      if(tier==='free' && !mobile){
        concurrent=true
        const selected=page.getByLabel('Тариф plus: Акварель',{exact:true})
        await selected.click()
        await page.getByText('Проверьте доступ.',{exact:false}).first().waitFor()
        assert(!await selected.isChecked(),'conflicting GET must restore the actual plans')
      }
      inAdmin=false
      await page.goto(origin+(mobile?'/phone/image':'/'),{waitUntil:'networkidle'})
      await page.locator('.studio-quality .sq-pro').click()
      for(const model of [seed,'studio:'+extra]){
        const list=page.locator('.studio-quality select')
        await list.selectOption(model)
        assert(await list.inputValue()===model,'published model did not reach user controls')
      }
      assert(!errors.length&&changes.length===(tier==='free'&&!mobile?3:2),JSON.stringify(errors))
      console.log('media checkbox -> Pro OK',tier,width,'Seedream and Studio, no generation')
    } finally {await page.close()}
  }
}

const browser = await chromium.launch({ headless: true })
try {
  const { context, page } = await openStudio(browser, 'mixed')
  await context.addInitScript((draft) => {
    window.sessionStorage.setItem('izo:studio-draft-v1', JSON.stringify(draft))
  }, {
    _studioVersion: 2,
    _studioOwner: 'anonymous',
    prompts: { text: 'Черновик должен сохраниться', i2i: '', edit: '', paint: '' },
    styleId: '',
    resolutionId: 'h-1280',
    quality: 'standard',
    seed: 424242,
    strengthPct: 63,
    editSlots: Array.from({ length: 4 }, () => ({ role: '', takeNote: '' })),
    editFaceStrengthPct: 75,
  })
  await page.reload({ waitUntil: 'domcontentloaded' })
  const textarea = page.locator('.prompt-section textarea')
  await textarea.waitFor({ state: 'visible' })
  assert(await textarea.inputValue() === 'Черновик должен сохраниться', 'prompt draft was not restored')

  const activeQuality = page.locator('.quality-button.active')
  assert(await activeQuality.count() === 1, 'exactly one quality button must be active')
  assert((await activeQuality.locator('.quality-label').textContent())?.includes('Стандарт'), 'standard quality was not restored')
  const activeModel = activeQuality.locator('.quality-model-name')
  const beforeHover = await activeModel.evaluate((node) => getComputedStyle(node).color)
  assert(!beforeHover.includes('rgba(0, 0, 0, 0)'), `active model label is transparent: ${beforeHover}`)
  await activeQuality.hover()
  const afterHover = await activeModel.evaluate((node) => getComputedStyle(node).color)
  assert(!afterHover.includes('rgba(0, 0, 0, 0)'), `hovered model label is transparent: ${afterHover}`)

  const selectedFormat = page.locator('.iv3-format-option.active')
  if (await selectedFormat.count() === 1) {
    assert((await selectedFormat.textContent())?.includes('1280×720'), 'wide format was not restored')
  }
  const historyImages = page.locator('.history-item img')
  await historyImages.first().waitFor({ state: 'visible' })
  assert(await historyImages.count() === 3, `mixed: expected 3 normalized history images, got ${await historyImages.count()}`)
  assert(!await page.getByText('Студия временно остановлена').count(), 'mixed: studio crashed after gallery render')
  await context.close()

  const malformed = await openStudio(browser, 'malformed')
  assert(await malformed.page.locator('.history-item img').count() === 0, 'malformed: invalid gallery records were rendered')
  assert(!await malformed.page.getByText('Студия временно остановлена').count(), 'malformed: invalid gallery records crashed studio')
  await malformed.context.close()

  const unavailable = await openStudio(browser, 'backend-unavailable')
  assert(!await unavailable.page.getByText('Студия временно остановлена').count(), 'backend-unavailable: studio crashed')
  assert(await unavailable.page.locator('.prompt-section textarea').isVisible(), 'backend-unavailable: prompt is not usable')
  await unavailable.context.close()

  await verifyIsolatedFailure(browser, 'studio-form', '[data-studio-region="preview"]')
  await verifyIsolatedFailure(browser, 'preview', '[data-studio-region="studio-form"]')
  await verifyIsolatedFailure(browser, 'history', '[data-studio-region="preview"]')

  if (!process.env.IZO_E2E_BASE_URL) {
    await verifyAvailability(browser, localOrigin)
    await verifyQuality(browser, localOrigin)
    await verifyVideoRefresh(browser, localOrigin)
    await verifyMediaPublication(browser, localOrigin)
  }
  console.log(JSON.stringify({
    ok: true,
    beforeHover,
    afterHover,
    baseUrl,
    galleryContracts: ['new', 'legacy', 'missing-id', 'malformed'],
    networkFailures: ['backend-unavailable', 'guest-401'],
    isolatedFailures: ['studio-form', 'preview', 'history'],
  }))
} finally {
  await browser.close()
  if (previewProcess && !previewProcess.killed) previewProcess.kill()
}
