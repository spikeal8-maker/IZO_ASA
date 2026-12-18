// UI-level acceptance with an isolated fake admin API. No provider or real credentials.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const port = '5266'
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
const model='tripo3d/h3.1',name='Tripo H3.1'
const fixture={id:'polza:'+model,upstreamId:model,modelType:'3d',group:'3d',supplier:'Polza',name,currency:'RUB'}
const platform={ok:true,contracts:{capabilities:'v1',jobs:'v1',media:'v1',billing:'v1'},apiVersion:'v1',defaultRoute:'/phone/3d',shell:{nativeReact:true},workspaces:['image','3d','audio'].map(id=>({id,label:id,shortLabel:id,route:'/phone/'+id,enabled:true,stage:'ready',navigation:'primary',operations:[]}))}
try{
  await ready()
  const browser=await chromium.launch()
  try{
    for(const mobile of [false,true]){
      const page=await browser.newPage({viewport:mobile?{width:390,height:844}:{width:1440,height:960},isMobile:mobile})
      page.setDefaultTimeout(5000)
      page.on('pageerror',err=>console.log(err.message))
      let signedIn=false,owner='A',role='admin',policy={revision:'a',plans:[],enabled:false,current:false,quote:{cost:'6.01',retail:'10.02',tokens:6,margin:4000}}
      const jobs=[]
      let failHistory=false
      await page.route('**/*',route=>{
        const req=route.request(),url=new URL(req.url()),path=url.pathname
        if(url.origin!==origin)return route.abort()
        if(!path.startsWith('/api/'))return route.continue()
        const send=json=>route.fulfill({json})
        if(path==='/api/auth/bootstrap-v2')return send({installation_id:'qa',anonymous_id:'qa'})
        if(path==='/api/auth/capabilities-v2')return send({password_login_available:true,password_register_available:false,email_otp_available:false,bot_login:{telegram_bot_login_available:false,max_bot_login_available:false}})
        if(path==='/api/auth/password/login-v2'){
          assert.equal(req.postDataJSON().email,'studio@example.test')
          signedIn=true
          return send({ok:true})
        }
        if(!signedIn)return route.fulfill({status:401,json:{detail:'guest'}})
        if(path==='/api/me-v2'||path==='/api/auth/session/refresh-v2')return send({internal_user_id:owner,account:{role,plan:'plus',token_balance:100},profile:{display_name:'QA'}})
        if(path==='/api/admin/polza/settings')return send({configured:true,targetMarginBps:4000,pricing:{revision:1,rows:[]}})
        if(path==='/api/admin/polza/catalog')return send({catalog:{revision:1,rows:[fixture],lastError:null}})
        if(path==='/api/phone/v1/platform')return send(platform)
        if(path==='/api/admin/polza/studio-policy'){
          if(req.method()==='GET')return send({models:{[model]:policy},runtime:'ready'})
          assert.deepEqual(req.postDataJSON(),{model,revision:'a',enabled:true,plans:['plus']})
          policy={...policy,revision:'b',enabled:true,current:true,plans:['plus']}
          return send(policy)
        }
        if(path.startsWith('/api/polza/studio/')){
          assert.equal(req.headers()['x-izo-studio-owner'],owner)
          if(path.endsWith('/offers'))return send({items:policy.enabled?[{kind:'3d',model,name,tokens:6,limit:1024,quote:'a'.repeat(64)},{kind:'music',model:'suno/sounds',name:'Sounds',tokens:2,limit:400,quote:'b'.repeat(64)},
            {kind:'music',model:'song',name:'Song',tokens:3,limit:400,quote:'c'.repeat(64),metered:true,promptRequired:true,uploads:[]}]:[]})
          if(path.endsWith('/history')){
            if(failHistory)return route.fulfill({status:503,json:{}})
            return send({items:owner==='A'?jobs:[{id:'speech',kind:'stt',prompt:'',model:'speech',files:[],status:'failed',tokens:0}]})
          }
          if(path.endsWith('/generate')){
            assert.ok(req.headers()['idempotency-key'])
            assert.deepEqual(req.postDataJSON(),{model,prompt:'Ceramic cup',quote:'a'.repeat(64)})
            jobs.push({id:'job',kind:'3d',prompt:'Ceramic cup',model,status:'completed',files:['cup.glb'],tokens:6})
            return send(jobs[0])
          }
        }
        return send({ok:true,items:[]})
      })
      try{
        await page.goto(origin+'/profile',{waitUntil:'networkidle'})
        const dialog=page.getByRole('dialog')
        await dialog.locator('input[type=email]').fill('studio@example.test')
        assert.equal(await dialog.getByRole('button',{name:/Войти через/}).count(),0)
        await dialog.locator('input[type=password]').fill('example-only')
        await dialog.getByRole('button',{name:'Войти',exact:true}).click()
        await dialog.waitFor({state:'hidden'})
        assert.ok(signedIn)
        await page.waitForLoadState('networkidle')
        console.log('Email login without bot buttons OK')
        await page.goto(origin+'/admin/models/polza',{waitUntil:'networkidle'})
        await page.locator('.polza-tabs').getByRole('button',{name:/^3D/i}).click()
        await page.getByLabel('На сайте: '+name).check()
        const apply=page.getByLabel('Применить: '+name)
        assert.ok(await apply.isDisabled())
        await page.getByLabel('Тариф plus: '+name).check()
        await page.locator('button.pz-saved').waitFor()
        assert.equal(policy.revision,'b')
        assert.deepEqual(policy.plans,['plus'])
        role='user'
        await page.getByText('Настроено для выбранных тарифов').waitFor()
        await page.goto(origin+(mobile?'/phone/3d':'/3d'))
        const studio=page.locator('.pzs-workspace')
        await studio.locator('textarea').fill('Ceramic cup')
        assert.doesNotMatch(await studio.locator('.pzs-submit').innerText(),/[0-9]+[,.]?[0-9]*\s*(?:\u20bd|\u0442\u043e\u043a|\u0442(?:\s|$))/iu)
        await studio.locator('.pzs-submit').click()
        await studio.getByText('Скачать GLB').waitFor()
        await page.reload()
        await studio.getByText('Скачать GLB').waitFor()
        assert.equal(jobs.length,1)
        owner='B'
        await page.reload()
        await studio.locator('textarea').waitFor()
        assert.equal(await studio.getByText('Скачать GLB').count(),0)
        assert.equal(await studio.locator('textarea').inputValue(),'')
        failHistory=true
        await page.goto(origin+(mobile?'/phone/audio':'/audio'))
        await studio.getByRole('button',{name:'Музыка',exact:true}).waitFor()
        await studio.locator('#cr-prompt').fill('Rain')
        await studio.locator('.pzs-submit').waitFor()
        assert.doesNotMatch(await studio.locator('.pzs-submit').innerText(),/[0-9]+[,.]?[0-9]*\s*(?:\u20bd|\u0442\u043e\u043a|\u0442(?:\s|$))/iu)
        const composer=studio.locator('.cr-composer')
        await composer.getByRole('alert').waitFor()
        await composer.locator('.sq-pro').click()
        await composer.locator('#cr-model').selectOption('song')
        assert.equal(await composer.locator('#cr-prompt').inputValue(),'Rain')
        await composer.getByRole('alert').waitFor()
        assert.ok(await composer.locator('.pzs-submit').isDisabled())
        failHistory=false
        await composer.getByRole('button',{name:'Обновить список и историю'}).click()
        await studio.getByText('Распознавание речи',{exact:true}).waitFor()
        assert.ok(await composer.locator('.pzs-submit').isEnabled())
        console.log('Audio price and prompt OK')
        console.log(mobile?'phone':'desktop','admin tariff -> 3D -> history -> account isolation OK')
      }catch(err){
        console.log(page.url(),(await page.locator('body').innerText()).slice(0,1200))
        throw err
      }finally{await page.close()}
    }
  }finally{await browser.close()}
}finally{child.kill()}
