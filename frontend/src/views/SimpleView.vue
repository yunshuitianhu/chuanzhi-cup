<script setup>
import {ref,computed,watch,nextTick} from 'vue'
import {useRoute} from 'vue-router'
import {useSessionStore} from '../stores/session'
import {useSimpleWorkflow,simpleStepTip} from '../composables/useSimpleWorkflow'
import SimpleStepper from '../components/simple/SimpleStepper.vue'
import SimpleDataEntry from '../components/simple/SimpleDataEntry.vue'
import SimpleResults from '../components/simple/SimpleResults.vue'
import SimpleAIInsight from '../components/simple/SimpleAIInsight.vue'
import SimpleNextActions from '../components/simple/SimpleNextActions.vue'
import ProjectPanel from '../components/ProjectPanel.vue'
import ContextSourceFocus from '../components/ContextSourceFocus.vue'
import '../styles/simple.css'
const store=useSessionStore(),summary=useSimpleWorkflow(store),route=useRoute()
const initialStep=route.hash==='#source-retest'?3:['#source-candidates','#source-comparison'].includes(route.hash)?1:0
const step=ref(initialStep)
const resultsVisited=ref(initialStep===1)
const aiVisited=ref(false)
const aiSection=ref(null)
watch(step,value=>{if(value===1)resultsVisited.value=true;if(value===2)aiVisited.value=true})
function focusSource(context){
  if(context?.kind!=='source_review')return
  const stage=context.selection?.stage
  if(stage==='retest'){step.value=3}
  else if(stage==='candidates'||stage==='comparison'){resultsVisited.value=true;step.value=1}
}
watch(()=>store.simpleChatRequest,async request=>{
  if(store.switchingProject)return
  step.value=2
  aiVisited.value=true
  await nextTick()
  if(step.value!==2||request!==store.simpleChatRequest||store.switchingProject)return
  aiSection.value?.focus({preventScroll:true})
  aiSection.value?.scrollIntoView({block:'start'})
})
// 样例载入会切换项目，保留数据入口直到它发出载入完成事件。
watch(()=>store.workspaceRevision,()=>{
  step.value=0
  aiVisited.value=false
  resultsVisited.value=false
})
watch(()=>store.simpleStepRequest,()=>{
  const target = Math.max(0, Math.min(3, Number(store.simpleStepTarget)||0))
  step.value = target
  if(target===2) aiVisited.value=true
})
const states=computed(()=>[summary.value.hasData?'已载入':'待开始',({idle:'待检测',loading:'检测中',ready:'已完成',stale:'已过期',failed:'失败'})[summary.value.detection],{idle:'待提问',loading:'执行中',ready:'已完成',failed:'失败',partial:'部分完成'}[summary.value.ai],'待人工确认'])
const stepLabels=['导入数据','异常检测','AI 研判','复测建议']
// 从首页“用 S04 仿真样例体验”进入时预选 S04 并在首步提示（不自动载入）。
const preselect=typeof route.query.sample==='string'&&/^S\d{2}$/.test(route.query.sample)?route.query.sample:''
const preselectTip=computed(()=>preselect?`已预选 ${preselect} 仿真样例（尚未载入）。点击「载入样例并检测」后在独立演示项目中载入，不会覆盖已保存作业；也可以改为上传自己的数据。`:'')
const baseTip=computed(()=>simpleStepTip(summary.value,step.value,{
  chatRunning:store.chatRunning,loading:store.loading,hasKey:!!store.config.keys.deepseek}))
const tip=computed(()=>step.value===0&&preselectTip.value&&!store.loading?preselectTip.value:baseTip.value)
</script>
<template><div v-show="!store.switchingProject" class="simple-page" :class="{'step-results': step===1}"><div class="simple-intro"><h1>四步，读懂这段水质记录。</h1><p class="simple-intro-sub">先看监测与规则筛查，再核实证据、安排复测。</p><span class="simple-identity">{{summary.identity}} · 结果按当前项目与数据版本展示</span></div><SimpleStepper :tip="tip" :step="step" :states="states" :labels="stepLabels" @select="step=$event" /><section class="simple-card" aria-live="polite"><ContextSourceFocus :kinds="['source_review']" @focus="focusSource" /><SimpleDataEntry v-if="step===0" @done="step=1" /><SimpleResults v-if="resultsVisited" v-show="step===1" /><div v-show="step===3" class="simple-next-actions-slot"><SimpleNextActions /></div><div v-if="aiVisited" v-show="step===2" ref="aiSection" tabindex="-1" aria-label="AI 研判"><SimpleAIInsight /></div></section><details :key="store.workspaceRevision" class="simple-card"><summary>项目保存、打开与导出</summary><ProjectPanel /></details><details id="simple-help" class="simple-card"><summary>帮助与结果说明</summary><p>无 AI 密钥时，仍可查看规则结果、采样地图与趋势；可在页面顶部「服务配置」填写 DeepSeek Key（仅本次网页会话有效）。预警和聚类是派生线索；仿真样例不代表现实河道污染。专业版提供完整证据及假定参数下的情景模拟。</p><p>两种模式共享项目与会话；切换不会清空数据或聊天草稿。保存项目后可在服务重启时恢复。</p></details></div></template>
