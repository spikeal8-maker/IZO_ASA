// UI acceptance against a local build and synthetic, owner-checked fixtures.
import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import {chromium} from 'playwright'
import {preview} from 'vite'
const server=await preview({preview:{host:'127.0.0.1',port:0,open:false}})
const base='http://127.0.0.1:'+server.httpServer.address().port
const browser=await chromium.launch()
const destination=process.env.POLZA_TEST_EVIDENCE
const before=!!process.env.IZO_FLOW_BEFORE
const platform={ok:true,contracts:{capabilities:'v1',jobs:'v1',media:'v1',billing:'v1'},apiVersion:'v1',defaultRoute:'/phone/image',shell:{nativeReact:true},workspaces:['image','video','chat','audio','3d'].map((id,i)=>({
  id,label:id,shortLabel:['Фото','Видео','Чат','Звук','3D'][i],route:'/phone/'+id,enabled:true,stage:'ready',navigation:i===4?'menu':'primary',operations:[]
}))}
const items=Array.from({length:18},(_,i)=>({id:'i'+i,imageId:'i'+i,mediaType:'image',url:'/api/media/flower.png',viewerSrc:'/api/media/flower.png',thumbnailUrl:'/api/media/flower.png',promptOriginal:'Сад после дождя · '+(i+1),width:960,height:720,createdAt:'2026-12-10T12:00:00Z',mode:'text_to_image'}))
const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=','base64')
const previews=await Promise.all([1,2,3,4,5].map(i=>readFile('public/preset-previews/i2i/female/i2i-transform-0'+i+'.webp')))
items.forEach((item,i)=>{
  item.url=item.viewerSrc=item.thumbnailUrl='/api/media/'+i+'.webp'
  item.height=[1200,960,1100,980][i%4]
})
const offers=['Кино','Движение'].map((name,i)=>({name,kind:'video',model:'fixture/'+i,limit:800,quote:'a'.repeat(64),metered:true,frameAllowed:true,uploads:[],promptRequired:true,tokens:5+i,defaults:{duration:6,resolution:'720p',aspect_ratio:'16:9'}}))
const music={...offers[0],model:'fixture/music',kind:'music',name:'Музыка'}
const modes={text_to_video:[],image_to_video:[],first_last_frame:[],reference_to_video:[]}
try{
for(const width of [1440,390]){
 const mobile=width===390, prefix=mobile?'/phone':''
 const page=await browser.newPage({viewport:{width,height:mobile?844:920},isMobile:mobile,hasTouch:mobile})
 page.setDefaultTimeout(10500)
 const errors=[]
 page.on('pageerror',err=>errors.push(err.message))
 let actor='A',posts=0,available=offers,native=[],delayProfile=false,deleted=false
 const nativeModel={id:'video/local',name:'Камера',supportedDurations:[4,6],supportedAspectRatios:['16:9','9:16'],
   supportedFrameImages:[],supportedResolutions:['720p'],generateAudio:true,publicPricing:{fromTokens:3,examples:[]}}
 await page.route('**/*',async r=>{
  const req=r.request(),url=new URL(req.url()),p=url.pathname
  if(url.origin!==base)return r.abort()
  const send=json=>r.fulfill({json})
  const file=p==='/gallery'?'index.html':p.split('/').pop()
  if((p==='/gallery'||p.startsWith('/static/gallery/'))&&['index.html','gallery.css','gallery.js'].includes(file))
   return r.fulfill({path:'../backend/static/gallery/'+file})
  if(!p.startsWith('/api/'))return r.continue()
  if(p.endsWith('bootstrap-v2'))return send({installation_id:'qa',anonymous_id:'qa'})
  if(delayProfile&&p.endsWith('me-v2'))await new Promise(resolve=>setTimeout(resolve,2850))
  if(deleted&&p==='/api/media/0.webp')return r.fulfill({status:404})
  if(p.endsWith('me-v2')||p.endsWith('refresh-v2'))return send({internal_user_id:actor,account:{role:'user',plan:'plus',token_balance:100},profile:{display_name:'QA'}})
  if(p.endsWith('/platform'))return send(platform)
  if(p.endsWith('/video/config'))return send({modes:{...modes,text_to_video:native,image_to_video:native},plan:'plus',availability:{},videoSlots:9,economy:{tokenRub:2}})
  if(p.endsWith('/studio/offers'))return send({items:[...available,music]})
  if(p.startsWith('/api/media/'))return r.fulfill({body:previews[Number.parseInt(p.split('/').pop())%5]||png,contentType:'image/webp'})
  if(p.endsWith('/gallery/items')){
    const filter=url.searchParams.get('filter')
    const visible=actor!=='A'||filter==='video'||filter==='favorite'?[]:items
    return send({items:visible,hasMore:false,limits:{originals:{used:18,limit:50},videos:{used:0,limit:3},feed:{used:0,limit:50},favorites:{used:0,limit:16}}})
  }
  if(p.endsWith('/generate')&&req.method()==='POST'&&req.headers()['x-izo-image-quote-only']!=='1')posts++
  return send({ok:true,items:[]})
 })
 const go=async path=>page.goto(base+path,{waitUntil:'networkidle'})
 const capture=async name=>{
   if(destination)await page.screenshot({path:destination+'/'+(before?'before-':'flow-')+name+'-'+width+'.png'})
 }
 try{
  await go(prefix+'/video')
  const panel=page.locator('.pzs-workspace').filter({visible:true}).first()
  await panel.locator('textarea').waitFor()
  await capture('video')
  if(before){
    await go(prefix+(mobile?'/image':'/'));await capture('image')
    await go('/gallery');await capture('gallery')
    continue
  }
  const prompt=page.locator('#sv-prompt')
  const select=page.locator('#sv-model')
  const tab=async label=>page.locator(mobile?'.phone-bottom-nav button':'.mode-tabs button').filter({hasText:label}).first().click()
  const checkWidth=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'horizontal overflow')
  await checkWidth()
  await select.selectOption('fixture/1')
  await prompt.fill('Туман над рекой, медленный наезд')
  await tab('Звук')
  await page.waitForURL('**/audio')
  await tab('Видео')
  await prompt.waitFor()
  assert.equal(await prompt.inputValue(),'Туман над рекой, медленный наезд')
  assert.equal(await select.inputValue(),'fixture/1')
  await page.getByText('Изображение → видео',{exact:true}).filter({visible:true}).first().click()
  await page.getByText('Движение в кадре',{exact:true}).waitFor()
  assert.equal(await prompt.inputValue(),'')
  const input=mobile?page.locator('.phone-video-sources input[type=file]').first():await Promise.all([
    page.waitForEvent('filechooser'),page.getByTitle('Загрузить с устройства').first().click()
  ]).then(([dialog])=>dialog.element())
  await input.setInputFiles({name:'image.png',mimeType:'image/png',buffer:png})
  await prompt.fill('Повернуть голову')
  const frames=page.locator('.phone-video-source img, .video-source img')
  await frames.first().waitFor()
  await page.reload({waitUntil:'networkidle'})
  await frames.first().waitFor()
  assert.equal(await prompt.inputValue(),'Повернуть голову')
  await checkWidth()
  if(!mobile)await page.getByTitle('Выбрать из галереи').first().click()
  await page.locator(mobile?'.phone-video-gallery-frames button':'.video-gallery-grid button').first().click()
  await page.waitForFunction(()=>document.querySelector('.phone-video-source img, .video-source img')?.src.includes('/api/media/0.webp'))
  await page.evaluate(()=>document.querySelector('.phone-content')?.scrollTo(0,0))
  await capture('frame')
  await tab(mobile?'Фото':'Изображение')
  const modes=page.locator(mobile?'.phone-image-tabs':'.image-mode-tabs').filter({visible:true}).first()
  await modes.waitFor()
  await page.waitForLoadState('networkidle')
  await capture('image')
  await checkWidth()
  await modes.getByText(mobile?'Изменить':'По фото',{exact:true}).click()
  const source=page.locator('.phone-image-preview img[src^="data:"]')
  if(mobile){
    await page.locator('.phone-image input[type=file]').first().setInputFiles({name:'portrait.png',mimeType:'image/png',buffer:png})
    await source.first().waitFor()
  }
  await page.getByText('Галерея',{exact:true}).filter({visible:true}).first().click()
  await page.waitForURL('**/gallery')
  const cards=page.locator('#galleryGrid .card')
  await cards.nth(1).waitFor()
  await page.waitForLoadState('networkidle')
  await checkWidth()
  await capture('gallery')
  await page.locator('#helpBtn').click()
  const shortcuts=page.locator('#helpModal .imageShortcuts a')
  await shortcuts.first().waitFor()
  assert.deepEqual(await shortcuts.evaluateAll(links=>links.map(a=>a.getAttribute('href'))),
    ['/#text-to-image','/#image-to-image','/#editor','/paint'])
  await page.locator('#helpModal [data-close-small]').click()
  assert.ok(await cards.evaluateAll(els=>els.every(el=>{
    const a=el.getBoundingClientRect()
    return [...el.querySelectorAll('img,video,.cardBottom')].every(child=>child.getBoundingClientRect().bottom<=a.bottom+1)
  })), 'cards must contain media and controls')
  const quick=page.locator('[data-quick-filter=image]')
  const query=page.locator('#searchInput')
  await page.locator('[data-quick-filter=video]').click()
  await page.locator('#galleryGrid [data-action=reset-gallery-filters]').waitFor()
  await quick.click()
  await cards.nth(1).waitFor()
  const response=page.waitForResponse(r=>r.url().includes('gallery/items?')&&new URL(r.url()).searchParams.get('q')==='Сад')
  await query.fill('Сад')
  await response
  await page.locator('#viewBtn').click()
  await page.locator('#galleryGrid.list .card').first().waitFor()
  await capture('list')
  await page.evaluate(()=>window.scrollTo(0,510))
  delayProfile=true
  await page.reload({waitUntil:'domcontentloaded'})
  await page.waitForFunction(()=>window.scrollY>470)
  delayProfile=false
  assert.equal(await query.inputValue(),'Сад')
  assert.equal(await quick.getAttribute('aria-pressed'),'true')
  await page.locator('#galleryGrid.list .card').first().waitFor()
  await page.locator('[data-studio=image]').click()
  await modes.locator('.active').filter({hasText:mobile?'Изменить':'По фото'}).waitFor()
  if(mobile)await source.first().waitFor()
  await tab('Видео')
  await frames.first().waitFor()
  assert.equal(await prompt.inputValue(),'Повернуть голову')
  assert.ok((await frames.first().getAttribute('src')).endsWith('/api/media/0.webp'))
  actor='B'
  await page.reload({waitUntil:'networkidle'})
  await prompt.waitFor()
  assert.equal(await frames.count(),0)
  const snapshots=await page.evaluate(()=>Object.keys(sessionStorage).filter(k=>k.startsWith('izo.flow.')||k.startsWith('izo.gallery.view.')).map(k=>sessionStorage.getItem(k)).join(' '))
  assert.doesNotMatch(snapshots,/Повернуть голову|Туман над рекой|Сад|\/api\/media\/0\.webp|data:image/)
  assert.equal(await page.locator('img[src*="/api/media/0.webp"]').count(),0)
  assert.equal(await prompt.inputValue(),'')
  assert.equal(await select.inputValue(),'fixture/0')
  await go('/gallery')
  assert.equal(await query.inputValue(),'')
  assert.equal(await page.locator('#galleryGrid.list').count(),0)
  assert.equal(await page.evaluate(()=>scrollY),0)
  available=[]
  await go(prefix+'/video')
  if(mobile){
    const empty=page.locator('.phone-video-model select')
    assert.ok(await empty.isDisabled())
    assert.equal(await empty.locator('option').innerText(),'Нет доступных моделей')
  }else await page.getByText('Для этого режима пока нет доступных моделей.',{exact:true}).first().waitFor()
  assert.equal(await page.locator('.sv-panel .pzs-submit').count(),0)
  available=offers.slice(0,1)
  await page.reload({waitUntil:'networkidle'})
  assert.ok(await select.isDisabled())
  assert.equal(await select.inputValue(),'fixture/0')
  native=[nativeModel]
  await page.reload({waitUntil:'networkidle'})
  const manual=page.locator(mobile?'.phone-video-prompt textarea':'.video-prompt textarea')
  await manual.first().waitFor()
  await page.getByText('Готовые настройки',{exact:true}).click()
  await prompt.fill('Крупный план')
  assert.equal(await manual.count(),0)
  await page.reload({waitUntil:'networkidle'})
  assert.equal(await prompt.inputValue(),'Крупный план')
  await page.getByText('Ручные настройки',{exact:true}).click()
  await manual.first().waitFor()
  assert.equal(await prompt.count(),0)
  await checkWidth()
  actor='A'
  await go('/gallery')
  assert.equal(await query.inputValue(),'')
  await page.locator('[data-studio=video]').click()
  await page.getByText('Готовые настройки',{exact:true}).click()
  await page.getByText('Движение в кадре',{exact:true}).waitFor()
  assert.equal(await frames.count(),0)
  assert.equal(await prompt.inputValue(),'')
  if(!mobile)await page.getByTitle('Выбрать из галереи').first().click()
  await page.locator(mobile?'.phone-video-gallery-frames button':'.video-gallery-grid button').first().click()
  await page.waitForFunction(()=>document.querySelector('.phone-video-source img, .video-source img')?.src.includes('/api/media/0.webp'))
  await prompt.fill('Движение вдоль реки')
  available=[offers[0],{...offers[1],limit:1,promptRequired:false,uploads:['videos']}]
  await page.reload({waitUntil:'networkidle'})
  await select.selectOption('fixture/1')
  const file=page.locator('.sv-panel input[type=file]')
  const submit=page.locator('.sv-panel .pzs-submit')
  await file.setInputFiles({name:'motion.mp4',mimeType:'video/mp4',buffer:Buffer.from('fixture')})
  await page.waitForFunction(()=>document.querySelector('.sv-panel .pzs-submit')?.disabled===false)
  await page.getByText('Ручные настройки',{exact:true}).click()
  await page.getByText('Готовые настройки',{exact:true}).click()
  assert.equal(await file.inputValue(),'')
  assert.ok(await submit.isDisabled())
  await select.selectOption('fixture/0')
  deleted=true
  await page.reload({waitUntil:'networkidle'})
  assert.equal(await frames.count(),0)
  assert.ok(await submit.isDisabled())
  await page.getByText('Сначала добавьте исходный кадр.',{exact:true}).waitFor()
  assert.equal(await prompt.inputValue(),'Движение вдоль реки')
  const mediaKey = 'izo.flow.v1.'+(mobile?'phone-video':'video')
  const secondFile=mobile?page.locator('.phone-video-sources input[type=file]').first():await Promise.all([
    page.waitForEvent('filechooser'),page.getByTitle('Загрузить с устройства').first().click()
  ]).then(([dialog])=>dialog.element())
  await secondFile.setInputFiles({name:'second.png',mimeType:'image/png',buffer:png})
  await frames.first().waitFor()
  await page.waitForFunction(key=>JSON.parse(sessionStorage.getItem(key+'.media.A'))?.draft.firstFrame?.startsWith('data:'),mediaKey)
  await page.evaluate(key=>{
    const save=Storage.prototype.setItem
    Storage.prototype.setItem=function(name,value){
      if(name===key+'.A'&&sessionStorage.getItem(key+'.media.A'))throw new DOMException('Full','QuotaExceededError')
      return save.call(this,name,value)
    }
  },mediaKey)
  await page.getByText('Ручные настройки',{exact:true}).click()
  await page.waitForFunction(key=>!sessionStorage.getItem(key+'.media.A')&&JSON.parse(sessionStorage.getItem(key+'.A'))?.draft.studio===false,mediaKey)
  assert.deepEqual(errors,[])
  assert.equal(posts,0)
  console.log(width,'tabs, prompt, frame, mode, gallery view, scroll, account isolation OK')
 }catch(e){console.error(errors,(await page.locator('body').innerText()).slice(0,600));await capture('error');throw e}
 finally{await page.close()}
}
}finally{await browser.close();await new Promise(r=>server.httpServer.close(r))}
