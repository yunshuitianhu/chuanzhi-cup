<script setup>
/**
 * 河道模型页 —— 对应 app.py 的 tab3。
 *
 * ⚠️ 本页顶部固定展示模型的已知局限。这不是可选的装饰：
 * 非恒定（潮汐）工况存在已确认的数值缺陷（连续性方程遗漏水面宽，
 * 质量不守恒，实测残差达蓄水率 103%），恒定流工况则已验证成立。
 * 演示与文档中不得把"潮汐模拟"作为宣传点。
 * 参数默认取 `tidal_amplitude_m = 0`（恒定流），要跑潮汐需用户显式开启。
 */
import { inject, computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { api } from '../api/client'
import { useSessionStore } from '../stores/session'
import { toastErr, toastOk } from '../composables/useToast'
import Panel from '../components/Panel.vue'
import EChart from '../components/EChart.vue'
import { chartLabelSize } from '../utils/textSize'
import PollutionPlayback from '../components/PollutionPlayback.vue'
import NumericalResolution from '../components/NumericalResolution.vue'
import CruiseAlignment from '../components/CruiseAlignment.vue'
import InverseExperiment from '../components/InverseExperiment.vue'
import ContextSourceFocus from '../components/ContextSourceFocus.vue'
import { GEOMETRY_KEYS, POLLUTION_KEYS, restoreRiverWorkspace } from '../utils/projectRestore'
import { riverStepForHash } from '../utils/riverHash'

// EChart 提供响应式字号（chartTextSize）：标准 16、大字 18；统一切换后图内刻度/图例/提示同步变化。
const chartTextSize = inject('chartTextSize', null)
const chartFont = computed(() => chartLabelSize(chartTextSize?.value))
const store = useSessionStore()
const route = useRoute()
const modelSteps = [
  { id: 'river-parameters', state: 'init', title: '参数来源', description: '核对建议和现场依据' },
  { id: 'river-hydrodynamics', state: 'hydro', title: '配置与水动力', description: '初始化断面，计算流场' },
  { id: 'river-pollution', state: 'pollution', title: '污染情景', description: '设定排放，查看扩散过程' },
]
const activeStep = computed(() => riverStepForHash(route.hash, modelSteps))
const recommendedStart = computed(() => store.status.has_data ? 'init' : 'hydro')
const stepDetail = ref(null)
const stepMenu = ref(null)
watch(activeStep, () => (stepDetail.value || stepMenu.value)?.focus({ preventScroll: true }), { flush: 'post' })

const params = ref(null)
const initResult = ref(null)
const hydroResult = ref(null)
const pollutionResult = ref(null)
const busy = ref('')
const alignmentRevision = ref(0)
const playbackRevision = computed(()=>({pollution:pollutionResult.value,alignment:alignmentRevision.value}))
const changedNotice = ref('')
const paramsNotice = ref('')
const runNotice = ref('')
const failedStep = ref('')
const STEP_LABEL = {blocked:'未开始', ready:'可计算', running:'计算中', done:'已完成', failed:'失败'}
const stepState = computed(()=>({
  init: busy.value==='init' ? 'running' : failedStep.value==='init' ? 'failed' : initResult.value ? 'done' : 'ready',
  hydro: busy.value==='hydro' ? 'running' : failedStep.value==='hydro' ? 'failed' : hydroResult.value ? 'done' : initResult.value ? 'ready' : 'blocked',
  pollution: busy.value==='pollution' ? 'running' : failedStep.value==='pollution' ? 'failed' : pollutionResult.value ? 'done' : hydroResult.value ? 'ready' : 'blocked',
}))
const parameterStepLabel = computed(() => store.status.has_data ? STEP_LABEL[stepState.value.init] : '需载入走航数据')

const defaultForm = {
  n_cross_sections: 50,
  mannings_n: 0.03,
  river_name: '自定义河段', length_m: 1000, width_avg_m: 30, depth_avg_m: 2,
  longitudinal_slope: .0001, bed_elevation_avg_m: 0, high_water_mean_m: 2,
  ammonia_nh3_mgL: 3, dissolved_oxygen_mgL: 2,
  bod_cbod_mgL: 20, water_temp_C: 25, k_nitrification: .15, k_cbod_decay: .25,
  k_sediment_oxygen_demand: 1, do_saturation_mgL: 8.25,
  upstream_flow_m3s: 6,
  tidal_amplitude_m: 0,     // 默认恒定流；潮汐工况有已知缺陷
  duration_h: 6,
  load_kg: 50,
  source_start_h: 0,
  duration_min: 30,
  chainage_m: 500,
  pollutant_type: 'ammonia',
  wq_refinement: 4,
}
const form = ref({ ...defaultForm })

async function focusHashTarget() {
  if (route.hash !== '#river-alignment') return
  await nextTick()
  if (disposed) return
  const target = document.getElementById('river-alignment')
  if (target && typeof target.scrollIntoView === 'function') target.scrollIntoView({ block: 'start' })
}

let hydrating = false
let disposed = false
let requestVersion = 0
let paramsRequest = 0
let hydrateRequest = 0
let lastHydratedKey = ''
let hydratePendingKey = ''
const geometryKeys = [...GEOMETRY_KEYS, 'n_cross_sections']
const hydroKeys = [...geometryKeys, 'upstream_flow_m3s','high_water_mean_m','duration_h','tidal_amplitude_m']
const pollutionKeys = [...hydroKeys, ...POLLUTION_KEYS, 'wq_refinement']
function currentWorkspaceKey() {
  return JSON.stringify([store.workspaceRevision, store.projectState.current?.id ?? null])
}
function captureRequest(keys) {
  const ticket = ++requestVersion, revision = store.status.analysis_revision, workspace = store.workspaceRevision
  const project = store.projectState.current?.id ?? null
  const snapshot = JSON.stringify(keys.map(k => form.value[k]))
  const current = () => !disposed && ticket === requestVersion && revision === store.status.analysis_revision
    && workspace === store.workspaceRevision && project === (store.projectState.current?.id ?? null)
    && !store.switchingProject
  return { current, matches: () => current() && snapshot === JSON.stringify(keys.map(k => form.value[k])) }
}
/** 模型动作会让后端撤销旧报告并推进 results_revision；成功后就地同步工作台。 */
async function refreshModelStatus() {
  try {
    await store.refreshStatus()
  } catch (e) {
    toastErr(`模型结果已完成，但工作台状态同步失败：${e.message}。请刷新页面核对报告与版本。`)
  }
}
async function hydrateWorkspace({ fetch = false } = {}) {
  const ticket = ++hydrateRequest
  ++requestVersion
  ++paramsRequest
  let workspace = store.workspaceRevision
  let project = store.projectState.current?.id ?? null
  hydrating = true
  params.value = null
  paramsNotice.value = ''
  initResult.value = null
  hydroResult.value = null
  pollutionResult.value = null
  busy.value = ''
  failedStep.value = ''
  changedNotice.value = ''
  runNotice.value = ''
  alignmentRevision.value = 0
  const stillCurrent = () => !disposed && ticket === hydrateRequest
    && workspace === store.workspaceRevision && project === (store.projectState.current?.id ?? null)
    && !store.switchingProject
  try {
    let saved = store.projectState
    if (fetch) {
      const fetched = await api.projects()
      if (disposed || ticket !== hydrateRequest || workspace !== store.workspaceRevision || store.switchingProject) return
      saved = fetched
      project = saved.current?.id ?? null
      store.projectState = saved
    }
    if (!stillCurrent()) return
    const draft = store.riverForm ?? saved.river_ui?.form ?? null
    const restored = restoreRiverWorkspace(saved, draft, defaultForm)
    Object.assign(form.value, restored.form)
    await nextTick()
    if (!stillCurrent()) return
    initResult.value = restored.init
    hydroResult.value = restored.hydro
    pollutionResult.value = restored.pollution
    store.riverForm = { ...form.value }
    lastHydratedKey = JSON.stringify([workspace, project])
    // 已配置项目优先恢复用户参数，避免自动建议覆盖另一条河流的设置。
    if (!saved.model?.initialized && !Object.keys(saved.river_ui?.form || {}).length && store.status.has_data) {
      await detectParams()
      if (!stillCurrent()) return
      store.riverForm = { ...form.value }
    }
  } catch (e) {
    if (!disposed && ticket === hydrateRequest) toastErr(`项目参数恢复失败：${e.message}`)
  } finally {
    if (ticket === hydrateRequest) {
      hydrating = false
      const pending = hydratePendingKey
      hydratePendingKey = ''
      if (pending && pending === currentWorkspaceKey() && pending !== lastHydratedKey
          && !store.switchingProject && !disposed) {
        hydrateWorkspace()
      }
    }
  }
}
function maybeHydrate() {
  if (disposed || store.switchingProject) return
  const key = currentWorkspaceKey()
  if (key === lastHydratedKey) return
  if (hydrating) { hydratePendingKey = key; return }
  hydrateWorkspace()
}
onMounted(() => { focusHashTarget() })
watch(() => route.hash, () => focusHashTarget(), { flush: 'post' })
onBeforeUnmount(() => { disposed = true })
onMounted(() => { hydrateWorkspace({ fetch: true }) })
watch(() => [store.workspaceRevision, store.projectState.current?.id ?? null, store.switchingProject], maybeHydrate)
watch(form, () => {
  if (hydrating || store.switchingProject) return
  store.riverForm = { ...form.value }
}, { deep:true })
watch(() => store.status.analysis_revision, () => {
  if (hydrating || store.switchingProject || currentWorkspaceKey() !== lastHydratedKey) return
  ++requestVersion
  params.value = null
  paramsNotice.value = ''
  initResult.value = null
  hydroResult.value = null
  pollutionResult.value = null
  busy.value = ''
  failedStep.value = ''
  changedNotice.value = ''
  runNotice.value = ''
  alignmentRevision.value = 0
  store.riverForm = null
  detectParams()
})
watch(() => ['river_name','length_m','width_avg_m','depth_avg_m','longitudinal_slope',
  'bed_elevation_avg_m','mannings_n','n_cross_sections','ammonia_nh3_mgL','dissolved_oxygen_mgL',
  'bod_cbod_mgL','water_temp_C','k_nitrification','k_cbod_decay','k_sediment_oxygen_demand','do_saturation_mgL']
  .map(k => form.value[k]), () => {
    if (hydrating) return
    initResult.value = hydroResult.value = pollutionResult.value = null
    changedNotice.value = '河段几何、初始水质或糙率已变化，请重新初始化模型。'
    failedStep.value = ''; runNotice.value = ''
})
watch(() => [form.value.upstream_flow_m3s, form.value.high_water_mean_m, form.value.duration_h], () => {
  if (hydrating) return
  hydroResult.value = pollutionResult.value = null
  changedNotice.value = '上游流量、下游水位或模拟时长已变化，请重新运行水动力。'
  failedStep.value = ''; runNotice.value = ''
})
watch(() => [form.value.wq_refinement, form.value.chainage_m, form.value.pollutant_type,
  form.value.load_kg, form.value.source_start_h, form.value.duration_min], () => {
  if (!hydrating) { pollutionResult.value = null; changedNotice.value = '排放或网格参数已变化，请重新模拟污染事件。'; failedStep.value=''; runNotice.value='' }
})

async function detectParams() {
  if (!store.status.has_data) return
  const ticket = ++paramsRequest
  const formSnapshot = JSON.stringify(form.value)
  const revision = store.status.analysis_revision
  const workspace = store.workspaceRevision
  const project = store.projectState.current?.id ?? null
  const current = () => !disposed && ticket === paramsRequest
    && revision === store.status.analysis_revision
    && workspace === store.workspaceRevision
    && project === (store.projectState.current?.id ?? null)
    && !store.switchingProject
  busy.value = 'params'
  try {
    const result = await api.riverParams()
    if (!current()) return
    params.value = result
    paramsNotice.value = ''
    if (JSON.stringify(form.value) !== formSnapshot) {
      toastOk('参数建议已返回，已保留你正在编辑的手工参数')
      return
    }
    for (const key of ['river_name', 'length_m', 'width_avg_m', 'depth_avg_m', 'longitudinal_slope',
      'bed_elevation_avg_m', 'high_water_mean_m', 'ammonia_nh3_mgL', 'dissolved_oxygen_mgL', 'mannings_n']) {
      if (params.value[key] != null) form.value[key] = params.value[key]
    }
    form.value.upstream_flow_m3s = params.value.avg_discharge_m3s ?? 6
    form.value.chainage_m = form.value.length_m / 2
    toastOk(`识别到河道：${params.value.river_name}`)
  } catch (e) {
    if (current()) paramsNotice.value = `自动参数建议未完成：${e.message}。请进入 02 手工填写河段参数，再运行模拟。`
  } finally {
    // 旧请求不能清掉新请求的 busy；项目切换时仍要让本页退出“检测中”。
    if (ticket === paramsRequest && busy.value === 'params') busy.value = ''
  }
}

async function runInit() {
  const request = captureRequest([...geometryKeys, 'upstream_flow_m3s'])
  initResult.value = hydroResult.value = pollutionResult.value = null
  failedStep.value = ''; runNotice.value = ''
  busy.value = 'init'
  try {
    const result = await api.riverInit({
      n_cross_sections: form.value.n_cross_sections,
      auto_detect: false,
      parameters: Object.fromEntries(['river_name', 'length_m', 'width_avg_m', 'depth_avg_m',
        'longitudinal_slope', 'bed_elevation_avg_m', 'high_water_mean_m', 'ammonia_nh3_mgL',
        'dissolved_oxygen_mgL', 'mannings_n', 'bod_cbod_mgL','water_temp_C','k_nitrification',
        'k_cbod_decay','k_sediment_oxygen_demand','do_saturation_mgL'].map(k => [k, form.value[k]]).concat([
        ['avg_discharge_m3s', form.value.upstream_flow_m3s]])),
    })
    if (!request.current()) return
    if (!request.matches()) { toastOk('参数已变化，请重新初始化；旧参数结果未采用'); return }
    initResult.value = result
    changedNotice.value = ''; failedStep.value = ''; runNotice.value = ''
    toastOk('模型初始化完成')
  } catch (e) {
    if (request.matches()) { failedStep.value='init'; runNotice.value=`初始化失败：${e.message}。请检查河段范围、断面数和参数来源后重试。` }
  } finally {
    // 失败或参数变化时后端也可能已撤销旧结果；只要仍在同一工作区就同步真实状态。
    if (request.current()) {
      await refreshModelStatus()
      if (request.current()) busy.value = ''
    }
  }
}

async function runHydro() {
  const request = captureRequest(hydroKeys)
  hydroResult.value = pollutionResult.value = null
  failedStep.value = ''; runNotice.value = ''
  busy.value = 'hydro'
  try {
    const result = await api.riverHydro({
      upstream_flow_m3s: form.value.upstream_flow_m3s,
      downstream_stage_m: form.value.high_water_mean_m,
      tidal_amplitude_m: form.value.tidal_amplitude_m,
      duration_h: form.value.duration_h,
    })
    if (!request.current()) return
    if (!request.matches()) { toastOk('参数已变化，请重新运行水动力；旧参数结果未采用'); return }
    hydroResult.value = result
    changedNotice.value = ''; failedStep.value = ''; runNotice.value = ''
    toastOk('水动力模拟完成')
  } catch (e) {
    if (request.matches()) { failedStep.value='hydro'; runNotice.value=`水动力模拟失败：${e.message}。请核对流量、水位、时长和断面设置后重试。` }
  } finally {
    if (request.current()) {
      await refreshModelStatus()
      if (request.current()) busy.value = ''
    }
  }
}

async function runPollution() {
  const request = captureRequest(pollutionKeys)
  pollutionResult.value = null
  failedStep.value = ''; runNotice.value = ''
  busy.value = 'pollution'
  try {
    const result = await api.riverPollution({
      chainage_m: form.value.chainage_m,
      pollutant_type: form.value.pollutant_type,
      load_kg: form.value.load_kg,
      source_start_h: form.value.source_start_h,
      duration_min: form.value.duration_min,
      simulation_hours: form.value.duration_h,
      wq_refinement: form.value.wq_refinement,
    })
    if (!request.current()) return
    if (!request.matches()) { toastOk('参数已变化，请重新模拟污染事件；旧参数结果未采用'); return }
    pollutionResult.value = result
    changedNotice.value = ''; failedStep.value = ''; runNotice.value = ''
    toastOk('污染事件模拟完成')
  } catch (e) {
    if (request.matches()) { failedStep.value='pollution'; runNotice.value=`污染模拟失败：${e.message}。请核对排放量、桩号、时段和网格细分后重试。` }
  } finally {
    if (request.current()) {
      await refreshModelStatus()
      if (request.current()) busy.value = ''
    }
  }
}

const CONF_LABEL = {
  known_river_database: ['🟢 已知河道库', 'good'],
  gps: ['🟢 GPS 轨迹', 'good'],
  gps_track_unregistered: ['航程建议·待参考线核实', 'low'],
  gps_repeated_coverage: ['往返去重·覆盖范围估算', 'low'],
  osm: ['🟡 OSM', 'mid'],
  regional_defaults: ['🟡 区域默认值', 'mid'],
  type_default: ['河道类型默认值', 'mid'],
  estimated_from_width: ['🟡 经验公式', 'mid'],
  estimated: ['🟠 经验估算', 'low'],
  amap_address: ['🟠 高德地址', 'low'],
  amap_reverse_geocode: ['🟡 高德逆地理', 'mid'],
  default: ['🔴 默认值', 'bad'],
  unknown: ['🔴 未知', 'bad'],
  user_scenario: ['🟠 用户情景输入', 'low'],
  manning_geometry_estimate: ['🟠 几何与曼宁公式估计', 'low'],
}

const paramRows = computed(() => {
  if (!params.value) return []
  const p = params.value
  return [
    ['河道名称', p.river_name, 'river_name'],
    ['位置', p.location, 'location'],
    [p.param_sources.length_m === 'gps_repeated_coverage' ? '走航覆盖长度' : '河段长度', `${p.length_m} m`, 'length_m'],
    ['平均宽度', `${p.width_avg_m} m`, 'width_avg_m'],
    ['平均水深', `${p.depth_avg_m} m`, 'depth_avg_m'],
    ['曼宁糙率', p.mannings_n, 'mannings_n'],
    ['纵向坡降', p.longitudinal_slope, 'longitudinal_slope'],
    ['平均流量', `${p.avg_discharge_m3s} m³/s`, 'avg_discharge_m3s'],
    ['潮差', `${p.tidal_range_m} m`, 'tidal_range_m'],
  ]
})

/** 污染事件的两个口径画成条形对比 —— 它们基准不同，并排展示才不会被误读。 */
const pollutionCompare = computed(() => {
  const d = pollutionResult.value
  if (!d) return null
  const std = d['相对标准限值'] || {}
  const base = d['相对监测基线'] || {}
  return {
    grid: { left: 6, right: 80, top: 20, bottom: 28, containLabel: true },
    tooltip: {
      backgroundColor: 'rgba(20,30,40,.95)', borderColor: '#2a3947',
      textStyle: { color: '#e8eef5', fontSize: chartFont.value },
    },
    xAxis: {
      type: 'value', splitNumber:3, axisLabel: { color: '#94a7b8' },
      splitLine: { lineStyle: { color: '#1e2a36' } },
    },
    yAxis: {
      type: 'category',
      data: [`相对标准限值 (${std['基准_mgL']} mg/L)`, `相对监测基线 (${base['基准_mgL']} mg/L)`],
      axisLabel: { color: '#94a7b8', fontSize: chartFont.value, width:110, overflow:'break', lineHeight:Math.round(chartFont.value*1.15) },
      axisLine: { lineStyle: { color: '#2a3947' } },
    },
    series: [{
      type: 'bar', barWidth: '42%',
      data: [
        { value: std['断面数'] ?? 0, itemStyle: { color: '#ff4d6d' } },
        { value: base['断面数'] ?? 0, itemStyle: { color: '#2ea3f2' } },
      ],
      label: { show: true, position: 'right', color: '#e8eef5', fontSize: chartFont.value,
               formatter: '{c} 个水质节点' },
    }],
  }
})
</script>

<template>
  <Panel title="水动力-水质模型" subtitle="一维简化水动力 + 守恒输移与耦合反应（恒定流情景）">
    <ContextSourceFocus :kinds="['scenario']" />
    <!-- 局限说明：固定展示，不可关闭 -->
    <div class="caveat">
      <div class="cv-title">模型适用范围</div>
      <p>给定河段、水流和排放条件，模拟污染物沿河移动与浓度变化。实际河流应用需要可靠参数；当前支持一维恒定流理想情景。</p>
      <p>项目自带求解器，无需安装商业水动力软件。几何、边界和反应参数仍需现场核实与率定；潮汐、支汊及二维回流暂不支持，不能据此认定污染责任。</p>
    </div>

    <p v-if="changedNotice" class="seq-hint" role="status">{{changedNotice}}</p>

    <nav ref="stepMenu" aria-label="河道模型步骤导航" tabindex="-1">
      <p v-if="!activeStep" class="start-guide">
        <template v-if="store.status.has_data"><strong>已载入走航数据，建议从 01 开始。</strong> 先核对参数建议，再到 02 配置模型。已有可靠参数时可直接进入 02。</template>
        <template v-else><strong>未载入走航数据，直接从 02 开始。</strong> 可用初始模板试算，或手工填写河段参数。需要自动参数建议时，先载入数据再进入 01。</template>
      </p>
      <ol class="model-guide">
        <li v-for="(step, index) in modelSteps" :key="step.id">
          <RouterLink :to="{ name: 'river', hash: `#${step.id}` }"
            :class="{ 'recommended-start': !activeStep && recommendedStart === step.state }"
            :aria-current-value="activeStep?.id === step.id ? 'step' : 'false'">
            <span class="model-step-number" aria-hidden="true">0{{ index + 1 }}</span>
            <span class="model-step-copy">
              <strong>{{ step.title }}</strong>
              <small>{{ step.description }}</small>
              <span v-if="!activeStep && recommendedStart === step.state" class="start-label">从这里开始</span>
              <em class="step-status" :data-state="stepState[step.state]">{{ step.state === 'init' ? parameterStepLabel : STEP_LABEL[stepState[step.state]] }}</em>
            </span>
          </RouterLink>
          <span v-if="index < modelSteps.length - 1" class="model-step-arrow" aria-hidden="true">→</span>
        </li>
      </ol>
    </nav>

    <div v-if="activeStep" :id="activeStep.id" ref="stepDetail" class="river-workspace" role="region" :aria-label="activeStep.title" tabindex="-1">
      <RouterLink class="mini model-back" :to="{ name: 'river' }">← 返回步骤列表</RouterLink>
      <!-- 参数自动检测 -->
      <section v-if="activeStep.state === 'init'" class="block">
        <h3 class="st"><span class="section-number" aria-hidden="true">01</span>河道参数自动检测 <em class="step-status" :data-state="stepState.init">{{parameterStepLabel}}</em></h3>
        <p class="desc">
          GPS 与地名识别提供位置和长度建议；缺失的水力参数以经验关系生成初始情景，需手工核实。
          参数建议不等于实测断面。缺少 GPS 时请直接手工配置；不自动套用任何特定河流的几何或流量。
        </p>
        <p v-if="paramsNotice" class="seq-hint" role="status">{{paramsNotice}}</p>
        <div class="btn-row parameter-actions">
          <RouterLink class="mini primary model-link" :to="{ name: 'river', hash: '#river-hydrodynamics' }">
            下一步：02 配置与水动力 <span aria-hidden="true">→</span>
          </RouterLink>
          <button class="mini" :disabled="!!busy || store.chatRunning || !store.status.has_data" @click="detectParams">
            {{ busy === 'params' ? '检测中…' : '重新检测' }}
          </button>
        </div>

        <div v-if="params" class="parameter-summary">
          <p v-if="params.param_sources.length_m === 'gps_repeated_coverage'" class="param-note">往返重合路段只计一次。进入 02 前请核对建模河段的起止位置与长度。</p>
          <p class="param-note">百分比是参数估计参考，不是统计概率或现场率定；缺失值请手工核对。</p>
          <dl class="params">
            <div v-for="[label, val, key] in paramRows" :key="key" class="prow">
              <dt class="pk">{{ label }}</dt>
              <dd class="pv" :class="{ 'numeric-value': key !== 'river_name' && key !== 'location' }">{{ val }}</dd>
              <dd class="ps" :class="(CONF_LABEL[params.param_sources[key]] || ['',''])[1]">
                {{ (CONF_LABEL[params.param_sources[key]] || [params.param_sources[key] || '—'])[0] }}
                <i v-if="params.param_confidence[key] != null">
                  {{ (params.param_confidence[key] * 100).toFixed(0) }}%
                </i>
              </dd>
            </div>
          </dl>
        </div>
      </section>

      <!-- 模拟参数与运行 -->
      <section v-else-if="activeStep.state === 'hydro'" class="block">
        <h3 class="st"><span class="section-number" aria-hidden="true">02</span>运行模拟 <em class="step-status" :data-state="stepState.hydro">{{STEP_LABEL[stepState.hydro]}}</em></h3>
        <p class="desc">以下参数均可编辑。初始模板仅用于情景分析；水位与河底须使用同一高程基准。修改后重新初始化，才会进入本次计算。</p>
        <fieldset class="form-section">
          <legend>河段几何与离散</legend>
          <div class="grid">
            <label>河段名称<input v-model="form.river_name" /></label>
            <label>河段长度 m<input v-model.number="form.length_m" type="number" min="10" /></label>
            <label>参考水面宽 m<input v-model.number="form.width_avg_m" type="number" min="0.5" /></label>
            <label>参考水深 m<input v-model.number="form.depth_avg_m" type="number" min="0.1" step="0.1" /></label>
            <label>河底坡降<input v-model.number="form.longitudinal_slope" type="number" min="0" step="0.0001" /></label>
            <label>平均河底高程 m<input v-model.number="form.bed_elevation_avg_m" type="number" step="0.1" /></label>
            <label>断面数<input v-model.number="form.n_cross_sections" type="number" min="3" max="100" /></label>
            <label>曼宁糙率<input v-model.number="form.mannings_n" type="number" min="0.00000001" max="0.2" step="0.001" /></label>
          </div>
          <p class="hint field-help">常用范围（应用约束，不是现场率定）：长度 10—100000 m；水面宽 0.5—5000 m；水深 0.1—100 m；断面 3—100；糙率 1e-8—0.2；坡降单位 m/m。</p>
        </fieldset>
        <fieldset class="form-section">
          <legend>水力边界与计算时段</legend>
          <div class="grid">
            <label>下游水位 m<input v-model.number="form.high_water_mean_m" type="number" step="0.1" /></label>
            <label>上游流量 m³/s<input v-model.number="form.upstream_flow_m3s" type="number" step="0.1" /></label>
            <label>模拟时长 h<input v-model.number="form.duration_h" type="number" min="0.5" max="48" step="0.5" /></label>
          </div>
        </fieldset>
        <fieldset class="form-section">
          <legend>初始水质</legend>
          <div class="grid">
            <label>初始氨氮 mg/L<input v-model.number="form.ammonia_nh3_mgL" type="number" min="0" step="0.1" /></label>
            <label>初始 DO mg/L<input v-model.number="form.dissolved_oxygen_mgL" type="number" min="0" step="0.1" /></label>
          </div>
        </fieldset>

        <details class="hint">
          <summary>反应情景参数（未经现场率定，可按河段修改）</summary>
          <p>CBOD 不由 COD 直接换算；饱和氧需结合温度、盐度和气压核实。修改后重新初始化。</p>
          <div class="grid">
            <label>初始 CBOD mg/L<input v-model.number="form.bod_cbod_mgL" type="number" min="0" /></label>
            <label>水温 °C<input v-model.number="form.water_temp_C" type="number" min="0" max="45" /></label>
            <label>硝化速率 d⁻¹<input v-model.number="form.k_nitrification" type="number" min="0" step="0.01" /></label>
            <label>CBOD 衰减 d⁻¹<input v-model.number="form.k_cbod_decay" type="number" min="0" step="0.01" /></label>
            <label>底泥耗氧 g/m²/d<input v-model.number="form.k_sediment_oxygen_demand" type="number" min="0" step="0.1" /></label>
            <label>饱和 DO mg/L<input v-model.number="form.do_saturation_mgL" type="number" min="0.1" step="0.1" /></label>
          </div>
        </details>
        <div class="btn-row">
          <button class="mini" :disabled="!!busy || store.chatRunning" @click="runInit">
            {{ busy === 'init' ? '初始化中…' : '初始化模型' }}
          </button>
          <button
            class="mini primary"
            :disabled="!!busy || store.chatRunning || !initResult"
            :title="initResult ? '' : '请先点左侧「初始化模型」'"
            @click="runHydro"
          >
            {{ busy === 'hydro' ? '计算中…' : '运行水动力' }}
          </button>
        </div>
        <!-- 按顺序禁用的按钮必须说明原因，否则就是一个看不出所以然的死按钮 -->
        <p v-if="runNotice && ['init','hydro'].includes(failedStep)" class="seq-hint" role="alert">{{runNotice}}</p>
        <p v-if="!initResult" class="seq-hint">「运行水动力」需先点「初始化模型」生成断面序列。</p>

        <div v-if="initResult" class="result">
          <span>断面数 <b>{{ initResult['断面数'] }}</b></span>
          <span>河段长度 <b>{{ initResult['河段长度_km'] }} km</b></span>
          <span>糙率 <b>{{ initResult['曼宁糙率'] }}</b></span>
        </div>

        <div v-if="hydroResult" class="result">
          <span>工况 <b>{{ hydroResult['工况'] }}</b></span>
          <span>帧数 <b>{{ hydroResult['输出帧数'] }}</b></span>
          <span>水位变幅 <b>{{ hydroResult['水位变幅_m'] }} m</b></span>
          <span>最大流速 <b>{{ hydroResult['最大流速_ms'] }} m/s</b></span>
        </div>
        <p v-if="hydroResult" class="cred">{{ hydroResult['结果可信度'] }}</p>
      </section>

      <!-- 污染事件 -->
      <section v-else class="block">
        <h3 class="st"><span class="section-number" aria-hidden="true">03</span>污染事件模拟（ADR 模型） <em class="step-status" :data-state="stepState.pollution">{{STEP_LABEL[stepState.pollution]}}</em></h3>
        <div class="grid">
          <label>污染物
            <select v-model="form.pollutant_type">
              <option value="ammonia">氨氮</option>
              <option value="cbod">CBOD</option>
            </select>
          </label>
          <label>排放量 kg<input v-model.number="form.load_kg" type="number" step="10" /></label>
          <label>污染源桩号 m<input v-model.number="form.chainage_m" type="number" step="100" /></label>
          <label>排放开始 h<input v-model.number="form.source_start_h" type="number" min="0" step="0.1" /></label>
          <label>排放持续 min<input v-model.number="form.duration_min" type="number" min="0.1" step="1" /></label>
          <label>水质网格细分
            <select v-model.number="form.wq_refinement">
              <option :value="1">1 倍（原网格，对照）</option>
              <option :value="2">2 倍</option>
              <option :value="4">4 倍（默认）</option>
              <option :value="8">8 倍（精细复算）</option>
            </select>
          </label>
        </div>
        <p class="hint">水质网格可独立细分，无需重新运行水动力。预计 {{ (form.n_cross_sections - 1) * form.wq_refinement + 1 }} 个水质节点；更细网格会增加计算量。几何信息仍来自原水动力断面。</p>
        <button
          class="mini primary"
          :disabled="!!busy || store.chatRunning || !hydroResult"
          :title="hydroResult ? '' : '请先运行水动力模拟'"
          @click="runPollution"
        >
          {{ busy === 'pollution' ? '模拟中…' : '模拟污染事件' }}
        </button>
        <p v-if="failedStep==='pollution'" class="seq-hint" role="alert">{{runNotice}}</p>
        <p v-if="!hydroResult" class="seq-hint">「模拟污染事件」需先运行水动力 —— 它提供流速场。</p>
        <p class="hint">COD 尚未实现独立组分模拟，当前支持氨氮和 CBOD，不使用 CBOD 冒充 COD。</p>

        <template v-if="pollutionResult">
          <div class="result">
            <span>峰值浓度 <b>{{ pollutionResult['峰值浓度_mgL'] }} mg/L</b></span>
            <span>峰值时刻 <b>{{ pollutionResult['峰值时刻_h'] }} h</b></span>
            <span>超标倍数 <b>{{ pollutionResult['超标倍数'] }}</b></span>
            <span>本时段实际注入 <b>{{ pollutionResult['实际注入量_kg']?.toFixed(3) ?? '—' }} kg</b></span>
            <span>输出时间点 <b>{{ pollutionResult['输出时间点数'] }}</b></span>
          </div>
          <p class="hint">排放开始时间相对模拟起点计算；本时段仅计入与排放时段重叠的负荷。源位置取最近水质计算节点，实际计算桩号 {{ pollutionResult['源位置离散']?.['实际计算桩号_m'] ?? '—' }} m，偏移 {{ pollutionResult['源位置离散']?.['与请求位置距离_m'] ?? '—' }} m。</p>
          <p class="cred">{{ pollutionResult['提示'] }}</p>
          <NumericalResolution :diagnostics="pollutionResult['数值诊断']" />
          <div v-if="pollutionResult['反应模型']?.version" class="reaction-info">
            <p>本次计算包含硝化耗氧、低氧限制及硝态氮转化。</p>
            <div class="result">
              <span>末时刻最低 DO <b>{{ pollutionResult['反应核算']?.final_minimum_do_mgL?.toFixed(3) ?? '—' }} mg/L</b></span>
              <span>硝化耗氧 <b>{{ pollutionResult['反应核算']?.nitrification_oxygen_demand_kg?.toFixed(3) ?? '—' }} kg O₂</b></span>
            </div>
            <p class="hint">{{ pollutionResult['反应模型'].parameter_status }}。{{ pollutionResult['反应模型'].simplifications }}。</p>
          </div>
          <EChart v-if="pollutionCompare" :option="pollutionCompare" :height="150" />
          <h3 class="st playback-title">污染扩散演示</h3>
          <PollutionPlayback :revision="playbackRevision" />
          <p class="hint">
            两个口径的基准不同，故结论未必一致：左为「是否超 GB3838 限值」，
            右为「本次排放相对监测基线的增量影响」。
          </p>
        </template>
        <CruiseAlignment :revision="pollutionResult" :model-busy="!!busy" @updated="alignmentRevision++" />
      </section>
    </div>
    <InverseExperiment />
  </Panel>
</template>

<style scoped>
.caveat {
  background: #30291c; border: 1px solid #655539; border-left: 3px solid #b99a61; border-radius: var(--radius-sm);
  padding: 14px 18px; margin-bottom: 20px; font-size: var(--font-body); line-height: 1.8;
  color: #e8c98a;
}
.cv-title { font-weight: 700; margin-bottom: 5px; font-size: var(--font-body); }
.caveat p { margin: 5px 0; }
.caveat code { background: #3a2a14; padding: 1px 5px; border-radius: 3px; }
.cv-foot { opacity: .8; font-size: var(--font-label); }

.start-guide { padding:12px 14px; margin:0 0 12px; background:var(--c-surface-2); border-radius:var(--radius-sm); color:var(--c-sub); font-size:var(--font-body); line-height:1.7; }
.start-guide strong { color:var(--c-ink); }

.block { padding:28px 0; border-bottom:1px solid var(--c-border); scroll-margin-top:84px; }
.block:last-child { border-bottom: none; }
.st { display:flex; align-items:center; gap:10px; margin:0 0 12px; font-size: 18px; font-weight:600; }
.desc { margin:0 0 16px; font-size: var(--font-body); color:var(--c-sub); line-height:1.85; max-width:860px; }

.mini {
  background: transparent; border: 1px solid var(--c-border); color: var(--c-ink);
  min-height:38px; padding:8px 16px; border-radius:var(--radius-sm); font-size: var(--font-body);
}
.mini:hover:not(:disabled) { border-color: var(--c-accent); }
.mini:disabled { opacity: .45; cursor: not-allowed; }
.mini.primary { background: var(--c-accent); color: #06121c; border-color: var(--c-accent); font-weight: 600; }

.parameter-summary { margin-top:16px; }
.params { margin:12px 0 0; display:grid; grid-template-columns:repeat(auto-fill, minmax(min(100%, 250px), 1fr)); gap:10px; }
.prow {
  display:grid; grid-template-rows:auto 1fr auto; align-items:start; gap:4px;
  background:var(--c-surface-2); border:1px solid var(--c-border-soft);
  border-radius:var(--radius-sm); padding:10px 12px; min-width:0;
}
.pk { color:var(--c-sub); font-size:var(--font-label); }
.pv { margin:0; color:var(--c-ink); font-size:18px; font-weight:600; line-height:1.4; overflow-wrap:anywhere; }
.numeric-value { white-space:nowrap; font-variant-numeric:tabular-nums; }
.ps { margin:0; font-size:var(--font-small); color:var(--c-sub); overflow-wrap:anywhere; }
.ps i { opacity: .75; font-style: normal; margin-left: 3px; }
.ps.good { color: var(--c-accent-2); }
.ps.mid { color: var(--sev-mild); }
.ps.low { color: #f59e0b; }
.ps.bad { color: #ff6b81; }

.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%,190px), 1fr)); gap:14px; margin-bottom:12px; }
.grid label { display: flex; flex-direction: column; gap:7px; font-size: var(--font-body); color:var(--c-sub); min-width:0; }
.grid input, .grid select {
  background: var(--c-surface-2); border: 1px solid var(--c-border); color: var(--c-ink);
  border-radius:var(--radius-sm); min-height:40px; width:100%; padding:8px 11px; font-family:inherit; font-size: var(--font-body);
}
.warn-text { color: var(--sev-mild); font-size: var(--font-label); }

.btn-row { display: flex; flex-wrap:wrap; gap: 10px; }
.parameter-actions { margin-top:12px; }
.model-link { display:inline-flex; align-items:center; gap:8px; text-decoration:none; }

.result { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,160px),1fr)); gap:16px; margin-top:16px; padding:15px 16px; border:1px solid var(--c-border); border-radius:var(--radius-sm); font-size: var(--font-body); color:var(--c-sub); }
.result span { display:flex; flex-direction:column; gap:4px; min-width:0; }
.result b { color:var(--c-ink); font-size: 19px; font-weight:600; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
.cred { margin:10px 0 0; font-size: var(--font-body); color:#e8c98a; line-height:1.8; }
.hint { margin:10px 0; font-size: var(--font-body); color:var(--c-sub); line-height:1.8; }
.seq-hint {
  margin: 8px 0 0; font-size: var(--font-label); color: #e8c98a;
  padding: 6px 11px; background: #2a1e10; border-radius: 6px;
  border-left: 2px solid #6b4a10; display: inline-block;
}
.model-guide { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:32px; padding:0; margin:0; list-style:none; }
.model-guide li { position:relative; min-width:0; }
.model-guide a { display:flex; align-items:flex-start; gap:12px; height:100%; padding:14px; border:1px solid var(--c-border); border-radius:var(--radius-sm); background:var(--c-surface-2); color:var(--c-ink); text-decoration:none; }
.model-guide a:hover, .model-guide a:focus-visible, .model-guide a[aria-current="step"], .model-guide a.recommended-start { border-color:var(--c-accent); background:var(--c-accent-soft); }
.start-label { color:var(--c-accent); font-size:var(--font-small); font-weight:600; }
.model-step-number { color:var(--c-accent); font-size:var(--font-label); font-variant-numeric:tabular-nums; }
.model-step-copy { display:grid; gap:4px; min-width:0; justify-items:start; }
.model-step-copy small { font-size:var(--font-label); color:var(--c-sub); }
.model-step-copy .step-status { margin-left:0; }
.model-step-arrow { position:absolute; top:50%; left:calc(100% + 7px); transform:translateY(-50%); color:var(--c-accent); font-size:18px; }
.river-workspace { padding-top:20px; scroll-margin-top:84px; }
.model-back { display:inline-flex; align-items:center; text-decoration:none; }
.step-status { font-style:normal; margin-left:8px; padding:1px 6px; border:1px solid #54707f; border-radius:9px; font-size: var(--font-label); color:#cfe0ea; background:#0c1520; }
.step-status[data-state="ready"] { color:var(--c-accent); border-color:#34566a; }
.step-status[data-state="done"] { color:#73d5be; border-color:#2d635a; }
.step-status[data-state="running"] { color:var(--sev-mild); border-color:#655539; }
.step-status[data-state="blocked"] { color:#b5c9d6; border-color:#54707f; background:#0c1520; }
.step-status[data-state="failed"] { color:#ffb3c1; border-color:#794354; }
.param-note { margin:0 0 8px; color:var(--c-sub); font-size: var(--font-label); line-height:1.6; }
.section-number { font-size: var(--font-label); letter-spacing:.05em; font-weight:500; color:var(--c-accent); }
.form-section { min-width:0; margin:0 0 20px; padding:0; border:0; }
.form-section legend { padding:0; margin-bottom:12px; font-size: var(--font-label); font-weight:600; color:var(--c-ink); }
details.hint { padding:12px 14px; background:var(--c-surface-2); border-radius:var(--radius-sm); margin-bottom:16px; }
details.hint summary { color:var(--c-ink); cursor:pointer; }
details.hint[open] summary { margin-bottom:12px; }
.playback-title { margin-top:24px; }
@media(max-width:700px){.model-guide { grid-template-columns:1fr; gap:25px; }.model-guide a { padding:10px 12px; }.model-step-arrow { top:100%; left:50%; transform:translateX(-50%) rotate(90deg); }.block { padding:24px 0; }.caveat { padding:12px 14px; }.grid { grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }}
@media(max-width:390px){.grid { grid-template-columns:1fr; }.mini { min-height:40px; }.result { grid-template-columns:1fr 1fr; gap:12px; padding:12px; }.result b { font-size: var(--font-content); }}
</style>
