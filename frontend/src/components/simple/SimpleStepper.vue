<script setup>
defineProps({step:Number,states:Array,tip:String,labels:{type:Array,default:()=>['导入数据','异常检测','AI 研判','复测建议']}});defineEmits(['select'])
</script>
<template>
  <nav class="simple-steps" :data-step="step" aria-label="分析步骤">
    <button v-for="(label,i) in labels" :id="i===0?'simple-data':'simple-step-'+i" :key="label" :aria-current="step===i?'step':undefined" :aria-label="'第 '+(i+1)+' / '+labels.length+' 步 '+label+'：'+states[i]" @click="$emit('select',i)">
      <span>0{{i+1}}</span><strong>{{label}}</strong><small>{{states[i]}}</small>
    </button>
    <p class="simple-step-compact" aria-hidden="true">第 {{step+1}} / {{labels.length}} 步 · {{labels[step]}}<small>{{states[step]}}</small></p>
  </nav>
  <p v-if="tip" class="step-tip" role="status">{{tip}}</p>
</template>
<style scoped>
.step-tip{border-left:3px solid var(--c-accent);padding:4px 14px;color:var(--c-ink);line-height:1.7;margin:10px 0 14px}
.simple-step-compact{display:none}
/* 手机与大字模式：收成单行进度，首屏留给结果摘要与主操作；展开步骤仍可点其他卡片？单行下点进度回到完整步骤。 */
@media(max-width:600px){
  .simple-steps{display:block;margin:8px 0 16px}
  .simple-steps button{display:none}
  .simple-step-compact{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:0;padding:12px 14px;background:#122735;border:1px solid #315365;border-radius:10px;color:var(--c-ink);font-weight:600;line-height:1.5}
  .simple-step-compact small{font-size:var(--font-small);color:var(--c-accent);font-weight:500}
}
:global(html[data-text-size="large"]) .simple-steps{display:block;margin:8px 0 16px}
:global(html[data-text-size="large"]) .simple-steps button{display:none}
:global(html[data-text-size="large"]) .simple-step-compact{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:0;padding:12px 14px;background:#122735;border:1px solid #315365;border-radius:10px;color:var(--c-ink);font-weight:600;line-height:1.5}
</style>
