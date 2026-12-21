<script setup>
/**
 * 交互式溯源地图（Leaflet）。
 *
 * 对应 app.py 中 folium 生成的 trace_map.html，改为前端直接渲染：
 *   - 走航轨迹（折线）
 *   - 聚类热点（虚线范围圆 + 实心中心，颜色按内梅罗等级）
 *   - Top-5 严重点位（编号标记）
 *   - 污染点位热力图
 *
 * 高德官方静态底图经后端取图；显示坐标转GCJ-02，原始数据保持WGS-84。
 */
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { severityLayer } from '../utils/severityLayer'
import { amapStaticLayer } from '../utils/amapStaticLayer'
import { displayTrace, wgsToGcj, gcjToWgs } from '../utils/mapCoordinates'
import { api, getSessionId } from '../api/client'
import { starcloudTileLayer } from '../utils/starcloudTiles'
import { useSessionStore } from '../stores/session'
import { toastErr } from '../composables/useToast'
import { nearestSamples, sampleMetrics, numberText } from '../utils/mapInteraction'
import { trailProfile, trailSegments } from '../utils/simulationTrail'
import { simulationTrailLayer } from '../utils/simulationTrailLayer'
import AskContext from './AskContext.vue'

const props = defineProps({simulation:{type:Object,default:null}, frameIndex:{type:Number,default:0}, focusSampleId:{type:Number,default:null}})
const emit = defineEmits({
  availability:count=>Number.isInteger(count)&&count>=0,
  select:sample=>sample===null || (!!sample && Number.isInteger(sample.id)),
  warnings:list=>Array.isArray(list),
})

const store = useSessionStore()
const el = ref(null)
const data = shallowRef(null)
const displayed = computed(() => displayTrace(data.value, provider.value === 'amap'))
const loading = ref(false)
const showHeat = ref(true), showClusters = ref(false), showTop5 = ref(true)
const showTrack = ref(false), heatRadius = ref(26), heatOpacity = ref(.94)
const wrapper = ref(null), fullscreen = ref(false)
let map = null
let layerGroup = null
let selectionGroup = null
let simulationTrail = null
const simulationProfile = computed(() => props.simulation ? trailProfile(props.simulation) : null)
let baseLayer = null, resizeObserver = null, disposed = false, loadVersion = 0, sourceVersion = 0
let heatLayer = null, heatPoints = null, heatRadiusKey = null, heatOpacityKey = null
const provider = ref(store.config.keys.starcloud ? 'starcloud' : store.config.keys.amap ? 'amap' : 'esri')
const baseState = ref('loading'), baseMessage = ref('正在加载底图…'), fallbackReason = ref('')
const tried = new Set()
const selectedId = ref(null), nearbyIds = ref([])
const selectedSample = computed(() => data.value?.samples?.find(s=>s.id === selectedId.value))
const sampleRows = computed(() => sampleMetrics.map(([key,label,unit])=>({key,label,unit,
  value:selectedSample.value?.values?.[key], interpolated:selectedSample.value?.interpolated?.[key], source:selectedSample.value?.sources?.[key],
  rawText:selectedSample.value?.quality?.raw_text?.[key], rawPreserved:selectedSample.value?.quality?.raw_preserved?.[key]})))
const sourceNames = {starcloud:'星图卫星影像', amap:'高德街道图', esri:'Esri 卫星图', osm:'OSM 街道图'}
const sourceMaxZoom = source => source === 'amap' ? 17 : source === 'starcloud' ? 18 : 19

async function refreshDetection() {
  try {await store.runBlackSpots()} catch(e) {toastErr(`检测更新失败：${e.message}`)}
}

function updateFullscreen() { fullscreen.value = document.fullscreenElement === wrapper.value }
async function toggleFullscreen() {
  try {
    if (fullscreen.value) await document.exitFullscreen()
    else await wrapper.value?.requestFullscreen()
  } catch { toastErr('当前窗口不支持全屏，请使用浏览器全屏模式。') }
}

function selectSource(source, automatic = false) {
  if (!map) return
  if (!automatic) { tried.clear(); fallbackReason.value = '' }
  const previous = provider.value
  const c = map.getCenter()
  let center = [c.lat, c.lng]
  if (previous === 'amap') center = gcjToWgs(center)
  if (source === 'amap') center = wgsToGcj(center)
  const version = ++sourceVersion
  baseLayer?.remove()
  provider.value = source
  tried.add(source)
  map.setMaxZoom(sourceMaxZoom(source))
  map.setView(center, Math.min(map.getZoom(), sourceMaxZoom(source)), {animate:false})
  baseState.value = 'loading'; baseMessage.value = `正在加载${sourceNames[source]}…`
  let successes = 0, failures = 0, fallbackQueued = false
  const report = (state, message) => {
    if (disposed || version !== sourceVersion) return
    baseState.value = state; baseMessage.value = message
    if (state !== 'error' || fallbackQueued) return
    const next = ['starcloud','amap','esri','osm'].find(s => !tried.has(s)
      && (s !== 'amap' || store.config.keys.amap) && (s !== 'starcloud' || store.config.keys.starcloud))
    if (next) {
      fallbackQueued = true
      fallbackReason.value = `${sourceNames[source]}加载失败：${message}；已尝试备用底图。`
      queueMicrotask(() => { if (!disposed && version === sourceVersion) selectSource(next, true) })
    }
  }
  if (source === 'amap') baseLayer = amapStaticLayer(api.amapStaticMap, report)
  else {
    const osm = source === 'osm', satellite = source === 'starcloud'
    // 星图瓦片由后端代理并使用当前会话密钥：必须带 X-Session-Id 头（自定义 createTile，会话 id 不进入 URL）。
    baseLayer = satellite ? starcloudTileLayer({ sessionId:getSessionId, maxZoom:sourceMaxZoom(source) })
      : L.tileLayer(osm
      ? 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'
      : 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {
      maxZoom:sourceMaxZoom(source), keepBuffer:1,
      attribution:osm ? '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>' : 'Esri',
    })
    let firstError = ''
    baseLayer.on('tileload', () => { successes++; report('ready', `${sourceNames[source]}已加载`) })
    baseLayer.on('tileerror', (event) => {
      failures++
      if (!firstError && typeof event?.error?.message === 'string') firstError = event.error.message
      const detail = firstError && /星图|Unsupported|Token|会话/.test(firstError) ? firstError : '底图服务不可达或拒绝访问'
      if (failures >= 3 && !successes) report('error', detail)
      else if (successes) report('partial', '部分底图未加载，可重试或切换底图')
    })
    baseLayer.on('load', () => { if (failures && !successes) report('error', firstError && /星图|Token|会话/.test(firstError) ? firstError : '底图服务不可达或拒绝访问') })
  }
  baseLayer.addTo(map)
  render()
}

function initMap() {
  if (map || !el.value) return
  // 小屏（容器或窗口 ≤640px）：Leaflet 默认署名栏会压在地图上盖住选点；改为把同一署名节点（保留完整链接与文字）
  // 移出地图容器，放在地图下方独立一行常显、允许换行，并随缩放按钮水平对齐；缩放按钮仍留在地图内左上。
  function setupAttribution() {
    const control = map.attributionControl && map.attributionControl.getContainer && map.attributionControl.getContainer()
    if (!control) return
    const container = map.getContainer()
    control.setAttribute('aria-label', '地图署名与数据来源')
    if (!control.parentNode || !container.parentNode) return
    const home = control.parentNode
    const row = document.createElement('div')
    row.className = 'leaflet-attribution-row'
    // 独立行放到地图外层（.map-shell 之外），避免被圆形地图容器裁剪；跟随 .wrap 宽度。
    const host = container.closest('.wrap') || container.parentNode
    host.parentNode.insertBefore(row, host.nextSibling)
    const link = control.querySelector('a[href^="https://leafletjs.com"]')
    const sync = () => {
      const width = container.clientWidth || window.innerWidth || 0
      const small = (width > 0 && width <= 640) || (window.innerWidth || 0) <= 640
      if (small) {
        if (control.parentNode !== row) row.appendChild(control)
        row.hidden = false
        control.classList.add('attribution-below')
      } else {
        if (control.parentNode !== home) home.appendChild(control)
        row.hidden = true
        control.classList.remove('attribution-below')
      }
    }
    if (link) link.title = 'Leaflet 署名（保留完整链接）'
    // 署名链接保持默认可点击：不拦截跳转。
    map.on('resize', sync)
    sync()
    setTimeout(sync, 0)
  }
  map = L.map(el.value, { zoomControl: true, attributionControl: true, minZoom:1, worldCopyJump:true })
  setupAttribution()
  map.createPane('sampleFocus').style.zIndex = '625' // 高于Top5标记，低于提示和弹窗。
  layerGroup = L.layerGroup().addTo(map)
  selectionGroup = L.layerGroup().addTo(map)
  map.setView([30, 105], 3)   // 中性初始视角；有数据后 fitBounds
  map.on('click', onMapClick)
  selectSource(provider.value)
  resizeObserver = new ResizeObserver(() => map?.invalidateSize())
  resizeObserver.observe(el.value)
}

function onMapClick(event) {
  if (props.simulation || !data.value) return
  const d = displayed.value
  nearbyIds.value = nearestSamples(d.samples, event.containerPoint || map.latLngToContainerPoint(event.latlng),
    coord=>map.latLngToContainerPoint(coord), Math.max(heatRadius.value,14))
  selectedId.value = nearbyIds.value[0] ?? null
}

function renderSimulation(fit) {
  const sim = props.simulation
  const coordinates = sim.mapping.positions.map(p=>p ? (provider.value === 'amap' ? wgsToGcj(p) : p) : null)
  const visible = coordinates.filter(Boolean)
  const values = sim.concentrations[props.frameIndex]
  if (!visible.length || !values) { simulationTrail?.setSegments([]); return }
  const segments = trailSegments(sim, props.frameIndex, simulationProfile.value).map(s => ({ ...s,
    from: provider.value === 'amap' ? wgsToGcj(s.from) : s.from,
    to: provider.value === 'amap' ? wgsToGcj(s.to) : s.to }))
  if (!simulationTrail) simulationTrail = simulationTrailLayer(segments).addTo(map)
  else simulationTrail.setSegments(segments)
  const source=sim.source.source_effective_chainage_m ?? sim.source.chainage_m
  if (source != null) {
    let nearest=0
    for(let i=1;i<sim.chainage.length;i++) if(Math.abs(sim.chainage[i]-source)<Math.abs(sim.chainage[nearest]-source))nearest=i
    if (coordinates[nearest]) {
      L.circleMarker(coordinates[nearest],{className:'simulation-source',radius:10,color:'#fff',weight:3,fillColor:'#f43f5e',fillOpacity:.9})
        .addTo(layerGroup).bindPopup(`情景排放点 · 实际计算桩号 ${numberText(sim.chainage[nearest],1)} m<br>`
          + `假定污染源（非识别结果）<br>T+${numberText(sim.times[props.frameIndex])} h · 浓度 ${numberText(values[nearest])} mg/L`)
    }
  }
  if (fit) map.fitBounds(L.latLngBounds(visible),{padding:[35,35],maxZoom:17})
}

function syncHeat(d) {
  if (!showHeat.value || !d?.heat?.length) {
    if (heatLayer?.canvas) heatLayer.canvas.style.display = 'none'
    return
  }
  if (!heatLayer || heatPoints !== d.heat || heatRadiusKey !== heatRadius.value || heatOpacityKey !== heatOpacity.value) {
    if (heatLayer && map.hasLayer(heatLayer)) map.removeLayer(heatLayer)
    heatLayer = severityLayer(d.heat, {radius:heatRadius.value, opacity:heatOpacity.value})
    heatPoints = d.heat; heatRadiusKey = heatRadius.value; heatOpacityKey = heatOpacity.value
  }
  if (!map.hasLayer(heatLayer)) heatLayer.addTo(map)
  if (heatLayer.canvas) heatLayer.canvas.style.display = ''
}

function render(fit = false) {
  if (!map || !layerGroup) return
  layerGroup.clearLayers()
  selectionGroup.clearLayers()
  if (props.simulation) {
    if (heatLayer && map.hasLayer(heatLayer)) map.removeLayer(heatLayer)
    renderSimulation(fit); return
  }
  if (simulationTrail) { map.removeLayer(simulationTrail); simulationTrail = null }
  const d = displayed.value
  if (!d) {
    if (heatLayer && map.hasLayer(heatLayer)) map.removeLayer(heatLayer)
    return
  }

  // 轨迹
  if (d.track?.length) {
    const line = L.polyline(d.track, { color: '#a4dcff', weight: 1, opacity: .6 })
    if (showTrack.value) {
      line.addTo(layerGroup)
      line.bindPopup(`走航轨迹 · ${d.track.length} 个点`)
    }
    if (fit) map.fitBounds(line.getBounds(), { padding: [24, 24], maxZoom:17 })
  }

  // 邻域平均严重程度；开关只增删缓存图层，不重复生成 1805 点栅格。
  syncHeat(d)

  // 聚类热点
  for (const c of (showClusters.value ? d.clusters || [] : [])) {
    L.circle(c.center, {
      radius: c.radius_m, color: c.color, weight: 1.5,
      fillOpacity: .06, dashArray: '5,5',
    }).addTo(layerGroup)

    L.circleMarker(c.center, {
      radius: Math.max(6, Math.min(16, Math.sqrt(c.count) * 1.6)),
      color: c.color, weight: 2, fillColor: c.color, fillOpacity: .55,
    }).addTo(layerGroup).bindPopup(
      `<b>热点 ${c.id} — ${c.grade}</b><br>`
      + `采样点：${c.count} 个<br>`
      + `时空增强评分均值：${c.avg_score}<br>`
      + `聚类显示半径：${Math.round(c.radius_m)} m<br>`
      + `时间：${c.time_range[0].slice(11, 19)} ~ ${c.time_range[1].slice(11, 19)}<br>`
      + `氨氮均值：${c.ammonia_mean ?? '—'} mg/L<br>`
      + `DO 均值：${c.do_mean ?? '—'} mg/L`,
    )
  }

  // Top-5 严重点位
  for (const p of (showTop5.value ? d.top5 || [] : [])) {
    L.marker(p.coord, {
      icon: L.divIcon({
        className: '',
        html: `<div style="background:${p.color};color:#fff;width:24px;height:24px;`
            + `border-radius:50%;display:flex;align-items:center;justify-content:center;`
            + `font-weight:700;font-size: 16px;border:2px solid #fff;`
            + `box-shadow:0 0 8px rgba(0,0,0,.7)">${p.rank}</div>`,
        iconSize: [24, 24], iconAnchor: [12, 12],
      }),
    }).addTo(layerGroup).bindPopup(
      `<b>第 ${p.rank} 严重点位 — ${p.grade}</b><br>`
      + `时间：${p.time}<br>`
      + `原始综合指数：${p.raw_score ?? '—'}<br>`
      + `时空增强排序评分：${p.score}<br>`
      + `氨氮：${p.ammonia ?? '—'} mg/L<br>`
      + `溶解氧：${p.do ?? '—'} mg/L<br>`
      + `COD：${p.cod ?? '—'} mg/L<br>`
      + `浊度：${p.turbidity ?? '—'} NTU`,
    )
  }
  renderSelection()
}

function renderSelection() {
  if (!selectionGroup || props.simulation) return
  selectionGroup.clearLayers()
  const selected=displayed.value?.samples?.find(s=>s.id === selectedId.value)
  if (selected) {
    const node=document.createElement('div')
    node.className='sample-popup'
    node.textContent=[`采样点 #${selected.id+1} · ${selected.grade}`, selected.time || '时间未提供',
      ...sampleMetrics.map(([key,label,unit])=>`${label}：${numberText(selected.values[key])} ${unit}`
        + (selected.values[key] == null && selected.interpolated[key] != null ? `（缺测；插值参考 ${numberText(selected.interpolated[key])}）` : '')),
      `原始综合指数：${numberText(selected.raw_score)}`].join('\n')
    if (selected.quality) node.textContent += '\n质控：' + selected.quality.label
      + '\n' + selected.quality.reasons.map(r=>r.message).join('、') + '\n标记不撤销阈值预警，不能确认仪器故障。'
    L.circleMarker(selected.coord,{pane:'sampleFocus',radius:9,color:'#fff',weight:3,fillColor:'#159aff',fillOpacity:1})
      .addTo(selectionGroup).bindPopup(node,{minWidth:Math.min(240,map.getSize().x-60),maxWidth:310,maxHeight:280}).openPopup()
  }
}

async function load() {
  const version = ++loadVersion
  selectedId.value = null; nearbyIds.value = []
  emit('warnings', [])
  if (props.simulation) { data.value=null;render(true);return }
  if (!store.status.has_data) { data.value = null; loading.value = false; render(); return }
  loading.value = true
  try {
    const result = await api.traceMap()
    if (disposed || version !== loadVersion) return
    data.value = result
    emit('availability',result.samples?.length || 0)
    const warningSource = Array.isArray(result.warnings)
      ? result.warnings
      : (result.samples || []).filter(sample => sample.warning)
    emit('warnings', warningSource.map(sample => ({
      id: sample.id, time: sample.time || '', coord: sample.coord || null, grade: sample.grade || '',
      severity: sample.grade || sample.severity || sample.warning_detail?.severity_label || '',
    })))
    render(true)
    focusEvidence()
  } catch (e) {
    if (!disposed && version === loadVersion) toastErr(`地图数据加载失败：${e.message}`)
  } finally {
    if (version === loadVersion) loading.value = false
  }
}

onMounted(() => { initMap(); load(); document.addEventListener('fullscreenchange', updateFullscreen) })
onBeforeUnmount(() => {
  disposed = true; loadVersion++; sourceVersion++; resizeObserver?.disconnect()
  document.removeEventListener('fullscreenchange', updateFullscreen)
  map?.remove(); map = null; layerGroup = null; selectionGroup = null
  simulationTrail = null
})

watch(() => [store.status.has_data, store.status.black_spot_count, store.status.analysis_revision, store.status.detection_algorithm_version, store.status.results_revision], load)
watch([showHeat, showClusters, showTop5, showTrack, heatRadius, heatOpacity], () => render())
watch(selectedId,renderSelection)
watch(selectedId,id=>{ if (focusingFromParent) return; emit('select',id===null?null:(data.value?.samples?.find(sample=>sample.id===id)||null)) }, {flush:'sync'})
let focusingFromParent = false
function focusEvidence() {
  const sample=data.value?.samples?.find(s=>s.id===props.focusSampleId)
  if (props.focusSampleId === null) {
    if (selectedId.value !== null) { focusingFromParent = true; selectedId.value = null; nearbyIds.value = []; focusingFromParent = false }
    return
  }
  // 父组件选中了本图暂时没有的采样点（如预警列表在候选面板中选择）时，不把本图置空、不向父组件回传 null。
  if (!sample) return
  focusingFromParent = true
  selectedId.value=sample.id
  nearbyIds.value=[sample.id]
  focusingFromParent = false
}
watch(()=>props.focusSampleId,focusEvidence)
watch(()=>props.simulation,load)
watch(()=>props.frameIndex,()=>render())
watch(() => [store.config.keys.starcloud, store.config.keys.amap], ([starcloud, amap], [hadStarcloud, hadAmap]) => {
  // 新增密钥（含刚保存的会话密钥）时切到可用底图；已有底图时换/清密钥会重新拉取。
  if (starcloud && (!hadStarcloud || provider.value === 'starcloud')) { selectSource('starcloud'); return }
  if (amap && (!hadAmap || provider.value === 'amap')) { selectSource('amap'); return }
  if (provider.value === 'starcloud' && !starcloud) selectSource('esri')
  else if (provider.value === 'amap' && !amap && !starcloud) selectSource('esri')
})
// 星图密钥状态/测试结果变化（保存、清除、换值、测试）时，若当前底图仍是星图也刷新瓦片。
watch(() => [store.config.key_state?.starcloud?.source, store.config.key_state?.starcloud?.verified,
  store.config.key_state?.starcloud?.configured], () => {
  if (provider.value === 'starcloud' && store.config.keys.starcloud && !disposed) selectSource('starcloud')
})
// 首次连接拿到会话后，若此前没有会话 id（星图瓦片不会匿名请求），重新拉取当前底图。
watch(() => store.ready, ready => {
  if (ready && !disposed && provider.value === 'starcloud' && store.config.keys.starcloud) selectSource('starcloud')
})
</script>

<template>
  <div ref="wrapper" class="wrap">
    <p v-if="!simulation && store.status.detection_outdated" class="map-warning">已有热点使用旧算法，请更新检测以重新计算热点与排序。
      <button type="button" :disabled="store.loading || store.chatRunning" @click="refreshDetection">更新检测</button>
    </p>
    <div class="basemap-options" role="group" aria-label="底图与地图视图">
      <label>地图底图
        <select :value="provider" @change="selectSource($event.target.value)">
          <option value="starcloud">星图卫星影像{{ store.config.keys.starcloud ? '' : '（需配置 Token）' }}</option>
          <option value="amap">高德街道图{{ store.config.keys.amap ? '' : '（需配置 Web服务 Key）' }}</option>
          <option value="esri">Esri 卫星图</option>
          <option value="osm">OSM 街道图</option>
        </select>
      </label>
      <button type="button" @click="selectSource(provider)">重试底图</button>
      <button type="button" @click="toggleFullscreen">{{ fullscreen ? '退出全屏' : '全屏查看' }}</button>
      <span role="status" :class="{ 'map-error':baseState === 'error' }">{{ baseMessage }}</span>
    </div>
    <p v-if="fallbackReason" class="map-warning">{{ fallbackReason }}</p>
    <p v-if="baseState === 'error'" class="map-warning">底图暂不可用，轨迹与热力图仍可查看。请检查网络或切换底图。</p>
    <div v-if="!simulation" class="layer-options" role="group" aria-label="显示图层">
      <label><input v-model="showHeat" type="checkbox" />严重程度热力图</label>
      <label><input v-model="showTrack" type="checkbox" />走航轨迹</label>
      <label><input v-model="showClusters" type="checkbox" />聚类范围</label>
      <label><input v-model="showTop5" type="checkbox" />Top5 点位</label>
      <details class="heat-settings">
        <summary>热力显示</summary>
        <div class="heat-sliders">
          <label>色带宽度<input v-model.number="heatRadius" aria-label="热力显示半径" type="range" min="12" max="42" step="1" /><span>{{ heatRadius }} px</span></label>
          <label>颜色强度<input v-model.number="heatOpacity" aria-label="热力不透明度" type="range" min="0.4" max="1" step="0.02" /><span>{{ Math.round(heatOpacity*100) }}%</span></label>
        </div>
      </details>
    </div>
    <p v-if="!simulation && data?.samples?.length" class="click-hint">点击污染色带查看最近采样点；同位置多条记录可按时间切换。</p>
    <p v-if="simulation" class="click-hint">假定源情景 · 初始仅标注有坐标的源位置。色带表示当前帧相对初始值的{{ simulation.constituent === 'do' ? 'DO下降量' : '浓度增量' }}，不是独立源贡献或二维污染范围；节点间线性显示，回退和复位不会保留未来轨迹。</p>
    <p v-if="simulation?.mapping.confirmation === 'automatic_scenario_preview_unconfirmed'" class="map-warning">已自动选取单向航段进行地图预览 · 实际水流方向尚未确认，可在航段设置中调整。</p>
    <p v-if="simulation && simulation.mapping.complete === false" class="map-warning">部分河段有坐标：{{numberText(simulation.mapping.mapped_range_m[0],1)}}–{{numberText(simulation.mapping.mapped_range_m[1],1)}} m / 模型终点 {{numberText(simulation.mapping.model_range_m[1],1)}} m。未覆盖的源点或色带不在地图显示。</p>
    <div v-if="!store.status.has_data && !simulation" class="tip">
      上传走航数据后显示严重程度热力图；完成黑臭检测后叠加热点和严重点位。
    </div>
    <div class="map-shell">
      <div ref="el" class="map"></div>
      <div v-if="data" class="legend">
      <div class="lg-title">相对 {{ data.target_water_class }} 类的综合污染指数</div>
      <div class="gradient"></div>
      <div class="ticks"><span v-for="v in [0,1,2,3,5,8]" :key="v" :style="{left:`${v/8*100}%`}">{{ v === 8 ? '≥8' : v }}</span></div>
        <div class="lg-note">绿 → 黄 → 橙 → 红 · 数字为 Top5</div>
      </div>
      <div v-else-if="simulation" class="legend">
        <div class="lg-title">模拟{{ simulation.label }} · mg/L</div>
        <div class="gradient" style="background:linear-gradient(90deg,#6f236b,#f43f5e 65%,#ffded5)"></div>
        <div class="sim-ticks"><span>0</span><span>{{ numberText(simulationProfile.max) }}</span></div>
        <div class="lg-note">{{ simulation.constituent === 'do' ? '相对初始DO下降量' : '相对初始浓度增量' }} · 播放帧统一增量色标 · 源点可点击</div>
        <div class="lg-note">可视下限 {{ simulationProfile.threshold.toExponential(1) }} mg/L（仅显示用）</div>
      </div>
    </div>
    <section v-if="selectedSample && !simulation" class="sample-detail" aria-label="采样点水质详情">
      <div class="sample-heading"><b>采样点 #{{ selectedSample.id+1 }} · {{ selectedSample.grade }}</b><button type="button" @click="selectedId=null">关闭</button></div>
      <p>{{ selectedSample.time || '时间未提供' }} · WGS-84 {{ numberText(selectedSample.coord[0],6) }}, {{ numberText(selectedSample.coord[1],6) }}</p>
      <p v-if="selectedSample.quality">质控：{{ selectedSample.quality.label }}。标记不撤销阈值预警，不能确认仪器故障。</p>
      <ul v-if="selectedSample.quality?.reasons?.length"><li v-for="(reason, i) in selectedSample.quality.reasons" :key="i">{{ reason.parameter === 'ammonia_nitrogen' ? '氨氮' : reason.parameter === 'dissolved_oxygen' ? 'DO' : '采样' }}：{{ reason.message }}</li></ul>
      <label v-if="nearbyIds.length>1">附近记录（{{ nearbyIds.length }} 条）
        <select v-model.number="selectedId"><option v-for="id in nearbyIds" :key="id" :value="id">#{{ id+1 }} · {{ data.samples.find(s=>s.id===id)?.time }}</option></select>
      </label>
      <div class="sample-metrics"><div v-for="row in sampleRows" :key="row.key"><span>{{ row.label }}</span><b>{{ numberText(row.value) }} {{ row.unit }}</b><small v-if="row.value == null && row.interpolated != null">缺测 · 插值参考 {{ numberText(row.interpolated) }}</small><small v-else>{{ row.value == null ? '缺测' : row.source === 'observed' ? '原始观测' : '记录值（无插值标记）' }}</small><small v-if="row.rawPreserved">导入原值：{{ row.rawText ?? '缺测' }}</small><small v-else-if="row.rawPreserved === false">旧记录未单独保留原值</small></div></div>
      <p>原始综合污染指数：{{ numberText(selectedSample.raw_score) }}</p>
      <AskContext :selector="{kind:'sample',sample_id:selectedSample.id}" :disabled="loading" label="让AI分析这个采样点" />
    </section>
    <p v-if="!simulation" class="map-footnote">沿线颜色表示相对 {{ data?.target_water_class || store.status.target_water_class }} 类的污染指数；横向晕染仅供显示，不表示污染范围。≥8 使用上限色，原始值见点位详情。</p>
    <p v-else class="map-footnote">{{ simulation.mapping.reason }} {{ simulation.notice }}</p>
  </div>
</template>

<style scoped>
.wrap { position:relative;min-width:0; }
.map :deep(.sample-popup) { white-space:pre-line;min-width:0;line-height:1.6;overflow-wrap:break-word; }
.click-hint { color:var(--c-sub);font-size: var(--font-label);line-height:1.8;margin:10px 0 12px;padding-left:11px;border-left:2px solid var(--c-accent); }
.sample-detail { margin-top:16px;padding:18px;background:var(--c-surface-2);border:1px solid var(--c-border);border-left:3px solid var(--c-accent);border-radius:10px;font-size: var(--font-label);overflow-wrap:anywhere; }
.sample-detail p { color:var(--c-sub);line-height:1.8; }
.sample-heading { display:flex;align-items:center;justify-content:space-between;gap:12px; }
.sample-heading b { font-size: var(--font-body);font-weight:600; }
.sample-heading button { color:var(--c-sub);background:var(--c-surface);border:1px solid var(--c-border);padding:6px 10px;border-radius:6px;cursor:pointer;flex-shrink:0; }
.sample-detail select { max-width:100%;background:var(--c-surface);color:var(--c-ink);padding:8px;border:1px solid var(--c-border);border-radius:6px; }
.sample-metrics { display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin:16px 0; }
.sample-metrics>div { display:grid;align-content:start;gap:6px;min-width:0;background:var(--c-surface);padding:12px;border-radius:7px; }
.sample-metrics>div>span { color:var(--c-sub);font-size: var(--font-label); }
.sample-metrics b { font-size: var(--font-content);line-height:1.6;font-weight:600;font-variant-numeric:tabular-nums; }
.sample-metrics small { color:var(--c-sub); }
.sim-ticks { display:flex;justify-content:space-between;margin-top:3px; }
.inverse-gradient { transform:scaleX(-1); }
.map-shell { position:relative; }
.wrap:fullscreen { background:var(--c-bg);padding:16px;overflow:auto; }
.wrap:fullscreen .map { height:calc(100dvh - 160px);min-height:350px; }
.basemap-options { display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:12px;padding:12px;background:var(--c-surface-2);border:1px solid var(--c-border);border-radius:9px;color:var(--c-sub);font-size: var(--font-label); }
.basemap-options>span { flex-basis:100%;font-size: var(--font-label);line-height:1.7;padding-top:3px;overflow-wrap:anywhere; }
.basemap-options label { display:flex;align-items:center;gap:9px;margin-right:auto;min-width:0; }
.basemap-options select,.basemap-options button { background:var(--c-surface);color:var(--c-ink);border:1px solid var(--c-border);border-radius:7px;padding:8px 10px;font:inherit;min-height:36px; }
.basemap-options button { flex-shrink:0; }
.basemap-options button:hover { border-color:var(--c-accent); }
.map-warning,.map-error { color:#f0bc67;font-size: var(--font-label);line-height:1.8; }
.map-warning { padding:9px 12px;border-left:2px solid #b2833b;background:#b2833b0d;border-radius:0 6px 6px 0; }
.layer-options { display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:12px;color:var(--c-sub);font-size: var(--font-label); }
.layer-options label { display:flex;align-items:center;gap:7px;cursor:pointer; }
.layer-options>label { padding:6px 9px;border:1px solid var(--c-border);border-radius:6px;background:var(--c-surface);min-height:34px; }
.layer-options input[type=checkbox] { margin:0;accent-color:var(--c-accent);width:14px;height:14px; }
.layer-options>label:has(input:checked) { color:var(--c-ink);background:var(--c-surface-2); }
.map { height:clamp(460px,65vh,640px);border-radius:10px;border:1px solid var(--c-border);overflow:hidden;z-index:0; }
.map-footnote { color:var(--c-sub);font-size: var(--font-label);line-height:1.8;margin:12px 0 0; }
.heat-settings { margin-left:auto;position:relative; }
.heat-settings summary { cursor:pointer;padding:6px 9px;min-height:34px; }
.heat-sliders { position:absolute;right:0;top:40px;z-index:600;width:270px;padding:14px;border:1px solid var(--c-border);border-radius:9px;background:var(--c-surface-2);box-shadow:var(--shadow-float); }
.heat-sliders label { align-items:center;gap:10px;margin:7px 0;font-size: var(--font-label); }
.heat-sliders input { width:110px;accent-color:var(--c-accent); }
.tip { padding:32px 18px;text-align:center;color:var(--c-sub);font-size: var(--font-body);line-height:1.8; }
.legend { position:absolute;left:10px;bottom:10px;z-index:500;background:rgba(23,33,43,.94);border:1px solid var(--c-border);border-radius:8px;padding:9px 12px;font-size: var(--font-label);line-height:1.7;pointer-events:none; }
.lg-title { font-weight:600;margin-bottom:3px; }
.lg-note { margin-top:4px;padding-top:4px;border-top:1px solid var(--c-border);color:var(--c-sub); }
.gradient { width:205px;height:9px;border-radius:4px;background:linear-gradient(to right,#17a05c 0%,#58d352 12.5%,#ffd91e 25%,#ff7b18 37.5%,#ef2825 62.5%,#ac002d 100%); }
.ticks { position:relative;height:20px;color:var(--c-sub); }
.ticks span { position:absolute;transform:translateX(-50%); }
@media(max-width:600px){
  .basemap-options{padding:10px}.basemap-options label{flex-wrap:wrap;max-width:100%;width:100%;margin:0}
  .basemap-options select{max-width:100%;min-width:0;flex:1}
  .map{height:460px;max-height:70dvh;min-height:320px}.legend{max-width:calc(100% - 20px)}.gradient{max-width:100%}
  .layer-options{gap:6px}.layer-options>label{font-size: var(--font-label);padding:6px 8px}
  .heat-settings{margin-left:0}.heat-sliders{left:0;right:auto;width:min(270px,calc(100vw - 60px))}
  .sample-detail{padding:13px}.sample-metrics{grid-template-columns:repeat(2,minmax(0,1fr));gap:7px}
  .sample-metrics>div{padding:9px}.sample-metrics b{font-size: var(--font-body)}
}
</style>
