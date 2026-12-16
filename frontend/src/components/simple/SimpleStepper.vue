<script setup>
import { ref, watch } from 'vue'
const props = defineProps({step:Number,states:Array,tip:String,labels:{type:Array,default:()=>['导入数据','异常检测','AI 研判','复测建议']}});defineEmits(['select'])
// 手机/大字模式默认收成单行进度，但保留可点击/可键盘聚焦的“切换步骤”按钮，展开后四步均可点。
const expanded = ref(false)
watch(() => props.step, () => { expanded.value = false })
</script>
<template>
  <nav class="simple-steps" :data-step="step" :class="{ 'steps-expanded': expanded }" aria-label="分析步骤">
    <button v-for="(label,i) in labels" :id="i===0?'simple-data':'simple-step-'+i" :key="label" :aria-current="step===i?'step':undefined" :aria-label="'第 '+(i+1)+' / '+labels.length+' 步 '+label+'：'+states[i]" @click="$emit('select',i)">
      <span>0{{i+1}}</span><strong>{{label}}</strong><small>{{states[i]}}</small>
    </button>
    <div class="simple-step-row">
      <p class="simple-step-compact" aria-live="polite">第 {{step+1}} / {{labels.length}} 步 · {{labels[step]}}<small class="step-state">{{states[step]}}</small></p>
      <button type="button" class="simple-step-toggle" :aria-expanded="expanded" aria-controls="simple-step-list" @click="expanded=!expanded">{{ expanded ? '收起步骤' : '切换步骤' }}</button>
    </div>
  </nav>
  <p v-if="tip" class="step-tip" role="status">{{tip}}</p>
</template>
<style scoped>
.step-tip{border-left:3px solid var(--c-accent);padding:4px 14px;color:var(--c-ink);line-height:1.7;margin:10px 0 14px}
.simple-step-compact{display:none}
/* 手机与大字模式：收成单行进度，首屏留给结果摘要与主操作；展开步骤仍可点其他卡片？单行下点进度回到完整步骤。 */
@media(max-width:600px){
  .simple-steps{display:block;margin:8px 0 16px}
  .simple-steps button:not(.simple-step-toggle){display:none}
  .simple-step-row{display:flex;align-items:center;gap:8px;margin:0;padding:6px 10px 6px 14px;background:#122735;border:1px solid #315365;border-radius:10px}
  .simple-step-toggle{display:inline-flex;align-items:center;min-height:36px;padding:4px 12px;background:#1a3242;color:var(--c-ink);border:1px solid #426071;border-radius:7px;font:inherit;cursor:pointer;white-space:nowrap}
  .simple-steps.steps-expanded button:not(.simple-step-toggle){display:flex;flex-direction:column;text-align:left;gap:2px;margin:0;padding:8px 12px;background:#122735;border:1px solid #315365;border-radius:10px;color:#adc3ce;cursor:pointer}
  .simple-steps.steps-expanded button[aria-current]{background:#c2e5df;color:#18343c;border-color:#c2e5df}
  .simple-steps.steps-expanded{grid-template-columns:repeat(2,minmax(0,1fr));display:grid}
  .simple-steps.steps-expanded .simple-step-row{grid-column:1/-1}
  .simple-step-compact{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:2px 8px;margin:0;flex:1;min-width:0;color:var(--c-ink);font-weight:600;line-height:1.5}
  .simple-step-compact .step-state{font-size:var(--font-small);color:var(--c-accent);font-weight:500;white-space:nowrap}
}
/* 大字模式：与手机一致只显示单行进度 + “切换步骤”；展开时才显示 4 张步骤卡（不再与切换按钮同时出现）。 */
:global(html[data-text-size="large"] .simple-steps) {display:block;margin:8px 0 12px}
:global(html[data-text-size="large"] .simple-steps button:not(.simple-step-toggle)) {display:none}
:global(html[data-text-size="large"] .simple-step-row) {display:flex;align-items:center;gap:8px;margin:0;padding:6px 10px 6px 14px;background:#122735;border:1px solid #315365;border-radius:10px}
:global(html[data-text-size="large"] .simple-step-compact) {display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:2px 8px;margin:0;flex:1;min-width:0;color:var(--c-ink);font-weight:600;line-height:1.5}
:global(html[data-text-size="large"] .simple-step-compact .step-state) {font-size:var(--font-small);color:var(--c-accent);font-weight:500;white-space:nowrap}
:global(html[data-text-size="large"] .simple-step-toggle) {display:inline-flex;align-items:center;min-height:40px;padding:4px 12px;background:#1a3242;color:var(--c-ink);border:1px solid #426071;border-radius:7px;font:inherit;cursor:pointer;white-space:nowrap}
:global(html[data-text-size="large"] .simple-steps.steps-expanded) {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
:global(html[data-text-size="large"] .simple-steps.steps-expanded button:not(.simple-step-toggle)) {display:flex;margin:0;padding:10px 14px;text-align:left;flex-direction:column;gap:2px;background:#122735;border:1px solid #315365;border-radius:10px;color:#adc3ce;cursor:pointer}
:global(html[data-text-size="large"] .simple-steps.steps-expanded button[aria-current]) {background:#c2e5df;color:#18343c;border-color:#c2e5df}
:global(html[data-text-size="large"] .simple-steps.steps-expanded .simple-step-row) {grid-column:1/-1}
</style>
