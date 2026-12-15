// Browser contract for public workspaces. All network traffic stays inside the test preview.
import assert from 'node:assert/strict'
export const platform={ok:true,contracts:{capabilities:'v1',jobs:'v1',media:'v1',billing:'v1'},apiVersion:'v1',defaultRoute:'/phone/image',shell:{nativeReact:true},workspaces:['image','video','chat','audio','3d'].map((id,i)=>({
  id,label:id,shortLabel:['Фото','Видео','Чат','Звук','3D'][i],route:'/phone/'+id,enabled:true,stage:'ready',navigation:i===4?'menu':'primary',operations:[]
}))}
const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=','base64')
const modes={text_to_video:[],image_to_video:[],first_last_frame:[],reference_to_video:[]}
const offer={kind:'video',name:'Polza AI · Кино',model:'fixture/clip',limit:800,quote:'a'.repeat(64),
  metered:true,frameAllowed:true,uploads:[],promptRequired:true,tokens:5,defaults:{duration:6,resolution:'720p',aspect_ratio:'16:9'}}
const old={kind:'video',id:'previous',model:offer.model,prompt:'Прошлая работа',files:[],status:'failed',tokens:0}
const secret=/polza|польз[ауые] ии|openrouter|fixture-internal|\/api\/|upstream/i
export async function checkPublic(page){
  assert.doesNotMatch(await page.locator('body').innerText(),secret)
  const labels=await page.locator('[aria-label],[title]').evaluateAll(nodes=>nodes.map(el=>
    [el.getAttribute('aria-label'),el.getAttribute('title')].join(' ')).join(' '))
  assert.doesNotMatch(labels,secret)
}

export async function verifyAvailability(browser, origin){
  for(const mobile of [false,true]){
    const page=await browser.newPage({viewport:mobile?{width:390,height:844}:{width:1440,height:920},isMobile:mobile,hasTouch:mobile})
    page.setDefaultTimeout(12000)
    const errors=[],posts=[]
    let state='outage'
    page.on('pageerror',err=>errors.push(err.message))
    await page.route('**/*',async r=>{
      const req=r.request(),url=new URL(req.url()),p=url.pathname
      if(url.origin!==origin)return r.abort()
      if(!p.startsWith('/api/'))return r.continue()
      const send=json=>r.fulfill({json})
      const outage=()=>r.fulfill({status:503,json:{detail:'Polza AI upstream fixture-internal'}})
      if(p.endsWith('bootstrap-v2'))return send({installation_id:'qa',anonymous_id:'qa'})
      if(p.endsWith('me-v2')||p.endsWith('refresh-v2'))return send({internal_user_id:'test',account:{role:'user',plan:'plus',token_balance:100},profile:{display_name:'QA'}})
      if(p.endsWith('/platform'))return send(platform)
      if(p.endsWith('/video/config'))return state==='outage'?outage():send({modes,plan:'plus',availability:{},videoSlots:9,economy:{tokenRub:2}})
      if(p.endsWith('/studio/offers')){
        if(state==='outage')return outage()
        if(state==='invalid')return send({items:[null]})
        return send({items:state==='empty'?[]:[offer]})
      }
      if(p.endsWith('/studio/history'))return state==='history'?outage():send({items:[old]})
      if(p.endsWith('/generate')&&req.method()==='POST'){
        posts.push(req.postDataJSON())
        return r.fulfill({status:503,json:{detail:'POLZA_STUDIO_OFFLINE'}})
      }
      return send({ok:true,items:[]})
    })
    const go=async path=>page.goto(origin+(mobile?'/phone':'')+path,{waitUntil:'networkidle'})
    const editor=page.locator('#sv-prompt'),retry=page.locator('.sv-retry button')
    const submit=page.locator('.sv-panel .pzs-submit')
    const message=page.locator('.sv-panel [role=alert]')
    try {
      await go('/video')
      for(const image of [false,true]){
        state='outage'
        if(image)await page.getByText('Изображение → видео',{exact:true}).filter({visible:true}).first().click()
        await retry.waitFor()
        await editor.waitFor()
        assert.ok(await editor.isEditable())
        assert.ok(await page.locator('.sv-draft-action').isDisabled())
        await page.locator('.sv-history').getByText('Прошлая работа',{exact:true}).waitFor()
        assert.equal(await message.count(),1)
        assert.doesNotMatch(await page.locator('body').innerText(),/нет доступных моделей/i)
        await checkPublic(page)
        const prompt=image?'Поворот камеры':'Прогулка по набережной'
        await editor.fill(prompt)
        if(image){
          const input=mobile?page.locator('.phone-video-sources input[type=file]').first():await Promise.all([
            page.waitForEvent('filechooser'),page.getByTitle('Загрузить с устройства').first().click()
          ]).then(([dialog])=>dialog.element())
          await input.setInputFiles({name:'frame.png',mimeType:'image/png',buffer:png})
          await page.locator('.phone-video-source img, .video-source img').first().waitFor()
        }
        if(!image){
          state='invalid'
          await Promise.all([page.waitForResponse(r=>r.url().endsWith('/studio/offers')),retry.click()])
          await retry.waitFor()
          await checkPublic(page)
          state='history'
          await retry.click()
          await message.filter({hasText:'историю'}).waitFor()
          assert.ok(await submit.isDisabled())
          assert.equal(await editor.inputValue(),prompt)
        }
        state='available'
        await retry.click()
        await page.locator('.sv-panel .pzs-submit:enabled').waitFor()
        assert.equal(await editor.inputValue(),prompt)
        assert.equal(await page.locator('.sv-panel .sq-current span').innerText(),'Кино')
        assert.equal(await page.locator('#sv-model').inputValue(),offer.model)
        assert.ok(await page.locator('#sv-model').isDisabled())
        await checkPublic(page)
        assert.equal(posts.length,Number(image))
        await submit.click()
        await message.filter({hasText:'Не удалось начать генерацию'}).waitFor()
        await checkPublic(page)
        assert.equal(posts.length,1+Number(image))
        assert.equal(posts.at(-1).prompt,prompt)
        assert.equal(posts.at(-1).model,offer.model)
        assert.equal(posts.at(-1).quote,offer.quote)
        if(image)assert.match(posts.at(-1).frame,/^data:image\/png/)
        else assert.equal(posts.at(-1).frame,undefined)
      }
      state='empty'
      await page.reload({waitUntil:'networkidle'})
      await editor.waitFor()
      assert.equal(await message.count(),0)
      assert.equal(await page.locator('#sv-model').isDisabled(),true)
      state='outage'
      for(const path of ['/audio','/3d']){
        await go(path)
        await page.locator('.cr-composer [role=alert]').waitFor()
        await page.locator('#cr-prompt').fill('Новый черновик')
        assert.ok(await page.locator('.cr-run button').isDisabled())
        await checkPublic(page)
      }
      assert.equal(posts.length,2)
      assert.deepEqual(errors,[])
      console.log('studio availability OK',mobile?'phone':'desktop','outage, invalid, history, retry, text, frame, zero, audio, mesh')
    } finally {await page.close()}
  }
}
