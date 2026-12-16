<script setup>
import {computed,nextTick,onBeforeUnmount,onMounted,reactive,ref,watch} from 'vue'
import {RouterLink} from 'vue-router'
import {api} from '../api/client'
import {useSessionStore} from '../stores/session'
import {candidateEligibility,comparisonMatches} from '../utils/sourceComparison'
import {CLOCK_CORRECTION_NOTE,CLOCK_CORRECTION_EXAMPLES,clockCorrectionLabel} from '../utils/clockCorrection'
import {isSyntheticStatus} from '../utils/sourceCandidates'
import ScenarioResults from './ScenarioResults.vue'
import AskContext from './AskContext.vue'
import {comparisonHeadline,comparisonStatusText,matchedSummary} from '../utils/sourceLabels'
import {loadComparisonInputs,saveComparisonInputs,clearComparisonInputs} from '../utils/comparisonDraft'

const props=defineProps({
  preview:{type:Object,required:true},
  candidatesCsv:{type:String,default:''},
})
const store=useSessionStore()
const synthetic=computed(()=>props.preview.synthetic===true||isSyntheticStatus(store.status))
const wqSource=computed(()=>props.preview.model?.wq_source||{available:false,ready:false})
const modelRange=computed(()=>Array.isArray(wqSource.value.chainage_range)?wqSource.value.chainage_range:null)
const simulationHours=computed(()=>Number(wqSource.value.simulation_hours))
const simulationHoursText=computed(()=>Number.isFinite(simulationHours.value)?`${simulationHours.value} h`:'待补充')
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
  if(!form.modelOrigin.trim())out.modelOrigin='请填写模拟开始时间（模型计时起点，须含时区偏移）'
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
  // 仅因编辑输入/取消勾选确认而失效时，输入草稿仍应保留（刷新可恢复）；只有显式“不再提示”才清空草稿。
  const keepDraft=message==='input'
  if(!keepDraft)clearComparisonInputs(inputStorage())
  requestToken++;controller?.abort();controller=null;submitting.value=false;activeRequest=false;waiting.value=false
  result.value=null;error.value=''
  if(wasActive&&message)stale.value=true
}
watch(inputSnapshot,(next,prev)=>{
  if(prev===undefined||next===prev)return
  invalidate('input')
  if(form.confirmed)form.confirmed=false
},{flush:'sync'})
watch(()=>form.confirmed,(next,prev)=>{
  if(prev===undefined||next===prev)return
  if(submitting.value||result.value||activeRequest)invalidate('input')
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
// 草稿/结果作用域 = [workspaceRevision, 项目 id, 分析版本, 结果版本]。刷新后 bootstrap 完成前缓存的 workspaceRevision 可能是 0，所以读取草稿时（savedDraft）会用 sessionStorage 的单调计数构造同格式 scope。
// 草稿范围必须绑定同一数据版本、同一预警点与同一候选CSV（摘要）；换预警/换CSV 后旧草稿不可再套用。
const csvText=computed(()=>String(props.candidatesCsv||'').trim())
function csvDigest(text){let h1=0x811c9dc5,h2=0x9e3779b9>>>0;for(let i=0;i<text.length;i++){const c=text.charCodeAt(i);h1=Math.imul(h1^c,16777619)>>>0;h2=Math.imul(h2^c,2246822519)>>>0}return h1.toString(16).padStart(8,'0')+h2.toString(16).padStart(8,'0')}
const csvKey=computed(()=>csvText.value?`len${csvText.value.length}:${csvDigest(csvText.value)}`:'empty')
const scopeKey=computed(()=>JSON.stringify([store.workspaceRevision,store.projectState.current?.id??null,
  store.status.analysis_revision??0,store.status.results_revision??0,
  props.preview?.warning?.sample_id??null,csvKey.value]))
watch(scopeKey,(next,prev)=>{if(prev===undefined||next===prev)return;invalidate(true);recoveryNotice.value=null;recoveryBlocked.value=false;clearOnUnmount=false})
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
    // 提交成功后不重写本地输入草稿：对照成功后禁用输入，旧草稿不应停留在 sessionStorage 里提示“可恢复”。
    clearComparisonInputs(inputStorage())
    clearOnUnmount=true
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
const ID_PREVIEW=24
const recordQuery=ref(''),showAllIds=ref(false),recoveryNotice=ref(null)
const matchedIds=computed(()=>Array.isArray(result.value?.evidence?.matched_record_ids)?result.value.evidence.matched_record_ids:[])
const filteredRecordIds=computed(()=>{const q=recordQuery.value.trim();return q?matchedIds.value.filter(id=>String(id).includes(q)):matchedIds.value})
const visibleRecordIds=computed(()=>recordQuery.value.trim()||showAllIds.value?filteredRecordIds.value:filteredRecordIds.value.slice(0,ID_PREVIEW))
function inputStorage(){try{return globalThis.sessionStorage}catch(e){return null}}
function resultInputs(){return {
  candidates:candidateRows.value.filter(row=>row.selected).map(row=>({id:row.candidate_id,chainage:row.chainage,edited:row.chainageEdited})),
  referencePathText:form.referencePathText,referenceNote:form.referenceNote,modelOrigin:form.modelOrigin,
  monitoringTimezone:form.monitoringTimezone,timeOffsetSeconds:form.timeOffsetSeconds,loadKg:form.loadKg,
  sourceStartH:form.sourceStartH,durationMin:form.durationMin,toleranceMgL:form.toleranceMgL,
  toleranceBasis:form.toleranceBasis,deltaToleranceMgL:form.deltaToleranceMgL,absoluteFitBasis:form.absoluteFitBasis,
}}
function draftInputs(){const candidates=candidateRows.value.filter(row=>row.selected).map(row=>({id:row.candidate_id,chainage:row.chainage,edited:row.chainageEdited}))
  const t=String(form.toleranceMgL??'').trim()
  const b=String(form.toleranceBasis??'').trim()
  const path=String(form.referencePathText??'').trim()
  const note=String(form.referenceNote??'').trim()
  const origin=String(form.modelOrigin??'').trim()
  // 仅当没有任何可恢复输入（未选候选、未填容限/依据、参考线仍是初始空数组或未填说明）时不保存草稿。
  const pathPristine=!path||path==='[]'
  if(!candidates.length&&!t&&!b&&pathPristine&&!note&&!origin)return null
  return {...resultInputs(),candidates}}
/** 刷新/离开后草稿只在 sessionStorage 保存“输入”；令牌、结果、确认勾选永不恢复，也不会自动提交。 */
function hasUserInput(){return candidateRows.value.some(row=>row.selected)||!!draftInputs()}
function restoreDraftInputs(){
  const saved=recoveryDraft.value||savedDraft()
  if(!saved||store.switchingProject)return
  // 已存在有效对照时，不再用输入草稿“恢复”。
  if(store.sourceComparison||result.value)return
  // 已有用户输入（如恢复前已选 B、改过表单）时不混选也不覆盖：清掉当前选择/焕新表单？不改用户值，只提示用户手动“不再提示”。
  if(hasUserInput()){recoveryBlocked.value=true;return}
  const byId=new Map((saved.candidates||[]).map(c=>[c.id,c]))
  const restoreRows=candidateRows.value.filter(row=>{const hit=byId.get(row.candidate_id);return hit&&row.eligibility.eligible})
  if(restoreRows.length>3){recoveryBlocked.value=true;return}
  for(const row of restoreRows){const hit=byId.get(row.candidate_id);row.selected=true;row.chainage=String(hit.chainage??'');row.chainageEdited=hit.edited===true}
  for(const key of ['referencePathText','referenceNote','modelOrigin','monitoringTimezone','timeOffsetSeconds','loadKg','sourceStartH','durationMin','toleranceMgL','toleranceBasis','deltaToleranceMgL','absoluteFitBasis']){
    if(typeof saved[key]==='string')form[key]=saved[key]
  }
  form.confirmed=false
  recoveryDraft.value=null
  recoveryBlocked.value=false
  restoredDraft=JSON.stringify(draftInputs())
  // 恢复后把同一份输入写到与读取一致的 scope（同一预警/CSV；bootstrap 前用 epoch 计数 scope），随后组件按同 scope 读回。
  const persistScope=effectiveScope()
  if(persistScope)saveComparisonInputs(inputStorage(),persistScope,draftInputs())
}
function dismissRecovery(){recoveryDismissed=true;clearComparisonInputs(inputStorage());recoveryDraft.value=null;recoveryNotice.value=null}
let clearOnUnmount=false,recoveryDismissed=false
// 与 savedDraft 一致的“实际草稿 scope”：bootstrap 前 workspaceRevision=0 时用 sessionStorage 单调计数替换第0位。
function effectiveScope(){
  if(store.workspaceRevision)return scopeKey.value
  let n=0;try{n=Number(inputStorage()?.getItem('wq:revision-epoch'))||0}catch{n=0}
  if(!n)return scopeKey.value
  try{const cur=JSON.parse(scopeKey.value);cur[0]=n;return JSON.stringify(cur)}catch{return scopeKey.value}
}
function savedDraft(){const storage=inputStorage();let scope=scopeKey.value;
  // 刷新后首次 bootstrap 完成前 workspaceRevision 可能仍为 0：按 sessionStorage 单调计数（每次 adoptProject +1）构造同格式候选 scope；两个候选都读，只取同格式、同预警/同CSV 的草稿。
  if(!store.workspaceRevision){let n=0;try{n=Number(storage?.getItem('wq:revision-epoch'))||0}catch{n=0}
    if(n>0){const cur=JSON.parse(scope);cur[0]=n;const alt=JSON.stringify(cur);const hit=loadComparisonInputs(storage,alt);if(hit)return hit}}
  return loadComparisonInputs(storage,scope)}
const recoveryDraft=ref(null)
const recoveryBlocked=ref(false)
const RECOVERY_COPY={title:'可恢复上次填写的对照参数（尚未填入，未运行，需重新确认）。',text:'页面刷新或离开后原对照令牌已失效，不会复用旧结果，也不会自动计算；点击下方按钮才会把上次填写的参数填回表单，请核对后重新勾选确认再运行。'}
const recoveryRendered=computed(()=>recoveryNotice.value||RECOVERY_COPY)
// 恢复提示只反映“存在可恢复的同范围草稿”，恢复或结果生成后自动隐藏。
const recoveryVisible=computed(()=>!!(recoveryDraft.value||recoveryNotice.value))
const recoveryBlockedText='当前已选择候选或已填写参数，未自动填入上次草稿（避免混选或覆盖）；请先清空当前选择/输入后再点上方按钮恢复，或选择“不再提示”关闭。'
// 刚恢复过的同一份草稿不再立即重亮提示（直到用户清空全部输入或换范围）。
let restoredDraft=null
function refreshRecovery(){if(!recoveryDismissed&&!store.sourceComparison&&!result.value)recoveryDraft.value=savedDraft();else if(recoveryDraft.value&&(store.sourceComparison||result.value))recoveryDraft.value=null}
onMounted(()=>{
  // 仅在已有同范围输入草稿时提示；不恢复令牌/结果/确认，也不会自动运行。
  // 刷新后初始 form 为空，不能用 draftInputs 作守卫；只要本地存有同 scope 的输入草稿就提示（不恢复令牌/结果/确认）。
  refreshRecovery()
})
// 草稿可能在组件挂载之后才写入（如预览返回、阈值变化后 flush），或 scope 变化使旧草稿失效：随 scope 与来源重新读取，“点过不再提示”后保持关闭。
watch([scopeKey,()=>store.sourceComparison,result],()=>{if(recoveryDraft.value&&(store.sourceComparison||result.value))recoveryDraft.value=null;else if(!recoveryDraft.value&&JSON.stringify(draftInputs())!==restoredDraft)refreshRecovery()},{flush:'sync'})
// 用户清空自己填的输入后，“未恢复”提示自动收起，恢复按钮可再次尝试（草稿仍在时）。
watch(draftInputs,value=>{if(recoveryBlocked.value&&!value&&!candidateRows.value.some(row=>row.selected))recoveryBlocked.value=false},{flush:'post'})
// 只在表单草稿真正变化时写入（或清除）本地输入草稿；“已提交过有效对照”时不再重写草稿，避免卸载/重建同名组件时互相覆盖删除。
watch(draftInputs,(value,prev)=>{
  if(prev===undefined||submitting.value)return
  if(result.value||store.sourceComparison){saveComparisonInputs(inputStorage(),effectiveScope(),null);return}
  saveComparisonInputs(inputStorage(),effectiveScope(),value)
  if(!value)restoredDraft=null
  if(value&&!recoveryDismissed&&!recoveryDraft.value&&JSON.stringify(value)!==restoredDraft)refreshRecovery()
}, {deep:true, flush:'post'})
watch(result,value=>{recordQuery.value='';showAllIds.value=false;if(value)recoveryNotice.value=null})
onBeforeUnmount(()=>{disposed=true;requestToken++;controller?.abort()
  // 卸载：只补充保存已有输入；草稿已经为空时不调用保存（保存空值会删除刚写入的同 scope 草稿，如隐藏/重建组件时）。
  if(!result.value&&store.sourceComparison==null&&!clearOnUnmount){const d=draftInputs();if(d)saveComparisonInputs(inputStorage(),effectiveScope(),d)}})
</script>
<template>
  <section id="source-comparison" class="source-comparison" aria-label="确认后同批情景对照">
    <h3>确认后自动情景对照</h3>
    <details class="lead-details"><summary>这一步做什么、会改动什么</summary><p class="lead">核对并可编辑候选、参考线/流向、时间时区、负荷假设与容限；只有明确确认后才会在服务端复用当前模型，对同一批已配准观测比较零负荷、当前源和所选候选。不调用 AI、不保存项目、不修改当前模型。</p></details>
    <p v-if="synthetic" class="synthetic-badge" role="note">仿真示例数据：候选为受控仿真测试位置，不代表真实企业、排口、责任或概率；不调用外部查询。</p>
    <div v-if="recoveryVisible||recoveryBlocked" class="recovery" role="status">
      <p v-if="recoveryBlocked"><strong>未恢复上次草稿。</strong> {{recoveryBlockedText}}</p>
      <p v-else><strong>{{recoveryRendered.title}}</strong> {{recoveryRendered.text}}</p>
      <button type="button" class="mini rerun-from-draft" :disabled="recoveryBlocked" @click="restoreDraftInputs">重新填入上次参数继续核对</button>
      <button type="button" class="mini" @click="dismissRecovery">不再提示</button>
    </div>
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
      <p class="hint">候选来自上方候选清单并由服务端按候选编号核验；默认不自动勾选。可直接修改各候选的排放位置（沿参考线，m），但支流/未确认/已排除候选不能绕过核验。</p>
      <article v-for="row in candidateRows" :key="row.candidate_id" class="candidate-row" :data-eligible="row.eligibility.eligible">
        <label class="check">
          <input type="checkbox" :checked="row.selected" :disabled="!row.eligibility.eligible||(!row.selected&&selectedCount>=3)"
            :data-candidate-id="row.candidate_id" @change="toggleCandidate(row,$event)" />
          <span><strong>{{row.name}}</strong> · {{row.source_kind_label}}</span>
        </label>
        <span class="meta">沿参考线的自动换算位置 {{fmt(row.projectedChainage,6)}} m · 距参考线 {{fmt(row.distance,3)}} m · 来源：{{row.source}}</span>
        <span v-if="row.needsReprojection" class="warning">该候选旧的换算位置/手动填写位置已失效，将由服务端按当前参考线重新换算；如需人工假设位置请直接填写。</span>
        <span v-else-if="!row.chainageEdited&&row.eligibility.eligible" class="hint">未手动修改时，提交将省略该位置并由服务端按当前参考线换算；直接填写则作为显式人工编辑位置。</span>
        <span v-if="!row.eligibility.eligible" class="warning">不可自动纳入：{{row.eligibility.reason}}</span>
        <label v-if="row.eligibility.eligible" class="inline-field">本候选排放位置（沿参考线，m；留空由服务端按当前参考线换算）
          <input :id="'cmp-candidate-'+row.candidate_id" type="number" step="any" min="0" v-model="row.chainage"
            :disabled="submitting" aria-label="本候选排放位置（m）" placeholder="留空则由服务端按当前参考线换算"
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
      <label>参考线（坐标对列表，WGS84 [纬度,经度]；首点→末点即上游→下游）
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
        <label>模拟开始时间（模型计时起点，含时区偏移）
          <input id="cmp-model-origin" v-model="form.modelOrigin" :disabled="submitting" placeholder="2026-10-24T09:00:00+08:00" @blur="attempted=true" />
        </label>
        <label>监测记录时区（如 Asia/Shanghai）
          <input id="cmp-timezone" v-model="form.monitoringTimezone" :disabled="submitting" placeholder="Asia/Shanghai" @blur="attempted=true" />
        </label>
        <label>仪器时钟修正 秒（记录时间＋修正秒数）
          <input id="cmp-time-offset" v-model="form.timeOffsetSeconds" type="number" step="any" :disabled="submitting" aria-describedby="cmp-time-offset-note" @blur="attempted=true" />
        </label>
      </div>
      <p id="cmp-time-offset-note" class="hint" role="note">{{CLOCK_CORRECTION_NOTE}}{{CLOCK_CORRECTION_EXAMPLES}}</p>
      <p v-if="attempted&&errors.modelOrigin" role="alert" class="field-error">{{errors.modelOrigin}}</p>
      <p v-if="attempted&&errors.monitoringTimezone" role="alert" class="field-error">{{errors.monitoringTimezone}}</p>
      <p v-if="attempted&&errors.timeOffsetSeconds" role="alert" class="field-error">{{errors.timeOffsetSeconds}}</p>
    </fieldset>

    <fieldset class="group" aria-label="负荷时间假设与容限">
      <legend>负荷/时段假设与容限（仅本次参数快照；有源情景共用同一假设，当前源按同一假设重算）</legend>
      <dl class="snapshot">
        <div><dt>当前模型源位置（沿参考线，m）</dt><dd>{{fmt(wqSource.chainage_m,6)}} m</dd></div>
        <div><dt>指标 / 组分</dt><dd>{{reference.constituent==='do'?'溶解氧':'氨氮'}} / {{wqSource.pollutant_type||'—'}}</dd></div>
        <div><dt>模型模拟时长</dt><dd>{{simulationHoursText}}</dd></div>
        <div><dt>模型水质网格</dt><dd>{{modelRange?`${fmt(modelRange[0],6)}–${fmt(modelRange[1],6)} m`:'—'}}</dd></div>
      </dl>
      <div class="fields">
        <label>负荷假设（kg）
          <input id="cmp-load" v-model="form.loadKg" type="number" step="any" min="0" :disabled="submitting" @blur="attempted=true" />
        </label>
        <label>排放开始（h，相对模拟开始时间）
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
        <label>可接受的平均误差上限（RMSE，mg/L，运行前确定）
          <input id="cmp-tolerance" v-model="form.toleranceMgL" type="number" step="any" min="0" :disabled="submitting" @blur="attempted=true" />
        </label>
        <label>区分两情景所需的平均误差差（ΔRMSE，mg/L，可选）
          <input id="cmp-delta-tolerance" v-model="form.deltaToleranceMgL" type="number" step="any" min="0" :disabled="submitting" placeholder="留空时只报告 ΔRMSE，不自动生成" @blur="attempted=true" />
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
        <p class="synthetic-badge" v-if="result.synthetic">{{result.synthetic_notice}}</p>
        <h4>同批对照结果 <span class="tag">{{comparisonStatusText(result.status)}}</span></h4>
        <p class="conclusion outcome-headline" role="status"><strong>{{comparisonHeadline(result)}}</strong></p>
        <p class="conclusion matched-line"><strong>{{matchedSummary(result)}}</strong>（固定观测 n={{result.evidence?.matched}} / 总记录 {{result.evidence?.records}}）</p>
        <p v-if="result.status==='ambiguous'&&result.relative_groups?.length" class="group-line">容限内不可区分情景：<span v-for="group in result.relative_groups" :key="group.group_id" class="reason">组{{group.group_id}}「{{group.labels.join('、')}}」RMSE差 {{fmt(group.rmse_spread_mgL)}} mg/L{{group.tied?'（组内并列）':''}}；</span></p>
        <div class="next-actions"><button type="button" class="mini goto-retest" @click="store.requestSimpleStep(3)">下一步：到第4步编辑复测草稿 →</button></div>
        <p><button type="button" class="mini" @click="store.requestSimpleStep(1)">返回第2步核对预警点与候选</button> <AskContext :selector="{kind:'source_review',stage:'comparison',comparison_id:result.comparison_id}" :disabled="submitting" label="带入 AI 复核" /></p>
        <p v-if="result.precondition" class="warning">{{result.precondition.notice}}（{{result.precondition.message}}）</p>
        <p class="hint">容限 {{result.tolerance?.mgL}} mg/L（{{result.tolerance?.basis}}）· 绝对拟合质量：{{result.tolerance?.absolute_fit_quality?.notice}}</p>
        <details class="verify" aria-label="核对结论与提交" open><summary>结论与判断依据（可展开核对原文）</summary>
        <p class="hint">结论：{{result.conclusion}}</p>
        <p class="hint">服务端判定原文：{{result.verdict}}</p>
        <p class="hint">基线：{{result.tolerance?.baseline_definition}}</p>
        <p class="hint">{{result.tolerance?.relative_error_difference?.notice}}</p>
        <p class="hint">相对误差差（ΔRMSE）容限：{{result.tolerance?.relative_error_difference?.delta_tolerance_mgL ?? '未单独指定（只报告 ΔRMSE：两情景平均误差之差）'}} · 相对并列规则：{{result.grouping_rule_label || result.grouping_rule}}</p>
        <p v-if="result.relative_groups?.length" class="hint">相对并列分组：
          <span v-for="group in result.relative_groups" :key="group.group_id" class="reason">组{{group.group_id}}「{{group.labels.join('、')}}」RMSE差 {{fmt(group.rmse_spread_mgL)}} mg/L{{group.tied?'（组内并列）':''}}；</span>
        </p>
        </details>
        <ScenarioResults v-if="result.scenarios?.length" :data="result" />
        <details class="evidence verify" aria-label="核对原始证据">
          <summary>核对原始证据（匹配记录编号、剔除、令牌与指纹）</summary>
          <p>匹配数 n = <strong>{{result.evidence?.matched}}</strong> / 总记录 {{result.evidence?.records}} · 剔除 {{result.evidence?.excluded}} · 指标 {{result.evidence?.metric}}（mg/L） · 固定观测集合摘要 <code>{{result.evidence?.matched_set_digest}}</code></p>
          <p v-if="recordQuery.trim()">查找记录编号命中 {{filteredRecordIds.length}} 条</p>
          <label class="record-search">按记录编号查找<input v-model="recordQuery" inputmode="search" placeholder="输入编号，如 720" aria-label="按记录编号查找" /></label>
          <p v-if="matchedIds.length">匹配记录编号（共 {{matchedIds.length}} 条，显示{{showAllIds?'全部':'前 '+ID_PREVIEW+' 条'}}）：<span class="ids">{{idsText(visibleRecordIds)}}</span>
            <button v-if="matchedIds.length>ID_PREVIEW&&!recordQuery.trim()" type="button" class="mini" @click="showAllIds=!showAllIds">{{showAllIds?'收起编号':'展开全部 '+matchedIds.length+' 条'}}</button>
          </p>
          <p v-else>匹配记录标识：<span class="ids">{{idsText(result.evidence?.matched_record_ids)}}</span></p>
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
        </details>
        <details class="assumptions verify" aria-label="确认参数快照">
          <summary>本次确认参数快照（令牌、指纹与技术字段）</summary>
          <p>负荷 {{result.assumptions?.load_kg}} kg（原 {{result.assumptions?.original_load_kg}}，{{result.assumptions?.load_edited?'已编辑':'沿用'}}）· 排放开始 {{result.assumptions?.source_start_h}} h · 持续 {{result.assumptions?.duration_min}} min · 模拟时长 {{result.assumptions?.simulation_hours}} h</p>
          <p>参考线/流向：{{result.reference?.direction_basis}} · 来源说明：{{result.reference?.reference_note}} · {{result.reference?.alignment_source==='request_override'?'本次编辑快照（未覆盖已保存配置）':'沿用已保存配置'}}</p>
          <p>时间：模拟开始时间 {{result.reference?.model_origin}} · 时区 {{result.reference?.monitoring_timezone}} · {{clockCorrectionLabel(result.reference?.time_offset_s)}}（记录时间＋修正秒数）· {{result.assumptions?.time?.notice}}</p>
          <p>容限依据：{{result.assumptions?.tolerance_basis}} · 绝对拟合依据：{{result.assumptions?.absolute_fit_basis || '未提供（仅相对结果）'}}</p>
          <p>候选：<span v-for="candidate in result.assumptions?.candidates||[]" :key="candidate.candidate_id" class="reason">{{candidate.name}}（{{candidate.source_kind_label}}）投影 {{fmt(candidate.projected_chainage_m,6)}} m → 对照桩号 {{fmt(candidate.requested_chainage_m,6)}} m{{candidate.position_edited?'（已编辑）':''}}；</span></p>
          <p class="hint">对照令牌 {{result.comparison_id}} · 输入指纹 <code>{{result.scope?.input_fingerprint}}</code> · 模型条件摘要 <code>{{result.model_conditions?.digest}}</code></p>
          <p class="hint">未修改当前模型/项目，未调用聊天或外部网络（{{result.side_effects?.model_modified===false&&result.side_effects?.project_saved===false&&result.side_effects?.chat_called===false?'已核验':'见服务端记录'}}）。</p>
          <ul><li v-for="(line,index) in result.notices||[]" :key="index">{{line}}</li></ul>
        </details>
      </section>
    </template>
  </section>
</template>
<style scoped>
.source-comparison{border:1px solid var(--c-border);border-radius:10px;padding:16px;margin:18px 0;background:var(--c-surface-2);line-height:1.75}
.lead-details summary{cursor:pointer;color:var(--c-sub);font-size:var(--font-label);min-height:32px;line-height:1.8}
.recovery{border:1px solid #c99f54;background:var(--c-surface);border-radius:8px;padding:10px 12px;margin:10px 0}
.outcome-headline{font-size:var(--font-content);line-height:1.6}
.matched-line{color:var(--c-ink)}
.group-line{color:var(--c-ink)}
.next-actions{margin:10px 0}
.next-actions .goto-retest{background:var(--c-accent);color:#10242b;border-color:var(--c-accent);font-weight:600;padding:9px 14px;font-size:var(--font-control)}
.verify>summary{cursor:pointer;color:var(--c-ink);font-weight:600;min-height:34px;line-height:1.8}
.record-search{max-width:280px}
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
