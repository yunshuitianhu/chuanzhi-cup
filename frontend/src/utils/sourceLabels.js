// 对照/复测/模型结果的界面中文标签（仅显示层映射；接口字段、导出与契约不改）。
// 未知取值原样显示，绝不把缺失编造成某个状态。

export const COMPARISON_STATUS_LABELS = Object.freeze({
  ambiguous: '多个情景并列',
  distinguishable_groups: '可分成多组',
  single_compatible: '仅一个情景容限内',
  baseline_only: '仅零负荷容限内',
  incompatible: '全部超出容限',
  insufficient_evidence: '证据不足',
})

export const COMPARISON_OUTCOME_LABELS = Object.freeze({
  multiple_compatible: '多个情景均与观测相容',
  relative_groups_distinguishable: '相对差异可分但非来源认定',
  single_within_tolerance: '仅一个情景在容限内',
  baseline_retained: '保留零负荷（无新增源）',
  all_exceed_tolerance: '所有情景均超出容限',
  insufficient_matched_records: '有效配准记录不足',
})

export const DISPOSITION_LABELS = Object.freeze({
  retained_baseline: '保留：零负荷基线',
  retained_tied: '保留：并列',
  retained_single: '保留：单一',
})

export const CONTROL_ROLE_LABELS = Object.freeze({
  background_or_candidate_upstream_reference: '上游/背景对照（按当前对照结果取位，未固定）',
  background_control: '背景对照',
  upstream_background_control: '上游背景对照',
  baseline: '零负荷基线',
  current_source: '当前源',
  candidate: '备选情景',
})

export const CONTROL_STATUS_LABELS = Object.freeze({
  pending_field_verification: '待现场核实',
  fixed_upstream_not_inferred: '未推断固定上游点',
  no_fixed_upstream_point: '未设固定上游点',
  relative_only: '仅相对说明',
  model_suggestion_only: '仅模型建议，需现场核实',
  open: '待排查',
})

export const PREDICTED_KEY_LABELS = Object.freeze({
  zero_load: '零负荷（无新增源基线）',
  current_source: '当前源',
  baseline: '零负荷（无新增源基线）',
})

export const TASK_STATUS_LABELS = Object.freeze({
  open: '待排查',
  closed: '已关闭',
  confirmed: '已确认',
  rejected: '已排除',
})

/** @param {Record<string, string>} map @param {any} value */
export function labelOf(map, value) {
  if (value === null || value === undefined || value === '') return '—'
  const key = String(value)
  return Object.prototype.hasOwnProperty.call(map, key) ? map[key] : key
}

/** 预测键：已知键（zero_load/current_source/baseline/hypothesis id）映射为中文，保留原键供核对。 */
/** @param {any} item @param {any} value */
export function predictedLabel(item, value) {
  if (item && typeof item === 'object') {
    if (value === item.hypothesis_id && (item.display_label || item.label)) return item.display_label || item.label
    if (value === item.role && item.baseline === true) return '零负荷（无新增源基线）'
  }
  return labelOf(PREDICTED_KEY_LABELS, value)
}

/** @param {any} status */
export function comparisonStatusText(status) {
  return labelOf(COMPARISON_STATUS_LABELS, status)
}

/** 对照结果一句话摘要（按实时分组生成，不写死数量）。 */
/** @param {Record<string, any> | null | undefined} result */
export function comparisonHeadline(result) {
  if (!result || typeof result !== 'object') return ''
  const status = comparisonStatusText(result.status)
  const verified = result.absolute_fit_assessed === true ? '绝对拟合已按依据评估' : '绝对拟合尚未评估'
  /** @type {any[]} */
  const groups = Array.isArray(result.relative_groups) ? result.relative_groups : []
  const baselineRetained = result.outcome === 'baseline_retained' || groups.some(/** @param {any} g */ (g) => /** @type {any[]} */ (g.labels || []).some((l) => /零负荷|baseline/i.test(String(l))))
  const totalLabels = new Set()
  for (const g of groups) for (const l of /** @type {any[]} */ (g.labels || [])) totalLabels.add(l)
  if (result.status === 'ambiguous' && groups.length && totalLabels.size) {
    return `本次仍有 ${totalLabels.size} 个情景无法区分${baselineRetained ? '，包含零负荷' : ''}（${status}）。`
  }
  if (result.status === 'distinguishable_groups' && groups.length) {
    return `本次可区分为 ${groups.length} 组（${status}）；分组只表示相对差异，不是来源认定。`
  }
  if (result.status === 'single_compatible') return `本次仅 1 个情景在容限内（${status}）；仍需结合反证复核，不是来源认定。`
  if (result.status === 'baseline_only') return '本次只有零负荷（无新增源）在容限内，保留无新增源假设。'
  if (result.status === 'incompatible') return '本次所有情景都超出容限；不能据此认定来源，请核对模型与数据。'
  if (result.status === 'insufficient_evidence') return '有效同批配准记录不足，证据不足，不生成对照结论。'
  return `${status}`
}

/** 匹配/排除统计句：本次 X / Y 条可对照，Z 条排除。 */
/** @param {{evidence?: {matched?: number | null, records?: number | null, excluded?: number | null} | null} | null | undefined} result */
export function matchedSummary(result) {
  const ev = result?.evidence
  if (!ev) return ''
  const matched = ev.matched ?? 0, records = ev.records ?? 0, excluded = ev.excluded ?? Math.max(0, records - matched)
  return `${matched} / ${records} 条可对照，${excluded} 条排除`
}

/** @param {{within?: boolean | null} | null | undefined} s */
export function scenarioVerdictLabel(s) {
  if (!s) return '—'
  if (s.within === true) return '容限内'
  if (s.within === false) return '超出容限'
  return '未判定'
}
