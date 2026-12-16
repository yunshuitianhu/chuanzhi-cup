// 同批对照“输入”草稿：刷新/离开页面后在 sessionStorage 保留可复查的参数。
// 安全边界：只保存输入和所属项目范围键（scopeKey）；comparison_id、结果、令牌、确认勾选一律不保存、不恢复、不自动提交。
export const INPUTS_KEY = 'wq:comparison-inputs'
const STRING_FIELDS = ['referencePathText', 'referenceNote', 'modelOrigin', 'monitoringTimezone', 'timeOffsetSeconds',
  'loadKg', 'sourceStartH', 'durationMin', 'toleranceMgL', 'toleranceBasis', 'deltaToleranceMgL', 'absoluteFitBasis']

export function sanitizeInputs(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const out = { candidates: [] }
  for (const field of STRING_FIELDS) {
    const v = value[field]
    // 数字输入框的 v-model 会给出 number（如 toleranceMgL:0.25），统一转成字符串保存，否则会被整字段丢弃。
    if (typeof v === 'string' || (typeof v === 'number' && Number.isFinite(v))) out[field] = String(v).slice(0, 20000)
  }
  if (Array.isArray(value.candidates)) {
    out.candidates = value.candidates
      .filter(item => item && typeof item === 'object' && typeof item.id === 'string' && item.id.length <= 200)
      .slice(0, 3)
      .map(item => ({ id: item.id, chainage: typeof item.chainage === 'string' ? item.chainage.slice(0, 40) : '', edited: item.edited === true }))
  }
  // 只要白名单里任一输入与“初始空表单”不同（选候选、填容限/依据、说明、负荷、时段等），草稿就有效；初始字段（如 referencePathText:'[]'）不算用户输入，纯空/初始草稿仍返回 null。
  const PRISTINE = { referencePathText: '[]', monitoringTimezone: 'Asia/Shanghai', timeOffsetSeconds: '0' }
  // 白名单字段按接受类型还原：toleranceMgL 等可能是数字（number 输入框的 v-model），必须按字符串比较，不能因类型不同被丢弃。
  const filled = STRING_FIELDS.some((field) => {
    const v = (out[field] === undefined || out[field] === null) ? '' : String(out[field]).trim()
    return v !== '' && v !== (PRISTINE[field] ?? '')
  })
  if (!out.candidates.length && !filled) return null
  return out
}

export function saveComparisonInputs(storage, scopeKey, value) {
  try {
    const clean = sanitizeInputs(value)
    if (!clean || !scopeKey) { storage?.removeItem?.(INPUTS_KEY); return false }
    storage.setItem(INPUTS_KEY, JSON.stringify({ v: 1, scope: String(scopeKey), inputs: clean }))
    return true
  } catch { return false }
}

export function loadComparisonInputs(storage, scopeKey) {
  try {
    const raw = storage?.getItem?.(INPUTS_KEY)
    if (!raw || !scopeKey) return null
    const parsed = JSON.parse(raw)
    if (!parsed || parsed.v !== 1 || parsed.scope !== String(scopeKey)) return null
    return sanitizeInputs(parsed.inputs)
  } catch { return null }
}

export function clearComparisonInputs(storage) {
  try { storage?.removeItem?.(INPUTS_KEY) } catch { /* optional */ }
}
