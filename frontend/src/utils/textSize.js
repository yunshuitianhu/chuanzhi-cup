// 大字模式：仅放大界面字号变量（html[data-text-size="large"]），可切换、可记忆，不改变浏览器缩放。
export const TEXT_SIZE_KEY = 'wq:text-size'
export const TEXT_SIZE_EVENT = 'wq:text-size-change'

export function normalizeTextSize(value) {
  return value === 'large' ? 'large' : 'standard'
}

export function textSizeLabel(value) {
  return normalizeTextSize(value) === 'large' ? '大字模式' : '标准字号'
}

export function readTextSize(storage = globalThis.localStorage) {
  try { return normalizeTextSize(storage?.getItem(TEXT_SIZE_KEY)) } catch { return 'standard' }
}

export function applyTextSize(value, { doc = globalThis.document, storage = globalThis.localStorage } = {}) {
  const mode = normalizeTextSize(value)
  try { doc?.documentElement?.setAttribute('data-text-size', mode) } catch { /* optional */ }
  try { storage?.setItem(TEXT_SIZE_KEY, mode) } catch { /* UI preference is optional. */ }
  try { globalThis.dispatchEvent?.(new CustomEvent(TEXT_SIZE_EVENT, { detail: mode })) } catch { /* optional */ }
  return mode
}

export function chartFontSize(mode) {
  return normalizeTextSize(mode) === 'large' ? 18 : 16
}

let echartsLib
function defaultInstances() {
  return (echartsLib || []).slice()
}

export function collectCharts(mode) {
  const size = chartFontSize(mode)
  applyChartFontSize(defaultInstances(), size)
}

export function applyChartFontSize(instances, size) {
  for (const inst of instances || []) {
    if (!inst || typeof inst.setOption !== 'function') continue
    const old = inst._textSize
    if (old === size) continue
    inst._textSize = size
    try {
      // ECharts 中未显式设置 fontSize 的刻度/图例/提示会继承根 textStyle。
      inst.setOption({ textStyle: { fontSize: size } })
    } catch { /* 图表更新失败不影响页面；下次完整渲染仍按新字号生成。 */ }
  }
  return size
}

// EChart.vue 在实例初始化/合并后登记实例，供全局切换时统一刷新字体。
export function registerCharts(client, instances) {
  if (client && instances) { echartsLib = instances; return }
  const known = echartsLib || []
  if (!known.includes(client)) known.push(client)
  echartsLib = known
}
