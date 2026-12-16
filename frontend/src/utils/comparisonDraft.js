// 同批对照“输入”草稿：刷新/离开页面后在 sessionStorage 保留可复查的参数。
// 安全边界：只保存输入和所属项目范围键（scopeKey）；comparison_id、结果、令牌、确认勾选一律不保存、不恢复、不自动提交。
export const INPUTS_KEY = 'wq:comparison-inputs'
const STRING_FIELDS = ['referencePathText', 'referenceNote', 'modelOrigin', 'monitoringTimezone', 'timeOffsetSeconds',
  'loadKg', 'sourceStartH', 'durationMin', 'toleranceMgL', 'toleranceBasis', 'deltaToleranceMgL', 'absoluteFitBasis']

export function sanitizeInputs(value) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const out = { candidates: [] }
  for (const field of STRING_FIELDS) {
    if (typeof value[field] === 'string') out[field] = value[field].slice(0, 20000)
  }
  if (Array.isArray(value.candidates)) {
    out.candidates = value.candidates
      .filter(item => item && typeof item === 'object' && typeof item.id === 'string' && item.id.length <= 200)
      .slice(0, 3)
      .map(item => ({ id: item.id, chainage: typeof item.chainage === 'string' ? item.chainage.slice(0, 40) : '', edited: item.edited === true }))
  }
  if (!out.candidates.length && !out.toleranceMgL && !out.toleranceBasis) return null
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
