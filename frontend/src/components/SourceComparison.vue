<script setup>
import {computed,nextTick,onBeforeUnmount,reactive,ref,watch} from 'vue'
import {RouterLink} from 'vue-router'
import {api} from '../api/client'
import {useSessionStore} from '../stores/session'
import {candidateEligibility,comparisonMatches} from '../utils/sourceComparison'
import {isSyntheticStatus} from '../utils/sourceCandidates'
import ScenarioResults from './ScenarioResults.vue'
import AskContext from './AskContext.vue'

const props=defineProps({
  preview:{type:Object,required:true},
  candidatesCsv:{type:String,default:''},
})
const store=useSessionStore()
const synthetic=computed(()=>props.preview.synthetic===true||isSyntheticStatus(store.status))
const wqSource=computed(()=>props.preview.model?.wq_source||{available:false,ready:false})
const modelRange=computed(()=>Array.isArray(wqSource.value.chainage_range)?wqSource.value.chainage_range:null)
const simulationHours=computed(()=>Number(wqSource.value.simulation_hours))
const reference=computed(()=>props.preview.reference||{})
const candidateRows=ref((props.preview.candidates||[]).map(candidate=>{
  const eligibility=candidateEligibility(candidate,props.preview)
  const chainage=candidate.chainage_conversion?.value_m
  return {
    candidate_id:candidate.candidate_id,name:candidate.name,
    source_kind:candidate.source_kind,source_kind_label:candidate.source_kind_label,
    source:candidate.source,manual_confirmation:candidate.manual_confirmation,
    eligibility,selected:false,
    chainage:chainage===null||chainage===undefined?'':String(Number(Number(chainage).toPrecision(8))),
    projectedChainage:chainage,
    distance:candidate.reference_line?.distance_to_reference_m,
    screen_status:candidate.screen_status,
    unknowns:candidate.unknowns||[],
    chainageEdited:false,needsReprojection:false,
  }
}))
const form=reactive({
  referencePathText:JSON.stringify(reference.value.reference_path||[],null,1),
  referenceNote:reference.value.reference_note||'',
  modelOrigin:reference.value.model_origin||'',
  monitoringTimezone:reference.value.monitoring_timezone||'',
  timeOffsetSeconds:String(reference.value.time_offset_s??0),
  loadKg:wqSource.value.ready&&wqSource.value.load_kg!=null?String(wqSource.value.load_kg):'',
  sourceStartH:wqSource.value.ready&&wqSource.value.source_start_h!=null?String(wqSource.value.source_start_h):'',
  durationMin:wqSource.value.ready&&wqSource.value.duration_min!=null?String(wqSource.value.duration_min):'',
  toleranceMgL:'',
  toleranceBasis:'',
  deltaToleranceMgL:'',
  absoluteFitBasis:'',
  confirmed:false,
})
const attempted=ref(false),result=ref(null),submitting=ref(false),waiting=ref(false),error=ref(''),stale=ref(false)
let requestToken=0,controller=null,disposed=false,activeRequest=false
const selectedCount=computed(()=>candidateRows.value.filter(row=>row.selected).length)
const parsedReference=computed(()=>{
  try{
    const parsed=JSON.parse(form.referencePathText)
    if(!Array.isArray(parsed)||parsed.length<2||parsed.length>500)
      return {valid:false,error:'参考线须为2~500个WGS84[纬度,经度]点'}
    for(const point of parsed){
      if(!Array.isArray(point)||point.length!==2)return {valid:false,error:'每个参考线点须为[纬度,经度]'}
      const lat=Number(point[0]),lon=Number(point[1])
      if(!Number.isFinite(lat)||!Number.isFinite(lon)||Math.abs(lat)>85||Math.abs(lon)>180)
        return {valid:false,error:'参考线坐标须为有限WGS84经纬度（纬度±85°、经度±180°）'}
    }
    return {valid:true,path:parsed,error:''}
  }catch(e){
    return {valid:false,error:'参考线须为JSON二维数组，例如 [[纬度,经度],[纬度,经度]]'}
  }
})
const prerequisites=computed(()=>{
  const items=[]
  if(!reference.value.direction_confirmed||!reference.value.reference_path?.length){
    items.push({code:'alignment',
      text:'缺少已确认参考线、流向与时间原点：请先在河道页核对并保存参考线与流向。',
      route:'/river#river-alignment'})
  }
  if(!wqSource.value.available||!wqSource.value.ready){
    items.push({code:'model_wq',
      text:'缺少可用于同批对照的单源污染情景模拟结果：请先在河道页完成初始化、恒定流水动力与污染情景模拟。',
      route:'/river#river-hydrodynamics'})
  }
  if(!candidateRows.value.some(row=>row.eligibility.eligible)){
    items.push({code:'no_eligible_candidates',
      text:'当前没有可自动纳入对照的候选；未核实线索、支流待核实或已排除候选不会自动参与，请补充或核实候选。',
      route:'/river#river-alignment'})
  }
  return items
})
const errors=computed(()=>{
  const out={}
  if(!parsedReference.value.valid)out.referencePath=parsedReference.value.error
  if(!form.referenceNote.trim())out.referenceNote='请填写参考线来源与核对说明（流向依据）'
  if(!form.modelOrigin.trim())out.modelOrigin='请填写模拟 T=0 的绝对时间（须含时区偏移）'
  else if(!/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$/.test(form.modelOrigin.trim()))
    out.modelOrigin='时间须含完整日期和时区偏移，例如 2026-10-24T09:00:00+08:00'
  if(!form.monitoringTimezone.trim())out.monitoringTimezone='请填写IANA监测时区，例如 Asia/Shanghai'
  const offset=Number(form.timeOffsetSeconds)
  if(form.timeOffsetSeconds===''||!Number.isFinite(offset)||offset< -86400||offset>86400)
    out.timeOffsetSeconds='仪器时钟修正须为 -86400~86400 秒'
  const load=Number(form.loadKg)
  if(form.loadKg===''||!Number.isFinite(load)||load<=0)out.loadKg='负荷须为正数（kg）'
  const start=Number(form.sourceStartH)
  if(form.sourceStartH===''||!Number.isFinite(start)||start<0)
    out.sourceStartH='排放开始时刻须为非负数（h）'
  else if(Number.isFinite(simulationHours.value)&&start>=simulationHours.value)
    out.sourceStartH=`排放开始时刻须早于当前模拟时长 ${simulationHours.value} h`
  const duration=Number(form.durationMin)
  if(form.durationMin===''||!Number.isFinite(duration)||duration<=0)
    out.durationMin='持续时间须为正数（min）'
  const tolerance=Number(form.toleranceMgL)
  if(form.toleranceMgL===''||!Number.isFinite(tolerance)||tolerance<=0)
    out.toleranceMgL='请填写大于0的RMSE容限（mg/L）'
  if(form.toleranceBasis.trim().length<2)
    out.toleranceBasis='请填写容限依据（如何运行前确定，不能留空或只填空白）'
  const deltaRaw=String(form.deltaToleranceMgL??'').trim()
  if(deltaRaw!==''){
    const delta=Number(deltaRaw)
    if(!Number.isFinite(delta)||delta<=0)out.deltaToleranceMgL='ΔRMSE判别容限须为大于0的数（mg/L），或留空'
  }
  const selected=candidateRows.value.filter(row=>row.selected)
  if(!selected.length)out.candidates='请选择至少1个可对照候选；线索、待核实和未确认候选不会自动纳入'
  if(selected.length>3)out.candidates='最多选择3个候选进行同批对照；系统不会静默截断候选'
  for(const row of selected){
    if(!row.chainageEdited)continue
    const value=Number(row.chainage)
    const key='candidate:'+row.candidate_id
    if(row.chainage===''||!Number.isFinite(value)||value<0){
      out[key]=`请填写候选「${row.name}」的模型对照桩号（m），或改由服务端按当前参考线重投影`;continue
    }
    if(modelRange.value&&(value<modelRange.value[0]||value>modelRange.value[1])){
      out[key]=`候选桩号须在当前模型水质网格 ${Number(Number(modelRange.value[0]).toPrecision(6))}–${Number(Number(modelRange.value[1]).toPrecision(6))} m 内；请编辑候选桩号`
    }
  }
  if(!form.confirmed)out.confirmed='请明确确认候选、参考线/流向、时间时区、负荷假设与容限后再运行'
  return out
})
const inputSnapshot=computed(()=>JSON.stringify({
  form:{...form,confirmed:false},
  candidates:candidateRows.value.map(row=>({id:row.candidate_id,selected:row.selected,
    chainage:row.chainage,edited:row.chainageEdited})),
  preview:[props.preview.scope?.data_version,props.preview.scope?.alignment_fingerprint,
    props.preview.scope?.candidate_input_digest,props.preview.warning?.sample_id],
  csv:(props.candidatesCsv||'').trim(),
}))
const formSnapshot=computed(()=>JSON.stringify({input:inputSnapshot.value,confirmed:form.confirmed}))
const firstError=computed(()=>{
  const keys=Object.keys(errors.value)
  if(!keys.length)return ''
  return errors.value[keys[0]]
})
function fieldId(key){
  return {'referencePath':'cmp-reference-path','referenceNote':'cmp-reference-note',
    'modelOrigin':'cmp-model-origin','monitoringTimezone':'cmp-timezone',
    'timeOffsetSeconds':'cmp-time-offset','loadKg':'cmp-load','sourceStartH':'cmp-source-start',
    'durationMin':'cmp-duration','toleranceMgL':'cmp-tolerance','toleranceBasis':'cmp-tolerance-basis',
    'deltaToleranceMgL':'cmp-delta-tolerance','candidates':'cmp-candidates','confirmed':'cmp-confirmed'}[key]
    || (key.startsWith('candidate:')?'cmp-candidate-'+key.slice('candidate:'.length):'')
}
async function focusFirstError(){
  await nextTick()
  if(typeof document==='undefined')return
  const key=Object.keys(errors.value)[0]
  if(!key)return
  const id=fieldId(key)
  const el=(id&&document.getElementById(id))||document.getElementById('source-comparison')
  if(el?.scrollIntoView)el.scrollIntoView({block:'center'})
  if(el?.focus)el.focus({preventScroll:true})
}
function invalidate(message=true){
  const wasActive=!!result.value||submitting.value||activeRequest
  if(result.value?.comparison_id)store.clearSourceComparison(result.value.comparison_id)
  else if(store.sourceComparison)store.clearSourceComparison(store.sourceComparison.comparison_id)
  requestToken++;controller?.abort();controller=null;submitting.value=false;activeRequest=false;waiting.value=false
  result.value=null;error.value=''
  if(wasActive&&message)stale.value=true
}
watch(inputSnapshot,(next,prev)=>{
  if(prev===undefined||next===prev)return
  invalidate(true)
  if(form.confirmed)form.confirmed=false
},{flush:'sync'})
watch(()=>form.confirmed,(next,prev)=>{
  if(prev===undefined||next===prev)return
  if(submitting.value||result.value||activeRequest)invalidate(true)
},{flush:'sync'})
watch(()=>form.referencePathText,(next,prev)=>{
  if(prev===undefined||next===prev)return
  for(const row of candidateRows.value){
    if(!row.chainageEdited){
      row.chainage=''
      row.projectedChainage=null
      row.needsReprojection=true
    }
  }
},{flush:'sync'})
const scopeKey=computed(()=>JSON.stringify([store.workspaceRevision,store.projectState.current?.id??null,
  store.status.analysis_revision??0,store.status.results_revision??0]))
watch(scopeKey,(next,prev)=>{if(prev===undefined||next===prev)return;invalidate(true)})
function currentCsv(){return (props.candidatesCsv||'').trim()}
function selectedPayload(){
  return candidateRows.value.filter(row=>row.selected).map(row=>{
    const item={candidate_id:row.candidate_id}
    if(row.chainageEdited){
      const value=Number(row.chainage)
      if(Number.isFinite(value)){item.chainage_m=value;item.position_edited=true}
    }
    return item
  })
}
function captureContext(){
  const workspace=store.workspaceRevision,projectId=store.projectState.current?.id??null
  const analysisRevision=store.status.analysis_revision??0,resultsRevision=store.status.results_revision??0
  const snapshot=formSnapshot.value,csv=currentCsv()
  const selected=selectedPayload()
  const sampleId=props.preview.warning?.sample_id
  return {
    workspace,projectId,analysisRevision,resultsRevision,sampleId,snapshot,csv,
    dataVersion:props.preview.scope?.data_version,
    previewAlignmentFingerprint:props.preview.scope?.alignment_fingerprint??null,
    candidateInputDigest:props.preview.scope?.candidate_input_digest,
    synthetic:props.preview.synthetic===true,
    candidates:selected,
    referencePath:parsedReference.value.path,
    modelOrigin:form.modelOrigin.trim(),
    monitoringTimezone:form.monitoringTimezone.trim(),
    referenceNote:form.referenceNote.trim(),
    timeOffset:Number(form.timeOffsetSeconds),
    maxDistanceM:Number(reference.value.max_distance_m??50),
    ambiguityM:Number(reference.value.ambiguity_m??5),
    maxSpeedMps:Number(reference.value.max_speed_mps??10),
    constituent:reference.value.constituent==='do'?'do':'ammonia',
    loadKg:Number(form.loadKg),sourceStartH:Number(form.sourceStartH),durationMin:Number(form.durationMin),
    toleranceMgL:Number(form.toleranceMgL),toleranceBasis:form.toleranceBasis.trim(),
    deltaToleranceMgL:String(form.deltaToleranceMgL??'').trim()?Number(form.deltaToleranceMgL):null,
    absoluteFitBasis:form.absoluteFitBasis.trim()||null,
    current:()=>!disposed&&!store.switchingProject&&workspace===store.workspaceRevision
      &&projectId===(store.projectState.current?.id??null)
      &&analysisRevision===(store.status.analysis_revision??0)
      &&resultsRevision===(store.status.results_revision??0)
      &&snapshot===formSnapshot.value&&csv===currentCsv()
      &&sampleId===props.preview.warning?.sample_id,
  }
}
async function run(){
  if(submitting.value)return
  if(prerequisites.value.length){error.value=prerequisites.value[0].text;return}
  if(store.switchingProject||store.loading||store.chatRunning){error.value='当前操作进行中，请稍候再运行对照。';return}
  attempted.value=true
  if(Object.keys(errors.value).length){
    error.value='请先补全并修正标出的字段，再运行同批对照。'
    await focusFirstError();return
  }
  const captured=captureContext()
  if(!captured.current())return
  requestToken++;controller?.abort();controller=new AbortController()
  const token=requestToken
  if(store.sourceComparison)store.clearSourceComparison(store.sourceComparison.comparison_id)
  submitting.value=true;activeRequest=true;waiting.value=false;result.value=null;error.value='';stale.value=false
  const body={
    sample_id:captured.sampleId,project_id:captured.projectId,
    analysis_revision:captured.analysisRevision,results_revision:captured.resultsRevision,
    data_version:captured.dataVersion,
    preview_alignment_fingerprint:captured.previewAlignmentFingerprint,
    candidate_input_digest:captured.candidateInputDigest,
    candidates:captured.candidates,
    alignment:{
      reference_path:captured.referencePath,
      model_origin:captured.modelOrigin,
      monitoring_timezone:captured.monitoringTimezone,
      time_offset_s:captured.timeOffset,
      max_distance_m:captured.maxDistanceM,
      ambiguity_m:captured.ambiguityM,
      max_speed_mps:captured.maxSpeedMps,
      confirmed:true,
      reference_note:captured.referenceNote,
      constituent:captured.constituent,
    },
    load_kg:captured.loadKg,source_start_h:captured.sourceStartH,duration_min:captured.durationMin,
    tolerance_mgL:captured.toleranceMgL,tolerance_basis:captured.toleranceBasis,
    confirmed:true,
  }
  if(captured.deltaToleranceMgL!==null)body.delta_tolerance_mgL=captured.deltaToleranceMgL
  if(captured.absoluteFitBasis!==null)body.absolute_fit_basis=captured.absoluteFitBasis
  if(captured.csv)body.candidates_csv=captured.csv
  try{
    const data=await api.sourceComparison(body,controller.signal,()=>{if(token===requestToken)waiting.value=true})
    if(token!==requestToken||!captured.current())return
    if(!comparisonMatches(data,captured)){
      error.value='返回的对照结果与当前项目、版本或确认输入不一致，已丢弃；请重新确认运行。';return
    }
    result.value=data
    store.rememberSourceComparison(data)
  }catch(e){
    if(token===requestToken&&captured.current()&&e.name!=='AbortError')
      error.value=e.message||'同批对照未完成，请核对输入后重试；已填写内容均保留。'
  }finally{
    if(token===requestToken){submitting.value=false;activeRequest=false;waiting.value=false}
  }
}
function reverseReference(){
  attempted.value=true
  if(!parsedReference.value.valid){error.value=parsedReference.value.error;return}
  form.referencePathText=JSON.stringify([...parsedReference.value.path].reverse(),null,1)
}
function toggleCandidate(row,event){
  if(event.target.checked&&selectedCount.value>=3){
    event.target.checked=false
    error.value='最多选择3个候选进行同批对照；未静默截断，请先取消其他候选。'
    return
  }
  row.selected=event.target.checked
  error.value=''
}
function markChainageEdited(row){
  row.chainageEdited=true
  row.needsReprojection=false
}
function onChainageInput(row,value){
  if(value===''||value===null||value===undefined){
    row.chainage=''
    row.chainageEdited=false
    row.projectedChainage=null
    row.needsReprojection=true
    return
  }
  row.chainage=String(value)
  markChainageEdited(row)
}
function fmt(value,digits=5){
  if(value===null||value===undefined||!Number.isFinite(Number(value)))return '—'
  return Number(Number(value).toPrecision(digits)).toString()
}
function idsText(ids){return Array.isArray(ids)&&ids.length?ids.join(', '):'无'}
function flagText(counts){
  return Object.entries(counts||{}).map(([key,value])=>`${key}：${value}`).join('；')
}
onBeforeUnmount(()=>{disposed=true;requestToken++;controller?.abort()})
</script>
<template>
  <section id="source-comparison" class="source-comparison" aria-label="确认后同批情景对照">
    <h3>确认后自动情景对照</h3>
    <p class="lead">核对并可编辑候选、参考线/流向、时间时区、负荷假设与容限；只有明确确认后才会在服务端复用当前模型，对同一批已配准观测比较零负荷、当前源和所选候选。不调用 AI、不保存项目、不修改当前模型。</p>
    <p v-if="synthetic" class="synthetic-badge" role="note">仿真示例数据：候选为受控仿真测试位置，不代表真实企业、排口、责任或概率；不调用外部查询。</p>
    <section v-if="prerequisites.length" class="missing" aria-label="对照前置条件">
      <h4>仍缺少的前置条件</h4>
      <ul><li v-for="item in prerequisites" :key="item.code">
        {{item.text}} <RouterLink :to="item.route">去补充 →</RouterLink>
      </li></ul>
    </section>
    <p v-if="reference.sample_time_declared===false" class="warning" role="status">
      样例/文件时间为无时区本地时间：{{reference.sample_time_notice}}
      本次需在下方核对模拟时间原点与监测时区，并由确认操作明确采用这时区假设。
    </p>

    <fieldset class="group" aria-label="可对照候选">
      <legend>候选（最多3个；未核实线索/待核实候选不自动纳入）</legend>
      <p class="hint">候选来自阶段A清单并由服务端按候选ID核验；默认不自动勾选。可直接修改模型对照桩号，但支流/未确认/已排除候选不能绕过核验。</p>
      <article v-for="row in candidateRows" :key="row.candidate_id" class="candidate-row" :data-eligible="row.eligibility.eligible">
        <label class="check">
          <input type="checkbox" :checked="row.selected" :disabled="!row.eligibility.eligible||(!row.selected&&selectedCount>=3)"
            :data-candidate-id="row.candidate_id" @change="toggleCandidate(row,$event)" />
          <span><strong>{{row.name}}</strong> · {{row.source_kind_label}}</span>
        </label>
        <span class="meta">阶段A参考线投影 {{fmt(row.projectedChainage,6)}} m · 距参考线 {{fmt(row.distance,3)}} m · 来源：{{row.source}}</span>
        <span v-if="row.needsReprojection" class="warning">该候选旧投影/手动桩号已失效，将由服务端按当前参考线重新投影；如需人工假设桩号请直接填写。</span>
        <span v-else-if="!row.chainageEdited&&row.eligibility.eligible" class="hint">未手动修改时，提交将省略桩号并由服务端按当前参考线重投影；直接填写则作为显式人工编辑桩号。</span>
        <span v-if="!row.eligibility.eligible" class="warning">不可自动纳入：{{row.eligibility.reason}}</span>
        <label v-if="row.eligibility.eligible" class="inline-field">模型对照桩号 m（留空=服务端重投影）
          <input :id="'cmp-candidate-'+row.candidate_id" type="number" step="any" min="0" v-model="row.chainage"
            :disabled="submitting" aria-label="候选对照桩号" placeholder="留空则由服务端按当前参考线重投影"
            @input="onChainageInput(row, $event.target.value)" />
        </label>
        <p v-if="row.selected&&attempted&&errors['candidate:'+row.candidate_id]" role="alert" class="field-error">
          {{errors['candidate:'+row.candidate_id]}}
        </p>
      </article>
      <p v-if="attempted&&errors.candidates" id="cmp-candidates" tabindex="-1" role="alert" class="field-error">{{errors.candidates}}</p>
      <p v-else class="hint">已选 {{selectedCount}} / 3 个候选。</p>
    </fieldset>

    <fieldset class="group" aria-label="参考线与时间时区流向">
      <legend>参考线、流向与时间时区（仅本次对照使用，不覆盖已保存配置）</legend>
      <label>参考线 JSON（WGS84 [纬度,经度]，列表首点→末点即上游→下游）
        <textarea id="cmp-reference-path" v-model="form.referencePathText" rows="3" :disabled="submitting" @blur="attempted=true" />
      </label>
      <p class="hint">当前流向假设：参考线列表首点→末点（上游→下游）。如需反向，可点击下方按钮或编辑坐标顺序；船行方向与自动预览航段不作为流向。</p>
      <button type="button" class="mini" :disabled="submitting" @click="reverseReference">反转参考线流向</button>
      <p v-if="attempted&&errors.referencePath" role="alert" class="field-error">{{errors.referencePath}}</p>
      <label>参考线来源与核对说明
        <input id="cmp-reference-note" v-model="form.referenceNote" :disabled="submitting" @blur="attempted=true" />
      </label>
      <p v-if="attempted&&errors.referenceNote" role="alert" class="field-error">{{errors.referenceNote}}</p>
      <div class="fields">
        <label>模拟 T=0 的绝对时间（含时区偏移）
          <input id="cmp-model-origin" v-model="form.modelOrigin" :disabled="submitting" placeholder="2026-10-24T09:00:00+08:00" @blur="attempted=true" />
        </label>
        <label>监测记录时区（IANA）
          <input id="cmp-timezone" v-model="form.monitoringTimezone" :disabled="submitting" placeholder="Asia/Shanghai" @blur="attempted=true" />
        </label>
        <label>仪器时钟修正 秒
          <input id="cmp-time-offset" v-model="form.timeOffsetSeconds" type="number" step="any" :disabled="submitting" @blur="attempted=true" />
        </label>
      </div>
      <p v-if="attempted&&errors.modelOrigin" role="alert" class="field-error">{{errors.modelOrigin}}</p>
      <p v-if="attempted&&errors.monitoringTimezone" role="alert" class="field-error">{{errors.monitoringTimezone}}</p>
      <p v-if="attempted&&errors.timeOffsetSeconds" role="alert" class="field-error">{{errors.timeOffsetSeconds}}</p>
    </fieldset>

    <fieldset class="group" aria-label="负荷时间假设与容限">
      <legend>负荷/时段假设与容限（仅本次参数快照；有源情景共用同一假设，当前源按同一假设重算）</legend>
      <dl class="snapshot">
        <div><dt>当前模型源桩号</dt><dd>{{fmt(wqSource.chainage_m,6)}} m</dd></div>
        <div><dt>指标 / 组分</dt><dd>{{reference.constituent==='do'?'溶解氧':'氨氮'}} / {{wqSource.pollutant_type||'—'}}</dd></div>
        <div><dt>模型模拟时长</dt><dd>{{simulationHours}} h</dd></div>
        <div><dt>模型水质网格</dt><dd>{{modelRange?`${fmt(modelRange[0],6)}–${fmt(modelRange[1],6)} m`:'—'}}</dd></div>
      </dl>
      <div class="fields">
        <label>负荷假设（kg）
          <input id="cmp-load" v-model="form.loadKg" type="number" step="any" min="0" :disabled="submitting" @blur="attempted=true" />
        </label>
        <label>排放开始（h，相对模拟 T=0）
          <input id="cmp-source-start" v-model="form.sourceStartH" type="number" step="any" min="0" :disabled="submitting" @blur="attempted=true" />
        </label>
        <label>排放持续（min）
          <input id="cmp-duration" v-model="form.durationMin" type="number" step="any" min="0" :disabled="submitting" @blur="attempted=true" />
        </label>
      </div>
      <p v-if="attempted&&errors.loadKg" role="alert" class="field-error">{{errors.loadKg}}</p>
      <p v-if="attempted&&errors.sourceStartH" role="alert" class="field-error">{{errors.sourceStartH}}</p>
      <p v-if="attempted&&errors.durationMin" role="alert" class="field-error">{{errors.durationMin}}</p>
      <div class="fields">
        <label>RMSE 容限（mg/L，运行前确定）
          <input id="cmp-tolerance" v-model="form.toleranceMgL" type="number" step="any" min="0" :disabled="submitting" @blur="attempted=true" />
        </label>
        <label>ΔRMSE 判别容限（mg/L，可选）
          <input id="cmp-delta-tolerance" v-model="form.deltaToleranceMgL" type="number" step="any" min="0" :disabled="submitting" placeholder="留空时仅报告ΔRMSE；不自动生成" @blur="attempted=true" />
        </label>
      </div>
      <label>容限依据（必填：如何运行前确定；系统不提供统一数值阈值）
        <textarea id="cmp-tolerance-basis" v-model="form.toleranceBasis" rows="2" :disabled="submitting" @blur="attempted=true"
          placeholder="例如：按本项目测量/模型误差说明与预先确定的判读规则设定；不使用官方质控限值或自造统一阈值" />
      </label>
      <label>绝对拟合质量依据（可选；未填时仅报告相对比较，不判定绝对拟合达标）
        <textarea id="cmp-absolute-fit-basis" v-model="form.absoluteFitBasis" rows="2" :disabled="submitting" @blur="attempted=true"
          placeholder="例如：本项目观测误差估计、有效性与覆盖判据；无观测误差估计时留空" />
      </label>
      <p v-if="attempted&&errors.toleranceMgL" role="alert" class="field-error">{{errors.toleranceMgL}}</p>
      <p v-if="attempted&&errors.toleranceBasis" role="alert" class="field-error">{{errors.toleranceBasis}}</p>
      <p v-if="attempted&&errors.deltaToleranceMgL" role="alert" class="field-error">{{errors.deltaToleranceMgL}}</p>
      <p class="hint">绝对 RMSE、匹配数 n、剔除原因与时间/空间覆盖会同时返回；不能仅凭最低 RMSE 或较基线改善认定来源，也不把容限/改善写成统计显著性、概率、置信度或责任。</p>
    </fieldset>

    <label class="check confirm" id="cmp-confirmed">
      <input id="cmp-confirmed-box" type="checkbox" v-model="form.confirmed" :disabled="submitting" @change="attempted=true" />
      <span>我已核对候选、参考线方向/流向、时间与监测时区、负荷假设及容限；确认由服务端复用当前模型运行同批对照，不把结果当作来源认定、责任或概率。</span>
    </label>
    <p v-if="attempted&&errors.confirmed" role="alert" class="field-error">{{errors.confirmed}}</p>

    <div class="comparison-actions">
      <button type="button" class="comparison-primary" :disabled="submitting||!!prerequisites.length||!store.ready||store.switchingProject||store.loading||store.chatRunning" @click="run">
        {{submitting?(waiting?'等待读取完成后运行…':'正在运行同批对照…'):'确认并运行同批对照'}}
      </button>
      <span v-if="prerequisites.length" class="disabled-reason" role="status">请先完成上方补参动作。</span>
      <span v-else-if="store.chatRunning" class="disabled-reason">AI任务进行中，结束后再运行对照。</span>
      <span v-else-if="store.loading" class="disabled-reason">当前操作进行中，请稍候。</span>
    </div>
    <p v-if="waiting" class="save-wait" role="status">正在等待其他读取完成，请稍候；已确认的输入均保留，不会自动重试提交。</p>
    <p v-if="firstError" class="hint" role="status">待补全：{{firstError}}</p>
    <p v-if="error" role="alert" class="error">{{error}}</p>
    <p v-if="stale" role="status" class="stale">假设或输入已修改，原对照结果已失效，请重新确认运行。</p>

    <template v-if="result">
      <section class="result" aria-label="同批对照结果">
        <h4>同批对照结果 <span class="tag">{{result.status}}</span></h4>
        <p class="synthetic-badge" v-if="result.synthetic">{{result.synthetic_notice}}</p>
        <p class="conclusion" role="status"><strong>{{result.conclusion}}</strong></p>
        <p class="hint">服务端判定：{{result.verdict}}</p>
        <p><button type="button" class="mini goto-retest" @click="store.requestSimpleStep(3)">到第4步编辑复测草稿 →</button></p>
        <AskContext :selector="{kind:'source_review',stage:'comparison',comparison_id:result.comparison_id}" :disabled="submitting" label="带入 AI 复核" />
        <p v-if="result.precondition" class="warning">{{result.precondition.notice}}（{{result.precondition.message}}）</p>
        <p class="hint">基线：{{result.tolerance?.baseline_definition}}</p>
        <p class="hint">容限：{{result.tolerance?.mgL}} mg/L（{{result.tolerance?.basis}}）· 绝对拟合质量：{{result.tolerance?.absolute_fit_quality?.notice}}</p>
        <p class="hint">{{result.tolerance?.relative_error_difference?.notice}}</p>
        <p class="hint">ΔRMSE 容限：{{result.tolerance?.relative_error_difference?.delta_tolerance_mgL ?? '未单独指定（仅报告ΔRMSE）'}} · 相对并列规则：{{result.grouping_rule_label || result.grouping_rule}}</p>
        <p v-if="result.relative_groups?.length" class="hint">相对并列分组：
          <span v-for="group in result.relative_groups" :key="group.group_id" class="reason">组{{group.group_id}}「{{group.labels.join('、')}}」RMSE差 {{fmt(group.rmse_spread_mgL)}} mg/L{{group.tied?'（组内并列）':''}}；</span>
        </p>
        <section class="evidence" aria-label="固定观测集合与剔除原因">
          <h4>固定观测集合、绝对误差与覆盖</h4>
          <p>匹配数 n = <strong>{{result.evidence?.matched}}</strong> / 总记录 {{result.evidence?.records}} · 剔除 {{result.evidence?.excluded}} · 指标 {{result.evidence?.metric}}（mg/L） · 固定观测集合摘要 <code>{{result.evidence?.matched_set_digest}}</code></p>
          <p>匹配记录标识：<span class="ids">{{idsText(result.evidence?.matched_record_ids)}}</span></p>
          <p v-if="result.evidence?.excluded_reasons?.length">剔除原因：
            <span v-for="reason in result.evidence.excluded_reasons" :key="reason.status" class="reason">{{reason.label}}（{{reason.status}}）：{{reason.count}}；</span>
          </p>
          <p v-else class="hint">剔除原因：无（全部记录匹配）；未匹配记录不会混入 RMSE。</p>
          <p>时间覆盖（排放前/中/后）：{{result.evidence?.time_coverage?.pre_emission_records ?? 0}} / {{result.evidence?.time_coverage?.during_emission_records ?? 0}} / {{result.evidence?.time_coverage?.post_emission_records ?? 0}} · 排放时段 {{fmt(result.evidence?.time_coverage?.emission_window_h?.[0],4)}}–{{fmt(result.evidence?.time_coverage?.emission_window_h?.[1],4)}} h · 匹配时间范围 {{fmt(result.evidence?.time_coverage?.matched_min_time_h,4)}}–{{fmt(result.evidence?.time_coverage?.matched_max_time_h,4)}} h</p>
          <p>空间覆盖：相对当前源上游 {{result.evidence?.space_coverage?.upstream ?? 0}} / 同位 {{result.evidence?.space_coverage?.at_position ?? 0}} / 下游 {{result.evidence?.space_coverage?.downstream ?? 0}}；观测桩号范围 {{fmt(result.evidence?.space_coverage?.chainage_min_m,5)}}–{{fmt(result.evidence?.space_coverage?.chainage_max_m,5)}} m</p>
          <p v-if="result.evidence?.metric_coverage">指标范围：{{fmt(result.evidence.metric_coverage.min_measured_mgL)}}–{{fmt(result.evidence.metric_coverage.max_measured_mgL)}} {{result.evidence.metric_coverage.unit}}（均值 {{fmt(result.evidence.metric_coverage.mean_measured_mgL)}}，n={{result.evidence.metric_coverage.matched_n}}）</p>
          <p v-if="result.evidence?.comparison_metrics">当前源有效假设指标：RMSE {{fmt(result.evidence.comparison_metrics.rmse_mgL)}} mg/L · MAE {{fmt(result.evidence.comparison_metrics.mae_mgL)}} mg/L · 偏差 {{fmt(result.evidence.comparison_metrics.bias_mgL)}} mg/L（{{result.evidence.comparison_metrics.notice}}）</p>
          <p>质控与有效性：{{flagText(result.quality_control?.matched_flag_counts)}} · 质控复核记录 [{{idsText(result.quality_control?.matched_review_record_ids)}}]</p>
          <p class="hint">{{result.quality_control?.notice}}</p>
        </section>
        <ScenarioResults v-if="result.scenarios?.length" :data="result" />
        <section class="assumptions" aria-label="确认参数快照">
          <h4>本次确认参数快照</h4>
          <p>负荷 {{result.assumptions?.load_kg}} kg（原 {{result.assumptions?.original_load_kg}}，{{result.assumptions?.load_edited?'已编辑':'沿用'}}）· 排放开始 {{result.assumptions?.source_start_h}} h · 持续 {{result.assumptions?.duration_min}} min · 模拟时长 {{result.assumptions?.simulation_hours}} h</p>
          <p>参考线/流向：{{result.reference?.direction_basis}} · 来源说明：{{result.reference?.reference_note}} · {{result.reference?.alignment_source==='request_override'?'本次编辑快照（未覆盖已保存配置）':'沿用已保存配置'}}</p>
          <p>时间：T=0 {{result.reference?.model_origin}} · 时区 {{result.reference?.monitoring_timezone}} · 时钟修正 {{result.reference?.time_offset_s}} s · {{result.assumptions?.time?.notice}}</p>
          <p>容限依据：{{result.assumptions?.tolerance_basis}} · 绝对拟合依据：{{result.assumptions?.absolute_fit_basis || '未提供（仅相对结果）'}}</p>
          <p>候选：<span v-for="candidate in result.assumptions?.candidates||[]" :key="candidate.candidate_id" class="reason">{{candidate.name}}（{{candidate.source_kind_label}}）投影 {{fmt(candidate.projected_chainage_m,6)}} m → 对照桩号 {{fmt(candidate.requested_chainage_m,6)}} m{{candidate.position_edited?'（已编辑）':''}}；</span></p>
          <p class="hint">对照令牌 {{result.comparison_id}} · 输入指纹 <code>{{result.scope?.input_fingerprint}}</code> · 模型条件摘要 <code>{{result.model_conditions?.digest}}</code></p>
          <p class="hint">未修改当前模型/项目，未调用聊天或外部网络（{{result.side_effects?.model_modified===false&&result.side_effects?.project_saved===false&&result.side_effects?.chat_called===false?'已核验':'见服务端记录'}}）。</p>
          <ul><li v-for="(line,index) in result.notices||[]" :key="index">{{line}}</li></ul>
        </section>
      </section>
    </template>
  </section>
</template>
<style scoped>
.source-comparison{border:1px solid var(--c-border);border-radius:10px;padding:16px;margin:18px 0;background:var(--c-surface-2);line-height:1.75}
h3{margin:0 0 8px;font-size:var(--font-content)}h4{margin:12px 0 8px;font-size:var(--font-body)}
p{margin:7px 0;color:var(--c-sub)}.lead,.hint{color:var(--c-sub);font-size:var(--font-label)}
.synthetic-badge{border-left:3px solid var(--c-accent);padding:8px 12px;background:var(--c-surface);color:var(--c-ink);font-weight:600}
.group{border:1px solid var(--c-border);border-radius:8px;padding:10px 12px;margin:12px 0;min-width:0}
legend{padding:0 6px;color:var(--c-ink);font-weight:600}
label{display:flex;flex-direction:column;gap:5px;margin:8px 0;color:var(--c-ink);font-size:var(--font-label)}
input[type=number],input:not([type=checkbox]),textarea,select{font:inherit;padding:8px;border:1px solid var(--c-border);border-radius:6px;background:var(--c-surface);color:var(--c-ink);max-width:100%;box-sizing:border-box}
textarea{width:100%;font-family:ui-monospace,Consolas,monospace}
.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));gap:6px 12px}
.candidate-row{border:1px solid var(--c-border);border-radius:7px;padding:8px 10px;margin:8px 0;background:var(--c-surface)}
.candidate-row[data-eligible=false]{border-left:3px solid #b2833b}
.check{flex-direction:row;align-items:flex-start;gap:8px;color:var(--c-ink);font-size:var(--font-label)}
.check input{width:auto;margin-top:5px}
.meta{display:block;margin:4px 0;color:var(--c-sub);font-size:var(--font-label)}
.inline-field{max-width:260px}
.snapshot{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,170px),1fr));gap:6px 12px;margin:6px 0 10px}
.snapshot div{margin:0}.snapshot dt{color:var(--c-sub);font-size:var(--font-label)}.snapshot dd{margin:0;color:var(--c-ink)}
.field-error,.warning{color:#f0bc67;font-size:var(--font-label)}
.error{color:#ffb7a7;font-size:var(--font-label)}
.stale{color:#f0bc67;font-size:var(--font-label);border-left:3px solid #b2833b;padding:6px 10px}
.missing ul{margin:6px 0;padding-left:20px}.missing li{margin:6px 0;color:var(--c-sub)}
.missing a{color:var(--c-accent);margin-left:6px}
.comparison-actions{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin:12px 0}
.comparison-primary{padding:9px 15px;border:0;border-radius:7px;background:var(--c-accent);color:#10242b;font-weight:600;cursor:pointer}
.comparison-primary:disabled{opacity:.45;cursor:default}
.mini{padding:6px 10px;border:1px solid var(--c-border);border-radius:6px;background:var(--c-surface);color:var(--c-ink);cursor:pointer;margin:4px 0}
.save-wait{color:var(--c-ink);border-left:3px solid var(--c-accent);padding:4px 10px}
.disabled-reason{color:#f0bc67;font-size:var(--font-label)}
.result{border-top:1px solid var(--c-border);margin-top:14px;padding-top:12px}
.conclusion{color:var(--c-ink);font-size:var(--font-body)}
.tag{font-size:var(--font-label);border:1px solid var(--c-border);border-radius:10px;padding:1px 8px;color:var(--c-ink);margin-left:6px}
.evidence,.assumptions{border:1px solid var(--c-border);border-radius:7px;padding:10px 12px;margin:10px 0;background:var(--c-surface)}
.ids{overflow-wrap:anywhere;font-size:var(--font-label)}
code{overflow-wrap:anywhere;font-size:var(--font-label)}
.reason{display:inline-block;margin-right:10px;color:var(--c-sub)}
.assumptions ul{padding-left:20px}
@media(max-width:600px){.source-comparison{padding:12px}.fields{grid-template-columns:1fr}}
</style>
