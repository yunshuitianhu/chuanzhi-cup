<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '../api/client'
import { useSessionStore } from '../stores/session'
import EChart from './EChart.vue'

const store = useSessionStore()
const scenarios = ref([])
const selectedId = ref('')
const loadingScenarios = ref(false)
const running = ref(false)
const result = ref(null)
const error = ref('')
const scenarioError = ref('')
const elapsed = ref(0)
const copied = ref(false)

let disposed = false
let requestTicket = 0
let timer = null
let copiedTimer = null

const selected = computed(() => scenarios.value.find(item => item.id === selectedId.value) || null)
const isNegative = computed(() => selected.value && selected.value.expected_status !== 'identified_in_scenario')
const unexpected = computed(() => Boolean(result.value && result.value.scenario
  && result.value.scenario.expected_status !== result.value.status))

const STATUS = {
  identified_in_scenario: ['情景内识别（未现场确认）', 'ok'],
  unidentifiable: ['拒绝：信号不足', 'warn'],
  model_mismatch: ['拒绝：模型失配', 'warn'],
  ambiguous: ['拒绝：多个候选近优', 'warn'],
  bound_limited: ['拒绝：负荷触界', 'warn'],
  load_unresolved: ['拒绝：负荷不可分辨', 'warn'],
  numerical_unresolved: ['拒绝：网格未收敛', 'warn'],
  holdout_missing: ['拒绝：缺少独立留出观测', 'warn'],
  holdout_mismatch: ['拒绝：留出观测不匹配', 'warn'],
  calibration_unverified: ['拒绝：校准依据不足', 'warn'],
}
const statusInfo = computed(() => STATUS[result.value?.status] || [result.value?.status || '未运行', 'idle'])
const diagnostics = computed(() => result.value?.diagnostics || {})
const candidateRows = computed(() => (result.value?.candidate_fits || []).slice(0, 8))
const truthError = computed(() => {
  const estimate = result.value?.estimate
  const truth = result.value?.truth
  if (!estimate || !truth || !truth.load_kg) return null
  return Math.abs(estimate.load_kg - truth.load_kg) / truth.load_kg
})
const pretty = computed(() => result.value ? JSON.stringify(result.value, null, 2) : '')
const previewOption = computed(() => {
  const preview = result.value?.preview
  if (!preview?.series?.length) return null
  const colors = ['#7cd4eb', '#8fe3a8', '#f2c46b']
  return {
    backgroundColor: 'transparent',
    grid: { left: 58, right: 24, top: 34, bottom: 44 },
    tooltip: { trigger: 'axis', valueFormatter: value => `${Number(value).toFixed(3)} mg/L` },
    legend: { top: 0, textStyle: { color: '#adc0cd' } },
    xAxis: {
      type: 'value', name: '时间 h', nameTextStyle: { color: '#93a8b8' },
      axisLabel: { color: '#93a8b8' }, splitLine: { lineStyle: { color: '#22303c' } },
    },
    yAxis: {
      type: 'value', name: '氨氮 mg/L', nameTextStyle: { color: '#93a8b8' },
      axisLabel: { color: '#93a8b8' }, splitLine: { lineStyle: { color: '#22303c' } },
    },
    series: preview.series.map((item, index) => ({
      name: `${item.chainage_m} m`, type: 'line', showSymbol: false, smooth: true,
      lineStyle: { width: 2, color: colors[index % colors.length] },
      itemStyle: { color: colors[index % colors.length] },
      data: item.times_h.map((time, point) => [time, item.concentrations_mgL[point]]),
    })),
  }
})

const EXPECTED = {
  identified_in_scenario: '情景内识别',
  model_mismatch: '模型失配（拒绝）',
  unidentifiable: '信号不足（拒绝）',
}
function expectedLabel(status) {
  return EXPECTED[status] || status
}

function fmt(value, digits = 2) {
  return value === null || value === undefined || Number.isNaN(Number(value))
    ? '—' : Number(value).toFixed(digits)
}

function stopTimer() {
  if (timer) clearInterval(timer)
  timer = null
}

function reset() {
  requestTicket += 1
  running.value = false
  result.value = null
  error.value = ''
  elapsed.value = 0
  stopTimer()
}

watch(() => store.workspaceRevision, reset)

onBeforeUnmount(() => {
  disposed = true
  requestTicket += 1
  stopTimer()
  if (copiedTimer) clearTimeout(copiedTimer)
})

async function loadScenarios() {
  if (loadingScenarios.value || scenarios.value.length) return
  loadingScenarios.value = true
  scenarioError.value = ''
  try {
    const data = await api.riverInverseScenarios()
    if (disposed) return
    scenarios.value = data.scenarios || []
    selectedId.value = scenarios.value[0]?.id || ''
  } catch (exc) {
    if (!disposed) scenarioError.value = exc.message || String(exc)
  } finally {
    if (!disposed) loadingScenarios.value = false
  }
}

function onToggle(event) {
  if (event.target.open && !scenarios.value.length) loadScenarios()
}

async function run() {
  if (!selected.value || running.value) return
  const ticket = ++requestTicket
  const workspace = store.workspaceRevision
  const project = store.projectState.current?.id ?? null
  running.value = true
  result.value = null
  error.value = ''
  copied.value = false
  elapsed.value = 0
  stopTimer()
  timer = setInterval(() => { elapsed.value = Number((elapsed.value + 0.2).toFixed(1)) }, 200)
  try {
    const data = await api.riverInverse({ scenario_id: selected.value.id })
    if (disposed || ticket !== requestTicket || workspace !== store.workspaceRevision
        || project !== (store.projectState.current?.id ?? null) || store.switchingProject) return
    result.value = data
  } catch (exc) {
    if (!disposed && ticket === requestTicket) error.value = exc.message || String(exc)
  } finally {
    if (ticket === requestTicket) {
      running.value = false
      stopTimer()
    }
  }
}

function summaryText() {
  const data = result.value
  if (!data) return ''
  const estimate = data.estimate
  const lines = [
    `受控反演：${data.scenario?.title || data.scenario?.id || ''}`,
    `状态：${statusInfo.value[0]}`,
    estimate ? `估计源位置：${fmt(estimate.source_m)} m；估计负荷：${fmt(estimate.load_kg, 3)} kg` : '未给出估计',
    data.truth ? `合成真值：源 ${data.truth.source_m} m；负荷 ${data.truth.load_kg} kg` : '',
    data.preview ? `下游预览：${data.preview.peaks.map(item => `${item.chainage_m} m 峰值 ${fmt(item.peak_mgL, 3)} mg/L @ ${fmt(item.peak_time_h)} h`).join('；')}` : '',
    '受控恒定流单源实验；不是现场准确率，不认定责任；下游为情景推演，不是实时预报。',
  ]
  return lines.filter(Boolean).join('\n')
}

async function copySummary() {
  try {
    await navigator.clipboard.writeText(summaryText())
    copied.value = true
    if (copiedTimer) clearTimeout(copiedTimer)
    copiedTimer = setTimeout(() => { copied.value = false }, 2500)
  } catch {
    error.value = '复制失败，请展开“原始响应 JSON”手动选择。'
  }
}

function exportJson() {
  if (!result.value) return
  const blob = new Blob([pretty.value], { type: 'application/json;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `controlled-inverse-${result.value.scenario?.id || 'result'}.json`
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}
</script>

<template>
  <details class="inverse-experiment" @toggle="onToggle">
    <summary>
      <span>受控单源反推实验</span>
      <small>固定场景 · 不读取当前项目数据</small>
    </summary>
    <div class="ie-body">
      <p class="ie-scope">
        在固定均匀河段和保守氨氮条件下，检验“能否从观测反推源位置与负荷”，并把估计送进下游情景预览。
        这是合成/受控实验，不是现场反推，也不认定责任。
      </p>
      <p v-if="scenarioError" class="ie-alert" role="alert">场景读取失败：{{ scenarioError }}</p>
      <p v-if="loadingScenarios" class="ie-muted">正在读取场景…</p>
      <template v-else-if="scenarios.length">
        <div class="ie-controls">
          <label>受控场景
            <select v-model="selectedId" :disabled="running">
              <option v-for="item in scenarios" :key="item.id" :value="item.id">{{ item.title }}</option>
            </select>
          </label>
          <button class="mini primary" :disabled="running || !selected" @click="run">
            {{ running ? `计算中… ${elapsed.toFixed(1)} s` : '运行受控单源反推' }}
          </button>
        </div>

        <div v-if="selected" class="ie-scenario">
          <p>{{ selected.description }}</p>
          <div class="ie-facts">
            <span>河段 <b>{{ selected.length_m }} m</b></span>
            <span>断面 <b>{{ selected.n_cross_sections }}</b></span>
            <span>候选 <b>{{ selected.candidates_m.length }}</b></span>
            <span>预期 <b>{{ expectedLabel(selected.expected_status) }}</b></span>
          </div>
          <p v-if="isNegative" class="ie-negative">这是负例：系统应拒绝给出估计。拒绝是预期行为，不是系统错误。</p>
        </div>

        <p v-if="error" class="ie-alert" role="alert">{{ error }}</p>

        <template v-if="result">
          <div class="ie-result-head">
            <span class="ie-badge" :data-tone="statusInfo[1]">{{ statusInfo[0] }}</span>
            <span class="ie-muted">服务端耗时 {{ result.runtime_seconds }} s</span>
            <span v-if="unexpected" class="ie-warn">实际状态与预期不一致，请核查</span>
          </div>
          <p v-if="result.reason" class="ie-reason">{{ result.reason }}</p>

          <div v-if="result.estimate" class="ie-result-grid">
            <div><span>估计源位置</span><b>{{ fmt(result.estimate.source_m) }} m</b></div>
            <div><span>估计负荷</span><b>{{ fmt(result.estimate.load_kg, 3) }} kg</b></div>
            <div><span>响应增益</span><b>{{ fmt(result.estimate.response_gain, 3) }}</b></div>
            <div><span>近优候选</span><b>{{ (result.near_best_sources_m || []).join(' / ') }} m</b></div>
          </div>

          <div v-if="result.truth" class="ie-truth">
            <span>合成真值：源 {{ result.truth.source_m }} m / 负荷 {{ result.truth.load_kg }} kg</span>
            <span v-if="truthError !== null">负荷相对误差 {{ (truthError * 100).toFixed(2) }}%</span>
          </div>

          <div v-if="result.estimate" class="ie-diagnostics">
            <span>观测 <b>{{ diagnostics.observation_count }}</b></span>
            <span>加权 RMSE <b>{{ fmt(diagnostics.weighted_rmse, 3) }}</b></span>
            <span>信号改善 <b>{{ fmt(result.signal_improvement, 2) }}</b></span>
            <span>正向试算次数 <b>{{ diagnostics.forward_evaluations }}</b></span>
            <span v-if="diagnostics.grid_check">网格复核 <b>{{ fmt(diagnostics.grid_check.normalized_rms_difference, 3) }}</b> / 限 {{ diagnostics.grid_check.limit }}</span>
            <span v-if="diagnostics.holdout">留出加权 RMSE <b>{{ fmt(diagnostics.holdout.weighted_rmse, 3) }}</b> / 限 {{ diagnostics.holdout.limit }}</span>
          </div>

          <div v-if="candidateRows.length" class="ie-table-wrap">
            <table>
              <caption>{{ result.estimate ? '候选源拟合（近优候选不是置信区间）' : '候选源拟合（仅诊断；本次拒绝给出估计）' }}</caption>
              <thead><tr><th scope="col">源桩号 m</th><th scope="col">负荷 kg</th><th scope="col">加权 SSE</th><th scope="col">响应增益</th></tr></thead>
              <tbody>
                <tr v-for="row in candidateRows" :key="row.source_m" :class="{ near: result.estimate && (result.near_best_sources_m || []).includes(row.source_m) }">
                  <td>{{ fmt(row.source_m) }}</td>
                  <td>{{ fmt(row.load_kg, 3) }}</td>
                  <td>{{ fmt(row.weighted_sse, 2) }}</td>
                  <td>{{ fmt(row.response_gain, 3) }}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <template v-if="result.preview">
            <h4>下游情景预览</h4>
            <EChart v-if="previewOption" :option="previewOption" :height="260" />
            <div class="ie-peaks">
              <span v-for="peak in result.preview.peaks" :key="peak.chainage_m">
                {{ peak.chainage_m }} m：峰值 {{ fmt(peak.peak_mgL, 3) }} mg/L @ {{ fmt(peak.peak_time_h) }} h
              </span>
            </div>
            <p class="ie-note">用估计出的源位置和负荷做的恒定流情景推演，不是实时预报，不代表现场准确率。</p>
          </template>
          <p v-else-if="result.preview_error" class="ie-warn">{{ result.preview_error }}</p>
          <p v-else-if="result.estimate" class="ie-muted">未计算下游预览。</p>

          <details class="ie-raw">
            <summary>查看原始响应 JSON</summary>
            <pre>{{ pretty }}</pre>
          </details>
          <div class="ie-actions">
            <button class="mini" @click="exportJson">导出 JSON</button>
            <button class="mini" @click="copySummary">{{ copied ? '已复制' : '复制摘要' }}</button>
          </div>
        </template>
      </template>
    </div>
  </details>
</template>

<style scoped>
.inverse-experiment {
  margin-top: 28px; padding-top: 18px; border-top: 1px solid var(--c-border);
  color: var(--c-sub); font-size: var(--font-label); line-height: 1.75;
}
.inverse-experiment > summary {
  display: flex; flex-wrap: wrap; align-items: baseline; gap: 10px;
  cursor: pointer; color: var(--c-ink); font-weight: 700; font-size: var(--font-body);
}
.inverse-experiment > summary small { color: var(--c-sub); font-weight: 400; font-size: var(--font-label); }
.ie-body { padding-top: 14px; }
.ie-scope { max-width: 880px; margin: 0 0 14px; }
.ie-controls { display: flex; flex-wrap: wrap; align-items: end; gap: 12px; margin-bottom: 14px; }
.ie-controls label { display: grid; gap: 5px; min-width: min(100%, 320px); }
.ie-controls select { min-height: 40px; }
.ie-scenario { padding: 12px 14px; border: 1px solid var(--c-border); border-radius: var(--radius-sm); background: var(--c-surface-2); }
.ie-scenario p { margin: 0 0 8px; }
.ie-facts { display: flex; flex-wrap: wrap; gap: 8px 18px; color: var(--c-sub); }
.ie-facts b { color: var(--c-ink); font-variant-numeric: tabular-nums; }
.ie-negative { color: #e8c98a; margin: 8px 0 0; }
.ie-alert { color: #ffb4b4; border-left: 3px solid #ff6b6b; padding: 6px 12px; background: #2a1a1a; }
.ie-warn { color: #e8c98a; }
.ie-muted { color: var(--c-sub); }
.ie-result-head { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin: 18px 0 8px; }
.ie-badge { display: inline-block; padding: 3px 10px; border-radius: 999px; border: 1px solid var(--c-border); color: var(--c-ink); }
.ie-badge[data-tone="ok"] { border-color: #3f8f68; background: #173326; color: #a8e6c2; }
.ie-badge[data-tone="warn"] { border-color: #8f733f; background: #332b17; color: #e8c98a; }
.ie-reason { max-width: 880px; margin: 0 0 12px; }
.ie-result-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 160px), 1fr)); gap: 10px; margin: 10px 0; }
.ie-result-grid > div { display: grid; gap: 3px; padding: 10px 12px; border: 1px solid var(--c-border); border-radius: var(--radius-sm); background: var(--c-surface-2); }
.ie-result-grid span { color: var(--c-sub); }
.ie-result-grid b { color: var(--c-ink); font-size: var(--font-content); font-variant-numeric: tabular-nums; }
.ie-truth { display: flex; flex-wrap: wrap; gap: 8px 20px; margin: 10px 0; padding: 9px 12px; border-left: 3px solid var(--c-accent); background: var(--c-surface-2); color: var(--c-sub); }
.ie-diagnostics { display: flex; flex-wrap: wrap; gap: 6px 18px; margin: 10px 0; }
.ie-diagnostics b { color: var(--c-ink); font-variant-numeric: tabular-nums; }
.ie-table-wrap { overflow-x: auto; border: 1px solid var(--c-border); border-radius: var(--radius-sm); margin: 14px 0; }
table { width: 100%; min-width: 470px; border-collapse: collapse; text-align: left; font-variant-numeric: tabular-nums; }
caption { padding: 8px 12px; background: var(--c-surface-2); text-align: left; color: var(--c-sub); }
th, td { padding: 8px 12px; border-top: 1px solid var(--c-border); }
th { color: var(--c-ink); font-weight: 500; }
tr.near td { color: #a8e6c2; background: #15271e; }
h4 { margin: 18px 0 8px; color: var(--c-ink); font-size: var(--font-body); }
.ie-peaks { display: flex; flex-wrap: wrap; gap: 6px 18px; margin-top: 8px; color: var(--c-sub); }
.ie-note { margin-top: 8px; color: var(--c-sub); }
.ie-raw { margin-top: 14px; }
.ie-raw summary { cursor: pointer; color: var(--c-ink); }
.ie-raw pre { max-height: 360px; overflow: auto; padding: 12px; background: #0c1520; border: 1px solid var(--c-border); border-radius: var(--radius-sm); font-size: var(--font-label); }
.ie-actions { display: flex; flex-wrap: wrap; gap: 10px; margin-top: 12px; }
@media (max-width: 700px) {
  .ie-controls { align-items: stretch; }
  .ie-controls button { width: 100%; }
  .ie-result-grid { grid-template-columns: 1fr 1fr; }
}
@media (max-width: 390px) {
  .ie-result-grid { grid-template-columns: 1fr; }
}
</style>
