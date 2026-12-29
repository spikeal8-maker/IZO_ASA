import assert from 'node:assert/strict'
import { checkPublic, platform } from './e2e-studio-availability.mjs'

const path = '/api/video/polza/offer'
const model = 'polza:grok-imagine-video-1-5'
const camera = {id:'camera',name:'Камера',supportedDurations:[4],supportedAspectRatios:['16:9'],
  supportedFrameImages:[],supportedResolutions:['720p'],generateAudio:true,publicPricing:{fromTokens:2}}
const modes = {text_to_video:[camera],image_to_video:[],first_last_frame:[],reference_to_video:[]}

export async function verifyVideoRefresh(browser, origin) {
  for (const mobile of [false,true]) {
    const page = await browser.newPage({viewport:mobile?{width:390,height:844}:{width:1440,height:920},isMobile:mobile,hasTouch:mobile})
    page.setDefaultTimeout(12000)
    let configured = false, configs = 0
    const generated = [], errors = []
    page.on('pageerror', e => errors.push(e.message))
    await page.route('**/*', route => {
      const req = route.request(), url = new URL(req.url()), p = url.pathname
      if (url.origin !== origin) return route.abort()
      if (!p.startsWith('/api/')) return route.continue()
      const send = json => route.fulfill({json})
      if (p.endsWith('bootstrap-v2')) return send({installation_id:'qa',anonymous_id:'qa'})
      if (p.endsWith('me-v2') || p.endsWith('refresh-v2')) return send({internal_user_id:'test',account:{role:'user',plan:'free',token_balance:100},profile:{display_name:'QA'}})
      if (p.endsWith('/platform')) return send(platform)
      if (p.endsWith('/video/config')) {
        configs++
        return send({modes,plan:'free',availability:{},videoSlots:0,videoStorage:{used:0,limit:0,free:0,full:true,storedBytes:0},economy:{tokenRub:2}})
      }
      if (p.endsWith('/video/estimate')) return send({chargedTokens:2})
      if (p === path) return configured ? send({model,fingerprint:'a'.repeat(64),priceRub:'3.50',credits:7})
        : route.fulfill({status:503,json:{detail:'POLZA_VIDEO_UNAVAILABLE'}})
      if (p.endsWith('/generate')) generated.push(p)
      return send({ok:true,items:[]})
    })
    try {
      await page.goto(origin+(mobile?'/phone/video':'/video'),{waitUntil:'networkidle'})
      const count = configs
      const picker = page.locator('.sv-panel .studio-quality')
      const list = picker.locator('select')
      const refresh = picker.locator('.sv-refresh')
      const prompt = page.locator(mobile?'.phone-video-prompt textarea':'.video-prompt textarea').first()
      await prompt.fill('Вечерний город')
      await picker.locator('.sq-pro').click()
      assert.equal(await list.inputValue(), 'native:camera')
      assert.doesNotMatch(await list.textContent(), /Grok/)
      const retry = () => Promise.all([page.waitForResponse(r => r.url().endsWith(path) && r.ok()),refresh.click()])
      configured = true
      await retry()
      await list.locator('option').filter({hasText:'Grok'}).waitFor({state:'attached'})
      assert.equal(await list.inputValue(), 'native:camera')
      await list.selectOption('native:'+model)
      // Simulate an old transport that delivers its rejection even after cancellation.
      await page.evaluate(endpoint => {
        const original = window.fetch
        window.fetch = (url, init) => {
          if (url !== endpoint) return original(url, init)
          window.fetch = original
          return new Promise(resolve => {
            window.finishOldOffer = () => {
              resolve(new Response(null, {status:503}))
              return init.signal.aborted
            }
          })
        }
      }, path)
      await refresh.click()
      await page.waitForFunction(() => !!window.finishOldOffer)
      await retry()
      assert.equal(await page.evaluate(() => window.finishOldOffer()), true)
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
      assert.equal(await list.inputValue(), 'native:'+model)
      assert.equal(await prompt.inputValue(),'Вечерний город')
      assert.equal(configs,count)
      assert.deepEqual(generated,[])
      assert.deepEqual(errors,[])
      await checkPublic(page)
      console.log('video offer refresh OK',mobile?'phone':'desktop')
    } finally { await page.close() }
  }
}
