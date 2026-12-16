<script setup>
import {ref,computed,onMounted,onBeforeUnmount,watch} from 'vue'
import {useSessionStore} from '../../stores/session'
import {useSimpleWorkflow} from '../../composables/useSimpleWorkflow'
import {api} from '../../api/client'
import TraceMap from '../TraceMap.vue'
import EChart from '../EChart.vue'
import SimpleDataTable from './SimpleDataTable.vue'
import SourceCandidates from '../SourceCandidates.vue'
import JobGuide from '../JobGuide.vue'
const store=useSessionStore(),summary=useSimpleWorkflow(store),error=ref(''),series=ref(null)
let version=0,controller,retries=0
const gpsCount=ref(null)
const indicator=ref(''),tableOpen=ref(false),trendSection=ref(null)
const warningIds=computed(()=>{
  const r=store.blackSpots?.result;const list=r?.['预警采样点']||r?.['预警记录']||r?.['black_spots']||null
  if(Array.isArray(list))return list.map(x=>(x&&typeof x==='object')?(x.id??x.record_id??x['记录编号']):x).filter(x=>x!==undefined&&x!==null)
  // 检测结果尚未含预警列表时，退回地图数据返回的预警列表（与地图点选/候选面板同源）。
  return warningSamples.value.map(x=>x?.id).filter(x=>x!==undefined&&x!==null)
})
function showWarnings(){const first=warningIds.value.find(id=>warningSamples.value.some(s=>s.id===id))??warningSamples.value[0]?.id??warningIds.value[0];if(first!==undefined&&first!==null)onSelectSample({id:first,warning:true});document.getElementById('simple-warning-anchor')?.scrollIntoView?.({block:'start'})}
function stepWarning(delta){if(!warningIds.value.length){showWarnings();return}const idx=warningIds.value.indexOf(currentWarningId.value);const next=warningIds.value[(idx+delta+warningIds.value.length)%warningIds.value.length];onSelectSample({id:next,warning:true})}
function toggleTable(){tableOpen.value=!tableOpen.value;if(tableOpen.value){retries=0;load()}}
function focusTrend(){if(!trendSection.value){document.querySelector('.simple-results details.fold-panel:nth-of-type(2) summary')?.scrollIntoView?.({block:'start'});return}trendSection.value.scrollIntoView({block:'start'});trendSection.value.focus?.({preventScroll:true})}
const selectedWarningId=ref(null),warningSamples=ref([]),nonWarningNotice=ref('')
const currentWarningId=computed(()=>selectedWarningId.value??null)
const scope=()=>JSON.stringify([store.workspaceRevision,store.projectState.current?.id,store.status.analysis_revision,store.status.results_revision])
async function load(){const token=++version,key=scope();controller?.abort();controller=new AbortController();series.value=null
 if(!store.status.has_data)return
 try{const data=await api.timeSeries(controller.signal);if(token===version&&key===scope()){series.value=data;error.value=''}}
 catch(e){if(token!==version||e.name==='AbortError')return
  // 读锁被同页其他请求（地图/候选）短暂占用时允许有界重试；仍失败才显示提示。
  // 只对明确的临时忙错误（409 + 会话忙文案）重试；过期/版本冲突等真实错误原样提示。
  const detail=String(e?.payload?.detail||e?.message||'')
  const busy=e?.status===409&&(e?.payload?.detail==='当前会话正在处理任务，请完成后再重试'||detail.includes('当前会话正在处理任务'))
  if(busy&&retries<3){  // 被新的 scope 变化取消时的 409 也已过期，不再重试/提示
   if(token!==version||key!==scope())return
   retries++;setTimeout(()=>{if(token===version)load()},400*(retries+1));return}
  if(token===version&&key===scope())error.value=e.message}}
onMounted(()=>{load();if(store.status.has_detection&&!store.blackSpots)store.refreshResults()})
// 只在这些值真正变化时重置选择并重新加载（用 watch 数组，避免读取无关响应式字段触发误重置）。
watch([()=>store.workspaceRevision,()=>store.projectState.current?.id??null,()=>store.status.analysis_revision??0,()=>store.status.results_revision??0],()=>{selectedWarningId.value=null;warningSamples.value=[];nonWarningNotice.value='';retries=0;load()})

onBeforeUnmount(()=>{version++;controller?.abort()})
async function detect(){error.value='';try{await store.runBlackSpots()}catch(e){error.value=e.message}}
function onWarnings(list){warningSamples.value=Array.isArray(list)?list:[]}
function isWarningId(id){const list=warningSamples.value.map(s=>s?.id).concat(warningIds.value);return list.includes(id)}
function onCandidatePick(id){if(id===null||id===undefined){onSelectSample(null);return}onSelectSample({id,warning:isWarningId(id)})}
function onMapSelect(id){if(id===null||id===undefined){onSelectSample(null);return}onSelectSample({id,warning:isWarningId(id)})}
function onSelectSample(sample){
  if(!sample){nonWarningNotice.value='';return}
  if(!sample.warning){
    selectedWarningId.value=null
    nonWarningNotice.value='该采样点不是当前筛查预警记录；请选择预警点，不会用任意采样点或热点数量代替预警。'
    return
  }
  selectedWarningId.value=sample.id;nonWarningNotice.value=''
}
const option=computed(()=>{const p=series.value?.panels?.find(p=>p.key===indicator.value)||series.value?.panels?.[0];return {tooltip:{trigger:'axis'},grid:{left:55,right:24,top:40,bottom:70},xAxis:{type:'category',data:series.value?.time||[]},yAxis:{type:'value',name:p?.label||'指标'},dataZoom:[{type:'inside'},{type:'slider',bottom:8}],series:p?[{type:'line',showSymbol:false,connectNulls:false,data:p.values||[],lineStyle:{color:'#83d3cf',width:2}}]:[]}})
</script>
<template><div class="simple-results"><header class="results-head"><h2>读懂本次检测</h2><p class="result-rule">预警采样点和聚类属于规则派生线索，不是已确认污染源。</p></header>
<div class="results-main" v-if="summary.hasDetection">
<button class="simple-primary view-warnings" type="button" @click="showWarnings">{{summary.warningPoints?'查看预警记录':'查看预警说明'}} →</button>
<button type="button" class="secondary" @click="focusTrend">查看指标趋势</button>
</div>
<div class="simple-stats"><article><span>监测记录</span><strong>{{summary.records}}</strong></article><article class="stat-warn"><span>预警采样点</span><strong>{{summary.warningPoints??'待检测'}}</strong></article><article><span>聚类线索</span><strong>{{summary.clusters??'待获取'}}</strong></article></div>
<p v-if="summary.warningPoints===0">本次筛查未发现符合当前规则的预警点；不代表已排除全部污染风险。</p>
<details class="results-actions"><summary>{{summary.hasDetection?'重新检测 / 首次检测':'运行基础筛查'}}</summary>
<button class="simple-primary" :disabled="!summary.hasData||store.loading||store.chatRunning" @click="detect">{{store.loading?'检测中…':summary.hasDetection?'重新检测':'运行基础筛查'}}</button>
<p v-if="!summary.hasData">请先导入监测数据。</p><p v-else-if="summary.detection==='stale'">已有检测依据已过期，请重新检测。</p><p v-else-if="!summary.hasDetection">已读取数据，下一步运行基础筛查。</p>
</details>
<p class="results-meta">{{store.status.time_range?.join(' 至 ')}}</p><p v-if="store.sampleLastDetection?.requested && !store.sampleLastDetection.ok" role="alert">样例已载入，检测未完成：{{store.sampleLastDetection.error}}</p><p v-if="error" role="alert">{{error}}</p>
<template v-if="summary.hasData"><div v-if="series?.panels?.length" id="simple-trend" ref="trendSection" tabindex="-1" class="simple-trend"><div class="trend-head"><h3>指标趋势</h3><label>指标<select v-model="indicator"><option v-for="p in series.panels" :key="p.key" :value="p.key">{{p.label}}</option></select></label></div><EChart :option="option" :height="260" /><p class="trend-note">趋势用于核对变化；预警以规则筛查记录为准，不用曲线峰值代替预警。</p></div>
<details class="fold-panel" :open="tableOpen"><summary @click.prevent="toggleTable">监测数据表格（前 {{store.preview.rows.length}} / {{store.preview.total}} 条）</summary><SimpleDataTable v-if="tableOpen" /></details>
<details class="fold-panel" open><summary>采样记录地图与预警点详情</summary><h3 id="simple-warning-anchor">采样记录地图</h3><p>每个点属于设备在不同时间采集的一条采样记录；点选预警点可核对采样时间与原值，预警点属于规则线索。</p><div class="warning-nav" v-if="store.blackSpots?.result"><button type="button" class="mini-nav" @click="stepWarning(-1)">上一条预警</button><button type="button" class="mini-nav" @click="stepWarning(1)">下一条预警</button><span v-if="selectedWarningId!==null">当前记录 #{{selectedWarningId}}（第 {{ Math.max(0, warningIds.indexOf(selectedWarningId)) + 1 }} / {{warningIds.length}} 条预警）</span></div><TraceMap :simulation="null" :frame-index="0" :focus-sample-id="selectedWarningId" @select="onMapSelect" @availability="warningSamples=$event" @warnings="onWarnings" /><p v-if="nonWarningNotice" role="status">{{nonWarningNotice}}</p></details>
<SourceCandidates :selected-id="selectedWarningId" :warnings="warningSamples" :notice="nonWarningNotice" @update:selectedId="onCandidatePick" /><div class="simple-jumps"><RouterLink to="/charts">在专业版查看完整图表</RouterLink><RouterLink to="/river#river-alignment">进入专业版河道模型</RouterLink><JobGuide /></div>
</template></div></template>
<style scoped>
.simple-results h2{font-size:var(--font-body);line-height:1.4;margin:0 0 2px}
.result-rule{margin:0 0 8px;line-height:1.6}
.simple-results .simple-stats{gap:10px;margin:6px 0 10px}
.simple-results .simple-stats article{padding:10px 14px}
.simple-results .simple-stats strong{line-height:1.25;margin-top:2px}
.simple-results .fold-panel>summary{min-height:0;padding:2px 0}
.simple-stats article.stat-warn{background:#23404c;box-shadow:inset 0 -3px 0 var(--c-accent)}
.results-main{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:10px 0 12px}
.simple-card .results-main .simple-primary{margin:0;min-height:48px;padding:10px 20px;font-size:var(--font-key)}
.simple-card .results-main .secondary{min-height:48px;margin:0}
.results-actions{margin:8px 0}
.results-actions summary{cursor:pointer;color:var(--c-sub);min-height:34px;line-height:1.8}
.results-meta{font-size:var(--font-label)}
.simple-trend{margin:14px 0;padding:12px 14px;border:1px solid #315365;border-radius:10px;background:#102230}
.simple-trend:focus-visible{outline:2px solid #a6e4dd}
.trend-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px}
.trend-head h3{margin:0}
.trend-note{font-size:var(--font-label)}
.fold-panel{margin:12px 0;border-top:1px solid #2b4858;padding-top:10px}
.fold-panel>summary{cursor:pointer;font-weight:600;color:var(--c-ink);min-height:36px;line-height:1.8}
.warning-nav{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:8px 0}
.simple-card .warning-nav .mini-nav{margin:0;min-height:40px;padding:6px 14px}
.simple-jumps{display:flex;flex-wrap:wrap;gap:6px 16px;margin-top:12px}
@media(max-width:600px){
 .simple-results .simple-stats{gap:7px;margin:6px 0 10px}
 .simple-card .results-main{display:grid;grid-template-columns:1fr}
 .simple-card .results-main .simple-primary{width:100%}
}
</style>