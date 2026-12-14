// The backend harness provides a disposable DB, real app routes and a synthetic Polza transport.
import assert from 'node:assert/strict'
import { chromium } from 'playwright'
import { preview } from 'vite'

const port = Number(process.argv[2]), width = Number(process.argv[3])
assert.ok(port > 0 && port <= 65535 && [390,1440].includes(width))
const mobile = width === 390
const server = await preview({ preview: { host: '127.0.0.1', port: 0, open: false } })
const base = 'http://127.0.0.1:' + server.httpServer.address().port
const errors = []
let actor = 'plus', commands = 0, polls = 0
const browser = await chromium.launch()
const page = await browser.newPage({ viewport:{width,height:mobile ? 844 : 920}, isMobile:mobile, hasTouch:mobile })
page.setDefaultTimeout(12500)
page.on('pageerror', err => errors.push(err.message))
await page.route('**/*', async route => {
  const req = route.request(), url = new URL(req.url()), path = url.pathname
  if (url.origin !== base) return route.abort()
  if (!path.startsWith('/api/')) return route.continue()
  const send = json => route.fulfill({ json })
  if (path === '/api/auth/bootstrap-v2') return send({installation_id:'qa', anonymous_id:'qa'})
  if (path === '/api/me-v2' || path === '/api/auth/session/refresh-v2') return send({
    internal_user_id:actor === 'mini' ? 'B' : 'A', account:{role:'user',plan:actor,token_balance:100}, profile:{display_name:'QA'} })
  if (path === '/api/phone/v1/platform' || path.startsWith('/api/polza/studio/')) {
    if (path.endsWith('/generate')) {
      assert.ok(req.headers()['idempotency-key'])
      commands++
    }
    if (path.includes('/poll/')) polls++
    const response = await route.fetch({url:'http://127.0.0.1:'+port+path, headers:{...req.headers(),'x-test-actor':actor}})
    if (!response.ok()) errors.push([path,response.status()])
    // Lose the response after admission. Only a history lookup may recover the receipt.
    if (path.endsWith('/generate') && commands === 6) return route.abort()
    return route.fulfill({ response })
  }
  return send({ok:true,items:[]})
})
const ui = page.locator('.creative')
const button = name => ui.getByRole('button',{name,exact:true})
const field = name => ui.getByLabel(name,{exact:true})
const go = kind => page.goto(base + (mobile ? '/phone/' : '/') + kind, { waitUntil:'networkidle' })
const start = ui.locator('.pzs-submit')
const png = { name:'view.png', mimeType:'image/png',
  buffer:Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64') }
const wav = Buffer.alloc(16044)
wav.write('RIFF')
wav.write('WAVEfmt ',8)
wav.write('data',36)
for (const [pos,value] of [[4,16036],[16,16],[24,8000],[28,16000],[40,16000]]) wav.writeUInt32LE(value,pos)
for (const [pos,value] of [[20,1],[22,1],[32,2],[34,16]]) wav.writeUInt16LE(value,pos)
const track = {name:'tone.wav',mimeType:'audio/wav',buffer:wav}

async function evidence(name) {
  const stage = await ui.locator('.cr-stage').boundingBox()
  assert.ok(stage && stage.width > 255 && stage.height > 258)
  if (process.env.POLZA_TEST_EVIDENCE) await page.screenshot({path:process.env.POLZA_TEST_EVIDENCE+'/'+name+'-'+width+'.png'})
  const overflow = await ui.evaluate(e => e.scrollWidth - e.clientWidth)
  assert.ok(overflow <= 1, 'Studio overflow: '+overflow)
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth+1))
}
async function receipt(count) {
  await ui.locator('.cr-items button').nth(count-1).waitFor()
  await ui.locator('.cr-items button').first().getByText(/Списано 2/).waitFor()
}
async function playback() {
  await button('Воспроизвести').click()
  await page.waitForFunction(()=>document.querySelector('.cr-visual audio')?.currentTime > .1)
  await button('Пауза').click()
  await field('Позиция').press('End')
  await page.waitForFunction(()=>document.querySelector('.cr-visual audio')?.currentTime > 1)
  await page.waitForFunction(()=>Number(document.querySelector('.cr-playback input')?.value) > 1)
}
try {
  await go('audio')
  await evidence('audio')
  await field('Модель').selectOption('fixture/pulse')
  await button('Пример').click()
  await button('Джаз').click()
  assert.match(await field('Описание трека').inputValue(),/Джаз/)
  await field('Описание трека').fill('Night\ntrain')
  await field('Модель').selectOption('fixture/echo')
  assert.equal(await field('Описание трека').inputValue(),'Night\ntrain')
  await field('Модель').selectOption('fixture/pulse')
  assert.match(await start.innerText(),/до 5 ток/)
  await evidence('music')
  await start.dblclick()
  await ui.getByText('Задание выполняется…',{exact:true}).waitFor()
  await page.reload()
  await receipt(1)
  assert.equal(commands,1)
  assert.equal(polls,1)
  await playback()
  await button('№ 2').click()
  assert.match(await ui.locator('.cr-caption a').getAttribute('href'),/-1\.mp3$/)
  await playback()
  await evidence('player')
  await button('Озвучка').click()
  await field('Текст для озвучки').fill('Добрый вечер')
  await start.click()
  await receipt(2)
  await playback()
  await button('В текст').click()
  await field('Запись речи').setInputFiles({...track,buffer:Buffer.from('invalid')})
  await ui.getByText(/Нужен WAV PCM/).waitFor()
  assert.ok(await start.isDisabled())
  await field('Запись речи').setInputFiles(track)
  await start.click()
  await receipt(3)
  assert.equal(await field('Расшифровка').inputValue(),'Тестовая запись')
  await button('Микс').click()
  await field('Первая дорожка').setInputFiles(track)
  assert.ok(await start.isDisabled())
  await field('Вторая дорожка').setInputFiles(track)
  await start.click()
  await receipt(4)
  await ui.locator('.cr-items button').last().click()
  await button('№ 2').waitFor()
  await ui.locator('summary').click()
  await ui.locator(mobile ? '.phone-audio-hold' : '.desktop-audio').waitFor()
  if (mobile) {
    await page.getByRole('button',{name:'Меню',exact:true}).tap()
    await page.getByRole('dialog').getByRole('button',{name:/3D-модели/}).tap()
    await page.waitForURL('**/phone/3d')
    await ui.getByRole('heading', { name:'3D-модели' }).waitFor()
    await page.waitForFunction(()=>document.querySelector('.phone-content')?.scrollTop === 0)
  } else await go('3d')
  await button('Показать сетку').waitFor()
  await evidence('model')
  await field('Описание модели').fill('Керамическая ваза')
  await start.click()
  await receipt(1)
  await ui.getByText('Скачать GLB').waitFor()
  await button('Показать сетку').waitFor()
  const canvas = ui.locator('.cr-canvas')
  const before = await canvas.screenshot()
  await canvas.press('ArrowRight')
  await button('Приблизить').click()
  assert.ok(!before.equals(await canvas.screenshot()))
  await button('Сбросить вид').click()
  await button('Показать сетку').click()
  assert.equal(await button('Показать сетку').getAttribute('aria-pressed'),'true')
  await button('По фото').click()
  await field('Вид спереди').setInputFiles({...png,buffer:Buffer.from('bad')})
  await ui.getByText('Не удалось прочитать изображение.').waitFor()
  assert.ok(await start.isDisabled())
  await field('Вид спереди').setInputFiles(png)
  await field('Вид слева').setInputFiles(png)
  await field('Вид сзади').setInputFiles(png)
  await button('Убрать файл · Вид слева').click()
  assert.ok(await start.isDisabled())
  await field('Вид слева').setInputFiles(png)
  await start.click()
  await receipt(2)
  await ui.getByText('Запуск не подтверждён.',{exact:false}).waitFor({state:'hidden'})
  assert.equal(await page.evaluate(()=>sessionStorage.getItem('izo.studio.pending.A.3d')),null)
  await page.reload()
  await receipt(2)
  await button('Приблизить').waitFor()
  const url = await ui.locator('.cr-caption a').getAttribute('href')
  assert.match(url,/-0\.glb$/)
  await evidence('model-result')
  actor = 'mini'
  await page.reload()
  await ui.getByText(/нет доступных моделей/i).waitFor()
  assert.equal(await ui.locator('.cr-items button').count(),0)
  assert.equal(await start.count(),0)
  await go('audio')
  await ui.getByText(/нет доступных моделей/i).waitFor()
  assert.equal(await ui.locator('.cr-items button').count(),0)
  assert.equal(await ui.locator('.cr-visual audio').count(),0)
  assert.equal(commands,6)
  assert.deepEqual(errors,[])
  console.log(width,'OK: music x2, voice, transcription, mix, text/photo to GLB, playback, history, owner change')
} catch(error) {
  console.error(errors,(await page.locator('body').innerText()).slice(-900))
  await evidence('failed').catch(()=>{})
  throw error
} finally {
  await browser.close()
  await new Promise(resolve=>server.httpServer.close(resolve))
}
