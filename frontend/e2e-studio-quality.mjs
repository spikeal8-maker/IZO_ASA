// End-to-end selection, quote and request binding on the same preview as the outage suite.
import assert from 'node:assert/strict'
import { checkPublic, platform } from './e2e-studio-availability.mjs'

const seed = 'polza:bytedance/seedream-4'
const quote = 'b'.repeat(64)
const local = {id:'server:local_flux_klein',name:'Flux2',label:'Flux2',provider:'comfyui',modelProfile:'local_flux_klein',tokenHint:1}
const native = {id:'camera',name:'Камера',supportedDurations:[4],supportedAspectRatios:['16:9'],
  supportedFrameImages:[],supportedResolutions:['720p'],generateAudio:true,publicPricing:{fromTokens:2}}
const chat = {id:'local:qa',name:'Собеседник',tokenCost:0,tokenKind:'free',contextChars:5000,provider:'local'}
const offer = (kind,i)=>({kind,name:'Polza AI · Мастер '+i,model:'fixture/'+kind+i,quote:String(i).repeat(64),
  limit:800,metered:true,promptRequired:true,uploads:[],tokens:i*10})
const items = [
  null, {kind:'image',model:'invalid',tokens:'bad'},
  ...['video','image','music','3d','chat'].flatMap(kind=>[offer(kind,2),offer(kind,1),offer(kind,3)]),
  {...offer('video',4),uploads:['images']},
  {...offer('3d',4),uploads:['front_image_url']},
  {...offer('tts',4),name:'Голос'},
  ...[4,5,6,7].map(i=>offer('image',i)),
]
export async function verifyQuality(browser, origin){
  for(const mobile of [false,true]){
    const page=await browser.newPage({viewport:mobile?{width:390,height:844}:{width:1440,height:920},isMobile:mobile,hasTouch:mobile})
    page.setDefaultTimeout(12000)
    const posts=[],errors=[],reads=[]
    let holdSubmit, lostCommand
    let dropResponse=false
    const render=()=>page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done()))))
    let historyOutage=false
    page.on('pageerror',err=>errors.push(err.message))
    await page.route('**/*',async r=>{
      const req=r.request(),url=new URL(req.url()),p=url.pathname
      if(url.origin!==origin)return r.abort()
      if(!p.startsWith('/api/'))return r.continue()
      const send=json=>r.fulfill({json})
      if(p.endsWith('bootstrap-v2'))return send({installation_id:'qa',anonymous_id:'qa'})
      if(p.endsWith('me-v2')||p.endsWith('refresh-v2'))return send({internal_user_id:'test',account:{role:'user',plan:'plus',token_balance:100},profile:{display_name:'QA'}})
      if(p.endsWith('/platform'))return send(platform)
      if(p.endsWith('/model-access'))return send({plan:'plus',modes:{text_to_image:{models:[local],publishedModels:[local],presets:{fast:local.id}}}})
      if(p.endsWith('/video/config'))return send({modes:{text_to_video:[null,native],image_to_video:[],first_last_frame:[],reference_to_video:[]},plan:'plus',availability:{},videoSlots:9,economy:{tokenRub:2}})
      if(p.endsWith('/video/estimate'))return send({chargedTokens:2})
      if(p.endsWith('/chat/models'))return send({models:[chat,{...chat,id:'locked',available:false,name:'Нельзя'}],defaultModel:chat.id})
      if(p.endsWith('/chat/threads'))return send({threads:[]})
      if(p.endsWith('/studio/offers')||p.endsWith('/studio/history')){
        reads.push([p,url.searchParams.get('workspace'),req.headers()['x-izo-pending']])
      }
      if(p.endsWith('/studio/offers'))return send({items})
      if(p.endsWith('/studio/history')&&lostCommand&&req.headers()['x-izo-pending']===lostCommand){
        return send({accepted:true,items:[{kind:'chat',model:'fixture/chat2',id:'recovered',status:'completed',
          prompt:'Тест выбора',answer:'Ответ из истории',files:[]}]})
      }
      if(p.endsWith('/studio/history'))return historyOutage
        ? r.fulfill({status:503,json:{detail:'synthetic history outage'}}) : send({items:[]})
      if(p.endsWith('/generate')&&req.method()==='POST'){
        const data=req.postDataJSON()
        if(req.headers()['x-izo-image-quote-only']==='1'){
          return data.modelProfile===seed ? send({model:seed,unit:'image',quote,priceRub:'2.00',tokens:5}) : send({})
        }
        posts.push({data,headers:req.headers(),p})
        if(holdSubmit)await holdSubmit.promise
        if(dropResponse){
          dropResponse=false
          lostCommand=req.headers()['idempotency-key']
          return r.abort()
        }
        return r.fulfill({status:402,json:{detail:'Not enough tokens.'}})
      }
      return send({ok:true,items:[]})
    })
    const picker=page.locator('.studio-quality')
    const pro=picker.locator('.sq-pro')
    const current=picker.locator('.sq-current')
    const list=picker.locator('select')
    const level=label=>picker.locator('.sq-levels button').filter({hasText:label})
    const noChooserPrice=async()=>{
      const labels=await picker.evaluate(el=>Array.from(el.querySelectorAll('.sq-levels button, .sq-list select option, .sq-current')).flatMap(row=>[row.textContent,row.getAttribute('title')||'']).join(' '))
      assert.doesNotMatch(labels,/\d+[\d.,]*\s*(?:ток|₽)|По расходу|Бесплатно|Цена уточняется/i)
      const runLabels = await page.locator('.pzs-submit, .cr-run small').allTextContents()
      assert.doesNotMatch(runLabels.join(' '), /\d+[\d.,]*\s*(?:ток|₽)/i)
    }
    const open=async path=>{
      await page.goto(origin+(mobile?'/phone'+path:path==='/image'?'/':path),{waitUntil:'networkidle'})
      await pro.waitFor()
      assert.equal(await picker.count(),1,path)
      assert.equal(await picker.locator('.sq-levels b').allTextContents().then(labels=>labels.join('/')),'Быстро/Стандарт/Максимум')
      assert.equal(await list.isVisible(),false)
      await noChooserPrice()
      await checkPublic(page)
    }
    const inspect=async count=>{
      await pro.click()
      await list.waitFor()
      assert.equal(await list.locator('option:not(:disabled)').count(),count)
      assert.doesNotMatch(await list.textContent(),/Нельзя|invalid|Polza/i)
      await noChooserPrice()
      assert.ok(await picker.evaluate(el=>el.getBoundingClientRect().right<=innerWidth+1))
      await checkPublic(page)
    }
    const submit=async(kind,i)=>{
      const before=posts.length
      const start=reads.length
      const expected=kind==='chat'?'tools':kind
      assert.equal(reads.findLast(([path])=>path.endsWith('/history'))?.[1],expected)
      holdSubmit=Promise.withResolvers()
      const button=page.locator('.pzs-submit:visible').first()
      try{
        await button.click()
        await button.filter({hasText:'Отправляем'}).waitFor()
        await render()
        if(kind==='video'){
          await page.evaluate(()=>sessionStorage.setItem('izo.studio.pending.test.video','newer-command'))
        }
        assert.deepEqual(reads.slice(start),[],kind+' must not race a pending POST')
      }finally{
        holdSubmit.resolve()
        holdSubmit=undefined
      }
      await page.getByText(/Недостаточно токенов на основном балансе/).first().waitFor()
      await render()
      if(kind==='video'){
        assert.equal(await page.evaluate(()=>sessionStorage.getItem('izo.studio.pending.test.video')),'newer-command')
      }
      assert.deepEqual(reads.slice(start),[],kind+' must not reload on a definite rejection')
      assert.equal(posts.length,before+1)
      const {p,data,headers}=posts.at(-1)
      assert.ok(headers['idempotency-key'])
      assert.equal(headers['x-izo-studio-owner'],'test')
      assert.equal(p,'/api/polza/studio/generate')
      assert.equal(data.model,offer(kind,i).model)
      assert.equal(data.quote,offer(kind,i).quote)
      assert.equal(data.prompt,'Тест выбора')
    }
    try{
      await open('/video')
      const nativePrompt=page.locator(mobile?'.phone-video-prompt textarea':'.video-prompt textarea').first()
      await nativePrompt.fill('Тест выбора')
      await level('Максимум').click()
      assert.equal(await page.locator('#sv-prompt').inputValue(),'Тест выбора')
      assert.match(await current.innerText(),/Мастер 3/)
      await inspect(4)
      await list.selectOption('native:camera')
      assert.equal(await nativePrompt.inputValue(),'Тест выбора')
      await list.selectOption('fixture/video2')
      assert.equal(posts.length,0)
      await submit('video',2)
      await open('/image')
      await inspect(9)
      const search=picker.getByRole('searchbox')
      await search.fill('seed')
      assert.equal(await list.locator('option:not(:disabled)').count(),1)
      await list.selectOption(seed)
      assert.match(await current.innerText(),/Seedream 4/)
      await noChooserPrice()
      await page.locator(mobile?'.phone-image-prompt textarea':'.prompt-section textarea').first().fill('Тест выбора')
      assert.equal(posts.length,1)
      await page.locator('.sq-action .pzs-submit').click()
      await page.getByText(/Недостаточно токенов на основном балансе/).first().waitFor()
      assert.equal(posts.at(-1).data.modelProfile,seed)
      assert.equal(posts.at(-1).headers['x-izo-image-quote'],quote)
      assert.equal(posts.at(-1).data.prompt,'Тест выбора')
      await list.selectOption('studio:fixture/image3')
      await submit('image',3)
      await list.selectOption(local.id)
      assert.equal(await page.locator('.sq-action .pzs-submit').count(),0)
      const imagePrompt=page.locator(mobile?'.phone-image-prompt textarea':'.prompt-section textarea').first()
      const beforeRecovery=posts.length
      historyOutage=true
      await picker.getByRole('button',{name:'Обновить модели'}).click()
      const scoped=page.getByText('История разовых запросов недоступна. Локальная генерация от неё не зависит.',{exact:true})
      await scoped.waitFor()
      assert.equal(await imagePrompt.inputValue(),'Тест выбора')
      assert.ok(await imagePrompt.isEditable())
      await page.getByRole('button',{name:'Повторить загрузку истории'}).click()
      await scoped.waitFor()
      await checkPublic(page)
      await list.selectOption('studio:fixture/image3')
      const blocked=page.locator('.sq-action .pzs-submit')
      assert.ok(await blocked.isDisabled())
      historyOutage=false
      await picker.getByRole('button',{name:'Обновить модели'}).click()
      await page.locator('.sq-action .pzs-submit:enabled').waitFor()
      assert.equal(posts.length,beforeRecovery)
      await list.selectOption(local.id)
      assert.equal(await imagePrompt.inputValue(),'Тест выбора')
      for(const [path,kind] of [['/audio','music'],['/3d','3d']]){
        await open(path)
        await level('Быстро').click()
        assert.match(await current.innerText(),/Мастер 1/)
        await level('Стандарт').click()
        assert.match(await current.innerText(),/Мастер 2/)
        await level('Максимум').click()
        assert.match(await current.innerText(),/Мастер 3/)
        await inspect(3)
        await list.selectOption('fixture/'+kind+'1')
        await page.locator('#cr-prompt').fill('Тест выбора')
        await submit(kind,1)
      }
      await open('/chat')
      await inspect(4)
      await list.selectOption('studio:fixture/chat2')
      await page.locator('.sq-action textarea').first().fill('Тест выбора')
      await submit('chat',2)
      const beforeLoss=reads.length
      dropResponse=true
      await page.locator('.sq-action .pzs-submit:visible').click()
      const answer=page.locator('.sq-action textarea[readonly]')
      await answer.waitFor()
      assert.equal(await answer.inputValue(),'Ответ из истории')
      assert.equal(await page.evaluate(()=>sessionStorage.getItem('izo.studio.pending.test.tools')),null)
      assert.ok(lostCommand)
      assert.deepEqual(reads.slice(beforeLoss).filter(([path])=>path.endsWith('/history')),
        [['/api/polza/studio/history','tools',lostCommand]])
      await page.locator('.sq-back').click()
      assert.match(await current.innerText(),/Собеседник/)
      assert.equal(posts.length,7)
      if(!mobile)await verifyChatImageChoice(page,origin)
      assert.deepEqual(errors,[])
      console.log('studio quality OK',mobile?'phone':'desktop','video, image, music, 3d, chat, pro, quote binding, partial catalogue')
    }catch(error){
      console.error('Quality fixture',mobile?'phone':'desktop',page.url(),(await picker.allInnerTexts()).join(' ').slice(0,320),errors)
      throw error
    }finally{await page.close()}
  }
}

async function verifyChatImageChoice(page,origin){
  const first={...local,id:'first',label:'Первая',modelProfile:'first',provider:'openrouter'}
  const second={...first,id:'second',label:'Вторая',modelProfile:'second'}
  const thread={id:'chat-image-test',title:'Тест',chatModelId:chat.id,contextChars:5000,
    createdAt:'2026-08-26T00:00:00Z',updatedAt:'2026-08-26T00:00:00Z'}
  const writes=[],jobs=[]
  let hold=Promise.withResolvers(),messages=0
  await page.route('**/api/**',async r=>{
    const req=r.request(),url=new URL(req.url()),p=url.pathname
    if(url.origin!==origin)return r.abort()
    const send=json=>r.fulfill({json})
    if(p.endsWith('/chat/models'))return send({models:[chat,{...chat,id:'local:alt',name:'Второй чат'}],defaultModel:chat.id})
    if(p.endsWith('/model-access'))return send({plan:'plus',modes:{
      text_to_image:{models:[first,second],presets:{fast:'first'}},edit:{models:[{...first,id:'edit',label:'Правка'}]}}})
    if((p.endsWith('/chat/threads')&&req.method()==='POST')||(p.endsWith('/'+thread.id)&&req.method()==='PATCH')){
      const body=req.postDataJSON()
      writes.push([req.method(),body.imageModelId??body.chatModelId])
      await hold.promise
      Object.assign(thread,body)
      return send({ok:true,thread})
    }
    if(p.endsWith('/phone/chat')&&req.method()==='POST'){
      messages++
      return send({reply:'Хорошо',modelId:chat.id,chargedTokens:0,tokenKind:'daily',
        tools:[{name:'generate_image',status:'requested',prompt:'Пейзаж'}]})
    }
    if(p==='/api/generate'){
      jobs.push(req.postDataJSON().modelProfile)
      return r.fulfill({status:400,json:{detail:'Тест остановлен'}})
    }
    return r.fallback()
  })
  try{
    await page.goto(origin+'/chat',{waitUntil:'networkidle'})
    const prompt=page.locator('.dc-composer textarea')
    await prompt.fill('Пейзаж')
    for(const i of [0,1,2]){
      hold=Promise.withResolvers()
      await page.locator('.dc-model-button').click()
      await page.locator('.dc-model-popover .model-filter').getByText(i===1?'Чат':'Изображение',{exact:true}).click()
      const buttons=page.locator('.dc-model-popover .dc-model-list button.model-item')
      await buttons.nth(1).waitFor()
      assert.equal(await buttons.count(),2)
      const pending=page.waitForRequest(r=>r.url().includes('/phone/chat/threads')&&r.method()===(i?'PATCH':'POST'))
      if(i===1)await buttons.filter({hasText:'Второй чат'}).click()
      else await buttons.nth(i?1:0).click()
      await pending
      await page.locator('.dc-send:disabled').waitFor({state:'attached'})
      await prompt.press('Enter')
      assert.equal(await buttons.first().isDisabled(),true)
      assert.equal(messages,0)
      assert.equal(jobs.length,0)
      hold.resolve()
      await page.locator('.dc-model-popover').waitFor({state:'detached'})
    }
    assert.deepEqual(writes,[['POST','first'],['PATCH','local:alt'],['PATCH','second']])
    const generated=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/generate')
    await prompt.press('Enter')
    await generated
    assert.equal(messages,1)
    assert.deepEqual(jobs,['second'])
    console.log('chat image choice OK: guarded create and patch, one selected submission')
  }finally{hold.resolve()}
}
