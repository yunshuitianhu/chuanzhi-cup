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

// 图表字号令牌：标准 16px、大字 18px；图表配置里显式写死的刻度/图例字号统一用这两个函数，
// 大字模式切换时 EChart 会重新计算 option（并同步根 textStyle），不再有“大字图仍是标准字号”的图表。
export function chartFontSize(mode) {
  return normalizeTextSize(mode) === 'large' ? 18 : 16
}

/** @param {string} [mode] */
export function chartLabelSize(mode) {
  return chartFontSize(mode)
}

