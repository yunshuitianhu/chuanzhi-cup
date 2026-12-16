<script setup>
import {CLOCK_CORRECTION_NOTE,CLOCK_CORRECTION_EXAMPLES} from '../utils/clockCorrection'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { useRoute } from 'vue-router'
import { api } from '../api/client'
import { useSessionStore } from '../stores/session'
import { numberText } from '../utils/mapInteraction'
import ScenarioResults from './ScenarioResults.vue'
import AskContext from './AskContext.vue'

const props = defineProps({ revision:{default:null}, modelBusy:Boolean })
const route = useRoute()
const emit = defineEmits(['updated'])
const store = useSessionStore()
const configDetails=ref(null), alignmentSection=ref(null)
const audit=ref(null), result=ref(null), error=ref(''), busy=ref(false)
const saving=ref(false), saveWaiting=ref(false)
const timezone=ref('Asia/Shanghai'), origin=ref(''), path=ref(''), note=ref(''), confirmed=ref(false)
const offset=ref(0), distance=ref(50), ambiguity=ref(5), maxSpeed=ref(10), constituent=ref('ammonia')
const start=ref(0), end=ref(1), reverse=ref(false)
const alternatives=ref(''), tolerance=ref(''), comparison=ref(null), comparing=ref(false), comparisonWaiting=ref(false), comparisonError=ref('')
const suggestions=ref(null), suggestError=ref(''), suggestLoading=ref(false)
const preview=ref(null), previewLoading=ref(false)
const suggestedSegments=computed(()=>Array.isArray(suggestions.value?.candidates) ? suggestions.value.candidates : [])
const positions=computed(()=>alternatives.value.trim().split(/[,，;；\s]+/).map(v=>v ? Number(v) : NaN))
const validComparison=computed(()=>positions.value.length<=3 && positions.value.every(x=>Number.isFinite(x) && x>=0)
  && Number.isFinite(tolerance.value) && tolerance.value>0)
const scenarioSelector=computed(()=>{
  const id=comparison.value?.comparison_id
  return typeof id==='string' && /^[0-9a-f]{32}$/.test(id) ? {kind:'scenario',comparison_id:id} : null
})
watch([result, alternatives, tolerance, ()=>store.status.results_revision],()=>{
  comparison.value=null
  comparisonError.value=''
  if(comparing.value) comparing.value=false
}, {flush:'sync'})
watch([()=>store.workspaceRevision,()=>props.revision],()=>{alternatives.value='';tolerance.value=''})
async function compare() {
  if(locked.value || !validComparison.value || !result.value)return
  const token=generation, workspace=store.workspaceRevision, revision=result.value.revision
  busy.value=true;comparing.value=true;comparisonWaiting.value=false;comparison.value=null;comparisonError.value=''
  try {
    const data=await api.compareScenarios({revision, alternatives_m:positions.value,
      tolerance_mgL:tolerance.value},controller?.signal,()=>{if(token===generation)comparisonWaiting.value=true})
    if(!disposed && token===generation && comparing.value && workspace===store.workspaceRevision){
      comparison.value=data
      const selected=store.questionContext
      if(selected?.kind==='scenario' && selected.selection?.comparison_id!==data.comparison_id)
        store.clearQuestionContext?.('排放情景对照已更新，原 AI 复核选择已失效，请重新带入当前结果后发送。')
    }
  } catch(e) {
    if(token===generation && comparing.value && e.name!=='AbortError')comparisonError.value=e.message
  } finally {
    if(token===generation){busy.value=false;comparing.value=false;comparisonWaiting.value=false}
  }
}
const locked=computed(()=>busy.value || props.modelBusy || store.chatRunning || store.loading || !store.ready)
// 逐点对照要读取当前污染模拟浓度场；没有污染模拟结果时不提交（后端仍做最终校验）。
const pollutionMissing=computed(()=>!props.revision)
const labels={matched:'可作情景对照',invalid_time:'时间无效',invalid_gps:'GPS无效或非原始',gps_jump:'航速异常线索',
  off_reference:'距参考线过远',ambiguous_position:'位置有歧义',outside_time:'超出模拟时段',outside_chainage:'超出模型桩号',
  unobserved_measurement:'缺少原始有效测值',duplicate_observation:'重复时空观测'}
let generation=0, controller, disposed=false
function cancel() { generation++; controller?.abort() }
function configChanged() {confirmed.value=false;result.value=null}

async function load() {
  cancel(); const token=generation, workspace=store.workspaceRevision
  saving.value=false;saveWaiting.value=false
  controller=new AbortController(); error.value='';result.value=null;audit.value=null
  suggestions.value=null;suggestError.value='';preview.value=null
  if(!store.status.has_data)return
  busy.value=true
  try {
    const [a,r]=await Promise.all([api.cruiseAudit(timezone.value,controller.signal),api.cruiseAlignment(controller.signal)])
    if(disposed || token!==generation || workspace!==store.workspaceRevision)return
    audit.value=a; end.value=Math.max(1,a.records-1)
    loadSuggestions(token, workspace, controller.signal)
    if(r.config) {
      const c=r.config
      path.value=JSON.stringify(c.reference_path);origin.value=c.model_origin;timezone.value=c.monitoring_timezone
      note.value=c.reference_note;offset.value=c.time_offset_s;distance.value=c.max_distance_m
      ambiguity.value=c.ambiguity_m;maxSpeed.value=c.max_speed_mps;constituent.value=c.constituent;confirmed.value=c.confirmed
      result.value=r
    } else {
      path.value='';note.value='';confirmed.value=false;origin.value=a.first_time || ''
    }
  } catch(e) {if(token===generation && e.name!=='AbortError')error.value=e.message}
  finally {if(token===generation)busy.value=false}
}
async function loadSuggestions(token=generation, workspace=store.workspaceRevision, signal=controller?.signal) {
  suggestLoading.value=true;suggestError.value=''
  try {
    const value=await api.cruiseSuggestions(timezone.value, signal)
    if(disposed || token!==generation || workspace!==store.workspaceRevision)return
    suggestions.value=value
  } catch(e) {if(!disposed && token===generation && e.name!=='AbortError'){suggestError.value=e.message;suggestions.value={candidates:[],notice:''}}}
  finally {if(token===generation)suggestLoading.value=false}
}
async function previewSegment(item) {
  if(locked.value || !item)return
  const token=generation, workspace=store.workspaceRevision
  previewLoading.value=true;error.value=''
  try {
    const value=await api.cruiseReference({start:item.start,end:item.end,reverse:false},controller?.signal)
    if(disposed || token!==generation || workspace!==store.workspaceRevision)return
    preview.value={...item,path:value.reference_path,notice:value.notice}
  } catch(e) {if(token===generation && e.name!=='AbortError')error.value=e.message}
  finally {if(token===generation)previewLoading.value=false}
}
// 预览只读、不改配置；只有用户点击这里才把候选起止填入，方向保持船行方向，不推断水流。
function usePreview() {
  if(!preview.value)return
  start.value=preview.value.start;end.value=preview.value.end;reverse.value=false
  preview.value=null;configChanged()
}
async function candidate() {
  const token=generation, workspace=store.workspaceRevision
  busy.value=true;error.value=''
  try {
    const value=await api.cruiseReference({start:start.value,end:end.value,reverse:reverse.value},controller?.signal)
    if(disposed || token!==generation || workspace!==store.workspaceRevision)return
    path.value=JSON.stringify(value.reference_path);note.value=value.reference_note;configChanged()
  } catch(e) {if(token===generation && e.name!=='AbortError')error.value=e.message}
  finally {if(token===generation)busy.value=false}
}
async function run() {
  if(busy.value || locked.value || pollutionMissing.value)return
  const token=generation, workspace=store.workspaceRevision, project=store.projectState.current?.id??null
  busy.value=true;saving.value=true;saveWaiting.value=false;error.value='';result.value=null
  try {
    const payload={reference_path:JSON.parse(path.value),model_origin:origin.value,monitoring_timezone:timezone.value,
      time_offset_s:offset.value,max_distance_m:distance.value,ambiguity_m:ambiguity.value,
      max_speed_mps:maxSpeed.value,confirmed:confirmed.value,reference_note:note.value,constituent:constituent.value}
    const value=await api.setCruiseAlignment(payload,controller?.signal,()=>{if(token===generation)saveWaiting.value=true})
    if(disposed || token!==generation || workspace!==store.workspaceRevision
       || project!==(store.projectState.current?.id??null))return
    saveWaiting.value=false
    result.value=value
    await store.refreshStatus()
    emit('updated')
  } catch(e) {
    if(token===generation && e.name!=='AbortError'){
      error.value = e instanceof SyntaxError
        ? '参考线须为JSON二维数组，例如 [[纬度,经度],[纬度,经度]]'
        : e && e.status===409 && typeof e.message==='string' && e.message.includes('当前会话正在处理任务')
          ? '当前会话正在处理其他读取或分析，已保留填写内容；请稍候再点击保存。'
          : e.message
    }
  }
  finally {if(token===generation){busy.value=false;saving.value=false;saveWaiting.value=false}}
}
async function openAlignmentFromHash() {
  if (route.hash !== '#river-alignment') return
  await nextTick()
  if (disposed) return
  if (configDetails.value) configDetails.value.open = true
  const target = alignmentSection.value || document.getElementById('river-alignment')
  if (target && typeof target.scrollIntoView === 'function') target.scrollIntoView({ block: 'start' })
  if (target && typeof target.focus === 'function') target.focus({ preventScroll: true })
}
onMounted(() => { load(); openAlignmentFromHash() })
watch(timezone, (next, prev) => { if (prev !== undefined && next !== prev) { suggestions.value = null; preview.value = null } })
watch(() => route.hash, () => openAlignmentFromHash(), { flush: 'post' })
watch([()=>store.workspaceRevision,()=>store.status.analysis_revision,()=>store.status.has_data,()=>props.revision],load)
onBeforeUnmount(()=>{disposed=true;cancel()})
</script>

<template>
  <section id="river-alignment" ref="alignmentSection" class="alignment" tabindex="-1">
    <h3>⑤ 走航时空配准与情景对照</h3>
    <p>每条观测按自己的采样时间与空间位置读取模型浓度。返航会回到相同位置，不把累计航程当作河道长度；不自动猜测水流方向或把整次走航当作同一时刻。</p>
    <button type="button" :disabled="locked" @click="load">重新核对当前轨迹</button>
    <p v-if="!store.status.has_data">请先加载走航数据。逐点对照还需要当前污染情景模拟结果。</p>
    <div v-if="store.status.has_data && pollutionMissing" class="prereq" role="status" data-alignment-prerequisite>
      <strong>还不能提交配准：尚未完成 03 污染模拟。</strong>
      <p>逐点对照要读取当前污染模拟的浓度场。参考线可以先填、先预览；请先返回第 03 步运行污染模拟，再保存配置并逐点对照。</p>
      <RouterLink class="mini" :to="{ name: 'river', hash: '#river-pollution' }">去完成 03 污染模拟 →</RouterLink>
    </div>
    <div v-if="audit" class="audit">
      <span>原始有效GPS {{audit.valid_gps}} / {{audit.records}}</span>
      <span>累计航程 {{numberText(audit.travelled_distance_m,1)}} m</span>
      <span>首末距离 {{numberText(audit.endpoint_distance_m,1)}} m</span>
      <p v-for="warning in audit.warnings" :key="warning" class="warning">{{warning}}</p>
      <p>{{audit.notice}}</p>
    </div>
    <details ref="configDetails">
      <summary>配置参考线与模拟时间原点</summary>
      <p>优先提供独立核实的河道中心线。也可从当前数据选取连续单向航段作为候选；所选方向须与模型上游→下游一致。坐标为WGS84的[纬度,经度]，不会按模型长度缩放。</p>
      <section class="suggest" aria-label="推荐片段" data-alignment-suggestions>
        <h4>系统按航段检查推荐的连续片段</h4>
        <p class="hint" v-if="suggestLoading" role="status">正在按当前轨迹的 GPS 与时间连续性检查…</p>
        <p class="warning" v-if="suggestError" role="alert">{{suggestError}}</p>
        <p class="hint" v-if="suggestions?.notice">{{suggestions.notice}}</p>
        <ul v-if="suggestions && !suggestLoading && !suggestedSegments.length" class="hint">
          <li>当前数据没有可推荐的连续单向片段，请改用独立参考线。</li>
        </ul>
        <ul v-if="suggestedSegments.length" class="suggest-list">
          <li v-for="(item, index) in suggestedSegments" :key="item.start + '-' + item.end" :data-suggest-index="index">
            <div class="suggest-info">
              <strong>候选 {{ index + 1 }}：记录 {{ item.start }} 至 {{ item.end }}（{{ item.records }} 条，约 {{ numberText(item.length_m, 1) }} m）</strong>
              <span>{{ item.reason }}；为船行方向的先后记录，不代表水流方向。</span>
            </div>
            <button type="button" class="mini" :disabled="locked || previewLoading" @click="previewSegment(item)">预览该片段</button>
          </li>
        </ul>
        <p v-if="preview" class="preview" role="status" data-alignment-preview>
          <strong>预览：记录 {{ preview.start }} 至 {{ preview.end }}（船行方向，界面显示前 {{ Math.min(preview.path.length, 200) }} 个抽样点，共约 {{ preview.path.length }} 点）。</strong>
          <span>预览只读，不改当前配置；{{ preview.notice }}</span>
          <span v-if="preview.path.length">首点 {{ preview.path[0][0].toFixed(5) }}, {{ preview.path[0][1].toFixed(5) }} → 末点 {{ preview.path[preview.path.length - 1][0].toFixed(5) }}, {{ preview.path[preview.path.length - 1][1].toFixed(5) }}。请在下方“参考线坐标对”中核对后再填入。</span>
          <span class="preview-actions">
            <button type="button" class="mini" :disabled="locked" @click="usePreview">人工确认，填入候选起止</button>
            <button type="button" class="mini" :disabled="locked" @click="preview = null">取消预览</button>
          </span>
        </p>
      </section>
      <div class="fields">
        <label>候选段起始记录（从 0 数起）<input v-model.number="start" type="number" min="0" :disabled="locked" /></label>
        <label>候选段结束记录（含）<input v-model.number="end" type="number" min="1" :disabled="locked" /></label>
      </div>
      <label class="check"><input v-model="reverse" type="checkbox" :disabled="locked" />反转所选候选段（仅当已核实水流方向与记录先后相反时勾选）</label>
      <button type="button" :disabled="locked || !audit" @click="candidate">生成候选参考线</button>
      <label>参考线坐标对（JSON：[[纬度,经度],…]）<textarea v-model="path" rows="4" placeholder="[[纬度,经度],[纬度,经度]]" :disabled="locked" @input="configChanged" /></label>
      <label>参考线来源与核对说明<input v-model="note" :disabled="locked" @input="configChanged" /></label>
      <div class="fields">
        <label>模拟开始时间（模型 T=0 的绝对时间）<input v-model="origin" placeholder="2025-08-01T10:33:00+08:00" :disabled="locked" @input="configChanged" /></label>
        <label>监测记录时区（IANA，如 Asia/Shanghai）<input v-model="timezone" placeholder="Asia/Shanghai" :disabled="locked" @input="configChanged" /></label>
        <label>对照指标<select v-model="constituent" :disabled="locked" @change="configChanged"><option value="ammonia">氨氮</option><option value="do">溶解氧</option></select></label>
      </div>
      <details class="advanced">
        <summary>高级配准参数（仪器时钟修正、距离与航速排查阈值）</summary>
        <div class="fields">
          <label>仪器时钟修正 秒<input v-model.number="offset" type="number" :disabled="locked" @input="configChanged" /></label>
          <label>离参考线最大距离 m<input v-model.number="distance" type="number" min="0.5" max="500" :disabled="locked" @input="configChanged" /></label>
          <label>位置歧义距离容差 m<input v-model.number="ambiguity" type="number" min="0" max="50" :disabled="locked" @input="configChanged" /></label>
          <label>航速排查阈值 m/s<input v-model.number="maxSpeed" type="number" min="0.1" max="50" :disabled="locked" @input="configChanged" /></label>
        </div>
        <p>时钟修正为“记录时间＋修正秒数”；{{CLOCK_CORRECTION_NOTE}}{{CLOCK_CORRECTION_EXAMPLES}} 建议时间来自首条可解析记录，仍须核实是否对应模拟开始时间。距离与航速阈值是排查设定，不代表仪器已校准。</p>
      </details>
      <label class="check"><input v-model="confirmed" type="checkbox" :disabled="locked" />我已核对参考线按模型上游至下游排列，并核对模拟开始时间</label>
      <p v-if="saveWaiting" class="save-wait" role="status">正在等待回放或其他读取完成，请稍候；已填写的参考线、时间原点和说明均保留。</p>
      <p v-if="pollutionMissing" class="prereq-hint">完成 03 污染模拟后才能提交配准；已填写内容会保留。</p>
      <button type="button" class="save" :disabled="locked || pollutionMissing || !confirmed || !path || !origin || !note" :title="pollutionMissing ? '需先完成 03 污染模拟' : ''" @click="run">{{ saving ? (saveWaiting ? '等待读取完成…' : '正在保存…') : '保存配置并逐点对照' }}</button>
    </details>
    <p v-if="error" role="alert" class="warning">{{error}}</p>
    <div v-if="result" class="comparison">
      <p>可对照 {{result.summary.matched}} / {{result.summary.records}} 条；排除 {{result.summary.excluded}} 条。配准配置随河流项目保存。</p>
      <p v-if="result.summary.comparison">情景对照平均误差（RMSE）{{numberText(result.summary.comparison.rmse_mgL,4)}} mg/L；平均偏差 {{numberText(result.summary.comparison.bias_mgL,4)}} mg/L。</p>
      <p v-else>没有满足当前时空范围与质量规则的配对观测，不计算误差。</p>
      <p class="warning">{{result.summary.notice}}</p>
      <section v-if="revision && confirmed && result.summary.matched>=3" class="joint">
        <h3>比较不同排放位置</h3>
        <p>沿用当前排放量、时段和水动力，另算零负荷与 1–3 个备选位置。每次只设一个源。请填写已核对的上游起算位置，不使用企业直线距离。</p>
        <div class="fields">
          <label>备选位置（沿河位置，m，逗号分隔）
            <input v-model="alternatives" :disabled="locked" placeholder="例如 150，380" />
          </label>
          <label>可接受的平均误差上限（RMSE，mg/L）
            <input v-model.number="tolerance" :disabled="locked" type="number" min="0" step="any" placeholder="按测量与模型误差预先设定" />
          </label>
        </div>
        <p v-if="alternatives && !validComparison">请输入 1–3 个非负位置（m）和大于零的误差容限。</p>
        <button type="button" :disabled="locked || !validComparison" @click="compare">{{comparing?(comparisonWaiting?'等待读取完成…':'正在计算各情景…'):'运行同批观测对照'}}</button>
        <p v-if="comparisonWaiting" class="wait-note" role="status">正在等待回放或其他读取完成，请稍候；已填写的候选位置与容限均保留，不会自动重试。</p>
        <p v-if="comparisonError" role="alert">{{comparisonError}}</p>
        <ScenarioResults v-if="comparison" :data="comparison" />
        <p v-if="comparison && scenarioSelector" class="review-note">带入只准备来源卡与可编辑问题，不会自动发送；请在对话页核对后手动发送。</p>
        <AskContext v-if="comparison && scenarioSelector" :selector="scenarioSelector" :disabled="locked || comparing" label="带入 AI 复核" />
      </section>
      <p v-else>联合对照需要当前污染模拟、已确认的配准和至少三条有效观测。</p>
      <div class="table-scroll"><table><thead><tr><th>记录</th><th>状态</th><th>相对模拟开始时间（h）</th><th>沿参考线位置（m）</th><th>观测 mg/L</th><th>模拟 mg/L</th></tr></thead>
        <tbody><tr v-for="row in result.rows.slice(0,20)" :key="row.record_id"><td>{{row.record_id}}</td><td>{{labels[row.status] || row.status}}</td><td>{{numberText(row.time_h,4)}}</td><td>{{numberText(row.chainage_m,1)}}</td><td>{{numberText(row.measured_mgL,3)}}</td><td>{{numberText(row.simulated_mgL,3)}}</td></tr></tbody>
      </table></div>
      <p>显示前20条；统计覆盖全部记录。超出时空范围、离线过远、位置歧义、航速异常、重复或缺测记录不进入误差统计。</p>
    </div>
  </section>
</template>

<style scoped>
.joint { margin:16px 0; padding:16px; border:1px solid var(--c-border); border-radius:10px; background:var(--c-surface); }
.joint button:not(:disabled) { color:var(--c-accent); border-color:currentColor; }
.alignment { margin-top:20px; scroll-margin-top:84px; padding:18px; background:var(--c-surface-2); border:1px solid var(--c-border); border-radius:9px; color:var(--c-sub); font-size: var(--font-label); line-height:1.8; }
h3 { margin:0 0 10px; color:var(--c-ink); font-size: var(--font-body); }
p { margin:8px 0; }
.fields { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px 12px; }
label { display:flex; flex-direction:column; gap:4px; margin:8px 0; }
input,textarea,select { width:100%; box-sizing:border-box; padding:8px; border:1px solid var(--c-border); border-radius:6px; color:var(--c-ink); background:var(--c-surface); font:inherit; }
.check { flex-direction:row; align-items:flex-start; gap:8px; }.check input { width:auto; margin-top:5px; }
button { padding:8px 12px; color:var(--c-ink); border:1px solid var(--c-border); border-radius:6px; background:var(--c-surface); cursor:pointer; }
button:disabled { opacity:.5; cursor:default; }
.warning { color:#dfb85a; }.audit { margin:10px 0; }.audit span { display:inline-block; margin-right:15px; }
.save-wait { color:var(--c-ink); border-left:3px solid var(--c-accent); padding:4px 10px; margin:8px 0; }
.review-note { color:var(--c-sub); font-size:var(--font-label); margin:10px 0 0; }
h4 { margin:6px 0; color:var(--c-ink); font-size:var(--font-label); }
.prereq { margin:10px 0; padding:10px 12px; border:1px solid #8f7a45; border-left:4px solid #dfb85a; border-radius:6px; background:#241f14; color:#f2e6c4; }
.prereq strong { color:#fff3cf; }.prereq p { margin:4px 0 8px; color:#f2e6c4; }
.prereq-hint { color:#dfb85a; margin:6px 0; }
.prereq a { display:inline-block; color:#fff3cf; border:1px solid #dfb85a; border-radius:6px; padding:4px 10px; text-decoration:none; }
.suggest { margin:8px 0 12px; padding:10px 12px; border:1px solid var(--c-border); border-radius:8px; background:var(--c-surface); }
.suggest-list { list-style:none; margin:0; padding:0; display:grid; gap:8px; }
.suggest-list li { display:flex; flex-wrap:wrap; gap:8px; align-items:center; justify-content:space-between; }
.suggest-info { display:flex; flex-direction:column; flex:1 1 260px; }.suggest-info span { color:var(--c-sub); }
.hint { color:var(--c-sub); }.preview { border-left:3px solid var(--c-accent); padding:6px 10px; margin:8px 0 0; background:var(--c-surface-2); display:flex; flex-direction:column; gap:4px; }
.preview-actions { display:flex; flex-wrap:wrap; gap:8px; }
.advanced { margin:8px 0; }.advanced summary { margin-top:8px; }
button.save:disabled { cursor:not-allowed; }
.wait-note { color:var(--c-ink); border-left:3px solid var(--c-accent); padding:4px 10px; margin:8px 0; }
summary { cursor:pointer; color:var(--c-ink); margin-top:12px; }.table-scroll { overflow:auto; }table { width:100%; min-width:650px; border-collapse:collapse; }th,td { text-align:left; padding:7px; border-bottom:1px solid var(--c-border); }
@media(max-width:650px) { .fields { grid-template-columns:1fr; } }
</style>
