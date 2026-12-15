<script setup>
defineProps({step:Number,states:Array,tip:String});defineEmits(['select'])
const labels=['导入数据','异常检测','AI 研判','复测建议']
</script>
<template>
  <nav class="simple-steps" aria-label="分析步骤">
    <button v-for="(label,i) in labels" :id="i===0?'simple-data':'simple-step-'+i" :key="label" :aria-current="step===i?'step':undefined" @click="$emit('select',i)">
      <span>0{{i+1}}</span><strong>{{label}}</strong><small>{{states[i]}}</small>
    </button>
  </nav>
  <p v-if="tip" class="step-tip" role="status">{{tip}}</p>
</template>
<style scoped>
.step-tip{border-left:3px solid var(--c-accent);padding:4px 14px;color:var(--c-ink);line-height:1.7;margin:12px 0 18px}
</style>
