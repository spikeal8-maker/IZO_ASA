import assert from 'node:assert/strict'
import { createHash, randomUUID } from 'node:crypto'
import { test } from 'node:test'
import { MODEL, videoPurchases } from './src/studio/polzaVideoPurchase.ts'

const price = { model: MODEL, fingerprint: 'a'.repeat(64), priceRub: '3.50', credits: 7 }
const account = 'persistent-owner'
const good = () => Response.json({ id: 'existing-owned-job' })
const unknown = () => Response.json({ detail: 'anything' }, {status: 503})
function harness(handler) {
  const values = new Map(), pending = new Map(), calls = []
  const storage = {
    getItem: k => values.get(k) ?? null,
    setItem: (k,v) => values.set(k,v),
    removeItem: k => values.delete(k),
  }
  const exclusive = async (k,fn) => {
    const next = (pending.get(k) || Promise.resolve()).catch(() => undefined).then(fn)
    pending.set(k,next)
    try { return await next } finally { if (pending.get(k) === next) pending.delete(k) }
  }
  const deps = { storage, exclusive, digest: async text => createHash('sha256').update(text).digest('hex'),
    uuid: randomUUID, send: async (body,headers) => { calls.push({body,headers}); return handler(calls.length) }}
  return {deps, calls, values}
}

test('lost reply survives app reload with same exact key and quote, no repeated purchase', async () => {
  const {deps,calls,values} = harness(n => n===1 ? unknown() : good())
  const a = videoPurchases(deps)
  assert.equal((await a.submit(account,'sunlit ocean',price)).state,'unknown')
  const original = a.read(account)
  assert.equal(original.state,'pending')
  assert.ok(!JSON.stringify([...values.values()]).includes('sunlit ocean'))
  const b = videoPurchases(deps)
  assert.equal((await b.submit(account,'changed prompt')).state,'restore_prompt')
  assert.equal(calls.length,1)
  assert.deepEqual(await b.submit(account,'sunlit ocean'),{state:'accepted',jobId:'existing-owned-job'})
  assert.deepEqual(calls[0],calls[1])
  assert.deepEqual(await videoPurchases(deps).submit(account,'sunlit ocean'),{state:'accepted',jobId:'existing-owned-job'})
  assert.equal(calls.length,2)
  assert.equal(await b.clearAccepted(account),true)
  assert.equal(b.read(account),null)
  assert.equal((await b.submit(account,'sunlit ocean')).state,'quote_required')
  await b.submit(account,'sunlit ocean',price)
  assert.notEqual(calls[2].headers['Idempotency-Key'],original.id)
})

test('only an exact pre-admission rejection releases an attempt', async () => {
  const {deps,calls} = harness(n => n===1
    ? Response.json({detail:'other'}, {status:422})
    : Response.json({detail:'POLZA_VIDEO_INVALID_REQUEST'}, {status:422}))
  const v=videoPurchases(deps)
  assert.equal((await v.submit(account,'sunlit ocean',price)).state,'unknown')
  assert.equal(await v.clearAccepted(account),false)
  assert.equal(v.read(account).state,'pending')
  assert.equal((await v.submit(account,'sunlit ocean')).state,'rejected')
  assert.equal(v.read(account),null)
  assert.equal(calls[0].headers['Idempotency-Key'],calls[1].headers['Idempotency-Key'])
})

test('competing desktop/phone submissions share profile storage and a successful receipt', async () => {
  const {deps,calls} = harness(good)
  const a=videoPurchases(deps),b=videoPurchases(deps)
  const replies=await Promise.all([a.submit(account,'same ocean',price),b.submit(account,'same ocean',price)])
  assert.equal(calls.length,1)
  assert.deepEqual(replies[0],replies[1])
  assert.notEqual(a.read(account).id,(await b.submit('other-owner','same ocean',price),b.read('other-owner').id))
  assert.equal(calls.length,2)
})

test('corrupt persisted attempt or write failure never starts a purchase', async () => {
  const {deps,calls} = harness(good)
  const v=videoPurchases({...deps,storage:{...deps.storage,setItem:()=>{throw new Error('disk blocked')}}})
  await assert.rejects(v.submit(account,'sunlit ocean',price),/disk blocked/)
  assert.equal(calls.length,0)
  deps.storage.setItem('izo:video-purchase:v1:'+account,'{')
  const v2=videoPurchases(deps)
  await assert.rejects(v2.submit(account,'sunlit ocean',price), SyntaxError)
  assert.equal(calls.length,0)
})

test('recovery cannot open a new purchase even with a current quote', async () => {
  const {deps,calls} = harness(n => n===1 ? unknown() : good())
  const v=videoPurchases(deps)
  assert.equal((await v.submit(account,'sunlit ocean',price,true)).state,'quote_required')
  assert.equal(calls.length,0)
  assert.equal((await v.submit(account,'sunlit ocean',price)).state,'unknown')
  assert.equal((await v.submit(account,'sunlit ocean',undefined,true)).state,'accepted')
  assert.deepEqual(calls[0],calls[1])
})

test('all ASCII controls are rejected before creating a request', async () => {
  const {deps,calls} = harness(good)
  const v=videoPurchases(deps)
  for(const n of [...Array.from({length:32},(_,i)=>i),127]) {
    await assert.rejects(v.submit(account,'sun'+String.fromCharCode(n)+'lit',price),/Invalid video description/)
  }
  assert.equal(v.read(account),null)
  assert.equal(calls.length,0)
  assert.equal((await v.submit(account,'sunlit ocean',price)).state,'accepted')
})
