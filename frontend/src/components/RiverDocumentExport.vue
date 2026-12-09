<script setup>
/**
 * 河道分析文档导出。
 *
 * 这里只负责读取当前会话的河道结果并触发下载；真正的数据快照、排版和
 * 边界说明都在后端 `backend/river_document.py` 生成，前端不拼报告正文。
 */
import { computed, onMounted, ref } from 'vue'
import { api, errorMessage } from '../api/client'
import { useSessionStore } from '../stores/session'
import { toastErr, toastOk } from '../composables/useToast'
import { riverDocumentFilename } from '../utils/riverDocument'

const store = useSessionStore()
const busy = ref(false)
const checking = ref(false)
const loadError = ref('')

const riverUi = computed(() => store.projectState.river_ui || {})
const init = computed(() => (riverUi.value.init && typeof riverUi.value.init === 'object' ? riverUi.value.init : null))
const hasAnalysis = computed(() => !!init.value)
const riverName = computed(() => init.value?.河道名称
  || riverUi.value.form?.river_name
  || store.riverForm?.river_name
  || '河道')
const stateText = computed(() => {
  if (!hasAnalysis.value) return '当前会话尚无河道模型结果。'
  const steps = []
  if (riverUi.value.hydro) steps.push('水动力已完成')
  if (riverUi.value.pollution) steps.push('污染事件已完成')
  return `${riverName.value} · ${steps.length ? steps.join(' · ') : '仅有初始化结果'}`
})

async function refresh() {
  checking.value = true
  loadError.value = ''
  try {
    await store.refreshProjects()
  } catch (error) {
    loadError.value = errorMessage(error)
  } finally {
    checking.value = false
  }
}

onMounted(refresh)

async function download() {
  if (busy.value || !hasAnalysis.value) return
  busy.value = true
  try {
    const blob = await api.riverDocument()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = riverDocumentFilename(riverName.value)
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    toastOk('河道分析文档已生成')
  } catch (error) {
    toastErr(`文档导出失败：${errorMessage(error)}`)
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="doc-export">
    <p class="desc">
      将本次河道模型的参数、水动力和污染事件结果导出为可编辑的 Word 文档。
      文档保留数据身份、参数来源和适用边界，不写入本机文件路径；未运行的步骤会明确标注。
    </p>
    <p class="doc-state" :data-ready="hasAnalysis" aria-live="polite">{{ stateText }}</p>
    <p v-if="loadError" class="doc-error" role="alert">
      状态读取失败：{{ loadError }}
      <button class="mini" :disabled="checking" @click="refresh">重新检查</button>
    </p>
    <p v-if="!hasAnalysis && !checking" class="hint">
      请先前往 <RouterLink to="/river">河道模型</RouterLink> 完成初始化和模拟。
    </p>
    <div class="btn-row">
      <button
        class="mini primary"
        :disabled="busy || !hasAnalysis || store.chatRunning"
        :title="!hasAnalysis ? '当前会话没有可导出的河道结果' : ''"
        @click="download"
      >
        {{ busy ? '生成中…' : '导出 Word 文档' }}
      </button>
      <button class="mini" :disabled="checking" @click="refresh">
        {{ checking ? '检查中…' : '刷新状态' }}
      </button>
    </div>
    <p v-if="store.chatRunning" class="hint">对话或分析正在运行，完成后再导出。</p>
    <p class="hint">
      导出只读取当前会话已保存的结果（筛查、溯源/预测、扩散模拟、治理案例和排查任务），
      不会重新运行模型或改写项目版本；未运行的步骤会明确标注。
      文档排版优先调用本机的文档排版 Skill；未安装时使用内置中文报告版式。
    </p>
  </div>
</template>

<style scoped>
.doc-export { display:grid; gap:12px; }
.desc { margin:0; font-size:var(--font-body); color:var(--c-sub); line-height:1.9; max-width:860px; }
.doc-state {
  margin:0; padding:10px 12px; background:var(--c-surface-2);
  border:1px solid var(--c-border); border-radius:var(--radius-sm);
  color:var(--c-sub); font-size:var(--font-body); line-height:1.7;
}
.doc-state[data-ready="true"] { border-color:var(--c-accent); color:var(--c-ink); }
.doc-error { margin:0; color:#ffb3c1; font-size:var(--font-label); line-height:1.8; }
.btn-row { display:flex; flex-wrap:wrap; gap:10px; }
.mini {
  background:transparent; border:1px solid var(--c-border); color:var(--c-ink);
  min-height:40px; padding:9px 18px; border-radius:var(--radius-sm);
  font-family:inherit; font-size:var(--font-body);
}
.mini:hover:not(:disabled) { border-color:var(--c-accent); }
.mini:disabled { opacity:.45; cursor:not-allowed; }
.mini.primary { background:var(--c-accent); color:#06121c; border-color:var(--c-accent); font-weight:600; }
.hint { margin:0; font-size:var(--font-label); color:var(--c-sub); line-height:1.8; }
.hint a { color:var(--c-accent); }
</style>
