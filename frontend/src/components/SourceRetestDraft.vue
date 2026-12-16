<script setup>
import {computed,onBeforeUnmount,ref,toRaw,watch} from 'vue'
import {api} from '../api/client'
import {useSessionStore} from '../stores/session'
import {comparisonRefCurrent,sourceRetestMatches,uuidText} from '../utils/sourceRetest'
import AskContext from './AskContext.vue'
import {comparisonStatusText,DISPOSITION_LABELS,CONTROL_ROLE_LABELS,CONTROL_STATUS_LABELS,TASK_STATUS_LABELS,PREDICTED_KEY_LABELS,labelOf} from '../utils/sourceLabels'

const store=useSessionStore()
const FALLBACK_ADVICE_BOUNDARY='基于当前模型与对照结果的复测建议，不是监测规范要求、不是法定或执法依据。'
const labels={ammonia:'氨氮',do:'溶解氧',cod:'COD',ph:'pH',turbidity:'浊度',sd:'透明度',orp:'ORP',flow:'流量/流向',connection:'入河连接'}
const result=ref(null),loading=ref(false),waiting=ref(false),error=ref(''),stale=ref(false)
const draft=ref(null),draftHypothesisId=ref(''),draftDirty=ref(false),draftStale=ref(false)
const saveConfirm=ref(false),saving=ref(false),saveWaiting=ref(false),saveError=ref(''),savedMessage=ref(''),requestId=ref('')
const isolatedNotice=ref('')
let requestToken=0,controller=null,disposed=false,activeRequest=false
let saveToken=0,saveController=null
const refData=computed(()=>store.sourceComparison)
function currentScope(){
  return {workspace:store.workspaceRevision,projectId:store.projectState.current?.id??null,
    analysisRevision:store.status.analysis_revision??0,resultsRevision:store.status.results_revision??0}
}
const refCurrent=computed(()=>comparisonRefCurrent(refData.value,currentScope()))
const refStale=computed(()=>!!refData.value&&!refCurrent.value)
const synthetic=computed(()=>result.value?.synthetic===true||refData.value?.synthetic===true)
const adviceBoundary=computed(()=>result.value?.advice_boundary||FALLBACK_ADVICE_BOUNDARY)
function predictedKeyLabel(suggestion,key){
  const list=Array.isArray(result.value?.hypotheses)?result.value.hypotheses:(Array.isArray(suggestion?.hypotheses)?suggestion.hypotheses:[])
  const hit=list.find(h=>h&&h.hypothesis_id===key)
  if(hit)return hit.display_label||hit.label||labelOf(PREDICTED_KEY_LABELS,key)
  if(key==='zero_load'||key==='baseline'||key==='current_source')return labelOf(PREDICTED_KEY_LABELS,key)
  return key
}
const projectKey=computed(()=>JSON.stringify([store.workspaceRevision,store.projectState.current?.id??null]))
const revisionKey=computed(()=>JSON.stringify([store.status.analysis_revision??0,store.status.results_revision??0]))
const comparisonKey=computed(()=>refData.value?.comparison_id??null)
watch(comparisonKey,(next,prev)=>{if(prev!==undefined&&next!==prev&&refData.value&&refCurrent.value)isolatedNotice.value=''})
function cloneJson(value){
  return value===null||value===undefined?null:JSON.parse(JSON.stringify(value))
}
function persistState(){
  store.sourceRetestDraft={
    workspace:store.workspaceRevision,
    projectId:store.projectState.current?.id??null,
    comparisonId:refData.value?.comparison_id??null,
    result:cloneJson(result.value),
    draft:cloneJson(draft.value),
    draftHypothesisId:draftHypothesisId.value,
    draftDirty:draftDirty.value,
    draftStale:draftStale.value,
    savedMessage:savedMessage.value,
    saveError:saveError.value,
    stale:stale.value,
    error:error.value,
    requestId:requestId.value,
    isolatedNotice:isolatedNotice.value,
  }
}
function restoreState(){
  const saved=store.sourceRetestDraft
  if(!saved||typeof saved!=='object')return
  const scope=currentScope()
  if(saved.workspace!==scope.workspace||(saved.projectId??null)!==(scope.projectId??null))return
  isolatedNotice.value=saved.isolatedNotice||''
  savedMessage.value=saved.savedMessage||''
  if(saved.draft&&typeof saved.draft==='object'){
    draft.value=cloneJson(saved.draft)
    if(!draft.value.retest)draft.value.retest={location:'',latitude:null,longitude:null,indicators:[],plan:'',observed_at:'',result:''}
    if(!Array.isArray(draft.value.retest.indicators))draft.value.retest.indicators=[]
    draftHypothesisId.value=saved.draftHypothesisId||''
    draftDirty.value=saved.draftDirty===true
    draftStale.value=saved.draftStale===true
    requestId.value=saved.requestId||uuidText()
    saveError.value=saved.saveError||''
  }
  if(saved.result&&refData.value&&saved.result.comparison_id===refData.value.comparison_id
      &&sourceRetestMatches(saved.result,refData.value,scope)){
    result.value=cloneJson(saved.result)
  }else if(saved.result){
    if(draft.value)draftStale.value=true
    stale.value=true
  }else if(saved.stale){
    stale.value=true
  }
  if(draft.value&&(!refCurrent.value||saved.draftStale))draftStale.value=true
  if(saved.error&&!result.value)error.value=saved.error
  if(saved.draftStale&&draft.value)saveConfirm.value=false
}
function abortSave(message=''){
  if(!saving.value)return
  saveToken++;saveController?.abort();saveController=null;saving.value=false;saveWaiting.value=false
  if(message)saveError.value=message
}
function invalidateResult(){
  const wasActive=!!result.value||loading.value||activeRequest
  requestToken++;controller?.abort();controller=null;loading.value=false;activeRequest=false;waiting.value=false
  result.value=null
  if(wasActive)stale.value=true
  error.value=''
  if(draft.value){abortSave();draftStale.value=true;saveConfirm.value=false}
}
function isolateProject(){
  if(saving.value)abortSave()
  requestToken++;controller?.abort();controller=null;loading.value=false;activeRequest=false;waiting.value=false
  saveToken++;saveController?.abort();saveController=null;saving.value=false;saveWaiting.value=false
  result.value=null;draft.value=null;draftHypothesisId.value='';draftDirty.value=false;draftStale.value=false
  saveConfirm.value=false;saveError.value='';savedMessage.value='';requestId.value='';error.value='';stale.value=false
  store.sourceRetestDraft=null
  isolatedNotice.value='项目已切换，旧项目复测草稿已隔离清空；请在本项目第2步重新确认对照后生成。'
}
restoreState()
watch(projectKey,(next,prev)=>{
  if(prev===undefined||next===prev)return
  isolateProject()
},{flush:'sync'})
watch([revisionKey,comparisonKey],(next,prev)=>{
  if(prev===undefined)return
  if(next[0]===prev[0]&&next[1]===prev[1])return
  invalidateResult()
},{flush:'sync'})
async function generate(){
  if(loading.value||!refData.value||!refCurrent.value)return
  if(draft.value){
    error.value='当前有本地复测草稿尚未保存或放弃；请先处理草稿，再重新生成，避免覆盖原草稿。';return
  }
  if(store.switchingProject||store.loading||store.chatRunning){error.value='当前操作进行中，请稍候再生成复测建议。';return}
  const ref=refData.value,captured=currentScope(),refId=ref.comparison_id
  requestToken++;controller?.abort();controller=new AbortController()
  const token=requestToken
  loading.value=true;activeRequest=true;waiting.value=false;error.value='';stale.value=false;result.value=null
  const current=()=>!disposed&&captured.workspace===store.workspaceRevision
    &&captured.projectId===(store.projectState.current?.id??null)
    &&captured.analysisRevision===(store.status.analysis_revision??0)
    &&captured.resultsRevision===(store.status.results_revision??0)
    &&store.sourceComparison?.comparison_id===refId&&!store.switchingProject
  try{
    const data=await api.sourceRetest({comparison_id:refId},controller.signal,()=>{if(token===requestToken)waiting.value=true})
    if(token!==requestToken||!current())return
    if(!sourceRetestMatches(data,ref,captured)){
      error.value='返回的复测建议与当前项目、版本或对照令牌不一致，已丢弃；请重新生成。';return
    }
    result.value=data
  }catch(e){
    if(token===requestToken&&current()&&e.name!=='AbortError')
      error.value=e.message||'复测建议生成失败，请核对对照后重试；未保存任何内容。'
  }finally{
    if(token===requestToken){loading.value=false;activeRequest=false;waiting.value=false}
  }
}
function selectDraft(hypothesis){
  if(!result.value)return
  if(saving.value||draftDirty.value||draftStale.value){
    error.value='当前草稿尚未保存、正在保存或已过期，请先处理当前草稿，避免覆盖原编辑。';return
  }
  if(!hypothesis?.draft_seed)return
  draft.value=structuredClone(toRaw(hypothesis.draft_seed))
  if(!draft.value.retest)draft.value.retest={location:'',latitude:null,longitude:null,indicators:[],plan:'',observed_at:'',result:''}
  if(!Array.isArray(draft.value.retest.indicators))draft.value.retest.indicators=[]
  draftHypothesisId.value=hypothesis.hypothesis_id
  draftDirty.value=false;draftStale.value=false;saveConfirm.value=false;saveError.value='';savedMessage.value=''
  requestId.value=uuidText()
  error.value=''
}
function markDraftInput(){
  if(!draft.value)return
  draftDirty.value=true;saveConfirm.value=false;saveError.value='';savedMessage.value=''
  if(saving.value){
    draftStale.value=true
    abortSave('保存请求在途时草稿已修改，已中止客户端等待并取消确认；请刷新下方排查任务核对该草稿是否已保存，再决定是否重新生成/确认，避免重复创建。')
  }
}
function onConfirmChange(){if(saveError.value)saveError.value=''}
function discardDraft(){
  if(saving.value)return
  draft.value=null;draftHypothesisId.value='';draftDirty.value=false;draftStale.value=false
  saveConfirm.value=false;saveError.value='';requestId.value='';error.value='';stale.value=false
  store.sourceRetestDraft=null
}
function recoverStaleDraft(){
  if(saving.value||loading.value||!draftStale.value||!refCurrent.value)return
  draft.value=null;draftHypothesisId.value='';draftDirty.value=false;draftStale.value=false
  saveConfirm.value=false;saveError.value='';requestId.value='';error.value=''
  store.sourceRetestDraft=null
  generate()
}
async function saveDraft(){
  if(saving.value||!draft.value||!result.value||!refCurrent.value||draftStale.value||!saveConfirm.value)return
  if(store.switchingProject||store.loading||store.chatRunning){
    saveError.value='当前操作进行中，请稍候再确认保存；草稿已保留。';return
  }
  const captured=currentScope()
  const refId=store.sourceComparison?.comparison_id
  const previewId=result.value.preview_id,hid=draftHypothesisId.value,reqId=requestId.value
  const token=++saveToken
  const current=()=>!disposed&&captured.workspace===store.workspaceRevision
    &&captured.projectId===(store.projectState.current?.id??null)
    &&captured.analysisRevision===(store.status.analysis_revision??0)
    &&captured.resultsRevision===(store.status.results_revision??0)
    &&store.sourceComparison?.comparison_id===refId
    &&result.value?.preview_id===previewId&&draftHypothesisId.value===hid
    &&!draftStale.value&&!store.switchingProject
  saveController?.abort();saveController=new AbortController()
  saving.value=true;saveWaiting.value=false;saveError.value='';savedMessage.value=''
  try{
    const body=structuredClone(toRaw(draft.value))
    for(const key of ['latitude','longitude'])
      body.retest[key]=body.retest[key]===''||body.retest[key]===null||body.retest[key]===undefined?null:Number(body.retest[key])
    if(!Array.isArray(body.retest.indicators))body.retest.indicators=[]
    body.status='open'
    const data=await store.confirmSourceRetest({
      preview_id:previewId,request_id:reqId,hypothesis_id:hid,draft:body,
    },saveController.signal,()=>{if(token===saveToken)saveWaiting.value=true})
    if(token!==saveToken||!current())return
    savedMessage.value=(data.notice||'已保存为新的待排查任务。')
    if(data.refresh_warning)savedMessage.value+=' '+data.refresh_warning
    draft.value=null;draftHypothesisId.value='';draftDirty.value=false;draftStale.value=false
    saveConfirm.value=false;requestId.value=''
  }catch(e){
    if(token===saveToken&&current()&&e.name!=='AbortError'){
      saveError.value=e.message||'保存失败；草稿内容已保留，请核对后重试或检查排查板，不会自动重试。'
      saveConfirm.value=false
    }
  }finally{
    if(token===saveToken){saving.value=false;saveWaiting.value=false;saveController=null}
  }
}
function fmt(value,digits=5){
  return value===null||value===undefined||!Number.isFinite(Number(value))?'—':Number(Number(value).toPrecision(digits)).toString()
}
function coords(value){return Array.isArray(value)&&value.length===2?value.map(n=>Number(n).toFixed(6)).join(', '):'—'}
onBeforeUnmount(()=>{
  disposed=true
  requestToken++;controller?.abort();controller=null
  if(saving.value){
    saveToken++;saveController?.abort();saveController=null;saving.value=false;saveWaiting.value=false;saveConfirm.value=false
    saveError.value='离开页面时保存请求在途，已中止客户端等待；服务端可能已保存。请返回后核对排查板；若未保存，可用同一草稿/确认请求重试（幂等，不会重复创建）。'
  }
  persistState()
})
</script>
<template>
  <section id="source-retest" class="source-retest" aria-label="反证分析与复测草稿">
    <h3>反证分析与复测草稿</h3>
    <p class="lead">接续第2步有效同批对照，仅对阶段B保留假设（含零负荷与并列）列支持、反证与未知项；只有具备同一模型/时间基准的可比时空预测时才给差异选点、相对时段与对照建议。这里是模型建议，不是监测规范要求、不是法定或执法依据。不调用AI、不联网，预览不保存。</p>
    <p v-if="synthetic" class="synthetic-badge" role="note">仿真示例数据：假设、预测与复测草稿仅用于受控演示，不代表现实污染、真实企业或排口；不关联真实企业。</p>
    <p v-if="!refData" class="hint" role="status">尚无当前项目/数据版本的有效同批对照。<template v-if="store.comparisonInvalidated">原对照令牌在刷新或离开页面后已失效（不会复用旧证据，也不会自动计算）；你填写的对照参数已保留在第2步，请返回第2步核对并重新运行同批对照。</template><template v-else>请先在简易版第2步选择一个预警点、确认候选与假设并完成同批对照，再在第4步生成复测草稿；不会自动生成时间、点位或来源。</template></p>
    <p v-else-if="refStale" class="stale" role="status">原对照已随项目、数据或版本变化失效：旧复测建议不可用，不会复用。请返回第2步重新确认同批对照。</p>
    <div v-else class="hint"><p><strong>对照有效 · {{comparisonStatusText(refData.status)}}</strong></p><details class="verify"><summary>核对对照令牌与指纹</summary>对照编号：{{refData.comparison_id}} · 输入指纹：{{refData.input_fingerprint}} · 状态原文：{{refData.status}}</details></div>
    <div class="actions">
      <button type="button" class="retest-primary" :disabled="!refCurrent||loading||!!draft||store.switchingProject||store.loading||store.chatRunning" @click="generate">
        {{loading?(waiting?'等待读取完成…':'正在整理反证与复测建议…'):'根据当前有效对照生成复测建议'}}
      </button>
      <button v-if="result" type="button" class="mini" :disabled="loading||saving" @click="store.requestSimpleStep(1)">返回第2步核对对照</button>
      <span v-if="draft" class="disabled-reason" role="status">本地复测草稿编辑中；保存或放弃后再重新生成。</span>
      <button v-if="draft&&draftStale&&refCurrent" type="button" class="retest-primary recover-stale" :disabled="loading||saving||store.switchingProject||store.loading||store.chatRunning" @click="recoverStaleDraft">放弃过期草稿并重新生成</button>
    </div>
    <p v-if="waiting" class="save-wait" role="status">正在等待其他读取完成，请稍候；不会自动重试。</p>
    <p v-if="error" role="alert" class="error">{{error}}</p>
    <p v-if="isolatedNotice" role="status" class="stale">{{isolatedNotice}}</p>
    <p v-if="stale" role="status" class="stale">原对照或项目/数据版本已变化，旧复测建议已失效；已保留任何本地草稿文本，但不能作为当前对照结果保存。</p>
    <p v-if="savedMessage" role="status" class="saved">{{savedMessage}}</p>
    <template v-if="result">
      <p class="boundary">{{result.advice_boundary}}</p>
      <AskContext :selector="{kind:'source_review',stage:'retest',preview_id:result.preview_id}" :disabled="loading||saving||!refCurrent" label="带入 AI 复核复测草稿" />
      <p class="hint"><strong>对照结论：{{comparisonStatusText(result.comparison_summary.status)}}</strong> · {{result.comparison_summary.verdict}}</p>
      <details class="verify"><summary>核对对照状态原文</summary>状态 {{result.comparison_summary.status}} · outcome {{result.comparison_summary.outcome}}</details>
      <p class="hint">固定观测 n={{result.comparison_summary.matched}} · 集合摘要 <code>{{result.comparison_summary.matched_set_digest}}</code> · 容限 {{result.comparison_summary.tolerance_mgL}} mg/L（{{result.comparison_summary.tolerance_basis}}） · 预览ID {{result.preview_id}}</p>
      <section class="hypotheses" aria-label="保留假设">
        <h4>保留假设（{{result.hypotheses.length}}）</h4>
        <p v-if="!result.hypotheses.length" class="warning">当前对照证据不足或未通过容限：不生成候选来源复测假设、固定点位或精确时段；请按下方补资料动作核对。</p>
        <article v-for="hypothesis in result.hypotheses" :key="hypothesis.hypothesis_id" class="hypothesis">
          <div class="cand-head">
            <strong>{{hypothesis.display_label}}</strong>
            <span class="tag" :title="hypothesis.disposition">{{labelOf(DISPOSITION_LABELS,hypothesis.disposition)}}</span>
            <span v-if="hypothesis.baseline_retained" class="tag">保留零负荷/无新增源</span>
          </div>
          <p class="hint">RMSE {{fmt(hypothesis.rmse_mgL)}} mg/L · 用户容限内：{{hypothesis.within_user_rmse_threshold?'是':'否'}} · 固定观测 n={{hypothesis.evidence_refs.matched}} · 摘要 <code>{{hypothesis.evidence_refs.matched_set_digest}}</code></p>
          <p v-if="hypothesis.relative_group" class="hint">相对分组：组{{hypothesis.relative_group.group_id}}（{{hypothesis.relative_group.labels.join('、')}}，组内最大差 {{fmt(hypothesis.relative_group.rmse_spread_mgL)}}）</p>
          <p><strong>支持证据</strong></p><ul><li v-for="(line,index) in hypothesis.support" :key="'s'+index">{{line}}</li></ul>
          <p><strong>反证/限制</strong></p><ul><li v-for="(line,index) in hypothesis.counterevidence" :key="'c'+index">{{line}}</li></ul>
          <p><strong>未知/待核实</strong></p><ul><li v-for="(line,index) in hypothesis.unknowns" :key="'u'+index">{{line}}</li></ul>
          <details><summary>证据引用（对照令牌/输入指纹/观测集合/记录ID）</summary><dl class="refs"><template v-for="(value,key) in hypothesis.evidence_refs" :key="key"><dt>{{key}}</dt><dd>{{value===null||value===undefined?'—':value}}</dd></template></dl></details>
          <button type="button" class="mini" :disabled="saving||draftDirty||draftStale" @click="selectDraft(hypothesis)">编辑此假设的复测草稿</button>
        </article>
      </section>
      <section v-if="result.comparable_prediction_available&&result.retest_suggestions.length" class="suggestions" aria-label="模型复测建议">
        <h4>模型复测建议（非监测规范要求、非固定上游点或距离）</h4>
        <article v-for="suggestion in result.retest_suggestions" :key="suggestion.suggestion_id" class="suggestion">
          <p class="boundary">{{suggestion.boundary}}</p>
          <p>指标与单位：{{suggestion.indicator.label}}（{{suggestion.indicator.unit}}）</p>
          <p>差异选点建议：{{suggestion.location.label}}<template v-if="suggestion.location.reference_wgs84">；参考线插值参考坐标 {{coords(suggestion.location.reference_wgs84)}}（按用户确认参考线插值，非现场实测坐标）</template></p>
          <p>相对时段：{{suggestion.relative_time.label}} · {{suggestion.relative_time.notice}}</p>
          <p>时间依据：{{suggestion.relative_time.time_basis.notice}}<template v-if="suggestion.relative_time.time_basis.outside_observed_time_window"> {{suggestion.relative_time.time_basis.coverage_notice}}</template></p>
          <p>上游/背景对照：{{suggestion.control.label}}</p>
          <p class="hint">模型建议性质：{{labelOf(CONTROL_ROLE_LABELS,suggestion.control.role)}} · 固定上游点：否 · 固定距离：否 · 状态：{{labelOf(CONTROL_STATUS_LABELS,suggestion.control.status)}} · 需现场核实：{{suggestion.control.verification_required.join('；')}}</p>
          <p>测什么与怎么测：{{suggestion.measurement_plan}}</p>
          <p>样品类型与依据：{{suggestion.sample_type.model_output}}；{{suggestion.sample_type.field_guidance}}</p>
          <p>模型预期差异（指标 {{suggestion.indicator.label}} / {{suggestion.indicator.unit}}；同时间基准）</p>
          <ul><li v-for="(value,key) in suggestion.predicted_mgL" :key="key" :data-predicted-key="key">{{predictedKeyLabel(suggestion,key)}}：{{fmt(value)}} {{suggestion.indicator.unit}}（模型预测，非实测<template v-if="key!=='zero_load'&&key!=='baseline'&&key!=='current_source'">；原键 {{key}}</template>）</li></ul>
          <p>预测最大差约 {{fmt(suggestion.predicted_spread_mgL)}} {{suggestion.indicator.unit}}（模型相对差异，无统一阈值，不代表概率/显著性/“一定会检出”）。</p>
          <p>条件式解读：</p><ul><li v-for="(item,index) in suggestion.interpretation" :key="'i'+index">{{item.pattern}} → {{item.effect}}</li></ul>
          <p>各保留假设的削弱条件：</p><ul><li v-for="item in suggestion.weakening" :key="item.hypothesis_id">{{item.label}}（预测 {{fmt(item.predicted_mgL)}} {{suggestion.indicator.unit}}）：{{item.condition}}</li></ul>
          <p>模型适用条件：{{suggestion.model_applicability.conditions.join('；')}}；不适用：{{suggestion.model_applicability.not_applicable_if.join('；')}}。{{suggestion.model_applicability.notice}}</p>
          <p>现场核实项：{{suggestion.field_verification_required.join('；')}}</p>
          <ul class="limits"><li v-for="(line,index) in suggestion.limitations" :key="'l'+index">{{line}}</li></ul>
        </article>
      </section>
      <section v-else class="missing" aria-label="复测建议缺参">
        <h4>暂不生成精确复测点位/时段（只列补资料动作）</h4>
        <p class="hint">可比时空预测不可用或对照证据不足：不虚构点位、相对时段或预测浓度，不把历史观测时刻当作未来计划。</p>
        <ul><li v-for="item in result.missing" :key="item.code">
          <strong>{{item.title}}</strong>：{{item.detail}}
          <button v-if="item.action&&item.action.step!==undefined" type="button" class="mini" @click="store.requestSimpleStep(item.action.step)">{{item.action.label}}</button>
        </li></ul>
      </section>
      <details class="boundary"><summary>阶段C证据与建议边界</summary>
        <ul><li v-for="(line,index) in result.notices" :key="'n'+index">{{line}}</li></ul>
        <ul><li v-for="(line,index) in result.limits" :key="'m'+index">{{line}}</li></ul>
      </details>
    </template>
    <section v-if="draft" class="draft-editor" aria-label="编辑复测草稿">
      <h4>编辑待确认复测草稿（新建待排查任务；不覆盖已有草稿/任务）</h4>
      <p class="boundary">{{adviceBoundary}}</p>
      <p v-if="synthetic" class="synthetic-badge">仿真测试草稿：仅用于受控演示，不关联真实企业、排口或真实位置。</p>
      <p v-if="draftStale" role="status" class="stale">过期草稿：原对照、项目、数据/版本或输入已变化；草稿文本仅保留供查看/复制，不能作为当前对照的新证据保存。可明确放弃本地草稿，或在当前有效对照下点击“放弃过期草稿并重新生成”；如已切换项目，旧项目草稿已隔离清空。</p>
      <p v-else-if="!refCurrent" role="status" class="stale">当前没有匹配本地的有效对照令牌；草稿文本保留但不能保存，请返回第2步重新确认同批对照。</p>
      <label>排查标题<input v-model="draft.title" maxlength="120" :disabled="saving" @input="markDraftInput" /></label>
      <label>候选假设<textarea v-model="draft.hypothesis" maxlength="2000" rows="2" :disabled="saving" @input="markDraftInput" /></label>
      <label>支持依据（来自当前有效对照证据；可核对补充）<textarea v-model="draft.supporting_notes" maxlength="4000" rows="3" :disabled="saving" @input="markDraftInput" /></label>
      <label>反证/未知项与限制（可核对补充）<textarea v-model="draft.opposing_notes" maxlength="4000" rows="3" :disabled="saving" @input="markDraftInput" /></label>
      <label>复测位置说明<input v-model="draft.retest.location" maxlength="300" :disabled="saving" @input="markDraftInput" /></label>
      <div class="two">
        <label>纬度 WGS84（可选，须成对）<input v-model="draft.retest.latitude" type="number" step="any" min="-90" max="90" :disabled="saving" @input="markDraftInput" /></label>
        <label>经度 WGS84（可选，须成对）<input v-model="draft.retest.longitude" type="number" step="any" min="-180" max="180" :disabled="saving" @input="markDraftInput" /></label>
      </div>
      <div class="checks" role="group" aria-label="复测指标">
        <label v-for="(text,key) in labels" :key="key"><input v-model="draft.retest.indicators" type="checkbox" :value="key" :disabled="saving" @change="markDraftInput" />{{text}}</label>
      </div>
      <label>复测计划<textarea v-model="draft.retest.plan" maxlength="3000" rows="3" :disabled="saving" @input="markDraftInput" /></label>
      <p class="hint">新任务保存为“{{labelOf(TASK_STATUS_LABELS,'open')}}”，不含实际复测时间、结果或复核结论；实际复测时间须未来由用户填带时区时间，不能把历史观测时刻当未来计划。保存仅新建任务，不覆盖下方既有草稿/任务。</p>
      <label class="check"><input type="checkbox" v-model="saveConfirm" :disabled="saving||draftStale||!refCurrent" @change="onConfirmChange" />我已核对草稿来源、支持/反证/未知项与相对时段；明确确认保存为新的待排查任务，不覆盖已有草稿/任务；模型建议不是监测规范要求、不是法定或执法依据。</label>
      <div class="actions">
        <button v-if="draftStale&&refCurrent" type="button" class="retest-primary" :disabled="loading||saving||store.switchingProject||store.loading||store.chatRunning" @click="recoverStaleDraft">放弃过期草稿并重新生成</button>
        <button type="button" class="retest-primary" :disabled="saving||!saveConfirm||draftStale||!refCurrent" @click="saveDraft">{{saving?(saveWaiting?'等待读取完成…':'正在确认保存…'):'确认保存为新排查任务'}}</button>
        <button type="button" class="mini" :disabled="saving" @click="discardDraft">放弃本地草稿编辑</button>
      </div>
      <p v-if="saveWaiting" class="save-wait" role="status">正在等待其他读取完成，请稍候；已填写草稿保留，不会自动重试写请求。</p>
      <p v-if="saveError" role="alert" class="error">{{saveError}}</p>
    </section>
  </section>
</template>
<style scoped>
.source-retest{border:1px solid var(--c-border);border-radius:10px;padding:16px;margin:0 0 18px;background:var(--c-surface-2);line-height:1.75}
h3{margin:0 0 8px;font-size:var(--font-content)}h4{margin:14px 0 8px;font-size:var(--font-body)}
p{margin:7px 0;color:var(--c-sub)}.lead,.hint{color:var(--c-sub);font-size:var(--font-label)}
.synthetic-badge{border-left:3px solid var(--c-accent);padding:8px 12px;background:var(--c-surface);color:var(--c-ink);font-weight:600}
.boundary{color:var(--c-ink);background:var(--c-surface);border-left:3px solid var(--c-accent);padding:6px 10px}
.actions{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:12px 0}
.retest-primary{padding:9px 15px;border:0;border-radius:7px;background:var(--c-accent);color:#10242b;font-weight:600;cursor:pointer}
.retest-primary:disabled{opacity:.45;cursor:default}
.mini{padding:6px 10px;border:1px solid var(--c-border);border-radius:6px;background:var(--c-surface);color:var(--c-ink);cursor:pointer;margin:4px 0}
.mini:disabled{opacity:.45;cursor:default}
.hypothesis,.suggestion,.draft-editor{border:1px solid var(--c-border);border-radius:8px;padding:12px 14px;margin:12px 0;background:var(--c-surface)}
.cand-head{display:flex;flex-wrap:wrap;gap:8px;align-items:baseline}.cand-head strong{color:var(--c-ink)}
.tag{font-size:var(--font-label);border:1px solid var(--c-border);border-radius:10px;padding:1px 8px;color:var(--c-ink)}
ul{margin:6px 0;padding-left:20px}li{margin:5px 0;color:var(--c-sub)}
.missing ul{padding-left:20px}.missing li{margin:8px 0}
.error{color:#ffb7a7;font-size:var(--font-label)}.warning,.stale,.disabled-reason{color:#f0bc67;font-size:var(--font-label)}
.stale{border-left:3px solid #b2833b;padding:6px 10px}.saved{color:var(--c-accent);border-left:3px solid var(--c-accent);padding:6px 10px}
.save-wait{color:var(--c-ink);border-left:3px solid var(--c-accent);padding:4px 10px}
.refs{display:grid;grid-template-columns:minmax(140px,auto) 1fr;gap:4px 10px;font-size:var(--font-label);word-break:break-all}
.refs dt{color:var(--c-sub)}.refs dd{margin:0;color:var(--c-ink)}
.draft-editor label{display:flex;flex-direction:column;gap:4px;margin:8px 0;color:var(--c-ink);font-size:var(--font-label)}
.draft-editor input:not([type=checkbox]),.draft-editor textarea,.draft-editor select{font:inherit;padding:8px;border:1px solid var(--c-border);border-radius:6px;background:var(--c-bg);color:var(--c-ink);max-width:100%;box-sizing:border-box}
.draft-editor textarea{width:100%}.two{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.checks{display:flex;flex-wrap:wrap;gap:8px}.checks label,.check{flex-direction:row!important;align-items:flex-start;gap:6px;color:var(--c-ink)}
.checks input,.check input{width:auto;margin-top:4px}code{overflow-wrap:anywhere;font-size:var(--font-label)}
.boundary ul li{color:var(--c-sub)}
@media(max-width:600px){.source-retest{padding:12px}.two{grid-template-columns:1fr}.refs{grid-template-columns:1fr}}
</style>
