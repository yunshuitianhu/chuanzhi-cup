import test from 'node:test'
import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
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
test('保存配准等待在途只读加载结束，只发送一次写请求',async()=>{
  const order=[]
  let releaseRead
  globalThis.fetch=async(path,options)=>{
    if(path.includes('/river/playback')){
      order.push('start playback')
      await new Promise(resolve=>{releaseRead=resolve})
      order.push('end playback');return new Response('{}',{status:200})
    }
    if(path==='/api/river/alignment' && options.method==='POST'){
      order.push('POST alignment');return new Response('{"ok":true}',{status:200})
    }
    throw Error('unexpected '+path)
  }
  const read=api.riverPlayback('ammonia')
  await new Promise(resolve=>setImmediate(resolve))
  let waiting=0
  const write=api.setCruiseAlignment({},undefined,()=>{waiting++;order.push('waiting')})
  await new Promise(resolve=>setImmediate(resolve))
  assert.equal(waiting,1)
  assert.equal(order.includes('POST alignment'),false)
  releaseRead()
  await read
  assert.equal((await write).ok,true)
  assert.equal(order.filter(item=>item==='POST alignment').length,1)
  assert.ok(order.indexOf('end playback')<order.indexOf('POST alignment'))
})
test('等待读取时取消配准保存不发出写请求',async()=>{
  let releaseRead,started=0
  globalThis.fetch=async path=>{
    if(path.includes('/river/playback')){
      started++;await new Promise(resolve=>{releaseRead=resolve});return new Response('{}',{status:200})
    }
    throw Error('unexpected '+path)
  }
  const read=api.riverPlayback('ammonia')
  await new Promise(resolve=>setImmediate(resolve))
  const controller=new AbortController()
  let waiting=0
  const write=api.setCruiseAlignment({},controller.signal,()=>{waiting++})
  controller.abort()
  releaseRead()
  await read
  await assert.rejects(write,error=>error && error.name==='AbortError')
  assert.equal(waiting,1)
  assert.equal(started,1)
})
test('配准保存遇临时忙不自动重试写操作',async()=>{
  let count=0
  globalThis.fetch=async()=>{count++;return busy()}
  await assert.rejects(api.setCruiseAlignment({}),/正在处理任务/)
  assert.equal(count,1)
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

test('证据全族读接口持续忙时都只重试到上限并抛出原409，过期不重试，写确认不重试',async()=>{
  for(const [name,call] of [
    ['reportEvidence',()=>api.reportEvidence('controlled')],
    ['evidenceRows',()=>api.evidenceRows('controlled','fact-1',0)],
    ['evidenceRecord',()=>api.evidenceRecord('controlled',2)],
    ['evidenceTool',()=>api.evidenceTool('controlled','tool-1')],
    ['analysisCards',()=>api.analysisCards('controlled')],
  ]){
    let count=0
    globalThis.fetch=async()=>{count++;return busy()}
    await assert.rejects(call(),/正在处理/,name)
    assert.equal(count,3,name+' 持续忙应重试至上限3次')
    count=0
    globalThis.fetch=async()=>{count++;return new Response(JSON.stringify({detail:'历史证据已过期，请重新分析生成当前证据。'}),{status:409})}
    await assert.rejects(call(),/已过期/,name)
    assert.equal(count,1,name+' 过期不重试')
  }
  let count=0
  globalThis.fetch=async()=>{count++;return busy()}
  await assert.rejects(api.confirmAnalysisCard('controlled','card-1',{}),/正在处理/)
  assert.equal(count,1,'证据确认写操作不重试')
})


test('证据视图在临时忙失败后有明确恢复入口，且过期不显示“任务占用已结束”入口',async()=>{
  const report=await readFile(new URL('../src/components/ReportEvidence.vue',import.meta.url),'utf8')
  assert.match(report,/任务占用已结束，重新核对证据/)
  assert.match(report,/busyRetry\.value=e\.status===409 && \(e\.payload\?\.detail\|\|''\)\.includes\('当前会话正在处理任务'\)/)
  // 过期证据的错误文案不含“当前会话正在处理任务”，不会显示临时忙恢复入口
  assert.equal('历史证据已过期，请重新分析生成当前证据。'.includes('当前会话正在处理任务'),false)
  const cards=await readFile(new URL('../src/components/AnalysisCards.vue',import.meta.url),'utf8')
  assert.match(cards,/重试加载卡片/)
  assert.match(cards,/重新读取该证据/)
  assert.match(cards,/async function retryInline/)
})
