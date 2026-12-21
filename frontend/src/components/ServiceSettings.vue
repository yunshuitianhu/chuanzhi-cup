<script setup>
/**
 * 外部服务配置（DeepSeek / 高德 / 星图）：会话级密钥保存、测试、清除并恢复服务器默认。
 *
 * 安全边界：
 *  - 密钥只随 POST /api/config/keys 的请求体发往同源后端（带 X-Session-Id），
 *    不写入浏览器本地存储、Pinia state、URL 或页面文本；保存/清除/换密钥后清空输入框。
 *  - 测试只发 provider+action，测试的是已保存的有效配置，会实际请求外部服务并可能消耗额度，仅由用户主动点击触发。
 *  - 仅用于受信服务器部署；返回状态以 /api/config 的 keys/key_state 为准，不推断。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useSessionStore } from '../stores/session'
import { keyRows, keyTag, validKeyValue } from '../utils/keyState.js'

const props = defineProps({
  /** 'sidebar' | 'simple' | 'welcome' */
  variant: { type: String, default: 'sidebar' },
  /** 首页/页头自带会话初始化时的状态（不依赖侧栏才 bootstrap） */
  ready: { type: Boolean, default: false },
  connecting: { type: Boolean, default: false },
  /** 不自动 bootstrap（例如页头已由外壳初始化会话时） */
  autoInit: { type: Boolean, default: false },
})
const emit = defineEmits(['connected'])

const store = useSessionStore()
const route = useRoute()
const router = useRouter()
const open = ref(false), dialog = ref(null), toggleButton = ref(null)
const drafts = ref({}), busy = ref(''), results = ref({}), errors = ref({})
const activeKey = ref('deepseek')
const rows = computed(() => keyRows(store.config?.keys, store.config?.key_state))
const active = computed(() => rows.value.find((row) => row.key === activeKey.value) || rows.value[0])
const blockedReason = computed(() => {
  if (store.loading) return '当前任务处理中，完成后再修改密钥。'
  if (store.chatRunning) return 'AI 任务进行中，完成后再修改或测试密钥。'
  if (store.switchingProject) return '项目切换中，请稍候。'
  return ''
})
const disabled = computed(() => !!blockedReason.value || !!busy.value)
const hasDraft = computed(() => validKeyValue(drafts.value[activeKey.value] || ''))
const ready = computed(() => props.ready || store.ready)
const connected = computed(() => store.ready || props.ready)

/** 连接/初始化当前网页会话（欢迎页尚未进入工作台时）。 */
async function ensureSession() {
  if (store.ready) return true
  if (props.ready) return true
  try { await store.bootstrap(); emit('connected') } catch { /* bootstrap 自身记录 error */ }
  return store.ready
}

function show() {
  open.value = true
  // 默认定位到第一个未配置或需要重填的服务，其次已选中的服务。
  const first = rows.value.find((row) => !row.ok && row.required) || rows.value.find((row) => !row.ok) || rows.value[0]
  if (first) activeKey.value = first.key
  nextTick(() => dialog.value?.querySelector('input[type=password]')?.focus())
}
function close() {
  open.value = false
  clearDrafts()
  nextTick(() => toggleButton.value?.focus())
}
function clearDrafts() {
  drafts.value = {}
  results.value = {}
  errors.value = {}
}
function onToggle() {
  if (open.value) close()
  else show()
}

/** 保存：只提交当前输入框的值；无论成功失败都立即清空输入框。 */
async function save(row) {
  const key = row.key
  const value = String(drafts.value[key] || '').trim()
  drafts.value[key] = ''
  errors.value[key] = ''; results.value[key] = ''
  if (!validKeyValue(value)) {
    errors.value[key] = '请输入有效密钥：8—2048 位可见 ASCII 字符，不含空格或中文。'
    return
  }
  if (!(await ensureSession())) { errors.value[key] = store.error || '会话尚未就绪，请稍后重试。'; return }
  busy.value = `save:${key}`
  try {
    await store.saveKey(key, value)
    results.value[key] = '已保存到本次网页会话：刷新页面仍有效，服务重启后需重新填写。'
    emit('connected')
  } catch (e) {
    errors.value[key] = e?.message || '保存失败，请稍后重试。'
  } finally { busy.value = '' }
}

/** 清除会话密钥并恢复服务器默认配置。 */
async function clear(row) {
  const key = row.key
  drafts.value[key] = ''
  errors.value[key] = ''; results.value[key] = ''
  if (!(await ensureSession())) { errors.value[key] = store.error || '会话尚未就绪，请稍后重试。'; return }
  busy.value = `clear:${key}`
  try {
    const config = await store.clearKey(key)
    const state = config?.key_state?.[key]
    results.value[key] = state?.source === 'session'
      ? '已清除本会话的密钥；当前页面存在其它来源的配置，请刷新查看。'
      : '已清除本会话的密钥并恢复服务器默认。'
    emit('connected')
  } catch (e) {
    errors.value[key] = e?.message || '清除失败，请稍后重试。'
  } finally { busy.value = '' }
}

/** 测试已保存的配置（只发 provider+action）；只由用户主动点击触发。 */
async function test(row) {
  const key = row.key
  if (!row.ok) { errors.value[key] = '请先保存密钥再测试。'; return }
  errors.value[key] = ''; results.value[key] = ''
  if (!(await ensureSession())) { errors.value[key] = store.error || '会话尚未就绪，请稍后重试。'; return }
  busy.value = `test:${key}`
  try {
    const config = await store.testKey(key)
    const state = config?.key_state?.[key]
    results.value[key] = state?.notice || (state?.verified === true ? '连接测试成功。' : '连接测试失败，请检查网络、密钥、权限及额度。')
    emit('connected')
  } catch (e) {
    errors.value[key] = e?.message || '测试请求失败，请稍后重试。'
  } finally { busy.value = '' }
}

function openSettingsFor(provider) {
  if (provider && rows.value.some((row) => row.key === provider)) activeKey.value = provider
  open.value = true
  nextTick(() => dialog.value?.querySelector('input[type=password]')?.focus())
}
function gotoChat() {
  close()
  if (!connected.value) return
  router.push('/chat')
}

/** 页面（含欢迎页）初始化一次会话；bootstrap 不发起外部请求，仅连接本地服务。 */
function init() {
  if (!store.ready && !store.connecting) store.bootstrap().catch(() => {})
}
onMounted(() => { if (props.variant === 'welcome' || props.autoInit) init() })
watch(() => route?.name, () => { results.value = {} }, { flush: 'post' })
watch(() => [store.config?.keys?.deepseek, store.config?.keys?.amap, store.config?.keys?.starcloud], () => {
  // 服务端状态变化后，过期的“测试结果”不再展示
  results.value = {}
}, { flush: 'post' })

defineExpose({ open, show, close, rows, activeKey, active, drafts, busy, results, errors, disabled, blockedReason, hasDraft, ready, save, clear, test, ensureSession, openSettingsFor })
</script>

<template>
  <span class="svc-wrap" :class="[`svc-${props.variant}`, { 'svc-connected': connected }]">
    <button
      ref="toggleButton"
      type="button"
      class="svc-trigger"
      aria-haspopup="dialog"
      :aria-expanded="open"
      aria-controls="svc-settings-dialog"
      :title="'外部服务配置：DeepSeek / 高德 / 星图（会话级密钥，仅用于受信服务器）'"
      @click="onToggle"
    >
      <span class="svc-trigger-label">服务配置</span>
      <span class="svc-trigger-state" :class="{ ok: rows.find((r) => r.key === 'deepseek')?.ok }">
        {{ rows.find((r) => r.key === 'deepseek')?.ok ? 'AI 已配置' : 'AI 未配置' }}
      </span>
    </button>

    <Teleport to="body">
    <div v-if="open" class="svc-overlay" role="presentation" @click.self="close">
      <section
        id="svc-settings-dialog"
        ref="dialog"
        class="svc-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="svc-settings-title"
        @keydown.esc.stop="close"
      >
        <header class="svc-head">
          <div>
            <h2 id="svc-settings-title">外部服务配置</h2>
            <p class="svc-lede">仅用于<b>受信服务器</b>部署：填写的密钥只保存在本次网页会话的内存中，不写入浏览器本地存储、项目或报告。</p>
          </div>
          <button type="button" class="svc-close" aria-label="关闭服务配置" @click="close">关闭</button>
        </header>

        <p v-if="!connected && !store.connecting" class="svc-alert" role="alert">
          尚未连接本地服务：{{ store.error || '请确认后端已启动。' }}
          <button type="button" class="svc-link" :disabled="store.connecting" @click="init">重新连接</button>
        </p>
        <p v-else-if="!connected" class="svc-note">正在连接本地服务…</p>

        <ul class="svc-rows" role="tablist" aria-label="外部服务">
          <li v-for="row in rows" :key="row.key">
            <button
              type="button"
              class="svc-row"
              role="tab"
              :aria-selected="activeKey === row.key"
              :class="{ selected: activeKey === row.key }"
              @click="activeKey = row.key"
            >
              <span class="svc-dot" :class="{ ok: row.ok, verified: row.verified }" aria-hidden="true"></span>
              <span class="svc-name">{{ row.name }}</span>
              <span class="svc-tag" :class="{ warn: row.ok && !row.verified, ok: row.verified }">{{ keyTag(row) }}</span>
            </button>
          </li>
        </ul>

        <form v-if="active" class="svc-panel" autocomplete="off" novalidate @submit.prevent="save(active)">
          <h3>{{ active.name }}<span v-if="active.required" class="svc-req">AI 功能需要</span></h3>
          <p class="svc-purpose">用途：{{ active.purpose }}。环境变量名：<code>{{ active.env }}</code>。</p>
          <p class="svc-state" role="status" aria-live="polite">{{ active.notice || keyTag(active) }}</p>

          <label class="svc-field">
            <span>密钥（仅本次网页会话）</span>
            <input
              v-model="drafts[active.key]"
              type="password"
              name="service-secret"
              autocomplete="new-password"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
              inputmode="text"
              :disabled="disabled"
              :placeholder="active.source === 'session' && active.ok ? '已在本会话保存；输入新值可替换' : '粘贴密钥后点「保存」（8—2048 位，无空格）；不显示、不写入本地存储'"
              :aria-label="`${active.name} 密钥`"
            >
          </label>
          <p class="svc-hint">
            更换密钥：直接输入新值再点保存（旧值会被覆盖）。清除后恢复服务器默认（<code>.env</code>）。同浏览器的当前会话标签页共享；服务重启后会话密钥失效，需要重填。
          </p>
          <div class="svc-actions">
            <button type="submit" class="svc-btn primary" :disabled="disabled || !hasDraft">{{ busy === `save:${active.key}` ? '保存中…' : '保存到本会话' }}</button>
            <button type="button" class="svc-btn" :disabled="disabled || !active.ok || active.source !== 'session'" :title="active.source !== 'session' ? '当前没有本会话保存的密钥' : '清除本会话密钥并恢复服务器默认'" @click="clear(active)">{{ busy === `clear:${active.key}` ? '清除中…' : '清除并恢复默认' }}</button>
            <button type="button" class="svc-btn" :disabled="disabled || !active.ok" :title="!active.ok ? '请先保存密钥' : '测试已保存的有效配置；会实际请求外部服务，可能消耗额度'" @click="test(active)">{{ busy === `test:${active.key}` ? '测试中…' : '测试连接' }}</button>
            <a class="svc-apply" :href="active.applyUrl" target="_blank" rel="noopener noreferrer">{{ active.applyLabel }} ↗</a>
          </div>
          <p class="svc-warn">「测试连接」仅在你主动点击时执行，会实际请求外部服务并可能消耗额度（DeepSeek 读取模型列表、高德取一张测试图、星图取一张测试瓦片），不会发送你的项目数据。</p>
          <p v-if="blockedReason" class="svc-note" role="status">{{ blockedReason }}</p>
          <p v-if="results[active.key]" class="svc-result" role="status">{{ results[active.key] }}</p>
          <p v-if="errors[active.key]" class="svc-error" role="alert">{{ errors[active.key] }}</p>
        </form>

        <footer class="svc-foot">
          <span>优先级：本次网页会话密钥 &gt; 服务器 <code>.env</code> &gt; 未配置。基础示例、筛查与图表无需密钥。</span>
          <button type="button" class="svc-btn" :disabled="!connected" @click="gotoChat">进入智能对话 →</button>
        </footer>
      </section>
    </div>
    </Teleport>
  </span>
</template>

<style scoped>
.svc-wrap{display:inline-flex;align-items:center;font-size:var(--font-label)}
.svc-trigger{display:inline-flex;align-items:center;gap:8px;min-height:38px;padding:6px 12px;border-radius:8px;border:1px solid var(--c-border);background:var(--c-surface-2);color:var(--c-ink);font:inherit;cursor:pointer;white-space:nowrap}
.svc-trigger:hover{border-color:var(--c-accent)}
.svc-trigger-state{font-size:var(--font-small);color:var(--c-sub)}
.svc-trigger-state.ok{color:var(--c-accent)}
.svc-overlay{position:fixed;inset:0;z-index:1200;display:grid;place-items:center;padding:16px;background:#04121bcc;isolation:isolate}
.svc-dialog{width:min(680px,100%);max-height:92dvh;overflow:auto;overscroll-behavior:contain;background:var(--c-surface);color:var(--c-ink);border:1px solid var(--c-border);border-radius:14px;padding:22px 24px;box-shadow:0 24px 80px #0009;font-size:var(--font-body);line-height:1.7}
.svc-head{display:flex;justify-content:space-between;align-items:flex-start;gap:16px}
.svc-head h2{margin:0;font-size:22px}
.svc-lede{margin:8px 0 0;color:var(--c-sub);font-size:var(--font-small)}
.svc-close,.svc-btn,.svc-link{font:inherit;font-size:var(--font-small);min-height:38px;padding:6px 12px;border-radius:8px;border:1px solid var(--c-border);background:var(--c-surface-2);color:var(--c-ink);cursor:pointer;white-space:nowrap}
.svc-btn.primary{background:var(--c-accent);color:#08222b;border-color:var(--c-accent);font-weight:600}
.svc-btn:disabled,.svc-link:disabled{opacity:.5;cursor:not-allowed}
.svc-rows{list-style:none;margin:16px 0 0;padding:0;display:grid;gap:8px}
.svc-row{width:100%;display:flex;align-items:center;gap:10px;flex-wrap:wrap;min-height:44px;padding:8px 12px;border-radius:10px;border:1px solid var(--c-border);background:var(--c-surface-2);color:var(--c-ink);font:inherit;text-align:left;cursor:pointer}
.svc-row.selected{border-color:var(--c-accent);box-shadow:inset 3px 0 0 var(--c-accent)}
.svc-dot{width:9px;height:9px;border-radius:50%;background:var(--c-muted, #8aa0ad);flex-shrink:0}
.svc-dot.ok{background:#e0a43b}.svc-dot.verified{background:var(--c-accent-2, #5fd6a6)}
.svc-name{font-weight:600}.svc-tag{font-size:var(--font-small);color:var(--c-sub)}
.svc-tag.ok{color:var(--c-accent)}
.svc-panel{margin-top:16px;padding-top:14px;border-top:1px solid var(--c-border)}
.svc-panel h3{margin:0;display:flex;align-items:center;gap:10px;font-size:var(--font-body)}
.svc-req{font-size:var(--font-small);font-weight:500;padding:1px 8px;border-radius:999px;background:#3b2a1a;color:#f2c177}
.svc-purpose,.svc-hint,.svc-note,.svc-warn,.svc-state{margin:6px 0 0;color:var(--c-sub);font-size:var(--font-small)}
.svc-warn{color:#e3b878}
.svc-field{display:grid;gap:6px;margin-top:10px;font-size:var(--font-small);color:var(--c-sub)}
.svc-field input{font:inherit;font-size:var(--font-control);min-height:44px;padding:8px 12px;border-radius:8px;border:1px solid var(--c-border);background:#0d1822;color:var(--c-ink);width:100%;box-sizing:border-box}
.svc-field input:focus-visible{outline:2px solid var(--c-accent);outline-offset:1px}
.svc-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:12px}
.svc-apply{font-size:var(--font-small);color:var(--c-accent);text-underline-offset:3px;min-height:38px;display:inline-flex;align-items:center}
.svc-result{margin:10px 0 0;font-size:var(--font-small);color:var(--c-accent)}
.svc-error{margin:10px 0 0;font-size:var(--font-small);color:#ffb4be}
.svc-alert{margin:12px 0 0;padding:8px 12px;border-radius:8px;border:1px solid #8a4a55;background:#33202a;color:#ffc5cd;font-size:var(--font-small)}
.svc-link{background:transparent;border-color:#8a4a55;color:#ffd5da;margin-left:6px;min-height:32px;padding:2px 8px}
.svc-foot{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin-top:18px;padding-top:12px;border-top:1px solid var(--c-border);font-size:var(--font-small);color:var(--c-sub)}
.svc-panel code,.svc-foot code,.svc-hint code{padding:1px 5px;border-radius:4px;background:#0b1620}
@media(max-width:600px){.svc-dialog{padding:16px}.svc-head{flex-wrap:wrap}}
</style>
