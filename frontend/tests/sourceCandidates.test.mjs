import test from 'node:test'
import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import {pathToFileURL,fileURLToPath} from 'node:url'
import {createRequire} from 'node:module'
import {createHash} from 'node:crypto'

const project=fileURLToPath(new URL('../../',import.meta.url))
const require=createRequire(pathToFileURL(project+'/frontend/package.json'))
const {parse,compileScript}=await import(pathToFileURL(require.resolve('@vue/compiler-sfc')).href)
const vueURL=pathToFileURL(project+'/frontend/node_modules/vue/dist/vue.runtime.esm-bundler.js').href
const {createRenderer,nextTick,reactive,h}=await import(vueURL)
const {candidateInputDigest,previewMatches,isSyntheticStatus,candidateStatusLabels}=await import(pathToFileURL(project+'/frontend/src/utils/sourceCandidates.js').href)
const sha=text=>createHash('sha256').update(text||'','utf8').digest('hex')
const EMPTY=sha('')
const renderer=createRenderer({
  createElement:tag=>({tag,children:[]}),createText:text=>({text}),createComment:text=>({text}),
  insert(node,parent){parent.children.push(node)},remove(){},setText(){},setElementText(){},
  parentNode:()=>null,nextSibling:()=>null,patchProp(){},
})
const settle=async()=>{await nextTick();await new Promise(resolve=>setImmediate(resolve));await nextTick()}
const waitFor=async(predicate,ms=300)=>{const end=Date.now()+ms;while(!predicate()){if(Date.now()>end)throw new Error('waitFor timeout');await new Promise(resolve=>setTimeout(resolve,5))}}
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return {promise,resolve,reject}}
let serial=0
globalThis.__sourceCandidateMocks={}

async function mount(api,store,props={}){
  const key='source-candidate-'+(++serial)
  const state=reactive({...props})
  globalThis.__sourceCandidateMocks[key]={api,store}
  const {descriptor}=parse(await readFile(project+'/frontend/src/components/SourceCandidates.vue','utf8'))
  const compiled=compileScript(descriptor,{id:key}).content
  const fixture='data:text/javascript,'+encodeURIComponent(
    `const state=globalThis.__sourceCandidateMocks[${JSON.stringify(key)}];`+
    'export const api=state.api;'+
    'export const useSessionStore=()=>state.store;'+
    'export const RouterLink={render:()=>null};'+
    'export default {render:()=>null};')
  const utilsURL=pathToFileURL(project+'/frontend/src/utils/sourceCandidates.js').href
  const code=compiled.replace(/from ['"]([^'"]+)['"]/g,(_match,dependency)=>{
    const target=dependency==='vue'?vueURL:dependency==='../utils/sourceCandidates'?utilsURL:fixture
    return 'from '+JSON.stringify(target)
  })
  const {default:Component}=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64')+'#'+key)
  Component.render=()=>null
  Component.props={selectedId:{default:null},warnings:{type:Array,default:()=>[]},notice:{type:String,default:''}}
  const Root={render:()=>h(Component,state)}
  const app=renderer.createApp(Root),vm=app.mount({children:[]})
  await settle()
  const child=vm.$.subTree.component
  return {state:child.setupState,props:state,app,done(){app.unmount();delete globalThis.__sourceCandidateMocks[key]}}
}

function store(extra={}){
  return reactive({
    ready:true,loading:false,chatRunning:false,switchingProject:false,workspaceRevision:1,
    projectState:{current:{id:'project-a'}},
    status:{has_data:true,has_detection:true,detection_outdated:false,rows:10,
      analysis_revision:2,results_revision:3,data_identity:{kind:'unknown'},sample_meta:null},
    ...extra,
  })
}
function preview(extra={}){
  return {
    version:'source-candidates-v1',synthetic:false,synthetic_notice:null,
    scope:{project_id:'project-a',analysis_revision:2,results_revision:3,
      data_version:'d'.repeat(64),alignment_fingerprint:null,
      candidate_input_digest:EMPTY,warning:{sample_id:5}},
    warning:{sample_id:5,record_id:6,label:'采样点 #6',time:'2026-01-01T00:00:00',
      coord:[0,0],grade:'预警',nemerow_raw:2.5,values:{ammonia_nitrogen:8,dissolved_oxygen:1}},
    reference:{direction_confirmed:true,ignored_playback_reference:false,sample_time_declared:false,
      sample_time_notice:'未声明时区'},
    missing:[],candidates:[{candidate_id:'c1',source_kind:'synthetic_test_position',
      source_kind_label:'仿真测试位置（非真实排口）',reference_line:{chainage_m:1}}],
    leads:[],notices:['仅候选清单'],...extra,
  }
}
function responseFor(body,extra={}){
  const base=preview(extra)
  return {...base,scope:{...base.scope,warning:{sample_id:body.sample_id},
    candidate_input_digest:sha(body.candidates_csv||'')}}
}

test('客户端候选版本校验、CSV摘要与仿真身份识别',async()=>{
  const captured={projectId:'project-a',analysisRevision:2,resultsRevision:3,sampleId:5,
    candidateInputDigest:EMPTY}
  assert.equal(await candidateInputDigest(''),EMPTY)
  assert.equal(await candidateInputDigest('abc'),sha('abc'))
  assert.equal(previewMatches(preview(),captured),true)
  assert.equal(previewMatches(preview({scope:{...preview().scope,project_id:'other'}}),captured),false)
  assert.equal(previewMatches(preview({scope:{...preview().scope,analysis_revision:3}}),captured),false)
  assert.equal(previewMatches(preview({scope:{...preview().scope,results_revision:4}}),captured),false)
  assert.equal(previewMatches(preview({scope:{...preview().scope,data_version:'bad'}}),captured),false)
  assert.equal(previewMatches(preview({scope:{...preview().scope,candidate_input_digest:sha('other')}}),captured),false)
  assert.equal(previewMatches(preview({scope:{...preview().scope,candidate_input_digest:'bad'}}),captured),false)
  assert.equal(previewMatches(preview({warning:{...preview().warning,sample_id:6}}),captured),false)
  assert.equal(previewMatches(preview(),{...captured,candidateInputDigest:sha('changed')}),false)
  assert.equal(isSyntheticStatus({data_identity:{kind:'synthetic'}}),true)
  assert.equal(isSyntheticStatus({sample_meta:{data_kind:'synthetic'}}),true)
  assert.equal(isSyntheticStatus({data_identity:{kind:'unknown'},sample_meta:null}),false)
  assert.equal(candidateStatusLabels.excluded,'已排除')
})

test('未选择预警点或未检测时禁用入口并说明原因，不发起候选请求',async()=>{
  let calls=0
  const api={sourceCandidates:async()=>{calls++;return preview()}}
  const s=store()
  let view=await mount(api,s,{selectedId:null,warnings:[]})
  try{
    assert.match(view.state.disabledReason,/没有筛查预警点/)
    assert.equal(view.state.canLoad,false)
    await view.state.load()
    assert.equal(calls,0)
  }finally{view.done()}
  s.status.has_detection=false
  view=await mount(api,s,{selectedId:5,warnings:[{id:5}]})
  try{
    assert.match(view.state.disabledReason,/基础筛查/)
    assert.equal(view.state.canLoad,false)
  }finally{view.done()}
})

test('点击排查可能来源只调用只读候选预览并按当前作用域带补充CSV',async()=>{
  const calls=[]
  const api={sourceCandidates:async(body,signal)=>{calls.push({body,signal:!!signal});return responseFor(body)}}
  const s=store()
  const view=await mount(api,s,{selectedId:5,warnings:[{id:5,time:'t',severity:'预警'}]})
  try{
    assert.equal(view.state.canLoad,true)
    view.state.candidatesCsv='名称,类型,纬度,经度\n仿真测试位置A,仿真测试位置,0,0'
    await view.state.load()
    assert.equal(calls.length,1)
    const csv='名称,类型,纬度,经度\n仿真测试位置A,仿真测试位置,0,0'
    assert.deepEqual(calls[0].body,{sample_id:5,project_id:'project-a',
      analysis_revision:2,results_revision:3,candidate_input_digest:sha(csv),candidates_csv:csv})
    assert.equal(calls[0].signal,true)
    assert.equal(view.state.result.warning.sample_id,5)
    assert.equal(view.state.loading,false)
    assert.equal(view.state.error,'')
  }finally{view.done()}
})

for(const field of ['workspace','project','analysis','results','warning']){
  test('迟到候选响应在'+field+'变化后丢弃且不显示旧清单',async()=>{
    const pending=deferred();let seenBody=null
    const api={sourceCandidates:async(body,signal)=>{seenBody=body;return pending.promise}}
    const s=store()
    const view=await mount(api,s,{selectedId:5,warnings:[{id:5},{id:6}]})
    try{
      const call=view.state.load()
      await settle()
      assert.equal(view.state.loading,true)
      if(field==='workspace')s.workspaceRevision++
      if(field==='project')s.projectState.current={id:'project-b'}
      if(field==='analysis')s.status.analysis_revision++
      if(field==='results')s.status.results_revision++
      if(field==='warning')view.props.selectedId=6
      await settle()
      assert.equal(view.state.loading,false)
      pending.resolve(responseFor(seenBody||{sample_id:5}))
      await call;await settle()
      assert.equal(view.state.result,null)
      assert.equal(view.state.error,'')
    }finally{view.done()}
  })
}

test('切换预警点或修改补充CSV后旧清单立即失效并要求重新排查',async()=>{
  let calls=0
  const api={sourceCandidates:async body=>{calls++;return {
    ...responseFor(body),
    warning:{...preview().warning,sample_id:body.sample_id}}}}
  const s=store()
  const view=await mount(api,s,{selectedId:5,warnings:[{id:5},{id:6}]})
  try{
    await view.state.load()
    assert.ok(view.state.result)
    view.props.selectedId=6
    await settle()
    assert.equal(view.state.result,null)
    assert.equal(view.state.stale,true)
    await view.state.load()
    assert.ok(view.state.result)
    view.state.candidatesCsv='名称,类型\n某候选,用户标记'
    await settle()
    assert.equal(view.state.result,null)
    assert.equal(view.state.stale,true)
    assert.equal(calls,2)
  }finally{view.done()}
})

test('请求进行中编辑补充CSV立即中止并丢弃旧摘要响应，不显示旧结果',async()=>{
  const pending=deferred();const calls=[]
  const api={sourceCandidates:async body=>{calls.push(body);return pending.promise}}
  const s=store()
  const view=await mount(api,s,{selectedId:5,warnings:[{id:5}]})
  try{
    const csvA='名称,类型\n候选甲,用户标记'
    const csvB='名称,类型\n候选乙,用户标记'
    view.state.candidatesCsv=csvA
    const call=view.state.load()
    await waitFor(()=>calls.length===1)
    assert.equal(calls[0].candidates_csv,csvA)
    assert.equal(view.state.loading,true)
    view.state.candidatesCsv=csvB
    assert.equal(view.state.loading,false)
    assert.equal(view.state.stale,true)
    pending.resolve(responseFor(calls[0]))
    await call;await settle()
    assert.equal(view.state.result,null)
    assert.equal(view.state.error,'')
    assert.equal(view.state.stale,true)
  }finally{view.done()}
})

test('响应CSV摘要不一致时丢弃候选清单',async()=>{
  const api={sourceCandidates:async body=>{const base=preview();return {
    ...base,scope:{...base.scope,warning:{sample_id:body.sample_id},
      candidate_input_digest:sha('different csv')}}}}
  const s=store()
  const view=await mount(api,s,{selectedId:5,warnings:[{id:5}]})
  try{
    view.state.candidatesCsv='名称,类型\n候选甲,用户标记'
    await view.state.load()
    assert.equal(view.state.result,null)
    assert.match(view.state.error,/补充输入不一致/)
  }finally{view.done()}
})

test('服务端409/错误保留选择与CSV输入且不自动重试，仿真身份不一致时丢弃',async()=>{
  let calls=0
  const api={sourceCandidates:async()=>{
    calls++;const error=new Error('项目或数据版本已变化，请重新选择预警点。');error.status=409;throw error
  }}
  const s=store()
  const view=await mount(api,s,{selectedId:5,warnings:[{id:5}]})
  try{
    view.state.candidatesCsv='名称,类型\n某候选,用户标记'
    await view.state.load()
    assert.equal(calls,1)
    assert.match(view.state.error,/版本已变化/)
    assert.equal(view.props.selectedId,5)
    assert.equal(view.state.candidatesCsv,'名称,类型\n某候选,用户标记')
    assert.equal(view.state.result,null)
  }finally{view.done()}
  const s2=store({status:{has_data:true,has_detection:true,detection_outdated:false,
    analysis_revision:2,results_revision:3,data_identity:{kind:'synthetic'},sample_meta:null}})
  const view2=await mount({sourceCandidates:async()=>preview({synthetic:false})},s2,
    {selectedId:5,warnings:[{id:5}]})
  try{
    await view2.state.load()
    assert.equal(view2.state.result,null)
    assert.match(view2.state.error,/身份不一致/)
    assert.equal(view2.state.synthetic,true)
  }finally{view2.done()}
})
