<script setup>
/**
 * 视频-传感器交叉印证结果展示。
 *
 * 对应 app.py 的 cross_validation.png 与 correlation_heatmap.png，
 * 改为 ECharts 热力图 + 一致性指标卡片。
 */
import { inject, computed, ref, watch } from 'vue'
import { useSessionStore } from '../stores/session'
import EChart from './EChart.vue'
import { chartLabelSize } from '../utils/textSize'
import FrameEvents from './FrameEvents.vue'
import VideoQuality from './VideoQuality.vue'
import { toastErr, toastOk } from '../composables/useToast'

defineProps({focusFrameId:{type:Number,default:null},focusVideoRevision:{type:String,default:null}})
// EChart 提供响应式字号（chartTextSize）：标准 16、大字 18；统一切换后图内刻度/图例/提示同步变化。
const chartTextSize = inject('chartTextSize', null)
const chartFont = computed(() => chartLabelSize(chartTextSize?.value))
const store = useSessionStore()
const offset = ref(0)
const windowSec = ref(30)
const rawResult = computed(() => store.crossValidation)
const result = computed(() => rawResult.value?.['视频质量版本']==='video-quality-v1'?rawResult.value:null)
const running = ref(false)

const hasVideo = computed(() => store.status.video_frames > 0)
function videoUpdated(settings){offset.value=settings.time_offset_sec;windowSec.value=settings.time_window_sec}

async function run() {
  running.value = true
  try {
    await store.runCrossValidation({
      time_offset_sec: Number(offset.value),
      time_window_sec: Number(windowSec.value),
    })
    toastOk(store.crossValidation?.['状态']==='未判定'
      ? '对照检查完成：条件不足，当前未判定'
      : '探索性线索对照完成')
  } catch (e) {
    toastErr(`交叉印证失败：${e.message}`)
  } finally {
    running.value = false
  }
}

/** 相关系数热力图：视频指标 × 传感器指标。 */
const heatOption = computed(() => {
  const corr = result.value?.['相关系数矩阵'] || []
  if (!corr.length) return {}

  const vLabels = [...new Set(corr.map((c) => c.视频指标))]
  const sLabels = [...new Set(corr.map((c) => c.传感器指标))]
  const data = corr.map((c) => [
    sLabels.indexOf(c.传感器指标), vLabels.indexOf(c.视频指标), c.Pearson_r,
  ])

  return {
    grid: { left: 108, right: 76, top: 16, bottom: 46 },
    tooltip: {
      backgroundColor: 'rgba(20,30,40,.95)', borderColor: '#2a3947',
      textStyle: { color: '#e8eef5', fontSize: chartFont.value },
      formatter: (p) => {
        const c = corr.find(
          (x) => x.视频指标 === vLabels[p.value[1]] && x.传感器指标 === sLabels[p.value[0]],
        )
        return c ? `${c.视频指标} × ${c.传感器指标}<br>Pearson r = ${c.Pearson_r}<br>`
          + `p = ${c.p_value}（${c.显著性}）<br>样本 ${c.样本数}` : ''
      },
    },
    xAxis: {
      type: 'category', data: sLabels, splitArea: { show: true },
      axisLabel: { color: '#94a7b8', fontSize: chartFont.value },
      axisLine: { lineStyle: { color: '#2a3947' } },
    },
    yAxis: {
      type: 'category', data: vLabels, splitArea: { show: true },
      axisLabel: { color: '#94a7b8', fontSize: chartFont.value },
      axisLine: { lineStyle: { color: '#2a3947' } },
    },
    visualMap: {
      min: -1, max: 1, calculable: true, orient: 'vertical', right: 8, top: 'center',
      textStyle: { color: '#94a7b8', fontSize: chartFont.value },
      inRange: { color: ['#2ea3f2', '#17212b', '#ff4d6d'] },
    },
    series: [{
      type: 'heatmap', data,
      label: {
        show: true, fontSize: chartFont.value,
        formatter: (p) => Number(p.value[2]).toFixed(2),
        color: '#e8eef5',
      },
      emphasis: { itemStyle: { shadowBlur: 8, shadowColor: 'rgba(0,0,0,.5)' } },
    }],
  }
})

/**
 * ⚠️ 键名必须与 `analysis.cross_validate_video_with_monitoring` 的
 * **实际产出**一致，全部是中文键。
 *
 * 本组件最初按英文键（alignment / agreement / correlations / findings）
 * 读取，后端一个都没有 —— `.get()` 取不到时静默落到 `?? '—'` 兜底，
 * 于是四个指标卡全是空白横杠，而接口返回的是 200、数据也完全正常。
 * 这正是项目里反复出现的那类缺陷，只不过这次发生在新前端上。
 * 改动前请用 `tests/前端字段名检查.py` 校验。
 */
const alignment = computed(() => result.value?.['时间对齐'] || {})
const agreement = computed(() => result.value?.['黑臭判定一致性'] || {})
const findings = computed(() => result.value?.['关键发现'] || [])

watch([() => rawResult.value?.['时间对齐']?.['时间偏移秒'], () => rawResult.value?.['时间对齐']?.['匹配窗口秒']], ([offsetSec, width]) => {
  if (Number.isFinite(offsetSec)) offset.value = offsetSec
  if (Number.isFinite(width)) windowSec.value = width
}, { immediate:true })
</script>

<template>
  <div v-if="!hasVideo" class="tip">
    请先在左侧上传巡航视频并加载，再进行交叉印证。
  </div>

  <template v-else>
    <VideoQuality :focus-frame-id="focusFrameId" :focus-video-revision="focusVideoRevision" @updated="videoUpdated" />
    <p v-if="rawResult && !result" class="interp">历史视频结果未按当前区域、质量与同步规则核实，请重新运行；历史比例不作为当前结果。</p>
    <div class="controls">
      <label>
        时间偏移 (秒)
        <input v-model.number="offset" type="number" step="any" />
      </label>
      <label>
        匹配窗口 (秒)
        <input v-model.number="windowSec" type="number" min="0.001" step="any" />
      </label>
      <button class="run" :disabled="running || store.loading || store.chatRunning || !Number.isFinite(Number(windowSec)) || Number(windowSec) <= 0" @click="run">
        {{ running ? '计算中…' : '运行交叉印证' }}
      </button>
      <span class="hint">视频已提取 {{ store.status.video_frames }} 帧</span>
    </div>

    <template v-if="result">
      <div class="metrics">
        <div class="metric">
          <span class="m-label">匹配成功帧</span>
          <span class="m-val">{{ alignment['匹配成功帧数'] ?? '—' }}</span>
          <span class="m-sub">/ {{ alignment['总视频帧数'] ?? '—' }}</span>
        </div>
        <div class="metric">
          <span class="m-label">暗色线索与预警对照符合比例</span>
          <span class="m-val">{{ agreement['一致率_%'] ?? '—' }}<small>%</small></span>
          <span class="m-sub">可分析匹配 {{alignment['可分析匹配帧数'] ?? '未记录'}} 帧</span>
        </div>
        <div class="metric">
          <span class="m-label">暗色线索对应传感器预警比例</span>
          <span class="m-val">{{ agreement['视频预警符合率_%'] ?? agreement['视频判黑准确率_%'] ?? '—' }}<small>%</small></span>
          <span class="m-sub">以传感器阈值预警为参照</span>
        </div>
        <div class="metric">
          <span class="m-label">传感器预警的暗色线索覆盖率</span>
          <span class="m-val">{{ agreement['传感器预警视频覆盖率_%'] ?? agreement['视频判黑召回率_%'] ?? '—' }}<small>%</small></span>
        </div>
      </div>

      <p v-if="agreement['解读']" class="interp">{{ agreement['解读'] }}</p>
      <p class="interp">{{ agreement['指标口径'] || '以传感器阈值筛查为参照，未经过人工真值复核，不能解释为现场准确率。' }}</p>

      <FrameEvents v-if="result['异常帧对照']?.length" :events="result['异常帧对照']" />
      <EChart v-if="heatOption.series" :option="heatOption" :height="300" />
      <p v-if="result['相关性说明']" class="interp">{{ result['相关性说明'] }}</p>
      <details v-if="result['相关性限制']?.length" class="findings"><summary>部分相关系数未计算（{{result['相关性限制'].length}} 项）</summary>
        <p v-for="message in result['相关性限制']" :key="message">{{message}}</p>
      </details>

      <ul v-if="findings.length" class="findings">
        <li v-for="(f, i) in findings" :key="i">{{ f }}</li>
      </ul>
    </template>
  </template>
</template>

<style scoped>
.tip { padding: 30px; text-align: center; color: var(--c-sub); font-size: var(--font-body); }

.controls { display: flex; align-items: flex-end; gap: 14px; flex-wrap: wrap; margin-bottom: 16px; }
.controls label { display: flex; flex-direction: column; gap: 5px; font-size: var(--font-label); color: var(--c-sub); }
.controls input {
  background: var(--c-surface-2); border: 1px solid var(--c-border); color: var(--c-ink);
  border-radius: 6px; padding: 6px 10px; width: 120px; font-family: inherit;
}
.run {
  background: var(--c-accent); color: #06121c; border: none;
  padding: 8px 18px; border-radius: 6px; font-weight: 600;
}
.run:disabled { opacity: .5; cursor: not-allowed; }
.hint { font-size: var(--font-label); color: var(--c-sub); }

.metrics { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 12px; }
@media (max-width: 900px) { .metrics { grid-template-columns: repeat(2, 1fr); } }
.metric {
  background: var(--c-surface-2); border: 1px solid var(--c-border);
  border-radius: 8px; padding: 10px 13px; display: flex; flex-direction: column; gap: 2px;
}
.m-label { font-size: var(--font-label); color: var(--c-sub); }
.m-val { font-size: 24px; font-weight: 700; color: var(--c-accent); }
.m-val small { font-size: var(--font-label); margin-left: 1px; }
.m-sub { font-size: var(--font-label); color: var(--c-sub); }

.interp {
  font-size: var(--font-label); color: var(--c-sub); margin: 0 0 12px;
  padding: 8px 12px; background: var(--c-surface-2); border-radius: 6px;
  border-left: 2px solid var(--c-accent);
}
.findings { margin: 12px 0 0; padding-left: 18px; font-size: var(--font-label); color: var(--c-sub); }
.findings li { margin: 3px 0; }
</style>
