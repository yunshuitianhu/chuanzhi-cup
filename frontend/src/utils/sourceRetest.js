/** 阶段C预览/确认的作用域校验与小工具。 */
export function comparisonRefCurrent(ref, current) {
  if (!ref || typeof ref !== 'object' || !current) return false
  return ref.workspace === current.workspace
    && (ref.projectId ?? null) === (current.projectId ?? null)
    && ref.analysis_revision === current.analysisRevision
    && ref.results_revision === current.resultsRevision
}
export function sourceRetestMatches(response, ref, current) {
  if (!response || typeof response !== 'object' || !ref || !comparisonRefCurrent(ref, current)) return false
  if (response.comparison_id !== ref.comparison_id) return false
  const scope = response.scope
  if (!scope || typeof scope !== 'object') return false
  if ((scope.project_id ?? null) !== (ref.projectId ?? null)) return false
  if (scope.analysis_revision !== ref.analysis_revision) return false
  if (scope.results_revision !== ref.results_revision) return false
  if (scope.data_version !== ref.data_version) return false
  if (scope.input_fingerprint !== ref.input_fingerprint) return false
  if (Boolean(response.synthetic) !== Boolean(ref.synthetic)) return false
  if (typeof response.preview_id !== 'string' || !response.preview_id) return false
  return true
}
export function uuidText() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID()
  const bytes = new Uint8Array(16)
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(bytes)
  else for (let i = 0; i < 16; i++) bytes[i] = Math.floor(Math.random() * 256)
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('')
  return `${hex.slice(0,8)}-${hex.slice(8,12)}-${hex.slice(12,16)}-${hex.slice(16,20)}-${hex.slice(20)}`
}
