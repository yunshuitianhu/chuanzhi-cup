<script setup>
/**
 * 多渠道污染溯源 —— 对应 app.py tab4 的第 3 区。
 *
 * 整合高德 POI、排污许可证、国控站点三路真实数据源，加权融合去重。
 * 未给坐标时自动取黑点最密集的聚类中心（已排除 DBSCAN 噪声簇 -1）。
 */
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '../api/client'
import { useSessionStore } from '../stores/session'
import { toastErr, toastOk } from '../composables/useToast'
import { traceRequest } from '../utils/traceRequest'

const store = useSessionStore()
const lat = ref(null)
const lon = ref(null)
const radius = ref(500)
const CANDIDATE_HEADER = '名称,类型,纬度,经度,主要污染物,数据来源,数据日期,来源链接\n'
const candidatesText = ref('')
const candidateError = ref('')
const loading = ref(false)
const data = ref(null)
const syntheticLimited = computed(() => {
  const d = data.value
  return !!d && (d['仿真跳过外查'] === true || d['数据身份']?.kind === 'synthetic' || !!d['仿真使用限制'])
})
const requestState = computed(() => traceRequest(lat.value,lon.value,radius.value))
const canRun = computed(() => !requestState.value.error && (requestState.value.manual || store.status.has_data))
const error = ref('')
const busy = computed(() => loading.value || store.loading || store.chatRunning || store.switchingProject || store.connecting || !store.ready)
let requestVersion = 0, disposed = false
// 状态对象会在查询后刷新；只在实际项目、监测版本或条件变化时撤销响应。
watch([() => store.projectState.current?.id, () => store.workspaceRevision, () => store.status.analysis_revision,
  () => store.switchingProject, lat, lon, radius, candidatesText], () => {
  requestVersion++
  data.value = null
  error.value = ''
}, {flush:'sync'})
onBeforeUnmount(() => { disposed = true; requestVersion++ })

function loadCandidateFile(event) {
  const file = event.target?.files?.[0]
  event.target.value = ''
  candidateError.value = ''
  if (!file) return
  if (file.size > 30000) {
    candidateError.value = 'CSV 文件超过 30000 字节，请只保留少量记录。'
    return
  }
  file.text().then(text => { candidatesText.value = text }).catch(() => {
    candidateError.value = 'CSV 文件读取失败，请检查文件编码。'
  })
}

function fillCandidateTemplate() {
  candidateError.value = ''
  if (candidatesText.value.trim()) {
    candidateError.value = '已有内容，未覆盖；如需表头请先点“清空”。'
    return
  }
  candidatesText.value = CANDIDATE_HEADER
}

function clearCandidateText() {
  candidatesText.value = ''
  candidateError.value = ''
}

function clearCandidateError() {
  candidateError.value = ''
}

async function run() {
  if (disposed || busy.value) return
  const request = requestState.value
  if (request.error) { toastErr(request.error); return }
  if (!canRun.value) return
  const version = ++requestVersion
  loading.value = true
  data.value = null
  error.value = ''
  const payload = {...request.payload}
  if (candidatesText.value.trim() && store.status?.data_identity?.kind !== 'synthetic')
    payload.candidates_csv = candidatesText.value.trim()
  try {
    const {result, warning} = await store._run(async () => {
      const result = await api.multiSource(payload)
      let warning = ''
      // 后端保存了新的溯源依据，下一次引用需要使用更新后的结果版本。
      try { await store.refreshStatus() }
      catch { warning = '查询已完成，但分析状态刷新失败，请刷新页面后再引用。' }
      return {result, warning}
    })
    if (disposed || version !== requestVersion) return
    data.value = result
    error.value = warning
    if (result['仿真跳过外查'] || result['数据身份']?.kind === 'synthetic')
      toastOk('当前为仿真/合成数据：已跳过真实企业/排口/站点外查')
    else
      toastOk(`查询完成：返回 ${(result['综合污染源列表'] || []).length} 条候选线索`)
  } catch (e) {
    if (!disposed && version === requestVersion) {
      error.value = `溯源失败：${e.message}`
      toastErr(error.value)
    }
  } finally {
    if (!disposed) loading.value = false
  }
}

const SRC_COLOR = {
  高德POI: '#2ea3f2', 排污许可证: '#00c9a7', 国控站点: '#a78bfa', 重点排污单位: '#f59e0b',
}

/**
 * 搜索中心的展示文本。
 *
 * 后端历史上对同一字段返回过两种形态：数组 [lat, lon] 与字符串
 * "lat, lon"（内核原样透传时是字符串）。直接对字符串取 [0] 会得到单个
 * 字符，再调 .toFixed() 就抛 TypeError、整块渲染失败。
 * 这里两种形态都兼容，避免前端因数据形态差异而崩。
 */
const centerText = computed(() => {
  const c = data.value?.['搜索中心']
  if (Array.isArray(c)) return `${Number(c[0]).toFixed(5)}, ${Number(c[1]).toFixed(5)}`
  if (typeof c === 'string') return c
  return data.value?.['搜索中心文本'] || '—'
})
</script>

<template>
  <div class="wrap">
    <div class="bar">
      <label>纬度<input v-model.number="lat" type="number" :disabled="busy" step="0.000001" placeholder="留空自动" /></label>
      <label>经度<input v-model.number="lon" type="number" :disabled="busy" step="0.000001" placeholder="留空自动" /></label>
      <label>半径 m<input v-model.number="radius" type="number" :disabled="busy" min="50" max="50000" step="50" /></label>
      <button :disabled="!canRun || busy" @click="run">
        {{ loading ? '正在查询…' : '查询周边候选' }}
      </button>
    </div>
    <p v-if="error" class="note warn" role="alert">{{ error }}</p>
    <p v-if="requestState.error" class="tip note warn">{{ requestState.error }}</p>
    <p v-else class="tip">
      <template v-if="!store.status.has_black_spots">
        未检出黑点也可查询：留空使用走航轨迹代表采样点；或手动填写WGS-84坐标。结果仅作周边背景线索。
      </template>
      <template v-else>坐标留空时自动使用黑点最密集的聚类中心。</template>
    </p>

    <details class="extra">
      <summary>补充许可/排口记录（可选，最多 200 条）</summary>
      <p class="tip">
        只用于本次候选排序，不核实排放、入河连接或责任。字段：名称、类型（企业/排口）、纬度、经度、主要污染物、数据来源。
      </p>
      <p class="tip">填好后点上方“查询周边候选”；“填入表头”只往空框放表头，不会提交，也不会覆盖已有内容。</p>
      <div class="extra-actions">
        <label class="file-label">选择 CSV<input type="file" accept=".csv,text/csv" :disabled="busy" @change="loadCandidateFile" /></label>
        <button type="button" class="mini" @click="fillCandidateTemplate">填入表头</button>
        <button v-if="candidatesText.trim()" type="button" class="mini" @click="clearCandidateText">清空</button>
      </div>
      <textarea
        v-model="candidatesText"
        rows="5"
        :disabled="busy"
        placeholder="名称,类型,纬度,经度,主要污染物,数据来源&#10;受控企业A,企业,23.1660,113.1210,氨氮,排污许可证"
        @input="clearCandidateError"
      ></textarea>
      <p v-if="candidateError" class="note warn" role="alert">{{ candidateError }}</p>
      <p v-else-if="candidatesText.trim()" class="tip">将随本次查询提交；同名同坐标记录会去重。</p>
    </details>

    <template v-if="data">
      <section v-if="syntheticLimited" class="synthetic-limit" role="status" aria-label="仿真数据限制">
        <h3>仿真 / 合成数据限制</h3>
        <p>{{ data['仿真使用限制'] || '当前为仿真/合成示例数据：不查询真实企业、排口、站点或外部服务，不混入补充候选。' }}</p>
        <p v-if="data['查询用途']">{{ data['查询用途'] }}</p>
        <p>未执行真实企业/排口/站点或外部地图查询，不混入补充候选CSV，不改变分析结果版本。</p>
      </section>
      <template v-else>
      <section v-if="data['污染源预测']" class="prediction" aria-label="候选排查结果">
        <h3>{{ data['污染源预测']['首选企业'] ? '首选候选' : '预测方向' }}</h3>
        <p class="prediction-answer">{{ data['污染源预测']['直接回答'] }}</p>
        <p class="note">{{ data['污染源预测']['排序说明'] }}</p>
        <ol v-if="data['污染源预测']['候选企业']?.length">
          <li v-for="candidate in data['污染源预测']['候选企业']" :key="candidate['名称']">
            <b>{{ candidate['名称'] }}</b>
            <span v-if="candidate['类型']">（{{ candidate['类型'] }}）</span>
            · 排序分 {{ candidate['排序分'] }} · 距搜索中心 {{ candidate['距离_m'] }} 米
            <p>{{ candidate['支持依据'].join('；') }}</p>
            <p class="note">待核对：{{ candidate['缺口'].join('；') }}</p>
          </li>
        </ol>
      </section>
      <div class="meta">
        <span class="chip">搜索中心 {{ centerText }}</span>
        <span class="chip">半径 {{ data['搜索半径_m'] }} m</span>
        <span v-if="Number(data['补充候选数']) > 0" class="chip">补充候选 {{ data['补充候选数'] }} 条</span>
        <span v-for="(n, src) in data['各数据源贡献']" :key="src" class="chip">
          <i :style="{ background: SRC_COLOR[src] || '#56687a' }"></i>{{ src }} {{ n }}
        </span>
      </div>

      <p class="note warn">{{ data['坐标系说明'] }}</p>
      <p class="note">搜索中心来源：{{ data['搜索中心来源'] || '当前查询坐标' }}</p>
      <p class="note warn">{{ data['查询用途'] }}</p>
      <p v-if="data['状态']" class="note">{{ data['状态'] }} —— {{ data['建议'] }}</p>

      <div v-if="(data['综合污染源列表'] || []).length" class="table-wrap">
        <table>
          <thead>
            <tr><th>#</th><th>名称</th><th>数据源</th><th>权重</th><th>距离</th><th>地址</th></tr>
          </thead>
          <tbody>
            <tr v-for="s in data['综合污染源列表']" :key="s['排名']">
              <td>{{ s['排名'] }}</td>
              <td class="name">{{ s['名称'] || '—' }}</td>
              <td>
                <span class="src" :style="{ borderColor: SRC_COLOR[s['数据源']] || '#56687a' }">
                  {{ s['数据源'] || '—' }}
                </span>
              </td>
              <td>{{ s['置信度权重'] ?? '—' }}</td>
              <td>{{ s['距离'] || s['distance'] || '—' }}</td>
              <td class="addr">{{ s['地址'] || s['address'] || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <details v-if="data['数据源说明']" class="srcs">
        <summary>数据来源说明</summary>
        <div v-for="(v, k) in data['数据源说明']" :key="k" class="src-row">
          <b>{{ k }}</b>{{ v }}
        </div>
      </details>
      </template>
    </template>
  </div>
</template>

<style scoped>
.bar { display: flex; gap: 10px; flex-wrap: wrap; align-items: flex-end; margin-bottom: 8px; }
.prediction { margin:12px 0; padding:16px; border:1px solid var(--c-accent); border-radius:9px; background:var(--c-surface-2); }
.prediction h3 { margin:0 0 8px; color:var(--c-accent); }
.prediction-answer { font-size:var(--font-content); line-height:1.8; color:var(--c-ink); }
.prediction li { margin:12px 0; line-height:1.7; }
.prediction li p { margin:4px 0; }
label { display: flex; flex-direction: column; gap: 4px; font-size: var(--font-label); color: var(--c-sub); }
input {
  background: var(--c-surface-2); border: 1px solid var(--c-border); color: var(--c-ink);
  border-radius: 7px; padding: 6px 10px; font-family: inherit; font-size: var(--font-label); width: 130px;
}
button {
  background: var(--c-accent); color: #06121c; border: none;
  padding: 8px 18px; border-radius: 7px; font-weight: 600; font-size: var(--font-body);
}
button:disabled { opacity: .45; cursor: not-allowed; }

.tip { margin: 0 0 12px; font-size: var(--font-label); color: var(--c-sub); }
.extra { margin: 8px 0 14px; padding: 10px 12px; border: 1px solid var(--c-border); border-radius: 8px; font-size: var(--font-label); color: var(--c-sub); }
.extra summary { cursor: pointer; color: var(--c-ink); }
.extra-actions { display: flex; flex-wrap: wrap; align-items: end; gap: 10px; margin: 8px 0; }
.file-label { width: auto; }
.file-label input[type="file"] { width: auto; padding: 4px; }
.extra textarea {
  width: 100%; box-sizing: border-box; min-height: 96px; resize: vertical;
  background: var(--c-surface-2); border: 1px solid var(--c-border); color: var(--c-ink);
  border-radius: 7px; padding: 8px 10px; font-family: ui-monospace, Consolas, monospace;
  font-size: var(--font-label); line-height: 1.5;
}
.extra button.mini { width: auto; }
.meta { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; }
.chip {
  display: inline-flex; align-items: center; gap: 6px;
  font-size: var(--font-label); color: var(--c-sub); background: var(--c-surface-2);
  border: 1px solid var(--c-border); padding: 3px 10px; border-radius: 20px;
}
.chip i { width: 7px; height: 7px; border-radius: 50%; }
.note { font-size: var(--font-label); color: var(--c-sub); margin: 4px 0; }
.note.warn { color: #e8c98a; }
.synthetic-limit { margin:12px 0; padding:14px 16px; border:1px solid #c99f54; border-radius:8px; background:var(--c-surface-2); color:var(--c-ink); }
.synthetic-limit h3 { margin:0 0 6px; color:#e8c98a; }
.synthetic-limit p { margin:4px 0; font-size:var(--font-label); color:var(--c-sub); line-height:1.7; }

.table-wrap { max-height: 380px; overflow: auto; border: 1px solid var(--c-border); border-radius: 8px; margin-top: 8px; }
table { width: 100%; border-collapse: collapse; font-size: var(--font-label); }
th {
  position: sticky; top: 0; background: var(--c-surface-2); padding: 8px 10px;
  text-align: left; font-weight: 600; color: var(--c-sub);
  border-bottom: 1px solid var(--c-border); white-space: nowrap;
}
td { padding: 6px 10px; border-bottom: 1px solid #1a242e; }
tr:hover td { background: #1a2530; }
.name { font-weight: 600; }
.addr { color: var(--c-sub); font-size: var(--font-label); max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.src { border: 1px solid; border-radius: 20px; padding: 1px 8px; font-size: var(--font-label); }

.srcs { margin-top: 12px; font-size: var(--font-label); color: var(--c-sub); }
.srcs summary { cursor: pointer; padding: 4px 0; }
.src-row { margin: 4px 0; line-height: 1.7; }
.src-row b { color: var(--c-ink); margin-right: 6px; }
</style>
