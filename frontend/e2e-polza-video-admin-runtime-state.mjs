// Video policy saved is distinct from a ready execution route. No external traffic.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
const port = '5294'
const origin = 'http://127.0.0.1:' + port
const cwd = fileURLToPath(new URL('.', import.meta.url))
const vite = fileURLToPath(new URL('./node_modules/vite/bin/vite.js', import.meta.url))
const child = spawn(process.execPath, [vite,'preview','--host','127.0.0.1','--port',port,'--strictPort'], {cwd,stdio:'ignore'})
const id = 'polza:grok-imagine-video-1-5'
const policy = {enabled:true,plans:['plus'],retailRub:'5.07',supplierCapRub:'3.50'}
const fixture = {id,upstreamId:id.slice(6),name:'Grok Imagine Video 1.5',supplier:'Polza',
  modelType:'video',group:'video',currency:'RUB',pricingVerified:true,pricingConditional:false}
async function ready() {
  const end=Date.now()+20000
  while(Date.now()<end) {
    if(await fetch(origin).then(r=>r.ok,()=>false)) return
    await new Promise(resolve=>setTimeout(resolve,200))
  }
  throw Error('Vite preview did not start')
}
try {
  await ready()
  const browser=await chromium.launch()
  try {
    for(const viewport of [{width:1440,height:960},{width:390,height:844}]) {
      let runtimeState='worker_disabled', writes=0, paid=0
      const page=await browser.newPage({viewport})
      await page.route('**/api/**',route=>{
        const req=route.request(), path=new URL(req.url()).pathname
        const send=(json,status=200)=>route.fulfill({status,json})
        if(path.includes('/generate')) { paid++; return send({},501) }
        if(req.method()==='PUT') writes++
        if(path==='/api/auth/bootstrap-v2') return send({installation_id:'qa',anonymous_id:'qa'})
        if(path==='/api/me-v2'||path==='/api/auth/session/refresh-v2') return send({internal_user_id:'qa',account:{role:'admin',plan:'business'},profile:{display_name:'QA'}})
        if(path==='/api/admin/polza/settings') return send({configured:true,targetMarginBps:4000,pricing:{revision:1,rows:[]}})
        if(path==='/api/admin/polza/catalog') return send({catalog:{revision:1,rows:[fixture],lastError:null}})
        if(path==='/api/admin/polza/video-policy') return send({model:id,policy,revision:'a',runtimeState,supplierRub:'1.62',maximumKnownRub:'3.0375'})
        return send({ok:true})
      })
      for(const [state,note] of [['worker_disabled','Видеогенерация не включена'],['sales_disabled','Продажи видео выключены'],['relay_not_ready','Подключение не готово'],['ready','Подключение готово']]) {
        runtimeState=state
        await page.goto(origin+'/admin/models/polza',{waitUntil:'networkidle'})
        await page.locator('.polza-tabs').getByRole('button',{name:/^Видео/}).click()
        const row=page.locator('.polza-media-policy-row',{hasText:fixture.name})
        await row.getByText(note,{exact:true}).waitFor()
        await row.getByText('Показ настроен',{exact:true}).waitFor()
        const toggle=row.getByRole('checkbox',{name:/На сайте:/})
        assert.equal(await toggle.isChecked(),true)
        assert.equal(await toggle.isDisabled(),false)
      }
      assert.equal(writes,0)
      assert.equal(paid,0)
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1))
      await page.close()
    }
    console.log('POLZA_VIDEO_RUNTIME_STATE_BROWSER_OK 1440/390 saved versus runtime no writes')
  }finally{await browser.close()}
}finally{child.kill()}
