// Invoked by backend/test_polza_profiles.py. The app talks to real policy,
// offers, generation, history and file routes, backed by an isolated test DB.
import {chromium} from 'playwright'
import {preview} from 'vite'
import assert from 'node:assert/strict'
const port=Number(process.argv[2]),width=Number(process.argv[3])
assert.ok(port>0&&port<=65535&&[390,1440].includes(width))
const mobile=width===390
const server=await preview({preview:{host:'127.0.0.1',port:0,open:false}})
const base='http://127.0.0.1:'+server.httpServer.address().port
const platform={ok:true,contracts:{capabilities:'v1',jobs:'v1',media:'v1',billing:'v1'},apiVersion:'v1',defaultRoute:'/phone/video',shell:{nativeReact:true},workspaces:['chat','image','3d','audio','video'].map(id=>({id,label:id,shortLabel:id,route:'/phone/'+id,enabled:true,stage:'ready',navigation:'primary',operations:[]}))}
let puts=0,commands=0,conflicts=0
const errors=[]
async function open(browser,actor){
  const page=await browser.newPage({viewport:{width,height:920},isMobile:mobile})
  page.setDefaultTimeout(9500)
  page.on('pageerror',err=>errors.push(err.message))
  await page.route('**/*',async route=>{
    const req=route.request(),url=new URL(req.url()),path=url.pathname
    if(url.origin!==base)return route.abort()
    if(!path.startsWith('/api/'))return route.continue()
    const send=json=>route.fulfill({json})
    if(path==='/api/auth/bootstrap-v2')return send({installation_id:'qa',anonymous_id:'qa'})
    if(path==='/api/me-v2'||path==='/api/auth/session/refresh-v2')return send({
      internal_user_id:actor==='mini'?'B':'A',account:{role:actor==='admin'?'admin':'user',plan:actor==='mini'?'mini':'plus',token_balance:100},profile:{display_name:'QA'}})
    if(path==='/api/phone/v1/platform')return send(platform)
    if(path==='/api/video/config')return send({modes:{text_to_video:[],image_to_video:[],first_last_frame:[],reference_to_video:[]},plan:actor,availability:{},videoSlots:9,economy:{tokenRub:2}})
    if(path.endsWith('/polza/retail'))return send({ok:true,retail:{revision:'test',rows:{}},routedModels:[]})
    if(path.endsWith('/polza/settings'))return send({configured:true,targetMarginBps:4000,pricing:{revision:1,rows:[]}})
    if(path.startsWith('/api/polza/studio/')||path.endsWith('/studio-policy')||path.endsWith('/polza/catalog')||path.endsWith('/polza/catalog-access')){
      if(req.method()==='PUT')puts++
      if(path.endsWith('/generate'))commands++
      const put=req.method()==='PUT'&&path.endsWith('/studio-policy')?req.postDataJSON():null
      const outdated=put?.model==='fixture/azure'&&put.plans.includes('pro')
      const response=await route.fetch({url:'http://127.0.0.1:'+port+path+url.search,headers:{...req.headers(),'x-test-actor':actor},
        ...(outdated?{postData:{...put,revision:'outdated'}}:{})})
      if(outdated&&response.status()===409){conflicts++;return route.fulfill({response})}
      if(!response.ok())errors.push([path,response.status()])
      return route.fulfill({response})
    }
    return send({ok:true,items:[]})
  })
  return page
}
async function evidence(page,label){
  if(process.env.POLZA_TEST_EVIDENCE)await page.screenshot({path:process.env.POLZA_TEST_EVIDENCE+'/'+label+'-'+width+'.png'})
}
try{
  const browser=await chromium.launch()
  try{
    const admin=await open(browser,'admin')
    await admin.goto(base+'/admin/models/polza?polzaType=video',{waitUntil:'networkidle'})
    const rows=admin.locator('.polza-text-table tbody tr:not(.polza-group-row)')
    const bulk=admin.locator('.pz-batch')
    await bulk.getByLabel('Состояние').selectOption('priced')
    await admin.getByLabel('В группу · Coral').waitFor()
    assert.equal(await rows.count(),3)
    await bulk.getByLabel('Сортировка').selectOption('sale')
    await rows.first().getByText('Coral',{exact:true}).waitFor()
    await bulk.getByLabel('Сортировка').selectOption('per')
    await rows.first().getByText('Azure',{exact:true}).waitFor()
    const search=admin.getByLabel('Поиск по каталогу')
    await admin.getByLabel('В группу · Coral').check()
    await search.fill('fixture/a')
    assert.equal(await rows.count(),2)
    await bulk.getByLabel(/Все видимые/).check()
    await bulk.getByText(/вне фильтра 1/).waitFor()
    await bulk.getByLabel('Для выбранных · plus').check()
    await bulk.getByLabel('Для выбранных · free').check()
    await bulk.getByText('Проверить изменения (2)').click()
    assert.equal(puts,0)
    await evidence(admin,'review')
    await bulk.getByText('Применить к 2').click()
    await bulk.getByText(/Сохранено 2 из 2/).waitFor()
    assert.equal(puts,2)
    await search.fill('')
    assert.ok(await admin.getByLabel('В группу · Coral').isChecked())
    await admin.reload({waitUntil:'networkidle'})
    await admin.getByLabel('В группу · Coral').waitFor()
    await bulk.getByLabel('Состояние').selectOption('on')
    assert.equal(await rows.count(),2)
    assert.equal(await rows.locator('.api-enabled input:checked').count(),2)
    assert.equal(await rows.locator('.tier-checks input:checked').count(),4)
    assert.ok(await admin.getByLabel('Тариф free: Azure').isChecked())
    assert.ok(await admin.getByLabel('Тариф plus: Azure').isChecked())
    assert.ok(await admin.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1))
    await rows.first().scrollIntoViewIfNeeded()
    await evidence(admin,'applied')
    // Another administrator changed one revision. Keep only the failed row selected.
    await bulk.getByLabel(/Все видимые/).check()
    await bulk.getByLabel('Для выбранных · pro',{exact:true}).check()
    await bulk.getByText('Проверить изменения (2)').click()
    await bulk.getByText('Применить к 2').click()
    await bulk.getByText(/Сохранено 1 из 2.*ошибок 1/).waitFor()
    await bulk.getByText(/Azure .*Данные изменились/).waitFor()
    assert.equal(conflicts,1)
    assert.ok(await admin.getByLabel('В группу · Azure').isChecked())
    assert.ok(!(await admin.getByLabel('В группу · Amber').isChecked()))
    await evidence(admin,'conflict')
    await bulk.getByText('Снять выбор').click()
    assert.ok(await admin.getByLabel('Тариф pro: Amber').isChecked())
    assert.ok(!(await admin.getByLabel('Тариф pro: Azure').isChecked()))
    await admin.getByLabel('В группу · Amber').check()
    await bulk.getByLabel('Действие').selectOption('remove')
    await bulk.getByText('Проверить изменения (1)').click()
    await bulk.getByText('Применить к 1').click()
    await admin.waitForFunction(()=>document.querySelector('[aria-label="Тариф pro: Amber"]')?.checked===false)
    await admin.reload({waitUntil:'networkidle'})
    await admin.getByLabel('В группу · Amber').waitFor()
    assert.ok(!(await admin.getByLabel('Тариф pro: Amber').isChecked()))
    assert.ok(await admin.getByLabel('Тариф plus: Amber').isChecked())
    assert.equal(puts,5)
    // Simulate a newly arrived retail snapshot that changes the second rule.
    const chatRows=['first','second'].map((name,i)=>({name,upstreamId:'chat/'+name,id:'polza:chat/'+name,
      modelType:'chat',group:'text',currency:'RUB',inputPerMillionRub:String(i+1),outputPerMillionRub:'3',
      pricingVerified:true,pricingConditional:false,quotedUnits:null}))
    const retail={revision:'r1',rows:{}}
    const writes=[]
    await admin.route('**/api/admin/polza/catalog',route=>route.fulfill({json:{catalog:{revision:2,
      rows:chatRows,lastError:null,fetchedAt:new Date().toISOString()}}}))
    await admin.route('**/api/admin/polza/retail',route=>{
      if(route.request().method()==='PUT'){
        const {modelId,entry}=route.request().postDataJSON()
        assert.equal(route.request().headers()['x-izo-polza-pricing'],'2:4000')
        writes.push(modelId)
        const extra={creditRub:'2',maxInputTokens:1000,maxOutputTokens:512,maxReserveMilli:5000}
        retail.rows[modelId]={...extra,...entry}
        retail.rows[chatRows[1].id]={...extra,enabled:true,plans:['business'],retailInRub:'8',retailOutRub:'10'}
        retail.revision='r2'
      }
      return route.fulfill({json:{ok:true,retail,routedModels:chatRows.map(row=>row.id)}})
    })
    await admin.goto(base+'/admin/models/polza?polzaType=text',{waitUntil:'networkidle'})
    await bulk.getByLabel('Сортировка').selectOption('cost')
    await bulk.getByLabel(/Все видимые/).check()
    await bulk.getByLabel('Для выбранных · mini').check()
    await bulk.getByText('Проверить изменения (2)').click()
    await bulk.getByText('Применить к 2').click()
    await bulk.getByText(/Сохранено 1 из 2.*ошибок 1/).waitFor()
    await bulk.getByText(/second .*Условия изменились/).waitFor()
    assert.deepEqual(writes,[chatRows[0].id])
    assert.equal(retail.rows[chatRows[0].id].retailInRub,'1.67')
    assert.equal(retail.rows[chatRows[0].id].retailOutRub,'5.00')
    await admin.close()
    const path=base+(mobile?'/phone/video':'/video')
    const user=await open(browser,'plus')
    const studio=user.locator('.pzs-workspace').filter({visible:true}).first()
    let resume
    const hold=new Promise(resolve=>{resume=resolve})
    await user.route('**/api/polza/studio/history',async route=>{await hold;return route.fallback()},{times:1})
    await user.goto(path,{waitUntil:'domcontentloaded'})
    await studio.locator('.sq-pro').click()
    await studio.getByLabel('Модель').selectOption('fixture/azure')
    assert.equal(await studio.locator('option').count(),2)
    assert.equal(await user.getByText('Нет модели',{exact:true}).filter({visible:true}).count(),0)
    await studio.locator('textarea').fill('sea')
    assert.ok(await studio.locator('.pzs-submit').isDisabled())
    assert.equal(commands,0)
    resume()
    await studio.locator('.pzs-submit').click()
    await user.locator('.sv-history button:enabled').waitFor()
    await evidence(user,'text')
    await user.getByText('Изображение → видео',{exact:true}).filter({visible:true}).first().click()
    const input=mobile?user.locator('.phone-video-sources input[type=file]').first():await Promise.all([
      user.waitForEvent('filechooser'),user.getByTitle('Загрузить с устройства').first().click()
    ]).then(([dialog])=>dialog.element())
    await input.setInputFiles({name:'image.png',mimeType:'image/png',buffer:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=','base64')})
    await studio.locator('.sq-pro').click()
    await studio.getByLabel('Модель').selectOption('fixture/amber')
    await studio.locator('textarea').fill('walk')
    await evidence(user,'frame')
    await studio.locator('.pzs-submit').click()
    await user.locator('.sv-history button:enabled').nth(1).waitFor()
    await user.waitForLoadState('networkidle')
    const historyRead=user.waitForResponse(r=>r.url().endsWith('/studio/history')).then(r=>r.json())
    await user.reload()
    const {items:history}=await historyRead
    await user.locator('.sv-history button:enabled').nth(1).waitFor()
    assert.equal(await user.locator('.sv-history').getByText(/Списано 2/).count(),2)
    const player=user.locator(mobile?'.phone-video-preview video':'.video-stage video')
    const download=user.locator(mobile?'.phone-video-preview a[download]':'.video-stage-actions a[download]').first()
    await download.waitFor({state:'visible'})
    assert.equal(await download.getAttribute('href'),await player.getAttribute('src'))
    await download.click({trial:true})
    await player.evaluate(async video=>{video.muted=true;await video.play()})
    await user.waitForFunction(()=>document.querySelector('.video-stage video,.phone-video-preview video')?.currentTime>0)
    await player.evaluate(video=>video.pause())
    assert.equal(await user.locator('.sv-history video').count(),0)
    await user.locator('.sv-history button').nth(1).click()
    await user.waitForFunction(file=>document.querySelector('.video-stage video,.phone-video-preview video')?.src.endsWith(file),history[1].files[0])
    await player.evaluate(async video=>{video.muted=true;await video.play()})
    await user.waitForFunction(()=>document.querySelector('.video-stage video,.phone-video-preview video')?.currentTime>0)
    await user.locator('.sv-history button:enabled').first().scrollIntoViewIfNeeded()
    await evidence(user,'user')
    // Restore a running job with an older clip. Simulate only its timing and
    // reuse the owner-checked files from the two completed requests above.
    const [latest,older]=history
    await user.route('**/api/polza/studio/history',route=>route.fulfill({json:{
      items:[{...latest,files:[],status:'processing',settled:false},older]}}))
    await user.route('**/api/polza/studio/poll/*',route=>route.fulfill({json:latest}))
    for(const chooseOlder of [false,true]){
      await user.reload()
      await user.locator('.sv-history button:enabled').first().waitFor()
      assert.ok((await player.getAttribute('src')).endsWith(older.files[0]))
      if(chooseOlder)await user.getByTitle('Открыть в плеере').click()
      await user.locator('.sv-history button:enabled').nth(1).waitFor()
      const expected=chooseOlder?older:latest
      await user.waitForFunction(file=>document.querySelector('.video-stage video,.phone-video-preview video')?.src.endsWith(file),expected.files[0])
    }
    await user.close()
    const excluded=await open(browser,'mini')
    const returned=excluded.waitForResponse(r=>r.url().endsWith('/studio/offers'))
    await excluded.goto(path,{waitUntil:'networkidle'})
    assert.deepEqual((await (await returned).json()).items,[])
    assert.equal(await excluded.locator('.pzs-submit, .sv-history button').count(),0)
    await excluded.close()
    assert.equal(commands,2)
    assert.deepEqual(errors,[])
    console.log(width,'verified real policy, tariff, text, frame, settlement, reload, MP4, Mini exclusion')
  }catch(e){console.error(errors);for(const p of browser.contexts().flatMap(c=>c.pages()))console.error((await p.locator('body').innerText()).slice(-900));throw e}
  finally{await browser.close()}
}finally{await server.close()}
