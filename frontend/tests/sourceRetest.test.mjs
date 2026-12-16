import test from 'node:test'
import assert from 'node:assert/strict'
import {readFile} from 'node:fs/promises'
import {pathToFileURL,fileURLToPath} from 'node:url'
import {createRequire} from 'node:module'

const project=fileURLToPath(new URL('../../',import.meta.url))
const require=createRequire(pathToFileURL(project+'/frontend/package.json'))
const {parse,compileScript}=await import(pathToFileURL(require.resolve('@vue/compiler-sfc')).href)
const vueURL=pathToFileURL(project+'/frontend/node_modules/vue/dist/vue.runtime.esm-bundler.js').href
const {createRenderer,nextTick,reactive,h}=await import(vueURL)
const {comparisonRefCurrent,sourceRetestMatches,uuidText}=await import(
  pathToFileURL(project+'/frontend/src/utils/sourceRetest.js').href)
const element=(tag)=>({tag,children:[],props:{},style:{},
  addEventListener(){},removeEventListener(){},setAttribute(){},removeAttribute(){}})
const renderer=createRenderer({
  createElement:element,createText:text=>({text}),createComment:text=>({text,comment:true}),
  insert(node,parent){
    if(node.parent)takeOut(node)
    node.parent=parent;parent.children.push(node)
  },
  remove(node){if(node.parent)takeOut(node)},
  setText(node,text){node.text=text},setElementText(node,text){node.text=text;node.children=[]},
  parentNode:node=>node.parent||null,
  nextSibling(node){
    if(!node.parent)return null
    const list=node.parent.children||[]
    const index=list.indexOf(node)
    return index>=0?list[index+1]||null:null
  },
  patchProp(el,key,prev,next){el.props[key]=next;if(key==='disabled')el.disabled=next;if(key==='checked')el.checked=next},
})
function takeOut(node){node.parent.children=node.parent.children.filter(child=>child!==node);node.parent=null}
function treeText(node){
  if(!node||node.comment)return ''
  if(node.text!==undefined)return node.text
  return (node.text||'')+(node.children||[]).map(treeText).join('')
}
function queryAll(node,predicate,out=[]){
  if(!node||node.comment)return out
  if(predicate(node))out.push(node)
  for(const child of node.children||[])queryAll(child,predicate,out)
  return out
}
const settle=async()=>{await nextTick();await new Promise(resolve=>setImmediate(resolve));await nextTick()}
const waitFor=async(predicate,ms=400)=>{const end=Date.now()+ms;while(!predicate()){if(Date.now()>end)throw new Error('waitFor timeout');await new Promise(resolve=>setTimeout(resolve,5))}}
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return {promise,resolve,reject}}
let serial=0
globalThis.__sourceRetestMocks={}

const CID='b'.repeat(32)
const DIGEST='c'.repeat(64)
const DATA_VERSION='a'.repeat(64)

function ref(extra={}){
  return {comparison_id:CID,workspace:1,projectId:'project-a',analysis_revision:2,results_revision:3,
    data_version:DATA_VERSION,input_fingerprint:DIGEST,synthetic:true,warning:{sample_id:5},
    status:'ambiguous',verdict:'...',...extra}
}
function scope(){return {workspace:1,projectId:'project-a',analysisRevision:2,resultsRevision:3}}
function store(extra={}){
  const s=reactive({
    ready:true,loading:false,chatRunning:false,switchingProject:false,workspaceRevision:1,
    projectState:{current:{id:'project-a'}},
    status:{analysis_revision:2,results_revision:3,data_identity:{kind:'synthetic'}},
    sourceComparison:ref(),
    sourceRetestDraft:null,
    simpleStepRequest:0,simpleStepTarget:0,
    selectedInvestigationId:'',investigationRevision:0,
    requestSimpleStep(step){this.simpleStepTarget=step;this.simpleStepRequest++},
    clearSourceComparison(id){if(!id||this.sourceComparison?.comparison_id===id)this.sourceComparison=null},
    rememberSourceComparison(result){this.sourceComparison={...ref(),comparison_id:result.comparison_id}},
    comparisonInvalidated:false,
    markComparisonExpired(){this.comparisonInvalidated=true},
    ...extra,
  })
  return s
}
function draftSeed(extra={}){
  return {
    title:'模型建议复测草稿（非规范要求）：零负荷',
    hypothesis:'基于当前模型与对照结果的复测建议，不是监测规范要求、不是法定或执法依据。零负荷假说。',
    supporting_notes:'· RMSE 0.1 <= 0.2',
    opposing_notes:'· 反证/限制：未提供绝对拟合依据',
    status:'open',
    retest:{location:'模型建议差异选点：沿参考线约 100 m',latitude:null,longitude:null,
      indicators:['ammonia'],plan:'在相对时段 T+0.1 h 附近测量氨氮；不是监测规范要求。',observed_at:'',result:''},
    review:{outcome:'',reviewer:'',notes:''},...extra,
  }
}
function hypothesis(id,label,role,extra={}){
  return {
    hypothesis_id:id,label:role==='baseline'?'零负荷':label,display_label:label,role,
    retained:true,baseline:role==='baseline',baseline_retained:role==='baseline',
    disposition:role==='baseline'?'retained_tied':'retained_tied',
    relative_group:{group_id:1,labels:['零负荷','备选1 · 仿真测试位置 A'],tied:true,rmse_spread_mgL:0.01},
    rmse_mgL:0.2,delta_rmse_vs_baseline_mgL:0.0,within_user_rmse_threshold:true,
    support:['本批固定观测（n=43，集合摘要 '+DIGEST+'）中本假设 RMSE 0.2 mg/L <= 用户设定容限 100 mg/L。'],
    counterevidence:['未提供观测误差估计或绝对拟合质量依据：无法判断绝对拟合是否相容，本次仅报告相对比较。'],
    unknowns:['参考线方向/流向、时间原点与监测时区均为用户确认假设，未独立现场核验。'],
    evidence_refs:{comparison_id:CID,input_fingerprint:DIGEST,matched_set_digest:DIGEST,matched:43,
      tolerance_mgL:100,tolerance_basis:'测试预设容限',rmse_mgL:0.2,within:true},
    boundary:'基于当前模型与对照结果的复测建议，不是监测规范要求、不是法定或执法依据。',
    draft_seed:draftSeed(),...extra,
  }
}
function response(extra={}){
  return {
    stage:'source-retest',version:'source-retest-v1',
    preview_id:'11111111-1111-4111-8111-111111111111',
    scope_id:'scope-1',expected_revision:0,comparison_id:CID,
    scope:{project_id:'project-a',analysis_revision:2,results_revision:3,
      data_version:DATA_VERSION,alignment_fingerprint:'d'.repeat(64),input_fingerprint:DIGEST,
      warning:{sample_id:5}},
    synthetic:true,synthetic_notice:'当前为仿真示例数据；仅用于受控演示。',
    comparison_summary:{status:'ambiguous',outcome:'multiple_compatible',verdict:'多个情景无法区分',
      conclusion:'并列保留',matched:43,tolerance_mgL:100,tolerance_basis:'测试预设容限',
      baseline_retained:true,tied:true,compatible_labels:['零负荷','备选1'],relative_groups:[],matched_set_digest:DIGEST},
    hypotheses:[
      hypothesis('zero_load','零负荷（无新增源基线）','baseline'),
      hypothesis('candidate-a','备选1 · 仿真测试位置 A','candidate'),
    ],
    prediction_available:true,comparable_prediction_available:true,
    prediction_basis:{input_fingerprint:DIGEST,time_grid_digest:'e'.repeat(64),space_grid_digest:'f'.repeat(64),
      historical_predictions_note:'不能拼成固定点时序',selection_method:'模型预测差最大候选点'},
    retest_suggestions:[{
      suggestion_id:'retest-1',
      boundary:'基于当前模型与对照结果的复测建议，不是监测规范要求、不是法定或执法依据。',
      not_monitoring_standard:true,model_suggestion_only:true,
      target_hypothesis_ids:['zero_load','candidate-a'],
      location:{chainage_m:120,label:'模型建议差异选点：沿用户确认参考线桩号约 120.0 m；采样可达性、混匀、安全待现场核实',
        reference_wgs84:[0,0.001],reference_wgs84_note:'参考线插值'},
      relative_time:{model_relative_time_h:0.1,window_h:[0.09,0.11],emission_relative_min:5,
        label:'模型相对时段 T+0.1 h 附近（约排放开始 +5 min；时间假设待核实；不是历史观测时刻或未来预约时间）',
        notice:'相对时段不是历史观测时刻，也不是未来预约时间；不承诺到达。',
        time_basis:{status:'pending_verification_sample_timezone_undeclared',
          sample_time_declared:false,requires_field_verification:true,outside_observed_time_window:false,
          notice:'样例/文件时间未声明时区：相对时段仅按用户确认假设。'}},
      indicator:{key:'ammonia',label:'氨氮',unit:'mg/L'},
      sample_type:{model_output:'模型在相对时刻的瞬时浓度预测（非时段平均）',
        field_guidance:'混合样不能直接当作瞬时预测值；频次不是区分保证。'},
      measurement_plan:'基于当前模型与对照结果的复测建议，不是监测规范要求。测什么：氨氮 mg/L；上游/背景对照条件式解释。',
      control:{role:'background_or_candidate_upstream_reference',chainage_m:null,
        fixed_upstream_point:false,fixed_distance:false,status:'pending_field_verification',
        label:'基于当前模型与对照结果的复测建议，不是监测规范要求、不是法定或执法依据。上游/背景对照角色（模型建议，非固定上游点或固定距离）；支流汇入口下游不能当作必然干净背景；可考虑上下游双向采样作为补充核查思路（模型建议，非规范要求）。',
        verification_required:['确认实际流向','核实采样可达性、混匀与安全']},
      predicted_mgL:{zero_load:0.2,'candidate-a':0.5},predicted_spread_mgL:0.3,
      weakening:[
        {hypothesis_id:'zero_load',label:'零负荷',predicted_mgL:0.2,other_predictions:[{label:'备选1',predicted_mgL:0.5}],
          condition:'测什么：氨氮；若目标点实测接近零负荷...削弱零负荷解释。'},
        {hypothesis_id:'candidate-a',label:'备选1',predicted_mgL:0.5,other_predictions:[{label:'零负荷',predicted_mgL:0.2}],
          condition:'测什么：氨氮；若实测更接近其他假设而偏离 0.5 mg/L，则削弱本假设。'},
      ],
      interpretation:[
        {pattern:'目标点与上游/背景对照同时段同指标同样异常或升高',effect:'削弱“仅本候选新增排放”的解释，提示背景/上游源/支流。'},
        {pattern:'上游/背景对照明显更低且特征不同、目标点接近某保留假设预测',effect:'仅支持下游河段/候选相对贡献，不能单独证明候选或排除所有上游源。'},
      ],
      model_applicability:{conditions:['一维恒定流主槽情景'],not_applicable_if:['潮汐/非恒定回流'],
        notice:'模型建议，不是规范要求。'},
      field_verification_required:['采样可达性','水体混匀','现场安全','确认实际流向与支流/回流关系'],
      limitations:['不是一个法定要求','不输出概率'],
    }],
    missing:[],notices:['模型建议不是监测规范要求','不调用AI/不联网'],limits:['限制'],
    advice_boundary:'基于当前模型与对照结果的复测建议，不是监测规范要求、不是法定或执法依据。',
    not_monitoring_standard:true,model_suggestion_only:true,...extra,
  }
}

async function mount(api,store){
  const key='source-retest-'+(++serial)
  globalThis.__sourceRetestMocks[key]={api,store}
  const {descriptor}=parse(await readFile(project+'/frontend/src/components/SourceRetestDraft.vue','utf8'))
  const compiled=compileScript(descriptor,{id:key}).content
  const fixture='data:text/javascript,'+encodeURIComponent(
    `const state=globalThis.__sourceRetestMocks[${JSON.stringify(key)}];`+
    'export const api=state.api;export const useSessionStore=()=>state.store;'+
    'export default {render:()=>null};')
  const utilsURL=pathToFileURL(project+'/frontend/src/utils/sourceRetest.js').href
  const labelURL=pathToFileURL(project+'/frontend/src/utils/sourceLabels.js').href
  const code=compiled.replace(/from ['"]([^'"]+)['"]/g,(_m,dep)=>{
    const target=dep==='vue'?vueURL:dep==='../utils/sourceRetest'?utilsURL:dep==='../utils/sourceLabels'?labelURL:fixture
    return 'from '+JSON.stringify(target)
  })
  const {default:Component}=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64')+'#'+key)
  Component.render=()=>null
  const app=renderer.createApp(Component),vm=app.mount({children:[]})
  await settle()
  return {state:vm.$.setupState,store,app,done(){app.unmount();delete globalThis.__sourceRetestMocks[key]}}
}

async function mountTemplate(api,store){
  const key='source-retest-template-'+(++serial)
  globalThis.__sourceRetestMocks[key]={api,store}
  const {descriptor}=parse(await readFile(project+'/frontend/src/components/SourceRetestDraft.vue','utf8'))
  const compiled=compileScript(descriptor,{id:key,inlineTemplate:true}).content
  const fixture='data:text/javascript,'+encodeURIComponent(
    `const state=globalThis.__sourceRetestMocks[${JSON.stringify(key)}];`+
    'export const api=state.api;export const useSessionStore=()=>state.store;'+
    'export default {render:()=>null};')
  const utilsURL=pathToFileURL(project+'/frontend/src/utils/sourceRetest.js').href
  const labelURL=pathToFileURL(project+'/frontend/src/utils/sourceLabels.js').href
  const code=compiled.replace(/from ['"]([^'"]+)['"]/g,(_m,dep)=>{
    const target=dep==='vue'?vueURL:dep==='../utils/sourceRetest'?utilsURL:dep==='../utils/sourceLabels'?labelURL:fixture
    return 'from '+JSON.stringify(target)
  })
  const {default:Component}=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64')+'#'+key)
  const container={children:[]}
  const app=renderer.createApp(Component),vm=app.mount(container)
  await settle()
  return {store,container,app,text:()=>treeText(container),buttons:()=>queryAll(container,n=>n.tag==='button'),
    done(){app.unmount();delete globalThis.__sourceRetestMocks[key]}}
}

test('阶段C作用域与令牌匹配辅助',()=>{
  assert.equal(comparisonRefCurrent(ref(),scope()),true)
  assert.equal(comparisonRefCurrent(ref(),{...scope(),workspace:2}),false)
  assert.equal(comparisonRefCurrent(ref(),{...scope(),projectId:'other'}),false)
  assert.equal(sourceRetestMatches(response(),ref(),scope()),true)
  assert.equal(sourceRetestMatches(response({scope:{...response().scope,data_version:'x'}}),ref(),scope()),false)
  assert.equal(sourceRetestMatches(response({comparison_id:'d'.repeat(32)}),ref(),scope()),false)
  assert.equal(sourceRetestMatches(response({synthetic:false}),ref(),scope()),false)
  assert.equal(sourceRetestMatches(response({scope:{...response().scope,input_fingerprint:'x'}}),ref(),scope()),false)
  assert.match(uuidText(),/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/)
})

test('没有当前有效对照或对照过期时不生成且不发请求',async()=>{
  let calls=0
  const api={sourceRetest:async()=>{calls++;return response()}}
  const s=store({sourceComparison:null})
  let view=await mount(api,s)
  try{
    await view.state.generate()
    assert.equal(calls,0)
    assert.equal(view.state.result,null)
  }finally{view.done()}
  const staleStore=store({sourceComparison:ref({workspace:0})})
  view=await mount(api,staleStore)
  try{
    assert.equal(view.state.refCurrent,false)
    assert.equal(view.state.refStale,true)
    await view.state.generate()
    assert.equal(calls,0)
  }finally{view.done()}
})

test('点击生成只调用只读复测预览，展示保留假设、模型建议边界与缺参动作',async()=>{
  const calls=[]
  const pending=deferred();let waitingCb=null
  const api={sourceRetest:async(body,signal,onWaiting)=>{calls.push({body,signal:!!signal});waitingCb=onWaiting;return pending.promise}}
  const s=store()
  const view=await mount(api,s)
  try{
    const run=view.state.generate()
    await waitFor(()=>calls.length===1)
    assert.deepEqual(calls[0].body,{comparison_id:CID})
    assert.equal(calls[0].signal,true)
    assert.equal(view.state.loading,true)
    waitingCb?.();await settle()
    assert.equal(view.state.waiting,true)
    pending.resolve(response());await run;await settle()
    assert.equal(view.state.loading,false)
    assert.equal(view.state.result.preview_id,'11111111-1111-4111-8111-111111111111')
    assert.equal(view.state.result.hypotheses.length,2)
    assert.equal(view.state.result.hypotheses[0].hypothesis_id,'zero_load')
    assert.equal(view.state.result.hypotheses[0].baseline_retained,true)
    assert.match(view.state.result.advice_boundary,/不是监测规范要求/)
    assert.equal(view.state.result.retest_suggestions[0].control.fixed_upstream_point,false)
    assert.equal(view.state.result.retest_suggestions[0].control.chainage_m,null)
    assert.equal(s.investigationRevision,0)
    assert.equal(s.selectedInvestigationId,'')
  }finally{view.done()}
  // Missing prediction action only returns to step 2, no fake suggestions.
  const missingApi={sourceRetest:async()=>response({prediction_available:false,comparable_prediction_available:false,
    retest_suggestions:[],missing:[{code:'flow_direction_unconfirmed',title:'流向未核实',
      detail:'不指定固定上游点，请补充资料',action:{label:'返回第2步核对对照与资料',step:1,route:null}}]})}
  const view2=await mount(missingApi,store())
  try{
    await view2.state.generate();await settle()
    assert.equal(view2.state.result.prediction_available,false)
    assert.equal(view2.state.result.retest_suggestions.length,0)
    assert.equal(view2.state.result.missing[0].action.step,1)
    assert.equal(view2.state.result.synthetic,true)
  }finally{view2.done()}
})

test('迟到响应在项目/数据/对照变化后丢弃；作用域不一致响应丢弃',async()=>{
  for(const field of ['workspace','project','analysis','results','comparison']){
    const pending=deferred()
    const api={sourceRetest:async()=>pending.promise}
    const s=store()
    const view=await mount(api,s)
    try{
      const run=view.state.generate();await waitFor(()=>view.state.loading===true)
      if(field==='workspace')s.workspaceRevision=2
      if(field==='project')s.projectState.current={id:'project-b'}
      if(field==='analysis')s.status.analysis_revision=3
      if(field==='results')s.status.results_revision=4
      if(field==='comparison')s.sourceComparison=ref({comparison_id:'d'.repeat(32)})
      await settle()
      assert.equal(view.state.loading,false)
      pending.resolve(response());await run;await settle()
      assert.equal(view.state.result,null)
      assert.equal(view.state.error,'')
    }finally{view.done()}
  }
  const mismatch=await mount({sourceRetest:async()=>response({scope:{...response().scope,project_id:'other'}})},store())
  try{
    await mismatch.state.generate();await settle()
    assert.equal(mismatch.state.result,null)
    assert.match(mismatch.state.error,/不一致/)
  }finally{mismatch.done()}
})

test('编辑草稿、显式确认、双击只保存一次且失败保留输入不自动重试',async()=>{
  const confirmCalls=[]
  const pending=deferred();let waitingCb=null
  const api={
    sourceRetest:async()=>response(),
    confirmSourceRetest:async(body,signal,onWaiting)=>{
      confirmCalls.push({body,signal:!!signal});waitingCb=onWaiting;return pending.promise
    },
  }
  const s=store()
  s.confirmSourceRetest=async function(payload,signal,onWaiting){
    const data=await api.confirmSourceRetest(payload,signal,onWaiting)
    this.selectedInvestigationId=data.task_id;this.investigationRevision++
    return data
  }
  const view=await mount(api,s)
  try{
    await view.state.generate();await settle()
    const h=view.state.result.hypotheses[0]
    view.state.selectDraft(h)
    await settle()
    assert.equal(view.state.draftHypothesisId,'zero_load')
    assert.equal(view.state.draft.status,'open')
    assert.match(view.state.requestId,/^[0-9a-f-]{36}$/)
    // No confirm means no save request.
    await view.state.saveDraft()
    assert.equal(confirmCalls.length,0)
    view.state.draft.title='用户编辑后的标题'
    view.state.markDraftInput()
    assert.equal(view.state.draftDirty,true)
    assert.equal(view.state.saveConfirm,false)
    view.state.saveConfirm=true
    const first=view.state.saveDraft()
    const second=view.state.saveDraft()
    await waitFor(()=>confirmCalls.length===1)
    await second
    assert.equal(confirmCalls.length,1)
    assert.equal(view.state.saving,true)
    assert.equal(confirmCalls[0].signal,true)
    assert.equal(confirmCalls[0].body.preview_id,response().preview_id)
    assert.equal(confirmCalls[0].body.hypothesis_id,'zero_load')
    assert.equal(confirmCalls[0].body.draft.title,'用户编辑后的标题')
    assert.equal(confirmCalls[0].body.draft.status,'open')
    assert.equal(confirmCalls[0].body.draft.retest.observed_at,'')
    assert.equal(confirmCalls[0].body.draft.retest.result,'')
    assert.deepEqual(confirmCalls[0].body.draft.review,{outcome:'',reviewer:'',notes:''})
    waitingCb?.();await settle()
    assert.equal(view.state.saveWaiting,true)
    pending.resolve({task_id:'task-1',idempotent:false,notice:'已确认并保存为新的排查任务（status=open）'})
    await first;await settle()
    assert.equal(confirmCalls.length,1)
    assert.equal(view.state.draft,null)
    assert.match(view.state.savedMessage,/已确认并保存/)
    assert.equal(s.selectedInvestigationId,'task-1')
    assert.equal(s.investigationRevision,1)
  }finally{view.done()}

  // 409 conflict preserves edited draft and clears confirmation; no automatic retry.
  let failCalls=0
  const failApi={
    sourceRetest:async()=>response(),
    confirmSourceRetest:async()=>{
      failCalls++;const error=new Error('排查记录或项目上下文已变化；已保留草稿，请重新载入/生成复测建议后再确认。')
      error.status=409;throw error
    },
  }
  const s2=store()
  s2.confirmSourceRetest=async payload=>failApi.confirmSourceRetest(payload)
  const view2=await mount(failApi,s2)
  try{
    await view2.state.generate();await settle()
    view2.state.selectDraft(view2.state.result.hypotheses[0])
    view2.state.draft.title='保留的冲突草稿'
    view2.state.markDraftInput()
    view2.state.saveConfirm=true
    await view2.state.saveDraft();await settle()
    assert.equal(failCalls,1)
    assert.match(view2.state.saveError,/已变化/)
    assert.equal(view2.state.draft.title,'保留的冲突草稿')
    assert.equal(view2.state.saveConfirm,false)
    assert.equal(s2.investigationRevision,0)
  }finally{view2.done()}
})

test('输入变化或保存期间编辑会失效并中止，迟到保存/预览响应不回填',async()=>{
  const confirmPending=deferred();let aborted=false
  const api={
    sourceRetest:async()=>response(),
    confirmSourceRetest:async(body,signal)=>new Promise((resolve,reject)=>{
      signal?.addEventListener('abort',()=>{
        aborted=true
        const error=new Error('aborted');error.name='AbortError';reject(error)
      })
      confirmPending.promise.then(resolve,reject)
    }),
  }
  const s=store()
  s.confirmSourceRetest=async function(payload,signal,onWaiting){
    const data=await api.confirmSourceRetest(payload,signal,onWaiting)
    this.selectedInvestigationId=data.task_id;this.investigationRevision++
    return data
  }
  const view=await mount(api,s)
  try{
    await view.state.generate();await settle()
    view.state.selectDraft(view.state.result.hypotheses[0])
    view.state.draft.retest.plan='编辑后的计划'
    view.state.markDraftInput()
    view.state.saveConfirm=true
    const pending=view.state.saveDraft()
    await waitFor(()=>view.state.saving===true)
    view.state.draft.title='保存中继续修改'
    view.state.markDraftInput();await settle()
    assert.equal(aborted,true)
    assert.equal(view.state.saving,false)
    assert.equal(view.state.saveConfirm,false)
    assert.equal(view.state.draftStale,true)
    assert.match(view.state.saveError,/中止客户端等待/)
    confirmPending.resolve({task_id:'late-task',notice:'should not apply'})
    await pending;await settle()
    assert.equal(view.state.draft.title,'保存中继续修改')
    assert.equal(view.state.draftStale,true)
    assert.equal(s.selectedInvestigationId,'')
    assert.equal(s.investigationRevision,0)
    // Scope change clears result and marks draft stale, preventing save.
    const view2=await mount({sourceRetest:async()=>response()},store())
    try{
      await view2.state.generate();await settle()
      view2.state.selectDraft(view2.state.result.hypotheses[0])
      view2.state.draft.title='项目切换保留文本'
      view2.state.markDraftInput()
      view2.state.saveConfirm=true
      view2.store.workspaceRevision=2
      await settle()
      assert.equal(view2.state.result,null)
      assert.equal(view2.state.draft,null)
      assert.equal(view2.state.isolatedNotice.includes('隔离清空'),true)
      assert.equal(view2.state.saveConfirm,false)
      view2.state.saveConfirm=true
      await view2.state.saveDraft()
      assert.equal(s.investigationRevision,0)
    }finally{view2.done()}
  }finally{view.done()}
})

test('存在未保存本地草稿时阻止重新生成并保护原草稿文本',async()=>{
  let calls=0
  const api={sourceRetest:async()=>{calls++;return response()}}
  const view=await mount(api,store())
  try{
    await view.state.generate();await settle()
    view.state.selectDraft(view.state.result.hypotheses[0])
    view.state.draft.title='未保存草稿标题'
    view.state.markDraftInput();await settle()
    await view.state.generate();await settle()
    assert.equal(calls,1)
    assert.match(view.state.error,/尚未保存或放弃/)
    assert.equal(view.state.draft.title,'未保存草稿标题')
    view.state.discardDraft();await settle()
    assert.equal(view.state.draft,null)
    await view.state.generate();await settle()
    assert.equal(calls,2)
  }finally{view.done()}
})

test('dirty 时重复选择同一假设不覆盖编辑，未编辑才允许重选',async()=>{
  const api={sourceRetest:async()=>response()}
  const view=await mount(api,store())
  try{
    await view.state.generate();await settle()
    const h=view.state.result.hypotheses[0]
    view.state.selectDraft(h)
    view.state.draft.title='编辑后的标题不可无声覆盖'
    view.state.markDraftInput();await settle()
    view.state.selectDraft(h);await settle()
    assert.equal(view.state.draft.title,'编辑后的标题不可无声覆盖')
    assert.match(view.state.error,/避免覆盖原编辑/)
    assert.equal(view.state.draftDirty,true)
  }finally{view.done()}
})

test('过期草稿保留可见/不可保存，可明确放弃并按当前有效对照重生成',async()=>{
  const cid2='d'.repeat(32)
  const p4=response({preview_id:'22222222-2222-4222-8222-222222222222',comparison_id:cid2,
    scope:{...response().scope,results_revision:4}})
  const bodies=[];let previewReturn=response()
  const api={sourceRetest:async body=>{bodies.push(body);return previewReturn}}
  let confirmCalls=0
  const s=store()
  s.confirmSourceRetest=async()=>{confirmCalls++;return {task_id:'x',notice:'x'}}
  const view=await mount(api,s)
  try{
    await view.state.generate();await settle()
    view.state.selectDraft(view.state.result.hypotheses[0])
    view.state.draft.title='过期草稿文本必须可见'
    view.state.markDraftInput();await settle()
    view.state.saveConfirm=true
    // Same-project revision change invalidates result but keeps draft visible as stale.
    s.status.results_revision=4
    await settle()
    assert.equal(view.state.result,null)
    assert.equal(view.state.stale,true)
    assert.equal(view.state.draft.title,'过期草稿文本必须可见')
    assert.equal(view.state.draftStale,true)
    assert.equal(view.state.saveConfirm,false)
    view.state.saveConfirm=true
    await view.state.saveDraft();await settle()
    assert.equal(confirmCalls,0)
    // New effective comparison makes recovery available; explicit recovery discards stale draft and regenerates once.
    previewReturn=p4
    s.sourceComparison=ref({comparison_id:cid2,results_revision:4})
    await settle()
    assert.equal(view.state.refCurrent,true)
    assert.equal(view.state.draftStale,true)
    view.state.recoverStaleDraft()
    await waitFor(()=>bodies.length===2);await waitFor(()=>view.state.result?.preview_id===p4.preview_id);await settle()
    assert.deepEqual(bodies[1],{comparison_id:cid2})
    assert.equal(view.state.draft,null)
    assert.equal(view.state.draftStale,false)
    assert.equal(view.state.stale,false)
    assert.equal(confirmCalls,0)
  }finally{view.done()}
})

test('项目切换隔离清空旧项目草稿；离开组件后同项目重挂载恢复草稿',async()=>{
  let calls=0
  const api={sourceRetest:async()=>{calls++;return response()}}
  const s=store()
  const view=await mount(api,s)
  await view.state.generate();await settle()
  view.state.selectDraft(view.state.result.hypotheses[0])
  view.state.draft.title='离开路由前的草稿'
  view.state.markDraftInput();await settle()
  const requestId=view.state.requestId
  view.done()
  const view2=await mount(api,s)
  try{
    assert.equal(calls,1)
    assert.equal(view2.state.result.preview_id,response().preview_id)
    assert.equal(view2.state.draft.title,'离开路由前的草稿')
    assert.equal(view2.state.draftDirty,true)
    assert.equal(view2.state.requestId,requestId)
    // Project switch isolates and clears old project draft.
    s.workspaceRevision=2
    await settle()
    assert.equal(view2.state.draft,null)
    assert.equal(view2.state.result,null)
    assert.equal(s.sourceRetestDraft,null)
    assert.match(view2.state.isolatedNotice,/隔离清空/)
    assert.equal(view2.state.refCurrent,false)
  }finally{view2.done()}
})

test('保存成功时项目列表刷新同项目不误判失效；在途离开保留幂等请求并提示核对',async()=>{
  let confirmCalls=0,pending=null
  const api={
    sourceRetest:async()=>response(),
    confirmSourceRetest:async(body,signal,onWaiting)=>new Promise((resolve,reject)=>{
      confirmCalls++
      signal?.addEventListener('abort',()=>{const e=new Error('abort');e.name='AbortError';reject(e)})
      if(confirmCalls===1)pending=resolve
      else resolve({task_id:'task-idem',idempotent:true,notice:'已确认并保存为新的排查任务（status=open）'})
    }),
  }
  const s=store()
  s.confirmSourceRetest=async function(payload,signal,onWaiting){
    const data=await api.confirmSourceRetest(payload,signal,onWaiting)
    // Simulate refreshProjects replacing projectState with same project id.
    this.projectState={current:{id:'project-a'}}
    this.selectedInvestigationId=data.task_id;this.investigationRevision++
    return data
  }
  let view=await mount(api,s)
  try{
    await view.state.generate();await settle()
    view.state.selectDraft(view.state.result.hypotheses[0])
    view.state.draft.title='同项目刷新不得误清结果'
    view.state.markDraftInput();view.state.saveConfirm=true;await settle()
    const save=view.state.saveDraft()
    await waitFor(()=>confirmCalls===1);await settle()
    pending({task_id:'task-1',idempotent:false,notice:'已确认并保存为新的排查任务（status=open）'})
    await save;await settle()
    assert.equal(view.state.savedMessage.includes('已确认并保存'),true)
    assert.equal(view.state.draft,null)
    assert.equal(view.state.result.preview_id,response().preview_id)
    assert.equal(s.selectedInvestigationId,'task-1')
  }finally{view.done()}
  // In-flight save then leave component: request aborted client wait, draft+request retained, retry is idempotent.
  let calls2=0,resolveSecond=null
  const api2={
    sourceRetest:async()=>response(),
    confirmSourceRetest:async(body,signal)=>new Promise((resolve,reject)=>{
      calls2++
      signal?.addEventListener('abort',()=>{const e=new Error('abort');e.name='AbortError';reject(e)})
      if(calls2===1)return // never resolves; leave page
      resolve({task_id:'task-idem',idempotent:true,notice:'已确认并保存（幂等，未重复创建）'})
    }),
  }
  const s2=store()
  s2.confirmSourceRetest=async function(payload,signal,onWaiting){
    const data=await api2.confirmSourceRetest(payload,signal,onWaiting)
    this.selectedInvestigationId=data.task_id;this.investigationRevision++;return data
  }
  view=await mount(api2,s2)
  await view.state.generate();await settle()
  view.state.selectDraft(view.state.result.hypotheses[0])
  view.state.draft.title='在途离开的草稿'
  view.state.markDraftInput();view.state.saveConfirm=true;await settle()
  const reqId=view.state.requestId
  const first=view.state.saveDraft()
  await waitFor(()=>calls2===1);await settle()
  view.done()
  await first.catch(()=>{});await settle()
  assert.equal(s2.sourceRetestDraft.draft.title,'在途离开的草稿')
  assert.equal(s2.sourceRetestDraft.requestId,reqId)
  assert.match(s2.sourceRetestDraft.saveError,/保存请求在途/)
  assert.equal(s2.investigationRevision,0)
  const view2=await mount(api2,s2)
  try{
    assert.equal(view2.state.draft.title,'在途离开的草稿')
    assert.equal(view2.state.requestId,reqId)
    assert.match(view2.state.saveError,/保存请求在途/)
    assert.equal(view2.state.saveConfirm,false)
    view2.state.saveConfirm=true
    await view2.state.saveDraft();await settle()
    assert.equal(calls2,2)
    assert.match(view2.state.savedMessage,/幂等/)
    assert.equal(s2.investigationRevision,1)
  }finally{view2.done()}
})

test('模板级：失效草稿保留可见、不可保存，并可明确放弃后重生成',async()=>{
  let previewCalls=0
  const api={sourceRetest:async()=>{previewCalls++;return response()}}
  const s=store()
  s.sourceRetestDraft={workspace:1,projectId:'project-a',comparisonId:CID,result:null,
    draft:draftSeed({title:'过期草稿模板文本'}),draftHypothesisId:'zero_load',draftDirty:true,draftStale:true,
    savedMessage:'',saveError:'',stale:true,error:'',requestId:'11111111-1111-4111-8111-111111111111',isolatedNotice:''}
  const view=await mountTemplate(api,s)
  try{
    const text=view.text()
    assert.match(text,/过期草稿/)
    assert.match(text,/不能作为当前对照的新证据保存/)
    const editor=queryAll(view.container,n=>n.tag==='section'&&String(n.props?.class||'').includes('draft-editor'))
    assert.equal(editor.length,1)
    assert.equal(queryAll(editor[0],n=>(n.tag==='input'||n.tag==='textarea')&&n.value==='过期草稿模板文本').length,1)
    const buttons=view.buttons()
    const recover=buttons.find(b=>treeText(b).includes('放弃过期草稿并重新生成'))
    assert.ok(recover)
    const discard=buttons.find(b=>treeText(b).includes('放弃本地草稿编辑'))
    assert.ok(discard)
    const save=buttons.find(b=>treeText(b).includes('确认保存为新排查任务'))
    assert.equal(save.props.disabled,true)
    const confirmBox=queryAll(editor[0],n=>n.tag==='input'&&n.props?.type==='checkbox'&&n.props?.disabled===true)
    assert.ok(confirmBox.length>=1)
    // Result block is absent, yet stale draft section stays visible; recovery explicitly regenerates.
    assert.equal(queryAll(view.container,n=>n.tag==='article'&&String(n.props?.class||'').includes('hypothesis')).length,0)
    recover.props.onClick();await settle()
    await waitFor(()=>previewCalls===1)
    await waitFor(()=>view.text().includes('保留假设（2）'))
    await settle()
    assert.equal(queryAll(view.container,n=>n.tag==='section'&&String(n.props?.class||'').includes('draft-editor')).length,0)
    assert.equal(queryAll(view.container,n=>n.value==='过期草稿模板文本').length,0)
    assert.equal(queryAll(view.container,n=>n.tag==='article'&&String(n.props?.class||'').includes('hypothesis')).length,2)
  }finally{view.done()}
})
