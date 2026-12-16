import test from 'node:test'
import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import {pathToFileURL,fileURLToPath} from 'node:url'
import {createRequire} from 'node:module'

const project=fileURLToPath(new URL('../../',import.meta.url))
const require=createRequire(pathToFileURL(project+'/frontend/package.json'))
const {parse,compileScript}=await import(pathToFileURL(require.resolve('@vue/compiler-sfc')).href)
const vueURL=pathToFileURL(project+'/frontend/node_modules/vue/dist/vue.runtime.esm-bundler.js').href
const {createRenderer,nextTick,reactive}=await import(vueURL)
const renderer=createRenderer({
  createElement:tag=>({tag,children:[]}),createText:text=>({text}),createComment:text=>({text}),
  insert(node,parent){parent.children.push(node)},remove(){},setText(){},setElementText(){},
  parentNode:()=>null,nextSibling:()=>null,patchProp(){},
})
const settle=async()=>{await nextTick();await new Promise(resolve=>setImmediate(resolve));await nextTick()}
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return {promise,resolve,reject}}
let serial=0
globalThis.__riverReadMocks={}

async function mount(component,api,store,props=component==='CruiseAlignment.vue'?{revision:1}:undefined){
  const key='river-read-'+(++serial)
  globalThis.__riverReadMocks[key]={api,store}
  const {descriptor}=parse(await readFile(project+'/frontend/src/components/'+component,'utf8'))
  const compiled=compileScript(descriptor,{id:key}).content
  const fixture='data:text/javascript,'+encodeURIComponent(
    `const state=globalThis.__riverReadMocks[${JSON.stringify(key)}];`+
    'export const api=state.api;'+
    'export const useSessionStore=()=>state.store;'+
    'export const useRoute=()=>({hash:""});'+
    'export const RouterLink={render:()=>null};'+
    'export const numberText=value=>String(value);'+
    'export const playbackClock=()=>({start(){},stop(){}});'+
    'export const peakTrailFrame=()=>0;'+
    'export const chartLabelSize=()=>16;'+
    'export const CLOCK_CORRECTION_NOTE="时钟修正按“记录时间＋修正秒数”计算：正值把记录时间向后移，负值向前移。";'+
    'export const CLOCK_CORRECTION_EXAMPLES="仪器钟偏慢 N 秒填 +N；仪器钟偏快 N 秒填 −N。";'+
    'export default {render:()=>null};')
  const clockURL=pathToFileURL(project+'/frontend/src/utils/clockCorrection.js').href
  const code=compiled.replace(/from ['"]([^'"]+)['"]/g,(_match,dependency)=>
    'from '+JSON.stringify(dependency==='vue'?vueURL:dependency==='../utils/clockCorrection'?clockURL:fixture))
  const {default:Component}=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64')+'#'+key)
  Component.render=()=>null
  const app=renderer.createApp(Component,props),vm=app.mount({children:[]})
  await settle()
  return {state:vm.$.setupState,app,done(){app.unmount();delete globalThis.__riverReadMocks[key]}}
}

function store(){
  return reactive({ready:true,loading:false,chatRunning:false,switchingProject:false,workspaceRevision:1,
    projectState:{current:{id:'project-a'}},questionContext:null,investigations:[],refreshStatus:async()=>{},
    status:{has_data:true,analysis_revision:1,results_revision:1}})
}

test('配准迟到旧项目响应在切换后不覆盖新项目，且旧请求被取消',async()=>{
  const s=store(),signals=[]
  const first=deferred(),second=deferred()
  let count=0
  const api={
    cruiseAudit:async()=>({records:5,first_time:'2026-01-01T00:00:00+00:00'}),
    cruiseAlignment:signal=>{signals.push(signal);return ++count===1?first.promise:second.promise},
  }
  const view=await mount('CruiseAlignment.vue',api,s)
  try{
    assert.equal(count,1)
    s.workspaceRevision=2
    await settle()
    assert.equal(count,2)
    assert.equal(signals[0].aborted,true)
    first.resolve({config:{reference_path:[[0,0],[0,1]],model_origin:'2026-01-01T00:00:00+00:00',
      monitoring_timezone:'Asia/Shanghai',time_offset_s:0,max_distance_m:50,ambiguity_m:5,max_speed_mps:10,
      confirmed:true,reference_note:'旧项目',constituent:'ammonia'},
      summary:{matched:1,records:5,excluded:4,notice:'old'}})
    await settle()
    assert.equal(view.state.result,null)
    assert.equal(view.state.error,'')
    second.resolve({config:{reference_path:[[0,0],[0,2]],model_origin:'2026-01-02T00:00:00+00:00',
      monitoring_timezone:'Asia/Shanghai',time_offset_s:0,max_distance_m:50,ambiguity_m:5,max_speed_mps:10,
      confirmed:true,reference_note:'新项目',constituent:'ammonia'},
      summary:{matched:3,records:5,excluded:2,notice:'new'}})
    await settle()
    assert.equal(view.state.result.summary.matched,3)
    assert.match(view.state.note,/新项目/)
  }finally{view.done()}
})

test('配准迟到旧项目失败在切换后不写入错误提示',async()=>{
  const s=store(),signals=[]
  const first=deferred(),second=deferred()
  let count=0
  const api={
    cruiseAudit:async()=>({records:5,first_time:'2026-01-01T00:00:00+00:00'}),
    cruiseAlignment:signal=>{signals.push(signal);return ++count===1?first.promise:second.promise},
  }
  const view=await mount('CruiseAlignment.vue',api,s)
  try{
    assert.equal(count,1)
    s.workspaceRevision=2
    await settle()
    assert.equal(count,2)
    first.reject(new Error('旧项目临时忙'))
    await settle()
    assert.equal(view.state.error,'')
    second.resolve({config:null,summary:{matched:0,records:0,excluded:0,notice:'新'}})
    await settle()
    assert.equal(view.state.error,'')
  }finally{view.done()}
})

test('污染模拟未完成时阻止配准提交并保留已填内容，完成后可提交',async()=>{
  const s=store()
  let saveCalls=0
  const api={
    cruiseAudit:async()=>({records:5,first_time:'2026-01-01T00:00:00+00:00'}),
    cruiseAlignment:async()=>({config:null,summary:{matched:0,records:0,excluded:0,notice:'n'}}),
    cruiseSuggestions:async()=>({records:5,candidates:[{start:0,end:4,records:5,length_m:100,reason:'ok'}],notice:'n',direction_confirmed:false}),
    setCruiseAlignment:async()=>{saveCalls++;return {config:{},summary:{matched:2,records:5,excluded:3,notice:'n'}}},
  }
  const view=await mount('CruiseAlignment.vue',api,s,{revision:null,modelBusy:false})
  try{
    await settle()
    assert.equal(view.state.pollutionMissing,true)
    assert.equal(view.state.suggestedSegments.length,1)
    view.state.path='[[0,0],[0,1]]';view.state.note='受控参考线';view.state.origin='2026-01-01T00:00:00+00:00';view.state.confirmed=true
    await view.state.run()
    assert.equal(saveCalls,0)
    assert.equal(view.state.path,'[[0,0],[0,1]]')
    view.done()
    const ready=await mount('CruiseAlignment.vue',api,s,{revision:{'峰值浓度_mgL':1},modelBusy:false})
    try{
      await settle()
      assert.equal(ready.state.pollutionMissing,false)
      ready.state.path='[[0,0],[0,1]]';ready.state.note='受控参考线';ready.state.origin='2026-01-01T00:00:00+00:00';ready.state.confirmed=true
      await ready.state.run()
      assert.equal(saveCalls,1)
    }finally{ready.done()}
  }finally{try{view.done()}catch{}}
})

test('推荐片段预览只读，点击人工确认才填入起止且保持船行方向',async()=>{
  const s=store()
  const previews=[]
  const api={
    cruiseAudit:async()=>({records:9,first_time:'2026-01-01T00:00:00+00:00'}),
    cruiseAlignment:async()=>({config:null,summary:{matched:0,records:0,excluded:0,notice:'n'}}),
    cruiseSuggestions:async()=>({records:9,candidates:[{start:2,end:6,records:5,length_m:120,reason:'通过检查'}],notice:'n',direction_confirmed:false}),
    cruiseReference:async params=>{previews.push(params);return {reference_path:[[30,120],[30.001,120]],notice:'非流向'}},
    setCruiseAlignment:async()=>{throw new Error('不应提交')},
  }
  const view=await mount('CruiseAlignment.vue',api,s,{revision:1,modelBusy:false})
  try{
    await settle()
    view.state.start=0;view.state.end=8;view.state.reverse=true
    const item=view.state.suggestedSegments[0]
    await view.state.previewSegment(item)
    assert.deepEqual(previews,[{start:2,end:6,reverse:false}])
    // 预览不改写表单与确认状态
    assert.equal(view.state.start,0);assert.equal(view.state.end,8);assert.equal(view.state.reverse,true)
    assert.equal(view.state.preview.start,2)
    view.state.usePreview()
    assert.equal(view.state.start,2);assert.equal(view.state.end,6);assert.equal(view.state.reverse,false)
    assert.equal(view.state.preview,null)
  }finally{view.done()}
})

test('保存配准等待读取时提示、保留输入、防重复提交且只写一次',async()=>{
  const s=store()
  const pendingSave=deferred()
  let saveCalls=0,captured=null,waitingCalls=0
  const api={
    cruiseAudit:async()=>({records:5,first_time:'2026-01-01T00:00:00+00:00'}),
    cruiseAlignment:async()=>({config:null,summary:{matched:0,records:0,excluded:0,notice:'n'}}),
    setCruiseAlignment:(payload,signal,onWaiting)=>{
      saveCalls++;captured={payload,signal}
      if(onWaiting){waitingCalls++;onWaiting()}
      return pendingSave.promise
    },
  }
  const view=await mount('CruiseAlignment.vue',api,s)
  try{
    await settle()
    view.state.path='[[0,0],[0,1]]'
    view.state.note='受控参考线'
    view.state.origin='2026-01-01T00:00:00+00:00'
    view.state.confirmed=true
    const first=view.state.run()
    const duplicate=view.state.run()
    await settle()
    assert.equal(saveCalls,1)
    assert.equal(waitingCalls,1)
    assert.equal(view.state.saveWaiting,true)
    assert.equal(view.state.saving,true)
    assert.equal(view.state.error,'')
    assert.equal(view.state.path,'[[0,0],[0,1]]')
    assert.equal(view.state.note,'受控参考线')
    assert.equal(view.state.confirmed,true)
    pendingSave.resolve({config:{reference_path:[[0,0],[0,1]]},summary:{matched:2,records:5,excluded:3,notice:'n'}})
    await first;await duplicate;await settle()
    assert.equal(saveCalls,1)
    assert.equal(view.state.saveWaiting,false)
    assert.equal(view.state.saving,false)
    assert.equal(view.state.result.summary.matched,2)
    assert.equal(view.state.path,'[[0,0],[0,1]]')
    assert.equal(view.state.note,'受控参考线')
  }finally{view.done()}
})

test('切项目时等待中的配准保存被取消且不写入旧结果',async()=>{
  const s=store()
  const pendingSave=deferred(),secondLoad=deferred()
  let saveCalls=0,loadCalls=0,signal=null
  const api={
    cruiseAudit:async()=>({records:5,first_time:'2026-01-01T00:00:00+00:00'}),
    cruiseAlignment:async()=>{
      loadCalls++
      return loadCalls===1?{config:null,summary:{matched:0,records:0,excluded:0,notice:'n'}}:secondLoad.promise
    },
    setCruiseAlignment:(payload,valueSignal,onWaiting)=>{
      saveCalls++;signal=valueSignal;onWaiting?.();return pendingSave.promise
    },
  }
  const view=await mount('CruiseAlignment.vue',api,s)
  try{
    await settle()
    view.state.path='[[0,0],[0,1]]';view.state.note='受控参考线'
    view.state.origin='2026-01-01T00:00:00+00:00';view.state.confirmed=true
    const pending=view.state.run()
    await settle()
    assert.equal(saveCalls,1)
    assert.equal(view.state.saveWaiting,true)
    s.workspaceRevision=2
    await settle()
    assert.equal(signal.aborted,true)
    assert.equal(view.state.saveWaiting,false)
    assert.equal(view.state.saving,false)
    pendingSave.resolve({config:{reference_path:[[0,0],[0,1]]},summary:{matched:9,records:9,excluded:0,notice:'old'}})
    await pending;await settle()
    assert.equal(view.state.result,null)
    assert.equal(view.state.error,'')
  }finally{view.done()}
})

test('配准保存遇会话忙不自动重试并提示等待保留输入',async()=>{
  const s=store()
  let saveCalls=0
  const api={
    cruiseAudit:async()=>({records:5,first_time:'2026-01-01T00:00:00+00:00'}),
    cruiseAlignment:async()=>({config:null,summary:{matched:0,records:0,excluded:0,notice:'n'}}),
    setCruiseAlignment:async()=>{
      saveCalls++
      const error=new Error('当前会话正在处理任务，请完成后再重试')
      error.status=409
      throw error
    },
  }
  const view=await mount('CruiseAlignment.vue',api,s)
  try{
    await settle()
    view.state.path='[[0,0],[0,1]]';view.state.note='受控参考线'
    view.state.origin='2026-01-01T00:00:00+00:00';view.state.confirmed=true
    await view.state.run();await settle()
    assert.equal(saveCalls,1)
    assert.match(view.state.error,/已保留填写内容/)
    assert.match(view.state.error,/稍候/)
    assert.equal(view.state.saving,false)
    assert.equal(view.state.saveWaiting,false)
    assert.equal(view.state.path,'[[0,0],[0,1]]')
    assert.equal(view.state.note,'受控参考线')
    assert.equal(view.state.confirmed,true)
  }finally{view.done()}
})

test('回放在项目切换后取消旧读取并只接纳新项目结果',async()=>{
  const s=store(),signals=[]
  const first=deferred(),second=deferred()
  let count=0
  const api={
    riverPlayback:(constituent,signal)=>{signals.push(signal);return ++count===1?first.promise:second.promise},
  }
  const view=await mount('PollutionPlayback.vue',api,s)
  try{
    assert.equal(count,1)
    const oldSignal=signals[0]
    s.workspaceRevision=2
    await settle()
    assert.equal(count,2)
    assert.equal(oldSignal.aborted,true)
    first.resolve({times:[0,1],concentrations:[[1,1],[1,2]],source:{},label:'旧'})
    await settle()
    assert.equal(view.state.result,null)
    assert.equal(view.state.error,'')
    second.resolve({times:[0],concentrations:[[2]],source:{},label:'新'})
    await settle()
    assert.equal(view.state.result.label,'新')
  }finally{view.done()}
})
