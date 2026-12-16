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
const {candidateEligibility,comparisonMatches,STRICT_CORRIDOR_M}=await import(
  pathToFileURL(project+'/frontend/src/utils/sourceComparison.js').href)
const sha=text=>createHash('sha256').update(text||'','utf8').digest('hex')
const renderer=createRenderer({
  createElement:tag=>({tag,children:[]}),createText:text=>({text}),createComment:text=>({text}),
  insert(node,parent){parent.children.push(node)},remove(){},setText(){},setElementText(){},
  parentNode:()=>null,nextSibling:()=>null,patchProp(){},
})
const settle=async()=>{await nextTick();await new Promise(resolve=>setImmediate(resolve));await nextTick()}
const waitFor=async(predicate,ms=300)=>{const end=Date.now()+ms;while(!predicate()){if(Date.now()>end)throw new Error('waitFor timeout');await new Promise(resolve=>setTimeout(resolve,5))}}
const deferred=()=>{let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b});return {promise,resolve,reject}}
let serial=0
globalThis.__sourceComparisonMocks={}

async function mount(api,store,props={}){
  const key='source-comparison-'+(++serial)
  const state=reactive({preview:preview(),candidatesCsv:'',...props})
  globalThis.__sourceComparisonMocks[key]={api,store}
  const {descriptor}=parse(await readFile(project+'/frontend/src/components/SourceComparison.vue','utf8'))
  const compiled=compileScript(descriptor,{id:key}).content
  const fixture='data:text/javascript,'+encodeURIComponent(
    `const state=globalThis.__sourceComparisonMocks[${JSON.stringify(key)}];`+
    'export const api=state.api;'+
    'export const useSessionStore=()=>state.store;'+
    'export const RouterLink={render:()=>null};'+
    'export default {render:()=>null};')
  const comparisonURL=pathToFileURL(project+'/frontend/src/utils/sourceComparison.js').href
  const candidatesURL=pathToFileURL(project+'/frontend/src/utils/sourceCandidates.js').href
  const labelsURL=pathToFileURL(project+'/frontend/src/utils/sourceLabels.js').href
  const draftURL=pathToFileURL(project+'/frontend/src/utils/comparisonDraft.js').href
  const clockURL=pathToFileURL(project+'/frontend/src/utils/clockCorrection.js').href
  const code=compiled.replace(/from ['"]([^'"]+)['"]/g,(_match,dependency)=>{
    const target=dependency==='vue'?vueURL
      :dependency==='../utils/sourceComparison'?comparisonURL
      :dependency==='../utils/sourceCandidates'?candidatesURL
      :dependency==='../utils/sourceLabels'?labelsURL
      :dependency==='../utils/comparisonDraft'?draftURL
      :dependency==='../utils/clockCorrection'?clockURL:fixture
    return 'from '+JSON.stringify(target)
  })
  const {default:Component}=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64')+'#'+key)
  Component.render=()=>null
  Component.props={preview:{type:Object,required:true},candidatesCsv:{type:String,default:''}}
  const Root={render:()=>h(Component,state)}
  const app=renderer.createApp(Root),vm=app.mount({children:[]})
  await settle()
  const child=vm.$.subTree.component
  return {state:child.setupState,props:state,app,done(){app.unmount();delete globalThis.__sourceComparisonMocks[key]}}
}

function store(extra={}){
  return reactive({
    ready:true,loading:false,chatRunning:false,switchingProject:false,workspaceRevision:1,
    projectState:{current:{id:'project-a'}},
    status:{analysis_revision:2,results_revision:3,data_identity:{kind:'synthetic'}},
    sourceComparison:null,simpleStepRequest:0,simpleStepTarget:0,
    rememberSourceComparison(result){
      this.sourceComparison={comparison_id:result.comparison_id,workspace:this.workspaceRevision,
        projectId:this.projectState.current?.id??null,analysis_revision:this.status.analysis_revision??0,
        results_revision:this.status.results_revision??0,data_version:result.scope?.data_version,
        input_fingerprint:result.scope?.input_fingerprint,synthetic:result.synthetic===true}
    },
    clearSourceComparison(comparisonId){
      if(!comparisonId||this.sourceComparison?.comparison_id===comparisonId)this.sourceComparison=null
    },
    requestSimpleStep(step){this.simpleStepTarget=step;this.simpleStepRequest++},
    ...extra,
  })
}
function candidate(id,name,extra={}){
  return {
    candidate_id:id,name,source_kind:'synthetic_test_position',
    source_kind_label:'仿真测试位置（非真实排口）',source:'受控测试位置，非真实排口',
    screen_status:'pending_verification',manual_confirmation:{confirmed:false},
    chainage_conversion:{value_m:120},reference_line:{status:'projected',distance_to_reference_m:0,ambiguous:false},
    coordinates_wgs84:[0,0],unknowns:['同河段待核实'],...extra,
  }
}
function preview(extra={}){
  return {
    synthetic:true,synthetic_notice:'当前为仿真示例数据；候选为明确标注仿真测试位置。',
    scope:{project_id:'project-a',analysis_revision:2,results_revision:3,
      data_version:'a'.repeat(64),alignment_fingerprint:'b'.repeat(64),
      candidate_input_digest:sha(''),warning:{sample_id:5}},
    warning:{sample_id:5,label:'采样点 #6',time:'2026-01-01T00:00:00'},
    reference:{direction_confirmed:true,reference_path:[[0,0],[0,0.00539]],reference_note:'受控测试参考线',
      model_origin:'2026-01-01T00:00:00+08:00',monitoring_timezone:'Asia/Shanghai',time_offset_s:0,
      max_distance_m:50,ambiguity_m:5,max_speed_mps:10,constituent:'ammonia',
      sample_time_declared:false,sample_time_notice:'样例时间为无时区本地时间，未声明时区'},
    model:{wq_source:{available:true,ready:true,load_kg:1,source_start_h:0,duration_min:10,
      simulation_hours:1,chainage_range:[0,600],pollutant_type:'ammonia',wq_refinement:1,chainage_m:300}},
    candidates:[
      candidate('synthetic-a-test-position','仿真测试位置 A',{chainage_conversion:{value_m:120}}),
      candidate('synthetic-b-test-position','仿真测试位置 B',{chainage_conversion:{value_m:450}}),
    ],
    missing:[],...extra,
  }
}
function responseFor(body,extra={}){
  const base={
    status:'single_compatible',outcome:'single_within_tolerance',
    verdict:'仅备选1在容限内。建议用独立时段或上下游同步采样复核。',
    conclusion:'仅备选1在用户设定容限内（相对比较）；不构成来源认定、责任或概率。',
    synthetic:true,synthetic_notice:'当前为仿真示例数据；候选为明确标注仿真测试位置。',
    matched:43,scenarios:[],contrast:null,absolute_fit_assessed:false,
    scope:{project_id:body.project_id,analysis_revision:body.analysis_revision,
      results_revision:body.results_revision,data_version:body.data_version,
      preview_alignment_fingerprint:body.preview_alignment_fingerprint,
      candidate_input_digest:body.candidate_input_digest,warning:{sample_id:body.sample_id},
      candidates:body.candidates.map(c=>{
        const edited=Object.prototype.hasOwnProperty.call(c,'chainage_m')
        return {candidate_id:c.candidate_id,
          requested_chainage_m:edited?c.chainage_m:120,
          projected_chainage_m:120,position_edited:edited}
      }),
      tolerance_mgL:body.tolerance_mgL,delta_tolerance_mgL:body.delta_tolerance_mgL??null,
      tolerance_basis:body.tolerance_basis,
      input_fingerprint:'f'.repeat(64)},
    assumptions:{load_kg:body.load_kg,source_start_h:body.source_start_h,
      duration_min:body.duration_min,alignment:body.alignment,
      absolute_fit_basis:body.absolute_fit_basis??null},
    evidence:{matched:43,records:43,excluded:0,matched_set_digest:'d'.repeat(64),
      matched_record_ids:[0,1],excluded_reasons:[],metric:'ammonia',
      time_coverage:{pre_emission_records:0,during_emission_records:43,post_emission_records:0,
        emission_window_h:[0,10/60],matched_min_time_h:0.05,matched_max_time_h:0.4},
      space_coverage:{upstream:0,at_position:0,downstream:43,chainage_min_m:210,chainage_max_m:400},
      metric_coverage:{min_measured_mgL:.2,max_measured_mgL:.3,mean_measured_mgL:.25,unit:'mg/L',matched_n:43}},
    tolerance:{mgL:body.tolerance_mgL,basis:body.tolerance_basis,
      baseline_definition:'零负荷情景：同一配准 matched 观测子集',absolute_fit_assessed:false,
      absolute_fit_quality:{notice:'未提供观测误差估计：仅报告相对比较'},
      relative_error_difference:{delta_tolerance_mgL:body.delta_tolerance_mgL??null,
        notice:'容限仅用于相对比较'}},
    reference:{direction_basis:'用户确认的参考线上游→下游方向假设',reference_note:body.alignment.reference_note,
      model_origin:body.alignment.model_origin,monitoring_timezone:body.alignment.monitoring_timezone,
      time_offset_s:body.alignment.time_offset_s,alignment_source:'request_override'},
    quality_control:{available:true,matched_flag_counts:{未触发规则:43},matched_review_record_ids:[],notice:'不删点'},
    model_conditions:{digest:'e'.repeat(64)},
    assumptions_extra:{},notice:[],side_effects:{model_modified:false,project_saved:false,chat_called:false},
    comparison_id:'c'.repeat(32),notices:['固定观测集合'],
    ...extra,
  }
  return base
}
function selectAndFill(view,{candidates=[['synthetic-a-test-position','120'],['synthetic-b-test-position','450']],form={}}={}){
  for(const [id,chainage] of candidates){
    const row=view.state.candidateRows.find(item=>item.candidate_id===id)
    assert.ok(row,id)
    row.selected=true
    row.chainageEdited=true
    row.chainage=String(chainage)
  }
  const {confirmed=true,...rest}=form
  Object.assign(view.state.form,{
    toleranceMgL:'0.05',toleranceBasis:'按测试数据预设容限说明',
    loadKg:'1',sourceStartH:'0',durationMin:'10',...rest,
  })
  view.state.form.confirmed=confirmed
}

test('候选资格与对照作用域预检',()=>{
  const p=preview()
  assert.equal(STRICT_CORRIDOR_M,10)
  assert.equal(candidateEligibility(p.candidates[0],p).eligible,true)
  const near=candidate('near','近距支流点',{source_kind:'user_provided_outfall',
    manual_confirmation:{confirmed:true},reference_line:{status:'projected',distance_to_reference_m:25,ambiguous:false}})
  const nearResult=candidateEligibility(near,{...p,synthetic:false})
  assert.equal(nearResult.eligible,false)
  assert.match(nearResult.reason,/支流|同河段/)
  const unconfirmed=candidate('u','未确认',{source_kind:'user_provided_outfall',
    manual_confirmation:{confirmed:false},reference_line:{status:'projected',distance_to_reference_m:0,ambiguous:false}})
  assert.match(candidateEligibility(unconfirmed,{...p,synthetic:false}).reason,/未人工确认/)
  assert.equal(candidateEligibility(unconfirmed,{...p,synthetic:true}).eligible,true)
  const lead=candidate('lead-1','线索',{source_kind:'excluded_user_lead'})
  assert.match(candidateEligibility(lead,p).reason,/线索/)
  const excluded=candidate('ex','外点',{screen_status:'excluded'})
  assert.match(candidateEligibility(excluded,p).reason,/已排除/)
  const noDirection=candidateEligibility(p.candidates[0],{...p,reference:{...p.reference,direction_confirmed:false}})
  assert.equal(noDirection.eligible,false)
  const ambiguous=candidateEligibility(candidate('a','歧义',{reference_line:{status:'projected',distance_to_reference_m:0,ambiguous:true}}),p)
  assert.equal(ambiguous.eligible,false)
})

test('未选候选/未填容限/未确认时阻止运行并定位字段，不发请求',async()=>{
  let calls=0
  const api={sourceComparison:async()=>{calls++;return responseFor({})}}
  const s=store()
  const view=await mount(api,s)
  try{
    assert.equal(view.state.prerequisites.length,0)
    assert.ok(view.state.errors.candidates)
    assert.ok(view.state.errors.toleranceMgL)
    assert.ok(view.state.errors.toleranceBasis)
    assert.ok(view.state.errors.confirmed)
    await view.state.run()
    assert.equal(calls,0)
    assert.equal(view.state.attempted,true)
    assert.match(view.state.error,/补全/)
    assert.equal(view.state.result,null)
  }finally{view.done()}
  const unavailable=preview({reference:{direction_confirmed:false,reference_path:null},
    model:{wq_source:{available:false,ready:false}},candidates:[]})
  const view2=await mount(api,s,{preview:unavailable})
  try{
    assert.ok(view2.state.prerequisites.length>=3)
    assert.ok(view2.state.prerequisites.some(item=>item.route==='/river#river-alignment'))
    assert.ok(view2.state.prerequisites.some(item=>item.route==='/river#river-hydrodynamics'))
    await view2.state.run()
    assert.equal(calls,0)
  }finally{view2.done()}
})

test('确认后按服务端快照提交一次并可编辑参数/反转流向',async()=>{
  const calls=[]
  const api={sourceComparison:async(body,signal,onWaiting)=>{calls.push({body,signal:!!signal});return responseFor(body)}}
  const s=store()
  const view=await mount(api,s)
  try{
    selectAndFill(view,{
      candidates:[['synthetic-a-test-position','120']],
      form:{deltaToleranceMgL:'0.01',absoluteFitBasis:'本项目观测误差估计说明'},
    })
    assert.equal(Object.keys(view.state.errors).length,0,JSON.stringify(view.state.errors))
    await view.state.run()
    assert.equal(calls.length,1)
    const body=calls[0].body
    assert.equal(body.sample_id,5)
    assert.equal(body.project_id,'project-a')
    assert.equal(body.analysis_revision,2)
    assert.equal(body.results_revision,3)
    assert.equal(body.data_version,'a'.repeat(64))
    assert.equal(body.preview_alignment_fingerprint,'b'.repeat(64))
    assert.equal(body.candidate_input_digest,sha(''))
    assert.deepEqual(body.candidates,[{candidate_id:'synthetic-a-test-position',chainage_m:120,position_edited:true}])
    assert.equal(body.alignment.model_origin,'2026-01-01T00:00:00+08:00')
    assert.equal(body.alignment.monitoring_timezone,'Asia/Shanghai')
    assert.equal(body.alignment.confirmed,true)
    assert.equal(body.load_kg,1)
    assert.equal(body.source_start_h,0)
    assert.equal(body.duration_min,10)
    assert.equal(body.tolerance_mgL,0.05)
    assert.equal(body.tolerance_basis,'按测试数据预设容限说明')
    assert.equal(body.delta_tolerance_mgL,0.01)
    assert.equal(body.absolute_fit_basis,'本项目观测误差估计说明')
    assert.equal(body.confirmed,true)
    assert.ok(view.state.result)
    assert.equal(view.state.error,'')
    assert.equal(s.sourceComparison?.comparison_id,'c'.repeat(32))
    // Change an input after result: old result immediately invalid.
    view.state.form.toleranceMgL='0.1'
    await settle()
    assert.equal(view.state.result,null)
    assert.equal(view.state.stale,true)
    assert.equal(view.state.form.confirmed,false)
    assert.equal(s.sourceComparison,null)
    // Reverse flow editing reverses reference path.
    const before=JSON.parse(view.state.form.referencePathText)
    await view.state.reverseReference()
    const after=JSON.parse(view.state.form.referencePathText)
    assert.deepEqual(after,[...before].reverse())
  }finally{view.done()}
})

test('重挂载后修改表单输入会清空已保存的阶段C对照引用，避免沿用旧对照',async()=>{
  let calls=0
  const api={sourceComparison:async body=>{calls++;return responseFor(body)}}
  const s=store()
  const first=await mount(api,s)
  try{
    selectAndFill(first,{candidates:[['synthetic-a-test-position','120']]})
    await first.state.run();await settle()
    assert.ok(first.state.result)
    assert.ok(s.sourceComparison)
  }finally{first.done()}
  assert.ok(s.sourceComparison,'step switch/unmount keeps ref for step4')
  const second=await mount(api,s)
  try{
    assert.equal(second.state.result,null)
    second.state.form.sourceStartH='0.12'
    await settle()
    assert.equal(s.sourceComparison,null)
    assert.equal(calls,1)
  }finally{second.done()}
})

test('双击只发一次，等待读取有提示，输入修改中止并在途响应不回填',async()=>{
  const pending=deferred();const calls=[];let waitingCb=null
  const api={sourceComparison:async(body,signal,onWaiting)=>{calls.push(body);waitingCb=onWaiting;return pending.promise}}
  const s=store()
  const view=await mount(api,s,{preview:preview()})
  try{
    selectAndFill(view,{candidates:[['synthetic-a-test-position','120']]})
    const first=view.state.run()
    const second=view.state.run()
    await waitFor(()=>calls.length===1)
    await second
    assert.equal(calls.length,1)
    assert.equal(view.state.submitting,true)
    waitingCb?.()
    await settle()
    assert.equal(view.state.waiting,true)
    // Edit while in flight: aborts token, clears busy, old response discarded.
    view.state.form.sourceStartH='0.1'
    await settle()
    assert.equal(view.state.submitting,false)
    assert.equal(view.state.stale,true)
    assert.equal(view.state.result,null)
    pending.resolve(responseFor(calls[0]))
    await first;await settle()
    assert.equal(view.state.result,null)
    assert.equal(view.state.error,'')
    assert.equal(calls.length,1)
  }finally{view.done()}
})

test('锁忙/服务端错误保留输入且不自动重试，作用域不一致响应被丢弃',async()=>{
  let calls=0
  const api={sourceComparison:async()=>{
    calls++
    const error=new Error('当前会话正在处理任务，请完成后再重试')
    error.status=409;error.payload={detail:error.message}
    throw error
  }}
  const s=store()
  const view=await mount(api,s)
  try{
    selectAndFill(view,{candidates:[['synthetic-a-test-position','120']],
      form:{toleranceMgL:'0.2',toleranceBasis:'保留的容限依据'}})
    await view.state.run()
    assert.equal(calls,1)
    assert.match(view.state.error,/正在处理任务/)
    assert.equal(view.state.result,null)
    assert.equal(view.state.submitting,false)
    assert.equal(view.state.form.toleranceMgL,'0.2')
    assert.equal(view.state.form.toleranceBasis,'保留的容限依据')
    const row=view.state.candidateRows.find(item=>item.candidate_id==='synthetic-a-test-position')
    assert.equal(row.selected,true)
    assert.equal(row.chainage,'120')
  }finally{view.done()}
  const mismatch=await mount({sourceComparison:async body=>{
    const base=responseFor(body)
    return {...base,scope:{...base.scope,project_id:'other-project'}}
  }},s)
  try{
    selectAndFill(mismatch,{candidates:[['synthetic-a-test-position','120']]})
    await mismatch.state.run()
    assert.equal(mismatch.state.result,null)
    assert.match(mismatch.state.error,/不一致/)
  }finally{mismatch.done()}
})

test('最多选择3个候选，不静默截断；候选桩号超出模型范围有字段错误',async()=>{
  const extra=preview({candidates:[
    candidate('c1','候选1'),candidate('c2','候选2'),candidate('c3','候选3'),candidate('c4','候选4'),
  ]})
  let calls=0
  const view=await mount({sourceComparison:async body=>{calls++;return responseFor(body)}},store(),{preview:extra})
  try{
    for(const id of ['c1','c2','c3']){
      const row=view.state.candidateRows.find(r=>r.candidate_id===id)
      view.state.toggleCandidate(row,{target:{checked:true}})
    }
    const fourth=view.state.candidateRows.find(r=>r.candidate_id==='c4')
    view.state.toggleCandidate(fourth,{target:{checked:true}})
    assert.equal(fourth.selected,false)
    assert.equal(view.state.selectedCount,3)
    assert.match(view.state.error,/最多选择3个/)
    const firstRow=view.state.candidateRows.find(r=>r.candidate_id==='c1')
    firstRow.chainage='999'
    firstRow.chainageEdited=true
    Object.assign(view.state.form,{toleranceMgL:'0.05',toleranceBasis:'测试依据',confirmed:true})
    assert.ok(view.state.errors['candidate:c1'])
    await view.state.run()
    assert.equal(calls,0)
  }finally{view.done()}
})

test('参考线变化使未编辑候选旧桩号失效，提交省略桩号由服务端重投影并重新确认',async()=>{
  const calls=[]
  const api={sourceComparison:async body=>{calls.push(body);return responseFor(body)}}
  const s=store()
  const view=await mount(api,s)
  try{
    const row=view.state.candidateRows.find(item=>item.candidate_id==='synthetic-a-test-position')
    row.selected=true
    assert.equal(row.chainage,'120')
    assert.equal(row.chainageEdited,false)
    Object.assign(view.state.form,{toleranceMgL:'0.05',toleranceBasis:'测试依据'})
    view.state.form.confirmed=true
    assert.equal(Object.keys(view.state.errors).length,0,JSON.stringify(view.state.errors))
    const before=JSON.parse(view.state.form.referencePathText)
    await view.state.reverseReference()
    await settle()
    assert.equal(row.chainage,'')
    assert.equal(row.needsReprojection,true)
    assert.equal(row.chainageEdited,false)
    assert.equal(view.state.form.confirmed,false)
    assert.ok(view.state.errors.confirmed)
    await view.state.run()
    assert.equal(calls.length,0)
    view.state.form.confirmed=true
    await view.state.run()
    assert.equal(calls.length,1)
    assert.deepEqual(calls[0].candidates,[{candidate_id:'synthetic-a-test-position'}])
    assert.deepEqual(JSON.parse(JSON.stringify(calls[0].alignment.reference_path)),[...before].reverse())
    assert.ok(view.state.result)
    assert.equal(view.state.result.scope.candidates[0].position_edited,false)
    assert.equal(view.state.result.scope.candidates[0].requested_chainage_m,
      view.state.result.scope.candidates[0].projected_chainage_m)
  }finally{view.done()}
})

test('手动编辑候选桩号显式发送 position_edited，服务端回传不一致时丢弃',async()=>{
  let calls=0
  const api={sourceComparison:async body=>{calls++;return responseFor(body)}}
  const s=store()
  const view=await mount(api,s)
  try{
    const row=view.state.candidateRows.find(item=>item.candidate_id==='synthetic-a-test-position')
    row.selected=true
    row.chainage='150'
    view.state.markChainageEdited(row)
    assert.equal(row.chainageEdited,true)
    Object.assign(view.state.form,{toleranceMgL:'0.05',toleranceBasis:'测试依据'})
    view.state.form.confirmed=true
    await view.state.run()
    assert.equal(calls,1)
    // The stub response echoes body; adjust a second call to fake unedited server result.
    assert.ok(view.state.result)
  }finally{view.done()}
  const bad=await mount({sourceComparison:async body=>{
    const base=responseFor(body)
    return {...base,scope:{...base.scope,candidates:[
      {candidate_id:'synthetic-a-test-position',requested_chainage_m:120,
       projected_chainage_m:120,position_edited:false}]}}
  }},s)
  try{
    selectAndFill(bad,{candidates:[['synthetic-a-test-position','150']]})
    await bad.state.run()
    assert.equal(bad.state.result,null)
    assert.match(bad.state.error,/不一致/)
  }finally{bad.done()}
})

test('清空手动编辑候选桩号恢复服务端自动重投影并重置确认',async()=>{
  const calls=[]
  const api={sourceComparison:async body=>{calls.push(body);return responseFor(body)}}
  const s=store()
  const view=await mount(api,s)
  try{
    const row=view.state.candidateRows.find(item=>item.candidate_id==='synthetic-a-test-position')
    row.selected=true
    view.state.onChainageInput(row,'150')
    await settle()
    assert.equal(row.chainageEdited,true)
    assert.equal(row.chainage,'150')
    Object.assign(view.state.form,{toleranceMgL:'0.05',toleranceBasis:'测试依据'})
    view.state.form.confirmed=true
    assert.equal(Object.keys(view.state.errors).length,0,JSON.stringify(view.state.errors))
    view.state.onChainageInput(row,'')
    await settle()
    assert.equal(row.chainage,'')
    assert.equal(row.chainageEdited,false)
    assert.equal(row.needsReprojection,true)
    assert.equal(view.state.form.confirmed,false)
    assert.ok(view.state.errors.confirmed)
    assert.equal(view.state.errors['candidate:synthetic-a-test-position'],undefined)
    await view.state.run()
    assert.equal(calls.length,0)
    view.state.form.confirmed=true
    await view.state.run()
    assert.equal(calls.length,1)
    assert.deepEqual(calls[0].candidates,[{candidate_id:'synthetic-a-test-position'}])
    assert.ok(view.state.result)
    assert.equal(view.state.result.scope.candidates[0].position_edited,false)
  }finally{view.done()}
})

// ---- 第三轮加固：草稿恢复不混选、不覆盖、换预警/换CSV不套旧值，恢复仅输入且需重新确认 ----
function memStorage() {
  const m = new Map()
  return { m, getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: k => m.delete(k) }
}
function withSessionStorage(storage) {
  const prev = globalThis.sessionStorage
  Object.defineProperty(globalThis, 'sessionStorage', { value: storage, configurable: true, writable: true })
  return () => Object.defineProperty(globalThis, 'sessionStorage', { value: prev, configurable: true, writable: true })
}
const { saveComparisonInputs, loadComparisonInputs } = await import(
  pathToFileURL(project + '/frontend/src/utils/comparisonDraft.js').href)

test('草稿恢复：恢复前已选B时不得混选或覆盖，恢复入口禁用并可“不再提示”', async () => {
  const api = { sourceComparison: async (body, signal, onWaiting) => responseFor(body) }
  const s = store()
  const view = await mount(api, s, { preview: preview() })
  const storage = memStorage(); const restore = withSessionStorage(storage)
  try {
    // 先像真实页面那样填一次，产生同范围草稿；卸载后重挂载模拟刷新
    selectAndFill(view, { candidates: [['synthetic-a-test-position', '120']], form: { toleranceMgL: '0.75', toleranceBasis: '上次填写的依据' } })
    await settle()
    const scope = view.state.scopeKey
    assert.equal(typeof scope, 'string')
    const saved = JSON.parse(storage.getItem('wq:comparison-inputs'))
    assert.equal(saved.scope, scope)
    view.done()
    // 刷新后用户先选了 B（不点恢复）并改了容限
    const view2 = await mount(api, s, { preview: preview() })
    try {
      const rowB = view2.state.candidateRows.find(item => item.candidate_id === 'synthetic-b-test-position')
      rowB.selected = true
      view2.state.form.toleranceMgL = '0.30'
      await settle()
      assert.ok(view2.state.recoveryDraft, '应提示可恢复')
      view2.state.restoreDraftInputs()
      await settle()
      // 不得把草稿 A 追加到已选 B 上，也不得把容限从 0.30 覆盖成 0.75
      assert.deepEqual(view2.state.candidateRows.filter(r => r.selected).map(r => r.candidate_id), ['synthetic-b-test-position'])
      assert.equal(view2.state.form.toleranceMgL, '0.30')
      assert.equal(view2.state.recoveryBlocked, true)
      assert.match(view2.state.recoveryBlockedText, /未.*混选|覆盖/)
      assert.equal(view2.state.form.confirmed, false)
      // 草稿仍在（未被覆盖删除）
      assert.ok(loadComparisonInputs(storage, scope))
    } finally { view2.done() }
  } finally { restore() }
})

test('草稿恢复：已满3个候选时不截断不混选；清空输入后仍可从同一草稿恢复且确认未勾选', async () => {
  const api = { sourceComparison: async (body, signal, onWaiting) => responseFor(body) }
  const s = store()
  const p = preview({ candidates: [
    candidate('synthetic-a-test-position', '仿真测试位置 A'),
    candidate('synthetic-b-test-position', '仿真测试位置 B'),
    candidate('synthetic-c-test-position', '仿真测试位置 C'),
  ] })
  const view = await mount(api, s, { preview: p })
  const storage = memStorage(); const restore = withSessionStorage(storage)
  try {
    selectAndFill(view, { candidates: [['synthetic-a-test-position', '120']], form: { toleranceMgL: '0.75', toleranceBasis: '上次填写的依据', confirmed: true } })
    await settle()
    view.done()
    const view2 = await mount(api, s, { preview: p })
    try {
      view2.state.form.confirmed = false
      for (const r of view2.state.candidateRows) { r.selected = true; r.chainageEdited = false; r.chainage = '' }
      await settle()
      view2.state.restoreDraftInputs(); await settle()
      assert.equal(view2.state.candidateRows.filter(r => r.selected).length, 3)
      assert.equal(view2.state.recoveryBlocked, true)
      // 清空用户输入后 blocked 自动收起，重新点恢复只填输入、确认必须保持未勾选
      for (const r of view2.state.candidateRows) { r.selected = false; r.chainage = '' }
      Object.assign(view2.state.form, { toleranceMgL: '', toleranceBasis: '', loadKg: '', sourceStartH: '', durationMin: '', deltaToleranceMgL: '', absoluteFitBasis: '', referencePathText: '[]', referenceNote: '', modelOrigin: '' })
      await settle()
      assert.equal(view2.state.recoveryBlocked, false)
      view2.state.restoreDraftInputs(); await settle()
      assert.equal(view2.state.recoveryBlocked, false)
      assert.deepEqual(view2.state.candidateRows.filter(r => r.selected).map(r => r.candidate_id), ['synthetic-a-test-position'])
      assert.equal(String(view2.state.form.toleranceMgL), '0.75')
      assert.equal(view2.state.form.confirmed, false)
      assert.equal(view2.state.result, null)
    } finally { view2.done() }
  } finally { restore() }
})

test('草稿恢复范围绑定预警与候选CSV：换预警/换CSV后不出旧提示、不套旧值', async () => {
  const api = { sourceComparison: async (body, signal, onWaiting) => responseFor(body) }
  const s = store()
  const p1 = preview()
  const view = await mount(api, s, { preview: p1 })
  const storage = memStorage(); const restore = withSessionStorage(storage)
  try {
    selectAndFill(view, { candidates: [['synthetic-a-test-position', '120']], form: { toleranceMgL: '0.75', toleranceBasis: '上次填写的依据' } })
    await settle()
    view.done()
    // 换预警（sample_id=5 → 9）
    const p2 = preview({ warning: { sample_id: 9 }, scope: { ...p1.scope, warning: { sample_id: 9 } } })
    const v2 = await mount(api, s, { preview: p2 })
    try {
      assert.equal(v2.state.recoveryDraft, null, '换预警后不应显示旧预警的草稿提示')
      assert.equal(loadComparisonInputs(storage, v2.state.scopeKey), null)
    } finally { v2.done() }
    // 换 CSV：同一预警但候选CSV变了
    const p3 = preview()
    const v3 = await mount(api, s, { preview: p3, candidatesCsv: 'name,lat,lon\nx,0,0.001\n' })
    try {
      assert.equal(v3.state.recoveryDraft, null, '换CSV后不应套用旧草稿')
    } finally { v3.done() }
  } finally { restore() }
})
