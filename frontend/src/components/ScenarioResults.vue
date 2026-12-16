<script setup lang="ts">
import { scenarioVerdictLabel } from '../utils/sourceLabels'
interface Observation {
  record_id: number
  chainage_m: number
  time_h: number
  measured_mgL: number
}
interface Scenario {
  label: string
  requested_m: number | null
  effective_m: number | null
  rmse_mgL: number
  gain_mgL: number
  within: boolean | null
  worst: Observation & { simulated_mgL: number }
}
interface Comparison {
  comparison_id?: string
  verdict: string
  matched: number
  constituent: 'ammonia' | 'do'
  pollutant_type: 'ammonia' | 'cbod'
  load_kg: number
  source_start_h: number
  duration_min: number
  tolerance_mgL: number
  scenarios: Scenario[]
  contrast: (Observation & { spread_mgL: number, values: {label:string, mgL:number}[] }) | null
}
defineProps<{data: Comparison}>()
const fmt = (n:number) => Number(n.toPrecision(5)).toString()
</script>

<template>
  <div class="results">
    <p role="status" class="verdict"><strong>{{ data.verdict }}</strong></p>
    <p>{{ data.constituent==='do'?'溶解氧':'氨氮' }} · {{ data.matched }} 条配准观测 · 容限 {{ data.tolerance_mgL }} mg/L</p>
    <p>有源情景均排放{{ data.pollutant_type==='cbod'?' CBOD':'氨氮' }} {{ data.load_kg }} kg，从第 {{ data.source_start_h }} 小时起，持续 {{ data.duration_min }} 分钟。</p>
    <div class="scroll" role="region" aria-label="情景误差对照" tabindex="0">
      <table>
        <thead><tr><th>情景</th><th>输入位置 → 模型计算位置（m）</th><th>平均误差 RMSE（mg/L）</th><th>比零负荷少多少误差（mg/L）</th><th>结论</th><th>差距最大记录：观测 → 模型（mg/L）</th></tr></thead>
        <tbody><tr v-for="s in data.scenarios" :key="s.label">
          <th>{{ s.label }}</th>
          <td data-label="输入位置 → 模型计算位置（m）">{{ s.effective_m===null?'—':s.requested_m+' → '+fmt(s.effective_m) }}</td>
          <td data-label="平均误差 RMSE（mg/L）">{{ fmt(s.rmse_mgL) }}</td>
          <td data-label="比零负荷少多少误差（mg/L）">{{ s.requested_m===null?'—':fmt(s.gain_mgL) }}</td>
          <td data-label="结论" :class="{within:s.within}" :title="s.within===null||s.within===undefined?'未判定':(s.within?'within_tolerance':'exceeds_tolerance')">{{ scenarioVerdictLabel(s) }}</td>
          <td data-label="差距最大记录：观测 → 模型（mg/L）">#{{ s.worst.record_id }} · {{ fmt(s.worst.measured_mgL) }} → {{ fmt(s.worst.simulated_mgL) }}</td>
        </tr></tbody>
      </table>
    </div>
    <p>浓度与误差单位均为 mg/L。负的“少多少误差”表示误差增大。零负荷保留原背景和反应过程；结论只表示是否在用户设定的容限内。</p>
    <div v-if="data.contrast" class="contrast">
      <strong>优先复核记录 #{{ data.contrast.record_id }}</strong>
      <p>距上游起算位置 {{ fmt(data.contrast.chainage_m) }} m · 模拟开始后 {{ fmt(data.contrast.time_h) }} h · 观测 {{ fmt(data.contrast.measured_mgL) }} mg/L</p>
      <span v-for="v in data.contrast.values" :key="v.label">{{ v.label }} {{ fmt(v.mgL) }} mg/L</span>
      <p>该处预测差距最大，为 {{ fmt(data.contrast.spread_mgL) }} mg/L。多组符合时仅比较容限内情景，否则比较全部情景。</p>
    </div>
    <p v-else>所比较的情景在有效观测位置没有预测差异。请核对排放开始时间和采样范围。</p>
    <p>结果仅供当前页面复核。容限由用户设定，未做独立留出验证，不能据此确认真实来源或责任。</p>
  </div>
</template>

<style scoped>
.results { margin-top:14px; font-variant-numeric:tabular-nums; }
strong, th { color:var(--c-ink); }
.scroll { overflow:auto; }
table { width:100%; border-collapse:collapse; white-space:nowrap; }
th,td { text-align:left; padding:8px; border-bottom:1px solid var(--c-border); }
.within { color:var(--c-accent); font-weight:600; }
.contrast { padding:12px 16px; background:var(--c-surface-2); border-radius:8px; }
span { display:inline-block; margin-right:16px; }
@media (max-width:760px) {
  table,tbody,tr,th,td { display:block; white-space:normal; overflow-wrap:anywhere; }
  thead { position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%); }
  tr { margin:12px 0; border:1px solid var(--c-border); border-radius:8px; }
  th { background:var(--c-surface-2); }
  td { display:flex; flex-wrap:wrap; justify-content:space-between; gap:0 8px; border:0; padding:4px 8px; }
  td::before { content:attr(data-label); color:var(--c-sub); font-weight:400; }
}
</style>
