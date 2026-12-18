import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { chromium } from 'playwright'
import { platform } from './e2e-studio-availability.mjs'

const origin = 'http://127.0.0.1:5257'
const preview = spawn(process.execPath, ['node_modules/vite/bin/vite.js', 'preview', '--host', '127.0.0.1', '--port', '5257', '--strictPort'], { stdio: 'ignore', env: {...process.env, FRONTEND_BUILD_LABEL:'qa-native-video-preview'} })
const amount = /\d[\d.,]*\s*(?:\u20bd|\u0442\u043e\u043a)/iu
const model = {
  id:'video/layout-test', name:'Video QA model', available:true,
  supportedResolutions:['720p'], supportedAspectRatios:['16:9'],
  supportedDurations:[4], supportedFrameImages:[], generateAudio:true,
  publicPricing:{fromTokens:17,examples:[{duration:4,resolution:'720p',aspectRatio:'16:9',tokens:17}]},
}

let browser
try {
  const until = Date.now() + 15000
  while (true) {
    if (preview.exitCode !== null || Date.now() > until) throw new Error('Local preview did not start')
    if (await fetch(origin).then(r=>r.ok).catch(()=>false)) break
    await new Promise(resolve=>setTimeout(resolve,150))
  }
  browser = await chromium.launch()
  for (const mobile of [false,true]) {
    const page = await browser.newPage({viewport:mobile?{width:390,height:844}:{width:1440,height:920},isMobile:mobile,hasTouch:mobile,serviceWorkers:'block'})
    const estimates=[],posts=[]
    await page.route('**/*', async route=>{
      const req=route.request(),url=new URL(req.url()),p=url.pathname
      if (url.origin !== origin) return route.abort()
      if (!p.startsWith('/api/')) return route.continue()
      const send=json=>route.fulfill({json})
      if (p.endsWith('bootstrap-v2')) return send({installation_id:'fixture',anonymous_id:'fixture'})
      if (p.endsWith('me-v2')||p.endsWith('refresh-v2')) return send({internal_user_id:'fixture',status:'active',account:{role:'user',plan:'plus',token_balance:100},profile:{display_name:'QA'}})
      if (p.endsWith('/platform')) return send(platform)
      if (p.endsWith('/video/config')) return send({modes:{text_to_video:[model],image_to_video:[],first_last_frame:[],reference_to_video:[]},plan:'plus',availability:{},videoSlots:9,economy:{tokenRub:2}})
      if (p.endsWith('/video/estimate')) {
        estimates.push(req.postDataJSON())
        return send({chargedTokens:17})
      }
      if (p.endsWith('/video/generate') && req.method()==='POST') {
        posts.push(req.postDataJSON())
        return route.fulfill({status:402,json:{detail:'Not enough tokens.'}})
      }
      return send({ok:true,items:[]})
    })
    await page.goto(origin+(mobile?'/phone/video':'/video'))
    const prompt=page.locator(mobile?'.phone-video-prompt textarea':'.video-prompt-field textarea').first()
    const submit=page.locator(mobile?'.phone-video-prompt button':'.video-generate').last()
    await submit.waitFor()
    assert.equal(posts.length,0)
    await prompt.fill('Wind moving through a meadow')
    await page.waitForFunction(selector=>!document.querySelector(selector)?.disabled,mobile?'.phone-video-prompt button':'.video-generate')
    assert.doesNotMatch(await submit.innerText(),amount)
    const chooser = page.locator('.studio-quality')
    if (await chooser.count()) {
      const labels = await chooser.locator('[title],option,.sq-current').evaluateAll(rows=>rows.map(el=>[el.textContent,el.getAttribute('title')].join(' ')).join(' '))
      assert.doesNotMatch(labels,amount)
    }
    if (!mobile) {
      assert.doesNotMatch(await page.locator('.video-live-price').innerText(),amount)
      assert.match(await page.locator('.video-live-price').innerText(),/\u043f\u0440\u043e\u0444\u0438\u043b/i)
    }
    const sent=page.waitForRequest(r=>new URL(r.url()).pathname.endsWith('/video/generate')&&r.method()==='POST')
    const responded=page.waitForResponse(r=>new URL(r.url()).pathname.endsWith('/video/generate')&&r.request().method()==='POST')
    await submit.click()
    const request=await sent
    const payload=request.postDataJSON()
    assert.equal(payload.model,model.id)
    assert.equal(payload.duration,4)
    assert.equal(payload.resolution,'720p')
    assert.equal(payload.mode,'text_to_video')
    assert.equal(payload.prompt,'Wind moving through a meadow')
    assert.equal((await responded).status(),402)
    assert.equal(posts.length,1)
    assert(estimates.length>0)
    console.log('native video amount hidden; quote and request intact',mobile?'phone':'desktop')
    await page.close()
  }
} finally {
  if (browser) await browser.close()
  preview.kill()
}
