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

async function mount(component,api,store){
  const key='river-read-'+(++serial)
  globalThis.__riverReadMocks[key]={api,store}
  const {descriptor}=parse(await readFile(project+'/frontend/src/components/'+component,'utf8'))
  const compiled=compileScript(descriptor,{id:key}).content
  const fixture='data:text/javascript,'+encodeURIComponent(
    `const state=globalThis.__riverReadMocks[${JSON.stringify(key)}];`+
    'export const api=state.api;'+
    'export const useSessionStore=()=>state.store;'+
    'export const numberText=value=>String(value);'+
    'export const playbackClock=()=>({start(){},stop(){}});'+
    'export const peakTrailFrame=()=>0;'+
    'export default {render:()=>null};')
  const code=compiled.replace(/from ['"]([^'"]+)['"]/g,(_match,dependency)=>
    'from '+JSON.stringify(dependency==='vue'?vueURL:fixture))
  const {default:Component}=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64')+'#'+key)
  Component.render=()=>null
  const app=renderer.createApp(Component),vm=app.mount({children:[]})
  await settle()
  return {state:vm.$.setupState,app,done(){app.unmount();delete globalThis.__riverReadMocks[key]}}
}

function store(){
  return reactive({ready:true,loading:false,chatRunning:false,switchingProject:false,workspaceRevision:1,
    projectState:{current:{id:'project-a'}},questionContext:null,investigations:[],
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
