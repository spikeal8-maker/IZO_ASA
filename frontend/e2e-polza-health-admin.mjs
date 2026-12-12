// Isolated wallet status fixture: no provider contacts or paid paths.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { chromium } from 'playwright'
const origin = 'http://127.0.0.1:5284'
const preview = spawn(process.execPath, ['node_modules/vite/bin/vite.js', 'preview', '--host', '127.0.0.1', '--port', '5284', '--strictPort'], { stdio: 'ignore' })
const me = { internal_user_id:'qa-polza-health', profile:{display_name:'QA'}, account:{role:'admin',plan:'admin',token_balance:100} }
const wallet = {amount:'20',available:'0',reservedAmount:'20',spentAmount:'0'}
const snapshot = {configured:true,status:'SPENDABLE_ZERO',verified:true,stale:false,keyUsageRub:{limit_remaining:null},balanceRub:wallet,lastConfirmedBalanceRub:wallet,balanceObservedAt:'2026-12-12T08:25:00Z'}
let browser
try {
  for (let i=0; i<75; i++) {
    if (await fetch(origin).then(r=>r.ok,()=>false)) break
    if (i===74) throw Error('preview not ready')
    await new Promise(resolve=>setTimeout(resolve,200))
  }
  browser=await chromium.launch()
  for (const [width,variant] of [[1440,'zero'],[390,'stale'],[390,'older']]) {
    const page=await browser.newPage({viewport:{width,height:900}})
    await page.route('**/*', route=>{
      const url=new URL(route.request().url())
      if (url.origin!==origin) return route.abort()
      if (!url.pathname.startsWith('/api/')) return route.continue()
      const send=(json,status=200)=>route.fulfill({status,json})
      if (/\/api\/(me-v2|auth\/session\/refresh-v2)$/.test(url.pathname)) return send(me)
      if (url.pathname==='/api/auth/bootstrap-v2') return send({installation_id:'qa-polza-health',anonymous_id:'qa-polza-health'})
      if (url.pathname.endsWith('/polza/health')) {
        if (variant==='older') return send({},404)
        return send(variant==='zero'?snapshot:{...snapshot,status:'BALANCE_UNKNOWN',stale:true,balanceRub:{}})
      }
      if (url.pathname.endsWith('/polza/settings')) return send({configured:true,pricing:{revision:1,rows:[]}})
      if (url.pathname.endsWith('/polza/catalog')) return send({catalog:{revision:1,rows:[]}})
      if (url.pathname.endsWith('/polza/retail')) return send({ok:true,retail:{revision:'r1',rows:{}}})
      return send({},404)
    })
    await page.goto(origin+'/admin/models/polza')
    const panel=page.locator('.polza-health')
    await panel.locator('summary').click()
    if (variant==='zero') {
      await panel.getByText('Нет доступных средств', {exact:true}).waitFor()
      await panel.getByText('Без лимита',{exact:true}).waitFor()
      assert.equal(await panel.locator('tr').filter({hasText:'Доступно к трате'}).locator('td').innerText(),'0 ₽')
    } else if (variant==='stale') {
      await panel.getByText('Последний подтверждённый баланс:',{exact:false}).waitFor()
      assert.notEqual(await panel.locator('tr').filter({hasText:'Доступно к трате'}).locator('td').innerText(),'0 ₽')
    } else {
      await panel.getByText('Состояние провайдера ещё не развёрнуто', {exact:false}).waitFor()
      const connection = page.locator('article.polza-connection')
      await connection.getByRole('button',{name:'настройки'}).click()
      await connection.getByRole('button',{name:'Проверить ключ'}).waitFor()
    }
    await page.close()
  }
  console.log('POLZA_HEALTH_ADMIN_PASS desktop zero; phone stale and legacy')
} finally {
  await browser?.close()
  preview.kill()
}