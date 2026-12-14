import { chromium } from 'playwright'
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { setTimeout as delay } from 'node:timers/promises'

const origin = 'http://127.0.0.1:5258'
const mp4 = await readFile(process.env.IZO_VIDEO_SMOKE_MP4)
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2n0kAAAAASUVORK5CYII=', 'base64')
const preview = spawn(process.execPath,['node_modules/vite/bin/vite.js','preview','--host','127.0.0.1','--port','5258','--strictPort'])
const model = {id:'fixture',name:'Fixture',provider:'openrouter',available:true,supportedDurations:[4],supportedResolutions:['480p'],supportedAspectRatios:['16:9'],generateAudio:false,publicPricing:{fromTokens:1}}
const platform = {ok:true,contracts:{capabilities:'v1',jobs:'v1',media:'v1',billing:'v1'},apiVersion:'v1',defaultRoute:'/phone/image',shell:{nativeReact:true},workspaces:['image','video'].map(id=>({id,label:id,shortLabel:id,route:'/phone/'+id,enabled:true,stage:'ready',navigation:'primary',operations:[]}))}
const browser = await chromium.launch()
try {
  for(let i=0;i<80;i++) {
    if(await fetch(origin).then(r=>r.ok,()=>false)) break
    await delay(100)
  }
  const page = await browser.newPage({viewport:{width:390,height:844},isMobile:true})
  page.on('pageerror',e=>console.log(e.message))
  page.setDefaultTimeout(5000)
  let owner='A', job
  const submitted=[]
  const seed = 'polza:bytedance/seedream-4', nano = 'polza:google/gemini-2.5-flash-image'
  let offers = 0, made = false
  const orders = [], previews = []
  const result = {id:'image_qa',url:'/api/media/result-A.png',width:1,height:1}
  await page.route('**/*',route=>{
    const url=new URL(route.request().url()), path=url.pathname
    if(url.origin!==origin) return route.abort()
    if(!path.startsWith('/api/')) return route.continue()
    const json=data=>route.fulfill({json:data})
    if(path==='/api/me-v2') return json({internal_user_id:owner,account:{role:'user',plan:'business',token_balance:100}})
    if(path==='/api/phone/v1/platform') return json(platform)
    if(path==='/api/video/config') return json({modes:{text_to_video:[model],image_to_video:[{...model,id:'frame'}],reference_to_video:[],first_last_frame:[]}})
    if(path==='/api/video/polza/offer') return route.fulfill({status:503,json:{}})
    if(path==='/api/generate'){
      const req=route.request(), id=req.postDataJSON().modelProfile
      if(req.headers()['x-izo-image-quote-only']){
        previews.push(id)
        if(!offers) return route.fulfill({status:503,json:{}})
        if(offers===1 && id===nano) return json({model:nano,unit:'image',availability:'plan_locked',requiredPlans:['pro'],requiredPlanLabels:{pro:'Профи+'}})
        return json({model:id,unit:'image',quote:'c'.repeat(64),priceRub:'4.01',tokens:9})
      }
      orders.push(id)
      return json({id:'job_pza_browser',status:'queued',progress:10})
    }
    if(path==='/api/phone/v1/jobs/job_pza_browser'){
      made=true
      return json({job:{id:'job_pza_browser',status:'completed',progress:100,terminal:true,modality:'image',result}})
    }
    if(path==='/api/gallery/items'){
      const items=[{id:owner,url:'/api/media/'+owner+'.png',width:1,height:1}]
      if(made && owner==='A') items.push(result)
      return json({items})
    }
    if(path.endsWith('.png')) return route.fulfill({contentType:'image/png',body:png})
    if(path==='/api/video/estimate') return json({chargedTokens:1})
    if(path==='/api/video/generate'){
      const input=route.request().postDataJSON()
      submitted.push(input)
      job={id:'clip'+submitted.length,status:'completed',progress:100,terminal:true,modality:'video',mode:input.mode,prompt:input.prompt,videoUrl:'/api/clip.mp4',createdAt:'2026-01-01T00:00:00Z'}
      return json({id:job.id})
    }
    if(path.startsWith('/api/phone/v1/jobs/clip')) return json({job})
    if(path==='/api/video/history') return json({items:job?[job]:[]})
    if(path==='/api/clip.mp4') return route.fulfill({contentType:'video/mp4',body:mp4})
    return json({ok:true,items:[],models:[],profiles:[]})
  })
  const visit=async id=>{await page.goto(origin+'/phone/'+id);await page.locator('.phone-'+id+'-prompt textarea').waitFor()}
  const prompt=page.locator('.phone-video-prompt textarea')
  const image=page.locator('.phone-image-prompt textarea')
  await visit('image')
  const offer=page.getByRole('button',{name:'Изображения · Польза ИИ'})
  await page.waitForLoadState('networkidle')
  assert.deepEqual(new Set(previews),new Set([seed,nano]))
  assert.equal(await offer.count(),0)
  offers=1
  await page.reload()
  await offer.click()
  await page.getByText('Модель: Seedream 4',{exact:true}).waitFor()
  await page.getByRole('link',{name:/Nano Banana.*Профи/}).waitFor()
  const picker=page.getByLabel('Модель изображения')
  assert.equal(await picker.count(),0)
  offers=2
  await page.reload()
  await offer.click()
  await picker.selectOption(nano)
  assert.equal(await picker.inputValue(),nano)
  await picker.selectOption(seed)
  assert.deepEqual(orders,[])
  await image.fill('draft A')
  await page.getByRole('button',{name:'Создать через Пользу ИИ'}).click()
  await page.getByAltText('Результат генерации',{exact:true}).waitFor()
  await page.reload()
  await page.locator('.phone-image-history img[src*="result-A"]').click()
  await page.getByRole('button',{name:'Оживить',exact:true}).click()
  await page.waitForURL(origin+'/phone/video')
  assert.deepEqual(orders,[seed])
  console.log('Mobile 0/1/2, locked plan, quote-only, Seedream job, history and handoff OK')
  await prompt.fill('motion A')
  await page.locator('.phone-video-sources img[src*="result-A"]').waitFor()
  owner='B'
  await visit('image')
  assert.equal(await image.inputValue(),'')
  await visit('video')
  assert.equal(await prompt.inputValue(),'')
  assert.equal(await page.locator('img[src*="A.png"]').count(),0)
  owner='A'
  await visit('image')
  assert.equal(await image.inputValue(),'draft A')
  await visit('video')
  assert.equal(await prompt.inputValue(),'motion A')
  console.log('A-B-A OK')
  const send=async()=>{
    const sent=page.waitForResponse('**/api/video/generate');await page.locator('.phone-video-prompt button').click();await sent
    await page.waitForFunction(()=>document.querySelector('.phone-video-preview video')?.videoWidth===64)
    await page.locator('.phone-video-preview video').evaluate(async v=>{v.muted=true;await v.play()})
    return submitted.at(-1)
  }
  await page.locator('.phone-video-gallery-frames button').first().click()
  assert.equal((await send()).firstFrame,'/api/media/A.png')
  await page.reload()
  await page.waitForFunction(()=>document.querySelector('.phone-video-preview video')?.videoWidth===64)
  await page.locator('.phone-video-sources input').setInputFiles({name:'file.png',mimeType:'image/png',buffer:png})
  await page.locator('.phone-video-sources img[src^="data:"]').waitFor()
  assert.match((await send()).firstFrame,/^data:image\/png/)
  console.log('Gallery, file, MP4 and reload OK')
  await page.getByText('Текст → видео',{exact:true}).click()
  assert.equal((await send()).firstFrame,null)
  assert.deepEqual(submitted.map(x=>x.model),['frame','frame','fixture'])
} finally { await browser.close(); preview.kill() }
