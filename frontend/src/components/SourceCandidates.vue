<script setup>
import {computed,onBeforeUnmount,ref,watch} from 'vue'
import {RouterLink} from 'vue-router'
import {api} from '../api/client'
import {useSessionStore} from '../stores/session'
import {candidateInputDigest,candidateStatusLabels,isSyntheticStatus,previewMatches} from '../utils/sourceCandidates'
import SourceComparison from './SourceComparison.vue'
import AskContext from './AskContext.vue'
const props=defineProps({
  selectedId:{default:null},
  warnings:{type:Array,default:()=>[]},
  notice:{type:String,default:''},
})
const emit=defineEmits(['update:selectedId'])
/** 候选面板内即时显示选择（父组件经 selectedId 回传后以父值为准）。 */
const localPick=ref(null)
const shownSelected=computed(()=>props.selectedId!==null&&props.selectedId!==undefined?props.selectedId:localPick.value)
const store=useSessionStore()
const candidatesCsv=ref(''),result=ref(null),resultCsv=ref(''),loading=ref(false),error=ref(''),stale=ref(false)
let requestToken=0,controller=null,disposed=false
const synthetic=computed(()=>isSyntheticStatus(store.status) || !!result.value?.synthetic)
const disabledReason=computed(()=>{
  if(!store.ready)return '正在连接服务，请稍候。'
  if(store.loading)return '当前操作进行中，请稍候。'
  if(store.chatRunning)return 'AI 任务执行中，结束后再查看候选清单。'
  if(store.switchingProject)return '正在切换项目，请稍候。'
  if(!store.status.has_data)return '请先导入并检测数据。'
  if(!store.status.has_detection)return '请先运行基础筛查并选择预警采样点。'
  if(store.status.detection_outdated)return '当前检测使用旧版口径或已过期，请重新运行基础筛查。'
  if(!props.warnings.length)return '本次没有筛查预警点；零预警也是有效结果，无需强行排查污染源。'
  if(!Number.isInteger(props.selectedId)||props.selectedId<0)return '请先在地图或上方列表选择一个预警采样记录。'
  return ''
})
const canLoad=computed(()=>!disabledReason.value && !loading.value)
let activeRequest=false
function currentCsv(){return (candidatesCsv.value||'').trim()}
function currentContext(){
  const workspace=store.workspaceRevision,projectId=store.projectState.current?.id??null
  const analysisRevision=store.status.analysis_revision??0,resultsRevision=store.status.results_revision??0
  const sampleId=props.selectedId,csv=currentCsv()
  return {
    workspace,projectId,analysisRevision,resultsRevision,sampleId,csv,
    current:()=>!disposed&&!store.switchingProject&&workspace===store.workspaceRevision
      &&projectId===(store.projectState.current?.id??null)
      &&analysisRevision===(store.status.analysis_revision??0)
      &&resultsRevision===(store.status.results_revision??0)
      &&sampleId===props.selectedId&&csv===currentCsv(),
  }
}
function invalidate(message=false){
  const wasActive=!!result.value||loading.value||activeRequest
  requestToken++;controller?.abort();controller=null;loading.value=false;error.value=''
  activeRequest=false
  if(wasActive&&message)stale.value=true
  result.value=null;resultCsv.value=''
}
watch(()=>[store.workspaceRevision,store.projectState.current?.id,store.status.analysis_revision,
  store.status.results_revision,props.selectedId],()=>invalidate(true))
watch(candidatesCsv,()=>invalidate(true),{flush:'sync'})
async function load(){
  const captured=currentContext()
  if(!canLoad.value||!captured.current())return
  requestToken++;controller?.abort();controller=new AbortController()
  const token=requestToken
  loading.value=true;activeRequest=true;error.value='';stale.value=false;result.value=null
  const csv=captured.csv
  try{
    let digest
    try{digest=await candidateInputDigest(csv)}
    catch(e){
      if(token===requestToken)error.value='当前环境无法校验补充CSV摘要，请刷新页面后重试。'
      return
    }
    if(token!==requestToken||!captured.current())return
    const body={sample_id:captured.sampleId,project_id:captured.projectId,
      analysis_revision:captured.analysisRevision,results_revision:captured.resultsRevision,
      candidate_input_digest:digest}
    if(csv)body.candidates_csv=csv
    const data=await api.sourceCandidates(body,controller.signal)
    if(token!==requestToken||!captured.current())return
    if(!previewMatches(data,{...captured,candidateInputDigest:digest})){
      error.value='返回的候选清单与当前项目、版本、预警点或补充输入不一致，已丢弃；请重新查看。';return
    }
    if(isSyntheticStatus(store.status)&&!data.synthetic){
      error.value='仿真数据下返回的身份不一致，已丢弃候选清单。';return
    }
    if(data.candidates.some(candidate=>!candidate.source_kind_label||!candidate.reference_line)){
      error.value='候选清单缺少必要字段，已丢弃；请重新查看。';return
    }
    result.value=data;resultCsv.value=csv
  }catch(e){
    if(token===requestToken&&captured.current()&&e.name!=='AbortError')
      error.value=e.message||'候选清单加载失败，请稍后重试。'
  }finally{if(token===requestToken){loading.value=false;activeRequest=false}}
}
function choose(event){
  const value=event.target?.value
  // 仅通知父组件用户选择；父组件处理后再通过 selectedId 回传，避免父/子事件名约定不一致时卡在空值。
  emit('update:selectedId',value===''||value===null||value===undefined?null:Number(value))
  if(value===''||value===null||value===undefined)localPick.value=null
  else localPick.value=Number(value)
}
function fmt(value){return value!==null&&value!==undefined&&Number.isFinite(Number(value))
  ? Number(Number(value).toPrecision(5)).toString() : '—'}
function coords(value){return Array.isArray(value)&&value.length===2?value.map(n=>Number(n).toFixed(6)).join(', '):'—'}
function statusLabel(value){return candidateStatusLabels[value]||value||'待核实'}
function sameReachLabel(value){return value==='excluded'?'已排除':value==='pending_verification'?'待核实':statusLabel(value)}
function timeLabel(value){return value==='pending_verification'?'待核实':value==='unknown'?'待核实':statusLabel(value)}
onBeforeUnmount(()=>{disposed=true;requestToken++;controller?.abort()})
</script>
<template>
  <section id="source-candidates" class="source-candidates" aria-label="排查可能来源">
    <h3>排查可能来源</h3>
    <p class="lead">先确认一个预警采样点，再查看离线候选清单与补资料动作。这里只列候选与引导，不运行模型对照、不调用 AI、不保存项目。</p>
    <p v-if="synthetic" class="synthetic-badge" role="note">仿真示例数据：候选仅限明确标注的仿真测试位置；不关联真实企业、排口或责任，不调用外部查询。</p>
    <div class="picker">
      <label>预警采样点
        <select :value="shownSelected ?? ''" :disabled="!warnings.length || store.switchingProject || store.loading || store.chatRunning" @change="choose">
          <option value="">请选择预警采样记录</option>
          <option v-for="warning in warnings" :key="warning.id" :value="warning.id">#{{ warning.id + 1 }} · {{ warning.time || '时间未提供' }} · {{ warning.severity || warning.grade || '预警' }}</option>
        </select>
      </label>
      <p v-if="notice" role="status" class="warning">{{notice}}</p>
      <p v-else-if="!warnings.length && store.status.has_detection && !store.status.detection_outdated" role="status" class="hint">本次没有筛查预警点；零预警是有效结果，不需要强行选择来源。</p>
    </div>
    <details class="csv-extra">
      <summary>补充候选/线索 CSV（可选，仅本次预览，不保存）</summary>
      <p>列：名称,类型,纬度,经度,坐标系,数据来源,数据日期,来源链接,人工确认。类型可为“用户标记”“排口”“仿真测试位置”“企业/POI/许可证/名录”。企业、POI、许可证和名录只列资料线索，不换算为排口或桩号；仿真数据下用户提供的真实名称与坐标不会进入候选或响应。</p>
      <textarea v-model="candidatesCsv" rows="4" aria-label="补充候选线索CSV" placeholder="名称,类型,纬度,经度,坐标系,数据来源,数据日期,来源链接,人工确认" />
    </details>
    <div class="actions">
      <button type="button" class="simple-primary" :disabled="!canLoad" @click="load">{{loading?'正在核对候选来源…':'排查可能来源'}}</button>
      <span v-if="disabledReason" class="disabled-reason" role="status">{{disabledReason}}</span>
    </div>
    <p v-if="error" role="alert" class="error">{{error}}</p>
    <p v-if="stale" role="status" class="stale">预警点或项目/数据版本已变化，原候选清单已失效，请重新点击「排查可能来源」。</p>
    <p class="guide-hint">缺少参考线、流向或时间原点时，可按补资料动作定位字段；也可结合顶部「操作指引」核对导入、筛查与河道配置步骤。</p>
    <template v-if="result">
      <AskContext v-if="result.scope?.warning && result.scope?.candidate_input_digest" :selector="{kind:'source_review',stage:'candidates',sample_id:result.scope.warning.sample_id,candidate_input_digest:result.scope.candidate_input_digest}" :disabled="loading" label="带入 AI 复核" />
      <div class="result-head">
        <p><strong>{{result.warning.label}}</strong> · {{result.warning.time || '时间未提供'}} · {{result.warning.grade || '预警'}} · 原始综合污染指数（无量纲，不是浓度） {{fmt(result.warning.nemerow_raw)}}</p>
        <p v-if="result.warning.coord">WGS84 {{coords(result.warning.coord)}} · 氨氮 {{fmt(result.warning.values.ammonia_nitrogen)}} mg/L · 溶解氧 {{fmt(result.warning.values.dissolved_oxygen)}} mg/L</p>
        <p v-else class="warning">所选预警点无有效原始 GPS，不能投影到参考线。</p>
        <p v-if="result.synthetic_notice" class="synthetic-badge" role="note">{{result.synthetic_notice}}</p>
        <p class="hint">参考线：{{result.reference.direction_confirmed?'用户已确认上游→下游方向（假设，未独立核验）':'流向/参考线待确认'}}
          <template v-if="result.reference.ignored_playback_reference"> · 仅有地图播放航段，已忽略，不作为流向依据</template>
        </p>
        <p v-if="!result.reference.sample_time_declared" class="warning">{{result.reference.sample_time_notice}}</p>
      </div>
      <section v-if="result.missing.length" class="missing" aria-label="缺参与补资料动作">
        <h4>还需补充的资料（待办）</h4>
        <ul>
          <li v-for="item in result.missing" :key="item.code" :class="{blocking:item.blocking}">
            <strong>{{item.title}}</strong>：{{item.detail}}
            <RouterLink v-if="item.action?.route" :to="item.action.route">{{item.action.label}} →</RouterLink>
            <span v-else class="action-text">{{item.action?.label}}</span>
          </li>
        </ul>
      </section>
      <section class="candidate-list" aria-label="离线候选清单">
        <h4>候选清单（{{result.candidates.length}}）</h4>
        <p v-if="!result.candidates.length" class="hint">暂无可筛查候选。请按上方补资料动作提供已核实排口坐标、用户标记或明确标注的仿真测试位置；不会自动生成真实排口。</p>
        <article v-for="candidate in result.candidates" :key="candidate.candidate_id" class="candidate" :data-status="candidate.screen_status">
          <div class="cand-head">
            <strong>{{candidate.name}}</strong>
            <span class="tag">{{statusLabel(candidate.screen_status)}}</span>
          </div>
          <p class="kind">{{candidate.source_kind_label}} · 人工确认：{{candidate.manual_confirmation.label}}</p>
          <p>来源：{{candidate.source}} · 数据日期：{{candidate.data_date || '未提供'}} · 坐标系：{{candidate.coordinate_system}}</p>
          <p v-if="candidate.original_coordinates">原始坐标 [{{coords(candidate.original_coordinates)}}]<template v-if="candidate.coordinates_wgs84"> → WGS84 [{{coords(candidate.coordinates_wgs84)}}]</template></p>
          <p v-if="candidate.coordinate_conversion?.note" class="hint">{{candidate.coordinate_conversion.note}}</p>
          <p>沿参考线位置（m）：{{candidate.chainage_conversion.value_m!==null ? fmt(candidate.chainage_conversion.value_m)+' m（参考线换算，待核实）' : '待核实'}}。{{candidate.chainage_conversion.notice}}</p>
          <p>是否同一河段：{{sameReachLabel(candidate.same_reach.status)}} — {{candidate.same_reach.reasons.join('；')}}</p>
          <p>位置与流向是否相容：{{statusLabel(candidate.direction.status)}} — {{candidate.direction.basis}}</p>
          <p>时间上能否到达预警点：{{timeLabel(candidate.time_reachability.status)}}<template v-if="candidate.time_reachability.minimum_travel_min!==null">（最短输移约 {{fmt(candidate.time_reachability.minimum_travel_min)}} min）</template> — {{candidate.time_reachability.basis}}</p>
          <p v-if="candidate.failed_reasons.length" class="warning">未通过/排除原因：{{candidate.failed_reasons.join('；')}}</p>
          <p v-if="candidate.unknowns.length">未知 / 待核实：{{candidate.unknowns.join('；')}}</p>
          <details><summary>候选依据（{{candidate.basis.length}}）</summary><ul><li v-for="(line,index) in candidate.basis" :key="index">{{line}}</li></ul></details>
          <p v-for="action in candidate.actions || []" :key="action.label" class="action-line">
            <RouterLink v-if="action.route" :to="action.route">{{action.label}} →</RouterLink>
            <span v-else>{{action.label}}</span>
          </p>
          <details v-if="candidate.original_fields && Object.keys(candidate.original_fields).length"><summary>原始字段</summary><dl><template v-for="(value,key) in candidate.original_fields" :key="key"><dt>{{key}}</dt><dd>{{value}}</dd></template></dl></details>
        </article>
      </section>
      <section v-if="result.leads.length" class="leads" aria-label="资料线索">
        <h4>资料线索（{{result.leads.length}}，不作为候选、不换算位置）</h4>
        <ul>
          <li v-for="lead in result.leads" :key="lead.candidate_id">
            <strong>{{lead.name}}</strong>
            <template v-if="lead.fields_redacted"> · 已脱敏（不返回用户任何自由文本字段）</template>
            <template v-else>{{lead.input_type?'（'+lead.input_type+'）':''}} · 来源：{{lead.source||'未提供'}} · 日期：{{lead.data_date || '未提供'}}</template>
            <span v-if="lead.status==='excluded_synthetic'" class="warning">[仿真模式已排除，不回显真实名称、坐标或自由文本]</span>
            <p class="hint">{{lead.reason}}</p>
          </li>
        </ul>
      </section>
      <SourceComparison v-if="result" :key="[result.scope?.data_version,result.scope?.warning?.sample_id,result.scope?.candidate_input_digest,result.scope?.alignment_fingerprint].join(':')" :preview="result" :candidates-csv="resultCsv" />
      <details class="boundary"><summary>数据边界与说明（哪些能算、哪些不能算）</summary><ul><li v-for="(line,index) in result.notices" :key="index">{{line}}</li></ul></details>
    </template>
  </section>
</template>
<style scoped>
.source-candidates{border:1px solid var(--c-border);border-radius:10px;padding:16px;margin:18px 0;background:var(--c-surface-2);line-height:1.75}
h3{margin:0 0 8px;font-size:var(--font-content)}
h4{margin:16px 0 8px;font-size:var(--font-body)}
p{margin:7px 0;color:var(--c-sub)}
.lead,.hint{color:var(--c-sub);font-size:var(--font-label)}
.synthetic-badge{border-left:3px solid var(--c-accent);padding:8px 12px;background:var(--c-surface);color:var(--c-ink);font-weight:600}
.picker label{display:flex;flex-direction:column;gap:6px;margin:8px 0;color:var(--c-ink)}
select,textarea{font:inherit;padding:8px;border:1px solid var(--c-border);border-radius:6px;background:var(--c-surface);color:var(--c-ink);max-width:100%;box-sizing:border-box}
.csv-extra{margin:10px 0}
.csv-extra summary{cursor:pointer;color:var(--c-ink);font-size:var(--font-label)}
.actions{display:flex;flex-wrap:wrap;align-items:center;gap:12px;margin:12px 0}
.source-candidates .simple-primary{padding:9px 15px;border:0;border-radius:7px;background:var(--c-accent);color:#10242b;font-weight:600;cursor:pointer}
.source-candidates .simple-primary:disabled{opacity:.45;cursor:default}
.disabled-reason,.warning{color:#f0bc67;font-size:var(--font-label)}
.error{color:#ffb7a7;font-size:var(--font-label)}
.stale{color:#f0bc67;font-size:var(--font-label);border-left:3px solid #b2833b;padding:6px 10px}
.guide-hint{font-size:var(--font-label);color:var(--c-sub)}
.result-head{border-top:1px solid var(--c-border);padding-top:10px;margin-top:10px}
.missing ul,.leads ul,.boundary ul{margin:6px 0;padding-left:20px}
.missing li{margin:8px 0;color:var(--c-sub)}
.missing li.blocking strong{color:#f0bc67}
.missing a,.action-line a{color:var(--c-accent);margin-left:6px;text-underline-offset:3px}
.action-text{display:inline-block;margin-left:6px;color:var(--c-ink)}
.candidate{border:1px solid var(--c-border);border-left:3px solid var(--c-accent);border-radius:8px;padding:12px 14px;margin:12px 0;background:var(--c-surface)}
.candidate[data-status=excluded]{border-left-color:#b2833b}
.cand-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:10px}
.cand-head strong{color:var(--c-ink)}
.tag{font-size:var(--font-label);border:1px solid var(--c-border);border-radius:10px;padding:1px 8px;color:var(--c-ink)}
.kind{font-size:var(--font-label)}
.action-line{margin:6px 0}
.original_fields dl,.candidate dl{display:grid;grid-template-columns:minmax(90px,auto) 1fr;gap:4px 10px;font-size:var(--font-label)}
dt{color:var(--c-sub)}dd{margin:0;overflow-wrap:anywhere}
details summary{cursor:pointer;color:var(--c-ink);font-size:var(--font-label)}
@media(max-width:600px){.source-candidates{padding:12px}.candidate{padding:10px}}
</style>
