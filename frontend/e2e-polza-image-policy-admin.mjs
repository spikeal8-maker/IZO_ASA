// UI-level acceptance with an isolated fake admin API. No provider or real credentials.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const port = '5236'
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


const model = 'polza:bytedance/seedream-4', upstreamId = model.replace('polza:', ''), label = 'Seedream 4'
const category = 'Изображения', media = 'image', price = '5.00', buying = '3.00'
const rowFixture = { id:model, upstreamId, name:label, supplier:'Polza', modelType:media, group:media,
  currency:'RUB', pricingVerified:true, pricingConditional:false }
const nano = 'polza:google/gemini-2.5-flash-image'
const nanoFixture = { ...rowFixture, id:nano, upstreamId:nano.slice(6), name:'Nano Banana', pricingVerified:false,
  quotedUnits:[{unit:'per_request',amount:'2.90'}] }
const catalogueOnly = { ...rowFixture, id:'polza:fixture/unrouted', upstreamId:'fixture/unrouted', name:'Не подключена: QA' }
try {
  await ready()
  const browser = await chromium.launch()
  try {
    for (const viewport of [{width:1880,height:962},{width:390,height:844}]) {
      const initial = {enabled:false,plans:[],retailRub:'',creditRub:'',supplierCapRub:''}
      let revision='a', policy=initial, writes=0, paidCalls=0, supplier='3'
      let nanoReady=false, nanoPolicy=initial, nanoRevision='n0', nanoWrites=0
      const page=await browser.newPage({viewport})
      await page.route('**/api/**', route=>{
        const req=route.request(), path=new URL(req.url()).pathname
        const send=(body,status=200)=>route.fulfill({status,json:body})
        if (path.endsWith('/generate')) { paidCalls++; return send({},501) }
        if (path==='/api/auth/bootstrap-v2') return send({installation_id:'qa',anonymous_id:'qa'})
        if (path==='/api/me-v2'||path==='/api/auth/session/refresh-v2') return send({internal_user_id:'qa',account:{role:'admin',plan:'business'},profile:{display_name:'QA'}})
        if (path==='/api/admin/polza/settings') return send({configured:true,targetMarginBps:4000,pricing:{revision:1,rows:[]}})
        if (path==='/api/admin/polza/catalog') return send({catalog:{revision:1,rows:[catalogueOnly,rowFixture,nanoFixture],lastError:null}})
        if(path!=='/api/admin/polza/'+media+'-policy') return send({ok:true})
        if(new URL(req.url()).searchParams.get('model')===nano) {
          if(req.method()==='PUT') {
            assert.equal(nanoReady,true)
            const payload=req.postDataJSON()
            if(payload.revision!==nanoRevision) return send({detail:'POLZA_IMAGE_CONFIG_STALE'},409)
            nanoWrites++; nanoRevision='n'+nanoWrites
            const {previewQuoteRub,...values}=payload.policy
            assert.equal(Number(previewQuoteRub),2.9)
            nanoPolicy={...values,supplierCapRub:'2.90'}
          }
          return send({model:nano,policy:nanoPolicy,revision:nanoRevision,supplierRub:'2.90',routeReady:nanoReady})
        }
        if(req.method()==='PUT'){
          const payload=req.postDataJSON()
          if(payload.revision!==revision) return send({detail:media==='image'?'POLZA_IMAGE_CONFIG_STALE':'VIDEO_POLICY_STALE'},409)
          const {repriceSupplierRub,previewQuoteRub,...values}=payload.policy
          if (values.enabled && !policy.supplierCapRub) assert.equal(Number(previewQuoteRub),Number(supplier))
          else assert.equal(previewQuoteRub,undefined)
          assert.deepEqual(Object.keys(values).sort(),['enabled','plans','retailRub'])
          if (repriceSupplierRub!==undefined) assert.equal(repriceSupplierRub,supplier)
          writes++; policy={...policy,...values,supplierCapRub:repriceSupplierRub||(policy.supplierCapRub||supplier)};revision=String(writes)
        }
        return send({model,policy,revision,supplierRub:media==='image'?supplier:'1.62',maximumKnownRub:supplier})
      })
      await page.goto(origin+'/admin/models/polza',{waitUntil:'networkidle'})
      await page.locator('.polza-tabs').getByRole('button',{name:/^Все/}).click()
      await page.locator('.polza-matrix').getByRole('searchbox').fill(label)
      const allRow=page.locator('.polza-matrix tr',{hasText:label})
      await allRow.getByRole('checkbox',{name:/На сайте:/}).waitFor()
      assert.match(await allRow.locator('.polza-cell-buy').innerText(),new RegExp(buying))
      assert.equal(await allRow.getByText('Не подключена к генерации в ИЗО').count(),0)
      await page.locator('.polza-tabs').getByRole('button',{name:new RegExp('^'+category)}).click()
      const matrix=page.locator('.polza-matrix'), row=matrix.locator('tr',{hasText:label})
      const showing=row.getByRole('checkbox',{name:/На сайте:/}), plus=row.getByRole('checkbox',{name:/Тариф plus:/})
      const apply=row.getByRole('button',{name:/Применить:/})
      await showing.waitFor()
      assert.equal(await matrix.locator('tr',{hasText:'fixture/unrouted'}).getByRole('checkbox').count(),0)
      const unconnected=matrix.locator('tr',{hasText:'fixture/unrouted'})
      await unconnected.getByText('Не подключена к генерации в ИЗО',{exact:true}).waitFor()
      const focus=matrix.getByRole('button',{name:'Только с настройками'})
      await focus.click()
      assert.equal(await focus.getAttribute('aria-pressed'),'true')
      await showing.waitFor()
      assert.equal(await unconnected.count(),0)
      assert.match(await row.locator('.polza-cell-buy').innerText(),new RegExp(buying))
      assert.match(await row.locator('.polza-cell-sell').innerText(),new RegExp(price))
      assert.equal(await row.locator('details,input:not([type=checkbox])').count(),0)
      assert.equal(await showing.isChecked(),false)
      await showing.check()
      assert.equal(await apply.isDisabled(),true)
      await plus.check()
      const search=matrix.getByRole('searchbox')
      await search.fill('fixture/unrouted')
      await showing.waitFor()
      assert.equal(await unconnected.count(),0)
      await search.fill('')
      assert.equal(writes,0)
      await apply.click()
      await row.getByText('Настройки сохранены.').waitFor()
      assert.deepEqual([writes,policy.enabled,policy.plans,policy.retailRub],[1,true,['plus'],price])
      await page.reload({waitUntil:'networkidle'})
      assert.equal(await showing.isChecked(),true)
      assert.equal(await plus.isChecked(),true)
      revision='remote'
      await showing.uncheck()
      await apply.click()
      await row.getByText(/другой вкладке/).waitFor()
      assert.equal(writes,1)
      supplier='4'
      await page.reload({waitUntil:'networkidle'})
      await apply.click()
      await row.getByText('Настройки сохранены.').waitFor()
      assert.deepEqual([writes,policy.supplierCapRub,policy.retailRub],[2,'4','6.67'])
      await showing.uncheck()
      await apply.click()
      await row.getByText('Настройки сохранены.').waitFor()
      assert.deepEqual([writes,policy.enabled,paidCalls],[3,false,0])
      const nanoRow=matrix.locator('tr',{hasText:'Nano Banana'})
      const nanoToggle=nanoRow.getByRole('checkbox',{name:/На сайте:/})
      await nanoRow.getByText('Генерация пока не включена',{exact:true}).waitFor()
      assert.equal(await nanoToggle.isDisabled(),true)
      await nanoRow.locator('.polza-cell-buy').filter({hasText:'2.90 ₽'}).waitFor()
      await nanoRow.locator('.polza-cell-sell').filter({hasText:'4.84 ₽'}).waitFor()
      nanoReady=true
      await page.reload({waitUntil:'networkidle'})
      await nanoToggle.check()
      await nanoRow.getByRole('checkbox',{name:/Тариф plus:/}).check()
      await nanoRow.getByRole('button',{name:/Применить:/}).click()
      await nanoRow.getByText('Настройки сохранены.').waitFor()
      assert.deepEqual([nanoWrites,nanoPolicy.enabled,nanoPolicy.plans,nanoPolicy.retailRub],[1,true,['plus'],'4.84'])
      assert.deepEqual([writes,policy.enabled,paidCalls],[3,false,0])
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1))
      await page.close()
    }
    console.log('POLZA_INLINEimageADMIN_BROWSER_OK desktop/phone scoped publish conflict off no paid')
  }finally{await browser.close()}
}finally{child.kill()}
