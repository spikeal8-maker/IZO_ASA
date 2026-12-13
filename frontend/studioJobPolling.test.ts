import test from 'node:test'
import assert from 'node:assert/strict'
import { exactStudioResult, pollStudioImageJob } from './src/studio/studioJobPolling.ts'
const pause = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))

test('matching gallery results never substitute a previous image', () => {
  const items = [{id:'old',url:'old.png'},{id:'exact',resultImageId:'new',url:'new.png'}]
  assert.equal(exactStudioResult(items,'new')?.url,'new.png')
  assert.equal(exactStudioResult(items,undefined),undefined)
  assert.equal(exactStudioResult(items,'missing'),undefined)
})

test('one request is in flight, wrong ID ignored and terminal result ends the poll', async () => {
  let reads=0, busy=0, peak=0
  const received:string[]=[]
  const end=await new Promise<boolean>(resolve=>{
    const timeout=setTimeout(()=>{stop(); resolve(false)},2000)
    const stop=pollStudioImageJob('correct',async()=>{
      reads++; peak=Math.max(peak,++busy)
      await pause(9); busy--
      return {id:reads===1?'unrelated':'correct',status:reads===3?'completed':'running'}
    },async(next)=>{
      received.push(next.status)
      if(next.status==='completed'){clearTimeout(timeout);resolve(true);return false}
      return true
    },1)
  })
  assert.equal(end,true)
  await pause(12)
  assert.equal(peak,1)
  assert.equal(reads,3)
  assert.deepEqual(received,['running','completed'])
})

test('a late response after cleanup cannot replace the preview', async () => {
  let receive:(v:{id:string;status:string})=>void=()=>undefined
  let applied=0
  let selectedSignal:AbortSignal|undefined
  const start=new Promise<void>(resolve=>{
    const stop=pollStudioImageJob('old',signal=>{
      selectedSignal=signal
      return new Promise(res=>{receive=res;resolve()})
    },async()=>{applied++;return true},1)
    startCleanup=stop
  })
  await start
  startCleanup()
  receive({id:'old',status:'completed'})
  await pause(10)
  assert.equal(selectedSignal?.aborted,true)
  assert.equal(applied,0)
})
let startCleanup:()=>void=()=>undefined
