// 配准“仪器时钟修正”的界面说明：记录时间＋修正秒数（与后端 relative = (记录−原点) + time_offset_s 一致）。
// 仅显示层文案；不改变计算，不把修正当作仪器校准或现场核验。
export const CLOCK_CORRECTION_NOTE = '时钟修正按“记录时间＋修正秒数”计算：正值把记录时间向后移，负值向前移。'
export const CLOCK_CORRECTION_EXAMPLES = '仪器钟偏慢 N 秒（实际已过 N 秒、仪器只显示较早时间）填 +N；仪器钟偏快 N 秒填 −N。'
export const CLOCK_CORRECTION_SHORT = '记录时间＋修正秒数（正向后移负向前移）'

/** @param {unknown} seconds */
export function clockCorrectionLabel(seconds) {
  const n = Number(seconds ?? 0)
  const value = Number.isFinite(n) ? n : 0
  if (value === 0) return '时钟修正 0 s（记录时间＋0 秒，不移动）'
  const sign = value > 0 ? '+' : '−'
  const magnitude = Math.abs(value)
  const dir = value > 0 ? '记录时间向后移' : '记录时间向前移'
  return `时钟修正 ${sign}${magnitude} s（记录时间${sign === '+' ? '＋' : '−'}${magnitude} 秒，${dir}）`
}
