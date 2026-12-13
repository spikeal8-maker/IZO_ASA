// Same-origin synthetic fixture for exact desktop image result continuity.
export async function routeDesktopExactImageFixture(state, url, route, json) {
  if (state.targetedResult && url.pathname === '/api/jobs/qa-local-image') {
    state.localJobs=(state.localJobs||0)+1
    if (state.targetedResult==='missing-job') { await route.fulfill(json({detail:'Not found'},404)); return true }
    await route.fulfill(json({id:'qa-local-image',status:'completed',progress:100,resultImageId:'qa-target-image'})); return true
  }
  if (state.targetedResult && url.pathname === '/api/gallery/items') {
    if (state.localJobs && state.targetedResult==='stalled-gallery') {
      state.galleryHeld=true
      await new Promise(resolve=>{state.releaseGallery=resolve})
      await route.abort().catch(()=>undefined); return true
    }
    const old = {id:'qa-unrelated-image',url:'/phone-preview-placeholder.jpg?old=1', width:1024,height:1024,promptOriginal:'Unrelated prior work'}
    const fresh = {...old,id:'qa-target-image',url:'/phone-preview-placeholder.jpg?target=1',promptOriginal:'Current QA image'}
    await route.fulfill(json({items:state.localJobs&&state.targetedResult==='exact-history'?[old,fresh]:[old]})); return true
  }
  return false
}

export async function runDesktopExactImageScenario(browser, targetedResult, {webOrigin, installMocks, assert}) {
  const page=await browser.newPage({viewport:{width:1440,height:900}})
  const state={mobile:false,localEnabled:true,modelGets:0,dispatches:0,targetedResult}
  try {
    await installMocks(page,state)
    await page.goto(webOrigin+'/#text-to-image',{waitUntil:'networkidle'})
    await page.locator('.prompt-section textarea').first().fill('Current QA image')
    await page.getByRole('button',{name:/^Сгенерировать/}).click()
    if(targetedResult==='exact-history') {
      await page.getByRole('img',{name:'Результат генерации'}).and(page.locator('img[src*="target=1"]')).waitFor()
      assert(await page.locator('.preview-panel img[src*="old=1"]').count()===0,'latest unrelated history incorrectly shown as fresh result')
    } else {
      const error = targetedResult==='missing-job' ? 'Задача не найдена. Проверьте историю перед новым запуском.'
        : 'Задача завершилась, но файл пока не найден. Проверьте этот результат в истории.'
      await page.getByRole('alert').filter({hasText:error}).waitFor({timeout:9000})
      assert(await page.getByRole('button',{name:/^Сгенерировать/}).isEnabled(),'terminal failure or gallery timeout did not release the user')
      assert(await page.locator('.preview-panel img[src*="old=1"]').count()===0,'missing current file substituted an unrelated old image')
      if(targetedResult==='missing-job') assert(state.localJobs===1,'404 resumed status poll')
      if(targetedResult==='stalled-gallery') assert(state.galleryHeld,'fixture did not actually stall the gallery')
    }
    assert(state.localDispatches===1 && state.localJobs>=1,'single user request and owned status expected')
    console.log('DESKTOP_EXACT_IMAGE_RESULT_OK '+targetedResult)
  } finally { state.releaseGallery?.(); await page.close() }
}
