<script setup>
/**
 * 应用外壳：侧边栏（配置 + 数据） + 顶部标签导航 + 路由视图。
 *
 * 结构对应 app.py：侧边栏 = st.sidebar，标签导航 = st.tabs 的四个页签。
 */
import { nextTick, onMounted, onBeforeUnmount, ref, shallowRef, computed, watch, provide } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useSessionStore } from './stores/session'
import { routes } from './router'
import StatusBadge from './components/StatusBadge.vue'
import AppIcon from './components/AppIcon.vue'
import DataPanel from './components/DataPanel.vue'
import JobGuide from './components/JobGuide.vue'
import ProjectPanel from './components/ProjectPanel.vue'
import TextSelectionMenu from './components/TextSelectionMenu.vue'
import SideQuestions from './components/SideQuestions.vue'
import TextSourceReturn from './components/TextSourceReturn.vue'
import Toast from './components/Toast.vue'
import ServiceSettings from './components/ServiceSettings.vue'
import TargetCursor from './components/TargetCursor.vue'
import WorkspaceBackground from './components/WorkspaceBackground.vue'
import { createRouteLoadRecovery } from './utils/routeFailures.js'
import { keyRows, keyTag } from './utils/keyState.js'
import { applyTextSize, readTextSize, textSizeLabel } from './utils/textSize.js'
import { simpleStepFor } from './utils/jobGuide.js'
import { mountRubberNavigation } from './utils/rubberNavigation.js'

const store = useSessionStore()
// 大字模式：在挂载前应用已保存偏好，避免首屏闪烁；切换立即生效并写入 localStorage。
const textSize = ref(readTextSize())
applyTextSize(textSize.value)
function toggleTextSize() { textSize.value = applyTextSize(textSize.value === 'large' ? 'standard' : 'large') }
provide('textSize', textSize)
const route = useRoute()
const router = useRouter()
const routeNotice = shallowRef(null)
const routeRecovery = createRouteLoadRecovery({
  isBusy: () => !!(store.chatRunning || store.loading || store.switchingProject),
  notify: notice => { routeNotice.value = notice },
})
const detachRecovery = routeRecovery.attach(router)
watch(() => [store.chatRunning, store.loading, store.switchingProject], () => routeRecovery.refreshBusy())
onBeforeUnmount(detachRecovery)
const navItems = routes.filter((r) => r.meta?.mode === 'professional')
const isSimple = computed(()=>route.meta.mode === 'simple')
const navigationTrack = ref(null), navigationThumb = ref(null)
let rubberNavigation
onMounted(() => { rubberNavigation = mountRubberNavigation(navigationTrack.value, navigationThumb.value, route.path) })
watch(() => route.path, async path => { await nextTick(); rubberNavigation?.select(path) })
onBeforeUnmount(() => rubberNavigation?.destroy())
const narrow = ref(false), mobileOpen = ref(false), desktopCollapsed = ref(false)
const sidebar = ref(null), sidebarToggle = ref(null)
const sidebarOpen = computed(() => narrow.value ? mobileOpen.value : !desktopCollapsed.value)
const sidebarVisible=computed(()=>sidebarOpen.value&&!store.textQuestions.open)
const quoteModal=computed(()=>store.textQuestions.open&&rightNarrow.value)
const rightNarrow=ref(false)
let rightMedia
onMounted(()=>{rightMedia=matchMedia('(max-width:1279px)');rightNarrow.value=rightMedia.matches;rightMedia.onchange=e=>{rightNarrow.value=e.matches}})
onBeforeUnmount(()=>{if(rightMedia)rightMedia.onchange=null})
watch(()=>store.textQuestions.open,open=>{if(open)mobileOpen.value=false})
let media, previousOverflow = ''

async function gotoSimpleStep(index) {
  if (route.name !== 'simple') {
    await router.push('/simple')
    await nextTick()
  }
  document.getElementById(index === 0 ? 'simple-data' : `simple-step-${index}`)?.click()
}

async function followGuide(target) {
  if (isSimple.value) {
    const step = simpleStepFor(target)
    if (step !== null) { await gotoSimpleStep(step); return }
    await router.push(target)
    return
  }
  if (target === 'data') {
    if (!sidebarVisible.value) toggleSidebar()
    await nextTick()
    const samples = document.getElementById('data-samples')
    samples?.scrollIntoView({block:'center'})
    samples?.querySelector('button:not(:disabled)')?.focus({preventScroll:true})
    return
  }
  if (target === 'tasks') {
    await router.push('/chat#task-entry')
    await nextTick()
    const entry = document.getElementById('task-entry')
    if (entry) { entry.open = true; entry.querySelector('summary')?.focus(); entry.scrollIntoView({block:'center'}) }
    return
  }
  await router.push(target)
}

function toggleSidebar() {
  if(store.textQuestions.open){store.textQuestions.open=false;if(narrow.value)mobileOpen.value=true;else desktopCollapsed.value=false;return}
  if (narrow.value) mobileOpen.value = !mobileOpen.value
  else {
    desktopCollapsed.value = !desktopCollapsed.value
    try { localStorage.setItem('wq:sidebar-collapsed', String(desktopCollapsed.value)) } catch { /* UI preference is optional. */ }
  }
}
async function closeSidebar() {
  mobileOpen.value = false
  await nextTick()
  sidebarToggle.value?.focus()
}
function sidebarKeys(event) {
  if (!narrow.value || !mobileOpen.value) return
  if (event.key === 'Escape') { event.preventDefault(); closeSidebar(); return }
  if (event.key !== 'Tab') return
  const controls = [...sidebar.value.querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled),textarea:not(:disabled),a[href],summary,[tabindex="0"]')]
    .filter(node => node.getClientRects().length)
  const first = controls[0], last = controls.at(-1)
  if ((event.shiftKey && document.activeElement === first) || (!event.shiftKey && document.activeElement === last)) {
    event.preventDefault(); (event.shiftKey ? last : first)?.focus()
  }
}
function syncViewport() { narrow.value = media.matches; mobileOpen.value = false }
watch(() => narrow.value && mobileOpen.value, async open => {
  document.body.style.overflow = open ? 'hidden' : previousOverflow
  if (open) { await nextTick(); sidebar.value?.querySelector('button')?.focus() }
})
watch(() => route.path, () => { if (narrow.value && mobileOpen.value) closeSidebar() })
onMounted(() => {
  previousOverflow = document.body.style.overflow
  media = window.matchMedia('(max-width:1023px)')
  syncViewport(); media.addEventListener('change', syncViewport)
  try { desktopCollapsed.value = localStorage.getItem('wq:sidebar-collapsed') === 'true' } catch { /* optional */ }
})
onBeforeUnmount(() => { media?.removeEventListener('change',syncViewport); document.body.style.overflow=previousOverflow })

onMounted(() => store.bootstrap())

const keySummary = computed(() => keyRows(store.config.keys, store.config.key_state))
</script>

<template>
  <div class="shell" :class="{'has-side-questions':store.textQuestions.open}">
    <WorkspaceBackground />
    <a class="skip-link" href="#main-content">跳到主要内容</a>
    <button v-if="!isSimple && narrow && mobileOpen" class="sidebar-backdrop" tabindex="-1" aria-label="关闭项目侧栏" @click="closeSidebar"></button>
    <!-- ─────────── 侧边栏 ─────────── -->
    <aside v-if="!isSimple" v-show="sidebarOpen&&!store.textQuestions.open" id="project-sidebar" ref="sidebar" class="sidebar" :class="{drawer:narrow}" :role="narrow ? 'dialog' : undefined" :aria-modal="narrow ? 'true' : undefined" aria-label="项目与数据" @keydown="sidebarKeys">
      <button v-if="narrow" class="drawer-close" @click="closeSidebar">关闭项目侧栏</button>
      <div class="brand"><div class="brand-symbol"><AppIcon name="river" /></div><div><div class="brand-title">水质监测与污染溯源助手</div><div class="brand-sub">河道巡检 · 证据辅助研判</div></div></div>

      <ProjectPanel />

      <DataPanel :key="store.workspaceRevision" />

      <section class="panel">
        <h3 class="panel-title">目标水质等级</h3>
        <div class="class-picker">
          <button
            v-for="c in (store.config.valid_classes || [])"
            :key="c"
            class="class-btn"
            :class="{ active: store.config.target_water_class === c }"
            :disabled="store.loading || store.chatRunning"
            @click="store.setTargetClass(c)"
          >{{ c }}</button>
        </div>
        <p class="hint">
          黑臭检测以此等级为基线计算超标倍数。切换会清空已有分析结果。
        </p>
      </section>

      <section class="panel service-panel" aria-label="外部服务配置">
        <h3 class="panel-title">外部服务配置</h3>
        <ServiceSettings variant="sidebar" :ready="store.ready" />
        <div class="key-row" v-for="k in keySummary" :key="k.key">
          <span class="dot" :class="{ ok: k.ok, verified: k.verified }"></span>
          <span class="key-name">{{ k.name }}</span>
          <span class="key-tag" :title="[k.notice, k.applyUrl].filter(Boolean).join(' ')" :class="{ warn: k.ok && !k.verified, ok: k.verified }">{{ keyTag(k) }}</span>
        </div>
        <p v-if="store.config.keys.deepseek === false" class="hint key-missing" role="status">
          未配置 AI 模型密钥：可先看示例、筛查与地图；要问 AI 请点上方「服务配置」立即配置。
        </p>
        <p class="hint">
          仅用于受信服务器部署：本页填写的密钥只保存在当前网页会话内存，不写入本地存储、项目或报告；清除后恢复服务器 <code>.env</code> 默认。「测试连接」需手动触发，会实际请求外部服务并可能消耗额度。
        </p>
      </section>

      <footer class="side-foot">
        <StatusBadge :ok="store.ready" :text="store.ready ? '后端已连接' : '后端未连接'" />
      </footer>
    </aside>

    <!-- ─────────── 主区 ─────────── -->
    <main class="main" :inert="(narrow && mobileOpen)||quoteModal">
      <header v-if="isSimple" class="simple-header"><RouterLink to="/">水质监测与污染溯源助手</RouterLink><span>{{store.projectState.current?.name || '临时会话'}} · {{store.status.rows || 0}} 条记录</span><ServiceSettings variant="simple" :ready="store.ready" /><button type="button" class="simple-text-size" :aria-pressed="textSize === 'large'" @click="toggleTextSize">{{ textSize === 'large' ? '标准字号' : '大字模式' }}</button><nav aria-label="浏览模式"><strong>简易版</strong><RouterLink to="/chat">专业版</RouterLink><a href="#simple-help">帮助</a><JobGuide @go="followGuide" /></nav></header>
      <nav v-show="!isSimple" class="tabs" aria-label="主要导航">
        <button ref="sidebarToggle" class="sidebar-toggle" :aria-expanded="sidebarVisible" aria-controls="project-sidebar" :aria-label="sidebarVisible ? '收起项目侧栏' : '展开项目侧栏'" :title="sidebarVisible ? '收起项目侧栏' : '展开项目侧栏'" @click="toggleSidebar"><AppIcon name="panel" /><span class="toggle-label">项目与数据</span></button>
        <div ref="navigationTrack" class="tab-links rubber-segment">
        <RouterLink
          v-for="item in navItems"
          :key="item.path"
          :to="item.path"
          class="tab"
          :data-rubber-value="item.path"
          :class="{ active: route.path === item.path }"
        >
          <AppIcon class="tab-icon" :name="item.name" />
          <span>{{ item.meta.title }}</span>
        </RouterLink>
        <div ref="navigationThumb" class="rubber-thumb" aria-hidden="true">
          <span v-for="item in navItems" :key="item.path" class="rubber-copy"><AppIcon class="tab-icon" :name="item.name" /><span>{{ item.meta.title }}</span></span>
        </div>
        </div>

        <button type="button" class="tab text-size-toggle" :aria-pressed="textSize === 'large'" :title="textSize === 'large' ? '切回标准字号' : '放大正文、表单与图表文字（投影用）'" @click="toggleTextSize"><span aria-hidden="true" class="text-size-glyph">{{ textSize === 'large' ? 'A⁻' : 'A⁺' }}</span><span>{{ textSizeLabel(textSize) }}</span></button>
        <RouterLink to="/simple" class="tab">简易版</RouterLink>
        <JobGuide v-if="!isSimple" @go="followGuide" />
        <SideQuestions />
        <div class="tabs-right">
          <template v-if="store.status.has_data">
            <span class="pill">数据 {{ store.status.rows }} 条</span>
            <span v-if="store.status.video_frames" class="pill">视频 {{ store.status.video_frames }} 帧</span>
            <span v-if="store.status.black_spot_count" class="pill warn">
              黑点 {{ store.status.black_spot_count }}
            </span>
          </template>
          <span v-else class="pill muted">未加载数据</span>
        </div>
      </nav>

      <p v-if="isSimple && store.ready && store.config.keys.deepseek === false" class="simple-ai-missing" role="status">
        未配置 AI 模型密钥：基础检测、地图与图表可用；要使用 AI 问答请点上方「服务配置」立即配置。
      </p>

      <div id="main-content" class="content" tabindex="-1">
        <section v-if="routeNotice" class="route-notice" role="alert" aria-label="页面加载提示">
          <strong>{{ routeNotice.title || '页面加载' }}</strong>
          <p>{{ routeNotice.message }}</p>
          <p>{{ routeNotice.warning }}</p>
          <p v-if="routeNotice.blockedReason">{{ routeNotice.blockedReason }}</p>
          <div class="route-actions">
            <button :disabled="!routeNotice.canReload" @click="routeRecovery.retry()">{{ routeNotice.reloadLabel }}</button>
            <button @click="routeRecovery.dismiss()">关闭提示</button>
          </div>
        </section>
        <section v-if="!store.ready" class="connection-panel" aria-live="polite">
          <h2>{{ store.connecting ? '正在连接项目服务' : '项目服务尚未就绪' }}</h2>
          <p v-if="store.connecting">{{ store.bootstrapStage }}…</p>
          <template v-else>
            <p>在项目目录运行 <code>python scripts/serve_web.py</code>，或双击 <code>start_web.cmd</code>，并保持终端运行。</p>
            <p>启动入口默认提供 <code>http://127.0.0.1:5174/</code>；自定义端口时请打开终端显示的地址。开发模式仍需同时运行前端和后端。</p>
            <p>若下方提示项目目录或数据恢复失败，请按对应阶段排查。已有项目不会因点击重连而被删除。</p>
          </template>
          <button :disabled="store.connecting || store.loading || store.chatRunning || store.switchingProject" @click="store.bootstrap()">
            {{ store.connecting ? '连接中…' : '重新连接' }}
          </button>
        </section>
        <div v-if="store.error" class="error-bar">
          <strong>出错了：</strong>{{ store.error }}
        </div>
        <TextSourceReturn />
        <RouterView v-if="store.ready && (isSimple || !store.switchingProject)" :key="isSimple ? 'simple' : store.workspaceRevision" />
      </div>
    </main>

    <TextSelectionMenu />
    <Toast />
    <TargetCursor />
  </div>
</template>

<style scoped>
.simple-header{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:12px;padding:20px 5%;border-bottom:1px solid var(--c-border);background:#122330e8}.simple-header a{color:var(--c-accent);text-decoration:none}.simple-header nav{display:flex;align-items:center;gap:18px}.simple-header>span{font-size:var(--font-small);color:var(--c-sub)}
.route-notice{border:1px solid var(--c-warning,#c99f54);background:var(--c-surface);border-radius:8px;padding:16px;margin-bottom:18px;overflow-wrap:anywhere}
.route-notice p{font-size: var(--font-body);line-height:1.7;margin:8px 0;color:var(--c-sub)}
.route-actions{display:flex;flex-wrap:wrap;gap:10px;margin-top:12px}
.route-actions button{padding:8px 12px;min-height:38px;border:1px solid var(--c-border);border-radius:6px;background:var(--c-surface-2);color:var(--c-ink)}
.route-actions button:disabled{opacity:.5}


.shell{display:flex;min-height:100vh;position:relative;isolation:isolate;--c-surface:rgba(20,33,45,.78);--c-surface-2:rgba(26,43,57,.92)}
.sidebar{width:280px;flex-shrink:0;background:rgba(16,29,40,.9);border-right:1px solid var(--c-border-soft);padding:26px 20px;display:flex;flex-direction:column;gap:24px;position:sticky;top:0;height:100dvh;overflow-y:auto;scrollbar-gutter:stable}
.brand{display:flex;align-items:center;gap:11px;padding-bottom:24px;border-bottom:1px solid var(--c-border-soft)}
.brand-symbol{width:34px;height:38px;flex-shrink:0;color:var(--c-accent);display:grid;place-items:center}
.brand-symbol svg{width:30px;height:30px}
.brand-title{font-size: var(--font-body);font-weight:650;line-height:1.65;letter-spacing:.02em}
.brand-sub{font-size: var(--font-label);color:var(--c-muted);margin-top:5px;letter-spacing:.06em}
.panel{padding:0 0 20px;border-bottom:1px solid var(--c-border-soft)}
.panel-title{margin:0 0 12px;font-size: var(--font-label);font-weight:500;color:var(--c-sub);letter-spacing:.06em}
.key-row{display:flex;align-items:flex-start;gap:9px;padding:5px 0;font-size: var(--font-small);line-height:1.5}
.dot{width:6px;height:6px;border-radius:50%;background:var(--c-muted);flex-shrink:0}
.dot.ok{background:var(--c-accent-2)}
.key-name{flex:0 0 auto;white-space:nowrap}.key-tag{flex:1 1 auto;min-width:0;font-size:var(--font-small);color:var(--c-sub);overflow-wrap:anywhere}
.hint{margin:12px 0 0;font-size: var(--font-label);color:var(--c-sub);line-height:1.8}
.hint code{background:var(--c-bg);padding:1px 4px;border-radius:3px}
.service-panel .panel-title{margin-bottom:10px}
.dot.verified{background:var(--c-accent)}
.key-tag.warn{color:#e0a43b}.key-tag.ok{color:var(--c-accent)}
.key-missing{color:#f2c177;margin-top:8px}
.simple-ai-missing{margin:10px 5% 0;padding:8px 12px;border:1px solid var(--c-border);border-radius:8px;background:var(--c-surface);color:#f2c177;font-size:var(--font-small)}
.simple-header .svc-wrap{margin-left:auto}
.class-picker{display:flex;gap:6px}
.class-btn{flex:1;padding:7px 0;border-radius:6px;border:1px solid var(--c-border);background:transparent;color:var(--c-sub);font-size: var(--font-body);font-weight:500;min-height:36px;transition:background var(--duration-fast),border-color var(--duration-fast)}
.class-btn:hover:not(:disabled){border-color:var(--c-accent);color:var(--c-ink)}
.class-btn.active{background:#263c4c;border-color:#9db6c5;color:var(--c-ink);box-shadow:inset 0 -2px 0 #9db6c5}
.class-btn:disabled{opacity:.5}
.side-foot{margin-top:auto;padding-top:8px}
.main{flex:1;min-width:0;display:flex;flex-direction:column}
.tabs{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px;padding:8px 24px;min-height:66px;background:rgba(12,21,32,.92);border-bottom:1px solid var(--c-border-soft);position:sticky;top:0;z-index:20}
.tab-links{display:flex;align-items:center;position:relative;isolation:isolate;min-width:0;overflow-x:auto;gap:4px;scrollbar-width:none;padding:4px;border-radius:12px;background:#142b38b3;box-shadow:inset 0 0 0 1px #86c8da14}
.rubber-thumb{position:absolute;left:4px;top:4px;height:calc(100% - 8px);background:#c2e5df;color:#12323b;pointer-events:none;opacity:0;z-index:1;will-change:clip-path}
.rubber-copy{position:absolute;top:0;height:100%;display:flex;align-items:center;justify-content:center;gap:8px;white-space:nowrap;font-size:var(--font-body);font-weight:600}
.rubber-ready .tab.active{background:transparent;box-shadow:none;font-weight:500}
.rubber-ready .tab.active:focus-visible{color:#12323b}
.sidebar-toggle,.drawer-close{flex-shrink:0;display:inline-flex;align-items:center;justify-content:center;gap:7px;border:1px solid var(--c-border);border-radius:8px;padding:8px 10px;background:transparent;color:var(--c-sub);min-height:38px}
.sidebar-toggle svg{width:17px;height:17px}.toggle-label{font-size: var(--font-label)}
.sidebar-toggle:hover{background:var(--c-surface);color:var(--c-ink)}
.sidebar-toggle,.tabs :deep(.side-launch){transition:transform .22s cubic-bezier(.23,1,.32,1),background .16s}
.sidebar-toggle:active,.tabs :deep(.side-launch:active){transform:scale(.93)}
.sidebar-backdrop{position:fixed;inset:0;background:#0009;border:0;z-index:900}
.skip-link{position:fixed;left:12px;top:-100px;z-index:1200;padding:8px 12px;background:var(--c-accent);color:#06121c}
.skip-link:focus{top:8px}
.tab{display:flex;align-items:center;justify-content:center;gap:8px;height:38px;padding:0 14px;border-radius:8px;color:var(--c-sub);text-decoration:none;font-size:var(--font-body);line-height:1;white-space:nowrap;flex:0 0 auto;transition:transform .16s cubic-bezier(.23,1,.32,1)}
.tab:active{transform:scale(.96)}.tab:focus-visible{outline:2px solid var(--c-accent);outline-offset:-2px;z-index:2;position:relative}
.tab:hover{color:var(--c-ink);background:var(--c-surface)}
.tab.active{color:var(--c-accent);background:var(--c-accent-soft);box-shadow:inset 0 -2px 0 var(--c-accent);font-weight:600}
.tab-icon{width:17px;height:17px;flex-shrink:0}
.tabs-right{margin-left:auto;display:flex;gap:12px;align-items:center}
.text-size-toggle{border:1px solid var(--c-border);background:transparent;color:var(--c-sub);min-height:38px}
.text-size-toggle[aria-pressed="true"]{background:#c2e5df;color:#12323b;border-color:#d4eee8;font-weight:600}
.text-size-toggle:hover{color:var(--c-ink)}
.tabs>.tab-links{flex:0 1 auto}
.simple-text-size{border:1px solid var(--c-border);background:transparent;color:var(--c-sub);border-radius:8px;min-height:40px;padding:4px 12px;white-space:nowrap}
.simple-text-size[aria-pressed="true"]{background:#c2e5df;color:#12323b;border-color:#d4eee8;font-weight:600}
.pill{font-size: var(--font-label);color:var(--c-sub);white-space:nowrap;font-variant-numeric:tabular-nums}
.pill.warn{color:var(--sev-mild)}.pill.muted{color:var(--c-muted)}
.content{flex:1;padding:28px 30px;min-width:0;width:100%;max-width:1600px;margin:0 auto}
.connection-panel{border:1px solid var(--c-border);background:var(--c-surface);padding:28px;border-radius:var(--radius-md);margin-bottom:20px}
.connection-panel h2{margin-top:0;font-size: 22px}.connection-panel p{color:var(--c-sub);overflow-wrap:anywhere}
.connection-panel button{padding:9px 16px;min-height:40px;color:#07222f;background:var(--c-accent);border:0;border-radius:var(--radius-sm)}
.error-bar{background:#301f29;border:1px solid #794354;color:#ffbdc7;padding:12px 16px;border-radius:var(--radius-sm);margin-bottom:20px;font-size: var(--font-body)}
@media(min-width:1280px){.has-side-questions .main{margin-right:400px}.has-side-questions .tabs-right{display:none}.has-side-questions .content{padding:24px}}
@media(max-width:1450px){.tabs-right{display:none}.toggle-label{display:none}.tab{padding:0 12px}}
/* 1130px 以下（含 1366×768 @125%/大字、1092×614）：导航轨道独占一行换行排版，避免“工具/简易版”重叠；不再压小字号。 */
@media(max-width:1130px){.tabs>.tab-links{order:3;flex:1 0 100%;justify-content:space-between}.tabs>.text-size-toggle{order:2}}
@media(max-width:1023px){
 .tabs>.tab-links{order:3;flex:1 0 100%;justify-content:space-evenly}.tabs>.text-size-toggle{order:2}
 .sidebar.drawer{position:fixed;inset:0 auto 0 0;z-index:1000;width:min(320px,calc(100vw - 24px));height:100dvh;overscroll-behavior:contain;padding:18px 20px}
 .drawer-close{align-self:flex-end}.tabs{padding:8px 12px;gap:8px;min-height:60px}.tab-links{flex:1;justify-content:space-evenly}
 .tab,.rubber-copy{font-size:var(--font-label)}.tab{padding:0 10px}.content{padding:22px 18px}.brand{padding-bottom:20px}
}
@media(max-width:600px){
 .tabs{gap:5px;padding:8px;flex-wrap:wrap;row-gap:4px}.tab-links{order:3;flex:1 0 100%;width:100%;justify-content:space-evenly;gap:2px;overflow-x:auto}.tab{font-size:var(--font-label);padding:0 6px}.tab-icon{display:none}.rubber-copy{gap:0}.sidebar-toggle{padding:8px}
 .tabs :deep(.side-launch){order:2;margin-left:auto;font-size: var(--font-label);padding:8px 6px}.content{padding:18px 10px}.connection-panel{padding:18px}.sidebar{gap:22px}
}
@media(prefers-reduced-motion:reduce){.tab,.sidebar-toggle,.tabs :deep(.side-launch){transition:none}.tab:active,.sidebar-toggle:active,.tabs :deep(.side-launch:active){transform:none}}

</style>
