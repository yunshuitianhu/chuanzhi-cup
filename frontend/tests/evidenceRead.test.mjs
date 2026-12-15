import test from 'node:test'
import assert from 'node:assert/strict'
globalThis.localStorage={getItem:()=>null,setItem:()=>{},removeItem:()=>{}}
const {api}=await import('../src/api/client.js')
const busy=()=>new Response(JSON.stringify({detail:'当前会话正在处理任务，请完成后再重试'}),{status:409})

test('证据只读请求短暂占用后重试成功',async()=>{
  let count=0
  globalThis.fetch=async()=>++count===1?busy():new Response('{"position":2}',{status:200})
  assert.equal((await api.evidenceRecord('controlled',2)).position,2)
  assert.equal(count,2)
})
test('过期证据直接拒绝，不因409而重试',async()=>{
  let count=0
  globalThis.fetch=async()=>{count++;return new Response('{"detail":"历史证据已过期"}',{status:409})}
  await assert.rejects(api.evidenceRecord('old',2),/已过期/)
  assert.equal(count,1)
})
test('播放器等待短暂读锁后显示真实模型缺失原因',async()=>{
  let count=0
  globalThis.fetch=async()=>++count===1?busy():new Response('{"detail":"请先运行模型"}',{status:400})
  await assert.rejects(api.riverPlayback(),/请先运行模型/)
  assert.equal(count,2)
})
test('持续占用有重试上限，写操作不重试',async()=>{
  let count=0
  globalThis.fetch=async()=>{count++;return busy()}
  await assert.rejects(api.reportEvidence('controlled'),/正在处理/)
  assert.equal(count,3)
  count=0
  await assert.rejects(api.setTargetClass('III'),/正在处理/)
  assert.equal(count,1)
})
test('取消播放器读取后不再发起重试',async()=>{
  const controller=new AbortController();let count=0
  globalThis.fetch=async()=>{count++;controller.abort();return busy()}
  await assert.rejects(api.riverPlayback('ammonia',controller.signal))
  assert.equal(count,1)
})
test('配准与播放器航段读取遇到临时忙重试，过期与其他错误不重试',async()=>{
  let count=0
  globalThis.fetch=async()=>++count===1?busy():new Response('{"status":"not_configured"}',{status:200})
  assert.equal((await api.cruiseAlignment()).status,'not_configured')
  assert.equal(count,2)
  count=0
  globalThis.fetch=async()=>++count===1?busy():new Response('{"start":0,"end":1}',{status:200})
  assert.equal((await api.playbackReference()).start,0)
  assert.equal(count,2)
  count=0
  globalThis.fetch=async()=>{count++;return busy()}
  await assert.rejects(api.cruiseAlignment(),/正在处理任务/)
  assert.equal(count,3)
  for(const [status,body] of [
    [409,{detail:'情景对照已更新，请重新运行并选择当前结果。'}],
    [409,{detail:'当前会话正在处理任务，请稍后重试'}],
    [500,{detail:'服务器错误'}],
  ]){
    count=0
    globalThis.fetch=async()=>{count++;return new Response(JSON.stringify(body),{status})}
    await assert.rejects(api.cruiseAlignment())
    assert.equal(count,1,JSON.stringify(body))
  }
})
test('并发只读加载串行执行，不同时抢占会话锁',async()=>{
  let active=0,maxActive=0
  const order=[]
  globalThis.fetch=async path=>{
    active++;maxActive=Math.max(maxActive,active);order.push(String(path))
    await new Promise(resolve=>setTimeout(resolve,20))
    active--;return new Response('{}',{status:200})
  }
  await Promise.all([
    api.questionContext('a'.repeat(32)),
    api.cruiseAlignment(),
    api.riverPlayback('ammonia'),
    api.playbackReference(),
  ])
  assert.equal(maxActive,1)
  assert.equal(order.length,4)
})
test('排队中的只读请求取消后不再发请求',async()=>{
  const started=[]
  let releaseFirst, firstStarted
  const startedSignal=new Promise(resolve=>{firstStarted=resolve})
  globalThis.fetch=async path=>{
    started.push(String(path))
    if(started.length===1){
      firstStarted()
      await new Promise(resolve=>{releaseFirst=resolve})
    }
    return new Response('{}',{status:200})
  }
  const first=api.cruiseAlignment()
  await startedSignal
  const controller=new AbortController()
  const second=api.riverPlayback('ammonia',controller.signal)
  controller.abort()
  releaseFirst()
  await first
  await assert.rejects(second,error=>error && error.name==='AbortError')
  assert.equal(started.filter(path=>path.includes('/river/playback')).length,0)
})
