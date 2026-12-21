<script setup>
/**
 * 智能对话页 —— 对应 app.py 的 tab1。
 *
 * 「开始自动分析」会让后端 Agent 自主编排整条工具链（12+6 步 SOP），
 * 与自由对话共用同一套 Function Calling 循环。
 */
import { nextTick, ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import { storeToRefs } from 'pinia'
import { useSessionStore } from '../stores/session'
import { sseHeaders, adoptSessionFrom } from '../api/client'
import { toastErr } from '../composables/useToast'
import Panel from '../components/Panel.vue'
import ChatBubble from '../components/ChatBubble.vue'
import TextQuoteCard from '../components/TextQuoteCard.vue'
import QuestionContextCard from '../components/QuestionContextCard.vue'
import VisualEvidence from '../components/VisualEvidence.vue'
import ContextSourceFocus from '../components/ContextSourceFocus.vue'
import {isQuestionContext,questionContextMatches} from '../utils/questionContext'
import AgentProgress from '../components/AgentProgress.vue'
import InvestigationBoard from '../components/InvestigationBoard.vue'
import { consumeAgentStream } from '../utils/agentStream'
import { createChatScroll } from '../utils/chatScroll'
import ServiceSettings from '../components/ServiceSettings.vue'

const props=defineProps({compact:{type:Boolean,default:false}})
const readingFullscreen=ref(false)
const chatPanel=ref(null)
let readingFocus=null,readingOverflow=''
function toggleReading(event){
  if(!readingFullscreen.value){readingFocus=event?.currentTarget;readingOverflow=document.body.style.overflow;document.body.style.overflow='hidden'}
  else{document.body.style.overflow=readingOverflow;nextTick(()=>readingFocus?.focus())}
  readingFullscreen.value=!readingFullscreen.value
}
function readingKeys(event){
  if(!readingFullscreen.value)return
  if(event.key==='Escape'){event.preventDefault();toggleReading();return}
  if(event.key!=='Tab')return
  const nodes=[...chatPanel.value.$el.querySelectorAll('button:not(:disabled),textarea:not(:disabled),a[href],[tabindex="0"]')].filter(n=>n.getClientRects().length)
  const first=nodes[0],last=nodes.at(-1)
  if((event.shiftKey&&document.activeElement===first)||(!event.shiftKey&&document.activeElement===last)){event.preventDefault();(event.shiftKey?last:first)?.focus()}
}
const store = useSessionStore()
const route = useRoute()
const input = computed({get:()=>store.chatDraft||'',set:value=>{store.chatDraft=value}})
const canAsk = computed(()=>store.ready && !store.loading && !store.switchingProject)
const { chatRunning: running, chatMessages: messages } = storeToRefs(store)
const analysisExpanded = ref(store.questionContext?.kind === 'source_review')
const visionStatus = ref('')
const aiNotice = ref('')
const attachmentBusy = ref(false)
const attachmentError = ref('')
const failedAttachment = ref(null)
const fileInput = ref(null)
const composerEl = ref(null)
const canAttach = computed(()=>!running.value && !store.loading && store.ready && !store.switchingProject)
const selectedKind = computed(()=>store.questionContext?.kind || (store.textQuestions?.pendingMain ? 'text_quote' : ''))
const autoBlockedByScenario = computed(()=>['scenario','source_review'].includes(store.questionContext?.kind))
const autoBlockedMessage = computed(()=>store.questionContext?.kind==='source_review'
  ? '已选择只读来源复核：请直接提问复核，或先移除复核卡再运行自动分析；自动分析不会丢弃当前复核卡。'
  : '已选择情景对照：请直接提问复核，或先移除情景卡再运行自动分析；自动分析不会丢弃当前情景卡。')
const autoBlockedTitle = computed(()=>store.questionContext?.kind==='source_review'
  ? '已选择只读来源复核，请直接提问复核或先移除复核卡'
  : '已选择情景对照，请直接提问复核或先移除情景卡')
const aiConfigured = computed(()=>!store.config?.keys || store.config.keys.deepseek!==false)
const serviceSettings = ref(null)
function ensureAi(){
  if(aiConfigured.value){aiNotice.value='';return true}
  aiNotice.value='未配置服务端模型密钥：可先载入内置示例、查看图表和运行基础筛查；AI 问答与报告需在「服务配置」填写模型 Key（仅本次网页会话有效），或在服务器 .env 配置后重启后端。'
  return false
}
function openServiceSettings(){
  if(!serviceSettings.value)return
  serviceSettings.value.openSettingsFor('deepseek')
}
// 直接在对话页配置密钥后：已配置即清除提示。
watch(aiConfigured, configured => { if(configured) aiNotice.value='' })
async function recheckConfig(){
  try{await store.refreshConfig();if(aiConfigured.value)aiNotice.value=''}
  catch(e){toastErr(`配置检查失败：${e.message}`)}
}
const contextLabels={image_asset:'图片',video_frame:'视频帧',text_quote:'文字',sample:'采样点',time_range:'时间范围',rag_excerpt:'资料片段',scenario:'情景对照',source_review:'只读来源复核'}
const collapsedContext = computed(()=>{
  if(store.questionContext)return {kind:store.questionContext.kind,title:store.questionContext.title,label:contextLabels[store.questionContext.kind]||'来源'}
  const pending=store.textQuestions?.pendingMain
  return pending?{kind:'text_quote',title:pending.title||'所选文字',label:'文字'}:null
})
function removeContext(){
  const wasReview=store.questionContext?.kind==='source_review'
  store.clearQuestionContext(wasReview
    ? '已移除只读来源复核卡；后续普通对话不携带该来源快照，也不经过来源复核输出边界校验；如需继续只读复核请重新带入 AI 复核。'
    : '')
}
function removeCollapsed(){
  if(store.questionContext){removeContext();return}
  if(store.textQuestions?.pendingMain){store.textQuestions.pendingMain=null;store.questionContextNotice=''}
}
const scroller = ref(null)
const clock=ref(Date.now())
const waitingTips = [
  '在「河道模型」里，可以填写实测河宽、水深等参数，再运行模拟。',
  '在「分析图表」的溯源地图上，点一下采样点就能查看该处的监测读数。',
  '选中回答中的一段文字，可以针对原文继续追问。',
  '想下次接着分析？点左侧「保存项目」，就能从已保存的项目继续。',
]
const showWaitingTip = computed(() => {
  const run = store.agentRun
  if (props.compact || store.switchingProject || store.agentConnectionError) return false
  if (run && (run.status !== 'running' || run.stop_requested)) return false
  if (store.chatStreaming) return messages.value.at(-1)?.role !== 'assistant'
  return !!run?.busy
})
const waitingTipStartedAt = ref(Date.now())
watch(showWaitingTip, visible => {
  if (visible) waitingTipStartedAt.value = Date.now()
})
const waitingTip = computed(() => {
  const elapsedMs = Math.max(0, clock.value - waitingTipStartedAt.value)
  return waitingTips[Math.floor(elapsedMs / 8000) % waitingTips.length]
})
const lastRequest=ref(null)
const scrollState = ref({following:true,hasUnseen:false})
const investigationVisited = ref(false)
const investigationDetails = ref(null)
const scrollController = createChatScroll({
  getElement: () => scroller.value,
  hasSelection: () => hasStreamSelection(),
  onChange: state => { scrollState.value = state },
})
function hasStreamSelection() {
  const selection = window.getSelection()
  return !!selection && !selection.isCollapsed && !!scroller.value &&
    (scroller.value.contains(selection.anchorNode) || scroller.value.contains(selection.focusNode))
}
function selectionChanged() { if (hasStreamSelection()) scrollController.pause() }
function readIntent(event) {
  if (event.type === 'wheel' && event.deltaY >= 0) return
  if (event.type === 'keydown' && !['ArrowUp','PageUp','Home'].includes(event.key)) return
  scrollController.pause()
}
async function latest() {
  if (hasStreamSelection()) window.getSelection()?.removeAllRanges()
  await nextTick()
  scrollController.jumpToLatest()
}
function composerKey(event) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault()
    send()
  }
}
function openInvestigation(event) { if (event.target.open) investigationVisited.value = true }
watch(() => [store.selectedInvestigationId,store.investigationRevision], async ([id]) => {
  if (!id || store.switchingProject) return
  const workspace=store.workspaceRevision
  const current=()=>workspace===store.workspaceRevision && !store.switchingProject && id===store.selectedInvestigationId
  investigationVisited.value = true
  await nextTick()
  if (!current()) return
  if (investigationDetails.value) investigationDetails.value.open = true
  await nextTick()
  if (current()) document.getElementById('investigation-board')?.scrollIntoView({block:'start'})
})
async function revealInvestigationBoard() {
  const workspace=store.workspaceRevision
  const current=()=>workspace===store.workspaceRevision && !store.switchingProject && route.hash==='#investigation-board'
  investigationVisited.value = true
  await nextTick()
  if (!current()) return
  if (investigationDetails.value) investigationDetails.value.open = true
  await nextTick()
  if (current()) document.getElementById('investigation-board')?.scrollIntoView({block:'start'})
}
watch(() => route.hash, hash => {
  if (hash === '#investigation-board') revealInvestigationBoard()
}, { immediate: true })
const suggestedQuestions = computed(() => props.compact ? [
  '这段河道的污染情况怎么样？',
  '这段河道的污染最可能来自哪里？',
  '这段河道后续怎么治理？',
] : [
  '这批监测数据有哪些缺测或异常需要复核？',
  '请解释黑臭筛查的判定依据和适用限制。',
  '请根据现有证据建议下一步复测指标。',
])
let timer, polling=false
const elapsed=computed(()=>Math.max(0,(store.agentRun?.elapsed_s||0)+
  (store.agentRun?.busy ? (clock.value-store.agentRunAt)/1000 : 0)))

async function refreshRun() {
  if(polling)return
  polling=true
  try { await store.refreshAgentRun() } catch { /* 进度面板显示状态未知，不能当作完成 */ }
  finally { polling=false }
}
async function stop() {
  try { await store.stopAgentRun() } catch(e) { toastErr(`停止请求未确认：${e.message}`); await refreshRun() }
}
onMounted(()=>{
  document.addEventListener('selectionchange',selectionChanged)
  document.addEventListener('keydown',readingKeys)
  scrollDown()
  refreshRun()
  let ticks=0
  timer=setInterval(()=>{clock.value=Date.now();if(++ticks%2===0 && store.agentRun?.busy)refreshRun()},1000)
})
onUnmounted(()=>{
  clearInterval(timer)
  scrollController.dispose()
  document.removeEventListener('selectionchange',selectionChanged)
  document.removeEventListener('keydown',readingKeys)
  if(readingFullscreen.value)document.body.style.overflow=readingOverflow
})

async function scrollDown() {
  await nextTick()
  scrollController.schedule()
}

async function toggleAnalysis(){
  const top=scroller.value?.scrollTop||0
  analysisExpanded.value=!analysisExpanded.value
  await nextTick()
  if(scroller.value)scroller.value.scrollTop=top
}

async function autoAnalyze() {
  if(autoBlockedByScenario.value){
    aiNotice.value=autoBlockedMessage.value
    return
  }
  if(!ensureAi())return
  return submit('请开始自动分析。',true)
}

async function send() {
  const text = input.value.trim()
  if (!text || running.value || !store.ready || store.loading || !canAsk.value) return
  if(!ensureAi())return
  if(store.textQuestions?.pendingMain){
    try{if(!await store.preparePendingQuote())return}catch(e){toastErr(e.message);return}
  }
  input.value = ''
  visionStatus.value = ['image_asset','video_frame'].includes(selectedKind.value) ? '准备图片' : ''
  return submit(text,false)
}

function autosize(){
  const el=composerEl.value
  if(!el)return
  el.style.height='auto'
  el.style.height=Math.min(140,Math.max(52,el.scrollHeight))+'px'
}
function pickImage(){
  if(!canAttach.value){attachmentError.value='当前任务尚未结束，结束后再添加图片。';return}
  fileInput.value?.click()
}
async function onFileChange(event){
  const file=event.target?.files?.[0]
  if(event.target)event.target.value=''
  if(file)await attachFile(file)
}
async function onPaste(event){
  const items=[...(event.clipboardData?.items||[])]
  const file=items.find(item=>item.kind==='file'&&String(item.type).startsWith('image/'))?.getAsFile()
  if(!file)return
  event.preventDefault()
  await attachFile(file)
}
async function attachFile(file){
  if(!file)return
  if(!String(file.type||'').startsWith('image/')&&!/\.(png|jpe?g|webp|bmp)$/i.test(file.name||'')){
    attachmentError.value='请选择PNG或JPEG等常见图片。';failedAttachment.value=null;return
  }
  if(!canAttach.value){attachmentError.value='当前任务尚未结束，结束后再添加图片。';return}
  attachmentBusy.value=true;attachmentError.value='';failedAttachment.value=null
  visionStatus.value=''
  try{
    await store.attachMedia(file)
    await scrollDown()
  }catch(e){
    attachmentError.value=e.message;failedAttachment.value=file
  }finally{attachmentBusy.value=false}
}
async function retryAttachment(){
  if(failedAttachment.value)await attachFile(failedAttachment.value)
}
async function openSide(){
  if(!store.questionContext)return
  try{await store.openSideThreadForContext(store.questionContext)}
  catch(e){toastErr(e.message)}
}
watch(()=>store.workspaceRevision,()=>{
  analysisExpanded.value=false
  visionStatus.value=''
  attachmentError.value=''
  failedAttachment.value=null
})
watch(input,()=>nextTick(autosize))
watch(()=>store.questionContext?.id,id=>{
  if(!id&&!running.value)visionStatus.value=''
  if(id&&store.questionContext?.kind==='source_review')analysisExpanded.value=true
})

async function retryLast() {
  if(lastRequest.value && !lastRequest.value.auto && lastRequest.value.context_id!==(store.questionContext?.id??null)) {
    if(!input.value.trim())input.value=lastRequest.value.text
    store.questionContextNotice='上次问题的上下文已移除或变化，请核对选择后重新发送。'
    return
  }
  if(lastRequest.value)return submit(lastRequest.value.text,lastRequest.value.auto)
}
async function submit(text,auto) {
  if(running.value || !store.ready || store.loading || (!canAsk.value && !auto))return
  if(!ensureAi())return
  const workspace=store.workspaceRevision, project=store.projectState.current?.id
  const current=()=>workspace===store.workspaceRevision && project===store.projectState.current?.id
  const token=crypto.randomUUID()
  if(auto && store.questionContext){
    aiNotice.value=autoBlockedByScenario.value
      ? autoBlockedMessage.value
      : '已选择来源上下文：请直接提问，或先移除卡片再运行自动分析。'
    return
  }
  const questionContext=auto?null:store.questionContext
  if(questionContext && (!isQuestionContext(questionContext)||!questionContextMatches(questionContext,store))) {
    store.clearQuestionContext('所选上下文已过期，请重新选择后发送。')
    if(!input.value.trim())input.value=text
    return
  }
  lastRequest.value={text,auto,context_id:questionContext?.id??null}
  if(!store.beginAgentStream())return
  messages.value.push({role:'user',content:text,uiRequest:token,...(questionContext?{question_context:questionContext}:{})})
  latest()
  let runId=null, answer=null
  function incomplete() {
    for(const message of messages.value)if(message.uiRequest===token && message.role==='assistant')message.incomplete=true
  }
  try {
    const res = await fetch('/api/agent/chat', {
      method: 'POST',
      headers: sseHeaders(),
      body: JSON.stringify({ message:text, auto, ...(questionContext?{context_id:questionContext.id}:{}) }),
    })
    if (!res.ok || !res.body) {
      const error=await res.json().catch(()=>({}))
      if(questionContext && [404,409,422].includes(res.status) && current()) {
        if(res.status===409&&res.headers?.get('X-Session-Conflict')==='busy')
          store.questionContextNotice='当前任务忙碌，引用和原问题已保留；任务结束后可重新发送。'
        else store.clearQuestionContext('所选来源已失效，请重新选择；原问题已保留。')
        if(!input.value.trim())input.value=text
      }
      throw new Error(error.detail || `HTTP ${res.status}`)
    }
    adoptSessionFrom(res)
    runId=res.headers.get('X-Agent-Run-Id')
    if(current())store.agentActiveId=runId
    await consumeAgentStream(res.body,async(event,payload)=>{
      if(!current())return
      if(runId && payload.run_id && runId!==payload.run_id)throw new Error('收到其它任务的事件，请核对当前任务')
      runId ||= payload.run_id
      store.agentActiveId=runId
      if(payload.progress)store.adoptAgentRun(payload.progress)
      if(event==='tool') {
        messages.value.push({role:'tool',content:`开始：${payload.name}`,uiRequest:token})
        answer=null
      } else if(event==='tool_done') {
        messages.value.push({role:payload.ok?'tool':'error',uiRequest:token,
          content:`${payload.name}：${payload.status==='skipped'?'已跳过':payload.ok?'完成':'失败，等待后续处理'}`})
        answer=null
      } else if(event==='vision') {
        const images=Array.isArray(payload.images)?payload.images:[]
        if(payload.status==='sent'){
          visionStatus.value=images.length>1?`已发送 ${images.length} 张图片`:'已发送图片'
          messages.value.push({role:'tool',uiRequest:token,
            content:`图片已发送给模型查看：${images.map(image=>image.label||'图片').join('、')||'本轮图片'}`})
        }else{
          visionStatus.value='图片未读取成功'
          const reason=(Array.isArray(payload.errors)?payload.errors:[payload.error]).filter(Boolean).join('；')
          messages.value.push({role:'error',uiRequest:token,
            content:`图片没有读取成功：${reason||'未知原因'}。可以重试读取图片。`})
        }
        answer=null
      } else if(event==='delta') {
        if(!answer) {
          messages.value.push({role:'assistant',content:'',run_id:runId,uiRequest:token,...(questionContext?{question_context:questionContext}:{})})
          answer=messages.value[messages.value.length-1]
        }
        answer.content+=payload.text || ''
      } else if(event==='done') {
        if(payload.status==='succeeded') {
          if(questionContext)store.clearQuestionContextById(questionContext.id)
          lastRequest.value=null
        } else {
          incomplete()
          if(!auto&&store.questionContext?.kind==='source_review'&&!input.value.trim())input.value=text
          messages.value.push({role:'error',uiRequest:token,content:payload.status==='cancelled'
            ? '本轮已停止。已完成的部分分析可保留；重新分析会从当前数据重新取证。'
            : '本轮未完整完成，请查看失败或缺失步骤后重新分析。'})
        }
      } else if(event==='error') {
        if(visionStatus.value==='准备图片')visionStatus.value='图片发送状态未知'
        incomplete()
        if(!auto&&store.questionContext?.kind==='source_review'&&!input.value.trim())input.value=text
        messages.value.push({role:'error',content:payload.message || '本轮执行失败',uiRequest:token})
      }
      scrollDown()
    })
  } catch (e) {
    if(current()) {
      incomplete()
      messages.value.push({role:'error',content:`${e.message}；请核对任务状态后重试。`,uiRequest:token})
      // 请求失败时保留原问题，避免用户重新输入；自动分析不把内部提示写回输入框。
      if(!auto && !input.value.trim())input.value=text
      toastErr(e.message)
    }
  } finally {
    if(current()) {
      store.chatStreaming=false
      store.agentActiveId=null
      running.value=true // 收到服务端状态前，不将连接关闭解释为可重新执行
      await refreshRun()
      await store.refreshStatus().catch(()=>{store.agentConnectionError='连接中断，尚未核实任务与数据状态。'})
    }
  }
}

</script>

<template>
  <Panel ref="chatPanel" id="image-asset" class="chat-workspace" :class="{'compact-chat':compact,'reading-fullscreen':readingFullscreen}" :role="readingFullscreen?'dialog':undefined" :aria-modal="readingFullscreen?'true':undefined" :aria-label="readingFullscreen?'AI 研判全屏阅读':undefined" :title="compact?'AI 研判':'智能对话'" dense>
    <template #actions>
      <button v-if="compact" type="button" class="info-toggle" :aria-pressed="readingFullscreen" @click="toggleReading">{{readingFullscreen?'退出全屏':'全屏阅读'}}</button>
      <button type="button" class="info-toggle" :aria-expanded="analysisExpanded" aria-controls="chat-analysis-info" @click="toggleAnalysis">{{ analysisExpanded ? '收起分析信息' : '分析信息' }}</button>
      <button v-if="store.questionContext && ['video_frame','image_asset','text_quote','source_review'].includes(store.questionContext.kind)" type="button" class="info-toggle side-ask" :disabled="running || store.loading" @click="openSide">侧边追问</button>
      <button v-if="!compact" class="primary" :disabled="!store.canAnalyze || !store.ready || store.loading || running || autoBlockedByScenario" :title="autoBlockedByScenario ? autoBlockedTitle : ''" :aria-busy="running" @click="autoAnalyze">
        <svg aria-hidden="true" viewBox="0 0 20 20"><path d="m10 2 1.8 5.7L18 10l-6.2 2.3L10 18l-1.8-5.7L2 10l6.2-2.3Z" /></svg>
        {{ store.sideRunning ? '侧边问答进行中…' : running ? '分析中…' : '开始自动分析' }}
      </button>
    </template>
    <ContextSourceFocus :kinds="['image_asset']" />
    <div v-if="!analysisExpanded && collapsedContext" class="context-line" aria-label="当前选择">
      <span class="context-kind">{{ collapsedContext.label }}</span>
      <span class="context-name" :title="collapsedContext.title">{{ collapsedContext.title }}</span>
      <button type="button" class="context-remove" aria-label="移除当前选择" @click="removeCollapsed">移除</button>
    </div>
    <p v-if="!compact && autoBlockedByScenario" class="tip warning" role="status">已选择情景对照：自动分析已停用，请直接提问复核，或先移除情景卡后再运行自动分析。</p>
    <p v-if="store.questionContextNotice" class="tip warning" role="status">{{store.questionContextNotice}}</p>
    <div id="chat-analysis-info"><div v-if="analysisExpanded" class="analysis-info">
      <div class="context-strip" aria-label="详细分析上下文">
        <span class="project-tag">{{ store.projectState.current?.name || '临时巡航会话' }}</span>
        <span>{{ store.status.has_data ? store.status.rows + ' 条记录' : '未载入监测表' }}<template v-if="store.status.data_filename"> · {{ store.status.data_filename }}</template></span>
        <span v-if="store.status.video_frames">{{ store.status.video_frames }} 帧<template v-if="store.status.video_filename"> · {{ store.status.video_filename }}</template></span>
        <span v-else>未载入视频</span>
        <span>目标 {{ store.config.target_water_class }} 类</span>
        <span>分析版本 {{ store.status.analysis_revision ?? 0 }} · 结果版本 {{ store.status.results_revision ?? 0 }}</span>
        <span v-if="store.status.data_identity?.kind==='synthetic'" class="data-kind">仿真数据</span>
      </div>
      <TextQuoteCard v-if="store.textQuestions?.pendingMain" :quote="store.textQuestions.pendingMain" removable @remove="store.textQuestions.pendingMain=null;store.questionContextNotice=''" />
      <QuestionContextCard v-if="store.questionContext" :context="store.questionContext" removable @remove="removeContext" />
      <VisualEvidence v-if="store.questionContext && ['video_frame','image_asset'].includes(store.questionContext.kind)"
        :context="store.questionContext" :disabled="running || store.loading || store.switchingProject" collapsed />
      <p v-if="!store.status.has_data && !store.questionContext" class="tip">从「项目与数据」载入监测表，或选择一段实际检索的资料、粘贴一张截图进行提问。</p>
      <p v-if="store.status.analysis_status === 'stale'" class="tip warning">检测或视频结果已更新，下方为历史对话；重新分析后可生成当前报告。</p>
      <p v-else-if="store.status.detection_outdated" class="tip warning">历史检测使用旧版证据口径，请重新分析。下方文字尚未按当前数据和走航时空限制复核。</p>
    </div></div>
    <div id="agent-progress"><AgentProgress :run="store.agentRun" :elapsed="elapsed" :connection-error="store.agentConnectionError" @stop="stop" @sync="refreshRun" /></div>
    <button v-if="lastRequest && !running && store.agentRun?.status!=='succeeded'" class="retry" @click="retryLast">从当前数据重新执行上一请求</button>
    <div class="conversation">
      <div ref="scroller" class="stream" role="region" aria-label="分析对话与报告" tabindex="0"
        @scroll.passive="scrollController.onScroll" @wheel.passive="readIntent" @keydown="readIntent" @pointerdown="readIntent" @touchstart.passive="readIntent">
        <div v-if="!messages.length" class="placeholder">
          <span class="eyebrow">河道研判工作台</span>
          <h3>从一个具体问题开始</h3>
          <p>查看异常、解释指标，或粘贴一张截图询问画面内容。</p>
          <div class="suggestions"><button v-for="question in suggestedQuestions" :key="question" :disabled="!canAsk || running" @click="input=question">{{ question }}<span aria-hidden="true">↗</span></button></div>
        </div>
        <ChatBubble v-for="(m, i) in messages" :key="i" :role="m.role" :content="m.content" :incomplete="m.incomplete" :evidence="m.evidence" :vision="m.vision" :question-context="m.question_context" :text-source="m.role==='assistant'?(m.text_source_id?{kind:'message',message_id:m.text_source_id}:m.run_id?{kind:'message',run_id:m.run_id}:null):null" @rendered="scrollDown" />
      </div>
      <div v-if="showWaitingTip" class="waiting-tip">
        <span class="waiting-tip-label">使用提示</span>
        <p>{{ waitingTip }}</p>
      </div>
      <div class="reading-controls"><span>{{ compact&&!readingFullscreen ? '全文阅读 · 使用页面滚动' : scrollState.following ? '跟随最新内容' : '已暂停跟随，可继续阅读' }}</span><button v-if="!scrollState.following" type="button" class="latest" @click="latest">{{ scrollState.hasUnseen ? '有新内容 · 回到最新' : '回到最新' }} <span aria-hidden="true">↓</span></button></div>
    </div>
    <p v-if="aiNotice" class="tip warning" role="alert" data-ai-notice>{{aiNotice}} <button v-if="!compact" type="button" class="retry" @click="openServiceSettings">立即配置</button> <button type="button" class="retry" @click="recheckConfig">刷新配置状态</button></p>
    <ServiceSettings v-if="!compact" ref="serviceSettings" variant="inline" :ready="store.ready" />
    <form class="composer" @submit.prevent="send">
      <textarea ref="composerEl" aria-label="向水质分析助手提问" v-model="input" rows="2" :disabled="!canAsk || !store.ready || store.loading || running"
        :placeholder="selectedKind==='source_review' ? '核对当前只读复核卡片后，输入或修改复核问题；点击确认发送才会请求模型…' : selectedKind==='image_asset' ? '说说你想从这张图片了解什么…' : '描述你想了解的异常、指标或证据…'" @keydown="composerKey" @input="autosize" @paste="onPaste"></textarea>
      <div class="composer-actions">
        <div class="composer-tools">
          <button type="button" class="attach" :disabled="!canAttach" :title="canAttach ? '添加或粘贴一张截图' : '当前任务结束后可添加图片'" @click="pickImage">图片</button>
          <input ref="fileInput" type="file" accept="image/png,image/jpeg,image/webp,image/bmp" hidden @change="onFileChange">
          <button v-if="attachmentBusy" type="button" class="attach" disabled>正在读取图片…</button>
          <button v-else-if="failedAttachment" type="button" class="attach retry-attach" @click="retryAttachment">重试读取图片</button>
          <span class="keyboard-hint">Enter 发送 · Shift+Enter 换行 · 可粘贴截图</span>
        </div>
        <span v-if="attachmentError" class="attach-error" role="alert">{{attachmentError}}</span>
        <button type="submit" :disabled="!input.trim() || running || !store.ready || store.loading || !canAsk">{{selectedKind==='source_review'?'确认发送复核问题':'发送'}} <span aria-hidden="true">↑</span></button>
      </div>
    </form>
  </Panel>
  <Panel v-if="!compact" class="followup-workspace" title="排查与复测" subtitle="保存候选假设、核对依据和人工复测记录">
    <details id="task-entry" ref="investigationDetails" class="investigation-details" @toggle="openInvestigation"><summary>查看或新建排查任务</summary><InvestigationBoard v-if="investigationVisited" /></details>
  </Panel>
</template>
<style scoped>
.primary{display:inline-flex;align-items:center;gap:8px;background:var(--c-accent);color:#07222f;border:1px solid transparent;padding:10px 16px;border-radius:var(--radius-sm);font-weight:650;font-size: var(--font-body);min-height:42px}.primary svg{width:17px;height:17px;fill:none;stroke:currentColor;stroke-width:1.4}.primary:disabled{opacity:.45;cursor:not-allowed}
.context-strip{flex-shrink:0;border-bottom:1px solid var(--c-border-soft);margin-bottom:8px;display:flex;flex-wrap:wrap;align-items:center;gap:8px 16px;color:var(--c-sub);font-size: var(--font-body);padding-bottom:6px}.project-tag{color:var(--c-ink);font-weight:600;max-width:100%;overflow-wrap:anywhere}.data-kind{color:#73d5be;border:1px solid #2d635a;border-radius:5px;padding:1px 6px}
.info-toggle{margin-left:auto;flex-shrink:0;border:1px solid var(--c-border);background:var(--c-surface-2);color:var(--c-ink);border-radius:20px;padding:3px 10px;font:inherit;font-size: var(--font-label);min-height:26px;white-space:nowrap}
.info-toggle+.info-toggle{margin-left:0}
.info-toggle:disabled{opacity:.5}
.info-toggle[aria-expanded=true]{border-color:var(--c-accent);color:var(--c-accent)}
.context-line{flex-shrink:0;display:flex;align-items:center;gap:8px;min-height:28px;padding:2px 0;font-size: var(--font-label);color:var(--c-sub);min-width:0}
.context-kind{flex-shrink:0;color:var(--c-accent);border:1px solid var(--c-border);border-radius:10px;padding:0 7px;font-size: var(--font-label);line-height:20px}
.context-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--c-ink)}
.context-remove{margin-left:auto;flex-shrink:0;border:0;background:transparent;color:var(--c-sub);font:inherit;font-size: var(--font-label);padding:3px 4px;min-height:24px}
.analysis-info{flex-shrink:0;max-height:40vh;overflow:auto;overscroll-behavior:contain;border-bottom:1px solid var(--c-border-soft);margin-bottom:6px;padding-bottom:8px;min-height:0}
.tip{margin:0 0 16px;padding:12px 14px;background:var(--c-surface-2);border-radius:var(--radius-sm);color:var(--c-sub);font-size: var(--font-body)}.warning{border-left:3px solid var(--sev-mild)}
.conversation{position:relative;display:flex;flex-direction:column;flex:1;min-height:0}.stream{flex:1;min-height:0;max-height:none;overflow-y:auto;overscroll-behavior:contain;scrollbar-gutter:stable;padding:6px 12px 20px 2px;display:flex;flex-direction:column;gap:28px;overflow-anchor:none}
.reading-controls{display:flex;align-items:center;justify-content:space-between;gap:12px;min-height:30px;padding:2px;color:var(--c-sub);font-size: var(--font-label)}.latest{white-space:nowrap;border:1px solid var(--c-border);border-radius:20px;background:var(--c-surface-2);color:var(--c-ink);padding:5px 12px;font-size: var(--font-label);min-height:30px}
.waiting-tip{display:flex;align-items:baseline;gap:12px;flex-shrink:0;margin:4px 0 8px;padding:9px 12px;border:1px solid var(--c-border);border-left:2px solid var(--c-accent);border-radius:8px;background:var(--c-surface-2);font-size:var(--font-label);line-height:1.5}
.waiting-tip-label{flex-shrink:0;color:var(--c-accent);font-weight:600}
.waiting-tip p{margin:0;color:var(--c-ink);min-width:0}
.placeholder{padding:38px 12px;max-width:620px;width:100%;margin:auto;color:var(--c-sub)}.eyebrow{font-size: var(--font-label);letter-spacing:.12em;color:var(--c-accent)}.placeholder h3{font-size: 27px;font-weight:600;color:var(--c-ink);margin:8px 0}.placeholder p{font-size: var(--font-content);margin:0 0 24px;line-height:1.8}
.suggestions{display:grid;gap:8px}.suggestions button{text-align:left;padding:12px 14px;border:1px solid var(--c-border);border-radius:var(--radius-sm);background:transparent;color:var(--c-ink);font-size: var(--font-body);display:flex;align-items:center;justify-content:space-between;gap:12px;line-height:1.6}.suggestions button:hover:not(:disabled){border-color:var(--c-accent);background:var(--c-surface-2)}.suggestions button:disabled{opacity:.45}
.composer{margin-top:6px;border:1px solid var(--c-border);border-radius:var(--radius-md);background:var(--c-surface-2);padding:5px 10px;transition:border-color var(--duration-fast)}.composer:focus-within{border-color:var(--c-accent);box-shadow:0 0 0 2px #7cd4eb12}.composer textarea{display:block;resize:none;width:100%;min-height:52px;max-height:140px;overflow-y:auto;background:transparent;border:0;outline:0;color:var(--c-ink);padding:4px;font:inherit;font-size: var(--font-content);line-height:1.65}.composer-actions{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}.composer-tools{display:flex;align-items:center;gap:8px;min-width:0;flex-wrap:wrap}.keyboard-hint{font-size: var(--font-label);color:var(--c-sub)}.attach{background:transparent;color:var(--c-sub);border:1px solid var(--c-border);border-radius:6px;padding:4px 10px;font:inherit;font-size: var(--font-label);min-height:30px}.attach:hover:not(:disabled){border-color:var(--c-accent);color:var(--c-ink)}.attach:disabled{opacity:.5}.attach-error{color:#ffb7a7;font-size: var(--font-label);flex-basis:100%;order:3;margin:0}
.composer button{display:flex;align-items:center;gap:12px;background:var(--c-accent);color:#07222f;border:0;padding:6px 15px;border-radius:var(--radius-sm);font-weight:650;min-height:32px}.composer button:disabled{opacity:.4;cursor:not-allowed}
.investigation-details>summary{cursor:pointer;color:var(--c-ink);font-size: var(--font-body);padding:2px 0}.investigation-details[open]>summary{margin-bottom:18px}.retry{margin-bottom:12px;border:1px solid var(--c-border);background:var(--c-surface-2);color:var(--c-ink);border-radius:var(--radius-sm);padding:8px 12px}
@media(max-width:600px){.stream{gap:16px;padding-right:2px}.context-strip{gap:6px 12px}.primary{min-height:40px;padding:8px 12px}.placeholder{padding:24px 4px}.placeholder h3{font-size: 24px}.keyboard-hint{font-size: var(--font-label)}.reading-controls{font-size: var(--font-label)}.latest{font-size: var(--font-label)}}

/* 工作区高度跟随视口；正文 flex:1 且 min-height:0，不再用 580px 固定高度撑坏矮屏。 */
.chat-workspace{display:flex;flex-direction:column;height:calc(100dvh - 122px);min-height:0}
.chat-workspace > :deep(.head){flex-shrink:0;padding:10px 20px}
.chat-workspace > :deep(.body){display:flex;flex-direction:column;flex:1;min-height:0;overflow:hidden;padding:8px 20px 10px}
.chat-workspace :deep(.progress){flex-shrink:0}
.retry,.reading-controls,.composer{flex-shrink:0}
@media(max-width:1023px){.chat-workspace{height:calc(100dvh - 104px)}}
@media(max-width:600px){.chat-workspace{height:calc(100dvh - 96px)}.chat-workspace > :deep(.head),.chat-workspace > :deep(.body){padding:8px 14px}.conversation{min-height:0}.keyboard-hint{display:none}.info-toggle{padding:5px 10px}}
@media(max-height:520px){.chat-workspace{height:calc(100dvh - 88px)}.chat-workspace > :deep(.head){padding:4px 14px}.chat-workspace > :deep(.body){padding:4px 14px;position:relative}.info-toggle{min-height:26px;padding:3px 10px}.conversation{min-height:0}.placeholder{display:none}.reading-controls{min-height:26px;padding:2px}.composer{padding:5px 8px}.composer textarea{min-height:40px;max-height:96px}.analysis-info{position:absolute;left:0;right:0;top:36px;bottom:0;max-height:none;margin:0;padding:10px 14px;background:var(--c-surface);border-top:1px solid var(--c-border);z-index:6}}
.chat-workspace.compact-chat{height:auto;max-height:none;min-height:780px}
.compact-chat:not(.reading-fullscreen)>:deep(.body){overflow:visible}
.compact-chat:not(.reading-fullscreen) .conversation{min-height:420px;flex:auto}
.compact-chat:not(.reading-fullscreen) .stream{overflow:visible;flex:auto;max-height:none}
.chat-workspace.reading-fullscreen{position:fixed;inset:12px;z-index:3000;height:calc(100dvh - 24px);min-height:0;max-height:none;background:#12232f;box-shadow:0 0 0 100vmax #061019c9}
@media(max-width:600px){.chat-workspace.reading-fullscreen{inset:0;height:100dvh;border-radius:0}.compact-chat .stream{padding-right:2px}}
</style>
