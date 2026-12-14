// UI-level acceptance with an isolated fake admin API. No provider or real credentials.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const port = '5273'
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
import {readFile} from 'node:fs/promises'
const fake=(i)=>({id:'polza:fixture/'+i,upstreamId:'fixture/'+i,name:'Fixture '+i,group:'3d',modelType:'3d',
  currency:'RUB',catalogSupplierRates:[{unit:'tier_parameter',conditions:['texture=HD'],amount:'24.2944'}]})
const rows=process.env.POLZA_TEST_ROWS?JSON.parse(await readFile(process.env.POLZA_TEST_ROWS,'utf8')):Array.from({length:377},(_,i)=>fake(i))
// Exercise saved preferences for a future model without a confirmed profile.
const target=rows.find(row=>row.group==='3d'&&!row.studioInput)??rows.find(row=>row.group==='3d')
let simulateUnavailable=false
const archive=[{...fake(901),archived:true}]
try{
  await ready()
  const browser=await chromium.launch()
  try{
    for(const viewport of [{width:1440,height:940},{width:390,height:844}]){
      const page=await browser.newPage({viewport})
      page.setDefaultTimeout(15000)
      const selections=Object.fromEntries([...rows,...archive].map(row=>[row.upstreamId,{enabled:false,plans:[],revision:'a',changed:false}]))
      const routedModels=rows.filter(row=>row.catalogChatRoute).map(row=>row.id)
      let writes=0,unexpected=0
      await page.route('**/*',route=>{
        const req=route.request(),url=new URL(req.url()),path=url.pathname
        if(url.origin!==origin)return route.abort()
        if(!path.startsWith('/api/'))return route.continue()
        const send=json=>route.fulfill({json})
        if(path==='/api/auth/bootstrap-v2')return send({installation_id:'qa',anonymous_id:'qa'})
        if(path==='/api/me-v2'||path.endsWith('session/refresh-v2'))return send({internal_user_id:'qa',account:{role:'admin',plan:'business'},profile:{display_name:'QA'}})
        if(path.endsWith('/polza/settings'))return send({configured:true,targetMarginBps:4000,pricing:{revision:1,rows:[]}})
        if(path.endsWith('/polza/catalog'))return send({catalog:{revision:1,rows,lastError:null}})
        if(path.endsWith('/polza/retail'))return send({ok:true,retail:{revision:'r',rows:{}},routedModels})
        if(path.endsWith('/polza/catalog-access')){
          if(req.method()==='GET')return send({selections,archive,catalogRevision:1,autoRefresh:true,catalogChat:true})
          assert.deepEqual(req.postDataJSON(),{model:target.upstreamId,revision:'a',enabled:true,plans:['plus','business']})
          writes++
          return send(selections[target.upstreamId]={enabled:true,plans:['plus','business'],revision:'b',changed:false})
        }
        if(path.endsWith('/image-policy')||path.endsWith('/video-policy'))return send({model:path.endsWith('/video-policy')?'polza:grok-imagine-video-1-5':url.searchParams.get('model')||'polza:bytedance/seedream-4',maximumKnownRub:'3.0375',policy:{enabled:false,plans:[],retailRub:'',creditRub:'',supplierCapRub:''},revision:'a',supplierRub:'3.00',routeReady:true})
        if(path.endsWith('/studio-policy'))return send({models:Object.fromEntries(rows.filter(r=>r.studioInput&&(!simulateUnavailable||r!==target)).map(r=>[r.upstreamId,
          {enabled:false,plans:[],revision:'1',current:false,quote:{cost:r.studioCostRub,retail:'50.00',tokens:10,margin:4000}}])),runtime:'disabled'})
        if(path.endsWith('/generate')||req.method()==='PUT')unexpected++
        return send({ok:true})
      })
      const visit=async()=>page.goto(origin+'/admin/models/polza?polzaType=all',{waitUntil:'networkidle'})
      simulateUnavailable=false
      await visit()
      const table=page.locator('.polza-text-table')
      const rendered=table.locator('tbody tr:not(.polza-group-row)')
      assert.equal(await rendered.count(),rows.length)
      const missing=await rendered.evaluateAll(list=>list.filter(row=>!row.querySelector('input[type=checkbox]')||row.querySelectorAll('.tier-checks input').length<4||!/[0-9]/.test(row.querySelector('.polza-cell-buy')?.textContent||'')).map(row=>row.cells[0].innerText))
      assert.deepEqual(missing,[])
      if(routedModels.length)assert.ok(await table.locator('.tier-checks input[aria-label^="Тариф admin"]').count()>=routedModels.length)
      if(target.studioInput){
        assert.equal(await table.getByLabel('Применить: '+target.name,{exact:true}).count(),1)
        simulateUnavailable=true
        await visit()
      }
      const search=page.getByLabel('Поиск по каталогу')
      await search.fill(target.upstreamId)
      await table.locator('.polza-cell-sell').getByText(/Ориентир/).first().waitFor()
      await page.getByLabel('Выбрать: '+target.name,{exact:true}).check()
      const save=page.getByLabel('Сохранить выбор: '+target.name,{exact:true})
      assert.ok(await save.isDisabled())
      for(const plan of ['plus','business'])await page.getByLabel('Тариф '+plan+': '+target.name,{exact:true}).check()
      await save.click()
      await page.getByText('Выбрана · показ приостановлен').waitFor()
      await visit()
      await search.fill(target.upstreamId)
      assert.ok(await page.getByLabel('Тариф business: '+target.name,{exact:true}).isChecked())
      assert.ok(!await page.getByLabel('Тариф pro: '+target.name,{exact:true}).isChecked())
      await save.scrollIntoViewIfNeeded()
      await page.evaluate(()=>window.scrollBy(0,120))
      if(process.env.POLZA_TEST_EVIDENCE)await page.screenshot({path:process.env.POLZA_TEST_EVIDENCE+'/selection-'+viewport.width+'.png'})
      await page.locator('.polza-tabs').getByRole('button',{name:/^Все \(/}).click()
      await page.locator('.pz-batch').getByLabel('Состояние').selectOption('priced')
      await page.getByRole('button',{name:'Архив (1)'}).click()
      await page.getByText('Fixture 901',{exact:true}).waitFor()
      assert.equal(writes,1)
      assert.equal(unexpected,0)
      console.log(viewport.width,rows.length,'rows with prices and plan controls',routedModels.length,'eligible chats. Plus+Business persisted. Archive OK. No paid calls.')
      await page.close()
    }
  }finally{await browser.close()}
}finally{child.kill()}
