// UI-level acceptance with an isolated fake admin API. No provider or real credentials.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

import {readFile} from 'node:fs/promises'
const clip=process.env.IZO_VIDEO_SMOKE_MP4?await readFile(process.env.IZO_VIDEO_SMOKE_MP4):null
const port = '5275'
const origin = 'http://127.0.0.1:' + port
const cwd = fileURLToPath(new URL('.', import.meta.url))
const vite = fileURLToPath(new URL('./node_modules/vite/bin/vite.js', import.meta.url))
const child = spawn(process.execPath, [vite, 'preview', '--host', '127.0.0.1', '--port', port, '--strictPort'], { cwd, stdio: 'ignore' })

async function ready() {
  const end = Date.now() + 20000
  while (Date.now() < end) {
    if (await fetch(origin).then((r) => r.ok, () => false)) return
    await new Promise((resolve) => setTimeout(resolve, 200))
  }
  throw Error('Vite preview did not start')
}
const platform={ok:true,contracts:{capabilities:'v1',jobs:'v1',media:'v1',billing:'v1'},apiVersion:'v1',defaultRoute:'/phone/3d',shell:{nativeReact:true},workspaces:['chat','image','3d','audio','video'].map(id=>({id,label:id,shortLabel:id,route:'/phone/'+id,enabled:true,stage:'ready',navigation:'primary',operations:[]}))}
try{
  await ready()
  const browser=await chromium.launch()
  try{
    for(const mobile of [false,true]){
      const page=await browser.newPage({viewport:mobile?{width:390,height:844}:{width:1440,height:960},isMobile:mobile})
      page.setDefaultTimeout(5000)
      page.setDefaultNavigationTimeout(15000)
      page.on('pageerror',err=>console.log(err.message))
      let jobs=[],writes=0,enabled=false
      const model='fixture/new',name='Mesh photo',quote='a'.repeat(64)
      const offer={model,name,quote,kind:'3d',metered:true,uploads:['image_url'],promptRequired:false,tokens:5,limit:1024}
      const policy=()=>({enabled,current:enabled,revision:enabled?'b':'a',plans:enabled?['plus']:[],quote:{cost:'6',retail:'10',tokens:5,margin:4000,profile:{operation:'3d'}}})
      await page.route('**/*',route=>{
        const req=route.request(),url=new URL(req.url()),path=url.pathname
        if(url.origin!==origin)return route.abort()
        if(!path.startsWith('/api/'))return route.continue()
        const send=json=>route.fulfill({json})
        if(path==='/api/auth/bootstrap-v2')return send({installation_id:'qa',anonymous_id:'qa'})
        if(path==='/api/me-v2'||path==='/api/auth/session/refresh-v2')return send({internal_user_id:'A',account:{role:'admin',plan:'plus',token_balance:100},profile:{display_name:'QA'}})
        if(path.endsWith('/polza/settings'))return send({configured:true,targetMarginBps:4000,pricing:{revision:1,rows:[]}})
        if(path.endsWith('/polza/catalog'))return send({catalog:{revision:1,rows:[{id:'polza:'+model,upstreamId:model,modelType:'3d',group:'3d',supplier:'Polza',name,currency:'RUB'}],lastError:null}})
        if(path.endsWith('/studio-policy')){
          if(req.method()==='GET')return send({models:{[model]:policy()},runtime:'ready'})
          assert.deepEqual(req.postDataJSON(),{model,revision:'a',enabled:true,plans:['plus']})
          enabled=true
          return send(policy())
        }
        if(path==='/api/phone/v1/platform')return send(platform)
        if(path==='/api/video/config')return send({modes:{text_to_video:[],image_to_video:[],first_last_frame:[],reference_to_video:[]},plan:'plus',availability:{},videoSlots:9,economy:{tokenRub:1}})
        if(path.endsWith('/file/clip.mp4'))return route.fulfill({contentType:'video/mp4',body:clip})
        if(path.startsWith('/api/polza/studio/')){
          assert.equal(req.headers()['x-izo-studio-owner'],'A')
          if(path.endsWith('/offers'))return send({items:enabled?[offer,{...offer,name:'Motion',kind:'video',model:'video',uploads:[],promptRequired:true,frameAllowed:true},...['embedding','classification','chat','tts','stt'].map(kind=>({...offer,name:kind,kind,model:kind,uploads:kind==='stt'?['recording']:[],promptRequired:kind!=='stt'}))]:[]})
          if(path.endsWith('/history'))return send({items:jobs})
          if(path.endsWith('/generate')){
            assert.ok(req.headers()['idempotency-key'])
            const body=req.postDataJSON()
            if(body.model===model)assert.ok(body.uploads.image_url.startsWith('data:image/png;base64,'))
            else if(body.model==='video'){
              if(writes===2)assert.equal(body.frame,undefined)
              else assert.ok(body.frame.startsWith('data:image/'))
            }else assert.equal(body.question,'positive?')
            writes++
            const result={id:'job'+writes,kind:body.model===model?'3d':body.model,prompt:body.prompt,model:body.model,status:'completed',files:body.model===model?['cup.glb']:body.model==='video'?['clip.mp4']:[],tokens:2,settled:true,answer:body.question?'0.83':undefined}
            jobs.push(result)
            return send(result)
          }
        }
        return send({ok:true,items:[]})
      })
      const go=tab=>page.goto(origin+(mobile?'/phone/':'/')+tab,{waitUntil:'networkidle'})
      const studio=page.locator('.pzs-workspace').filter({visible:true}).first()
      try{
        await page.goto(origin+'/admin/models/polza',{waitUntil:'networkidle'})
        await page.locator('.polza-tabs').getByRole('button',{name:/^3D/i}).click()
        await page.getByLabel('На сайте: '+name).check()
        await page.getByLabel('Тариф plus: '+name).check()
        await page.getByLabel('Применить: '+name).click()
        await page.getByText('Настроено для выбранных тарифов').waitFor()
        await go('3d')
        const submit=studio.locator('.pzs-submit')
        assert.ok(await submit.isDisabled())
        await studio.locator('input[type=file]').setInputFiles({name:'cup.png',mimeType:'image/png',buffer:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=','base64')})
        await submit.click()
        await studio.getByText('Скачать GLB').waitFor()
        await page.reload()
        await studio.getByText(/Списано 2/).waitFor()
        if(process.env.POLZA_TEST_EVIDENCE)await page.screenshot({path:process.env.POLZA_TEST_EVIDENCE+'/mesh-'+(mobile?'phone':'desktop')+'.png'})
        await go('audio')
        await studio.getByRole('button',{name:'В текст',exact:true}).click()
        assert.equal(await studio.locator('select').inputValue(),'stt')
        await studio.getByLabel('Запись речи',{exact:true}).waitFor()
        await go('chat')
        await page.locator('.sq-pro').click()
        await page.locator('#chat-model').selectOption('studio:classification')
        await studio.locator('textarea').fill('great')
        await studio.locator('input').fill('positive?')
        await submit.click()
        await studio.getByLabel('Результат').waitFor()
        assert.equal(await studio.getByLabel('Результат').inputValue(),'0.83')
        assert.equal(writes,2)
        if(clip){
          await go('video')
          for(const image of [false,true]){
            if(image){
              await page.getByText('Изображение → видео',{exact:true}).filter({visible:true}).first().click()
              const picker=mobile?page.locator('.phone-video-sources input[type=file]').first():await Promise.all([
                page.waitForEvent('filechooser'),page.getByTitle('Загрузить с устройства').first().click()
              ]).then(([dialog])=>dialog.element())
              await picker.setInputFiles({name:'frame.png',mimeType:'image/png',buffer:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=','base64')})
            }
            await studio.locator('textarea').fill(image?'move':'sun')
            await submit.click()
            await page.locator('.sv-history button:enabled').nth(image?1:0).waitFor()
          }
          await page.reload()
          await page.locator('.sv-history button:enabled').nth(1).waitFor()
          await page.locator('.video-stage video,.phone-video-preview video').evaluate(async video=>{video.muted=true;await video.play()})
          await page.waitForFunction(()=>document.querySelector('.video-stage video,.phone-video-preview video')?.currentTime>0)
          assert.equal(writes,4)
          console.log(mobile?'phone':'desktop','text and frame -> video -> reload and playback OK')
        }
        console.log(mobile?'phone':'desktop','Plus -> image to mesh -> settlement -> history, audio selector, classification result OK')
      }catch(err){
        console.log(page.url(),(await page.locator('body').innerText()).slice(0,1200))
        throw err
      }finally{await page.close()}
    }
  }finally{await browser.close()}
}finally{child.kill()}
