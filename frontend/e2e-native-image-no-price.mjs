import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { chromium } from 'playwright'
import { platform } from './e2e-studio-availability.mjs'
const origin = 'http://127.0.0.1:5260', amount = /\d[\d.,]*\s*(?:\u20bd|\u0442\u043e\u043a|\u0442(?:\s|$))/iu
const model = {id:'server:local_flux_klein',label:'QA Flux Image',provider:'comfyui',modelProfile:'local_flux_klein',tokenHint:17,supportedResolutionIds:['sq-hd']}
const alt={id:'google/gemini-3.1-flash-image-preview',label:'Nano Banana 2 Preview',provider:'openrouter',modelProfile:'google/gemini-3.1-flash-image-preview',tokenHint:17,supportedResolutionIds:['sq-hd','wide-hd']}
const prices={models:[{id:alt.id,formats:[{id:'square',short:'1:1',supported:true,tokens:7},{id:'wide',short:'16:9',supported:true,tokens:9}]}]}
const row = {label:'QA Images',models:[model,alt],publishedModels:[model,alt],presets:{fast:model.id}}
const child = spawn(process.execPath,['node_modules/vite/bin/vite.js','preview','--host','127.0.0.1','--port','5260','--strictPort'],{env:{...process.env,FRONTEND_BUILD_LABEL:'qa-native-image-preview'},stdio:'ignore'})
let browser
try {
  for(let n=0; !(await fetch(origin).then(r=>r.ok).catch(()=>false)); n++){if(n>80||child.exitCode!==null)throw Error('preview not available');await new Promise(resolve=>setTimeout(resolve,150))}
  browser=await chromium.launch()
  for(const phone of [false,true]){
    const page=await browser.newPage({viewport:phone?{width:390,height:844}:{width:1440,height:920},isMobile:phone,hasTouch:phone,serviceWorkers:'block'});page.setDefaultTimeout(7000)
    await page.route('**/*', async r=>{
      const q=r.request(),u=new URL(q.url()),p=u.pathname,send=json=>r.fulfill({json})
      if(u.origin!==origin)return r.abort();if(!p.startsWith('/api/'))return r.continue()
      if(p.endsWith('bootstrap-v2'))return send({installation_id:'qa',anonymous_id:'qa'})
      if(p.endsWith('me-v2')||p.endsWith('refresh-v2'))return send({internal_user_id:'qa',account:{role:'user',plan:'plus',token_balance:100},profile:{display_name:'QA'}})
      if(p.endsWith('/platform'))return send(platform);if(p.endsWith('/model-access'))return send({ok:true,plan:'plus',openrouterPricing:prices,modes:{text_to_image:row,image_to_image:row}})
      assert(q.method()!=='POST'||p!=='/api/generate'||q.headers()['x-izo-image-quote-only']==='1');return send({ok:true,items:[]})
    })
    await page.goto(origin+(phone?'/phone/image':'/'))
    const picker=page.locator('.studio-quality');await picker.locator('.sq-pro').click();const option=picker.locator('option[value="server:local_flux_klein"]');await option.waitFor({state:'attached'});assert.doesNotMatch(await option.textContent(),amount)
    if(!phone){await page.locator('.image-mode-tabs').getByRole('tab',{name:/\u041f\u043e \u0444\u043e\u0442\u043e/}).click();await page.locator('.quality-pro-toggle').click();await page.locator('.studio-model-formats').waitFor();const cost=page.locator('.studio-model-row').filter({hasText:'Nano Banana 2'}).locator('.studio-model-cost');await cost.waitFor();assert.match(await cost.innerText(),/1:1.*16:9/);assert.doesNotMatch(await cost.innerText(),amount)}
    else await page.locator('.phone-image-prompt textarea').fill('A quiet field')
    const controls=page.locator(phone?'.phone-image-prompt button':'.studio-model-list, .studio-model-formats, .generate-button');assert((await controls.count())>0);assert.doesNotMatch((await controls.allTextContents()).join(' '),amount)
    console.log('native image controls no amount',phone?'phone':'desktop');await page.close()
  }
} finally {if(browser)await browser.close();child.kill()}
