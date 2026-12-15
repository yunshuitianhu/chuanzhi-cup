/** 阶段A候选清单的客户端版本校验与展示辅助；不替代服务端校验。 */
export async function candidateInputDigest(text = '') {
  const value = typeof text === 'string' ? text : ''
  const bytes = new TextEncoder().encode(value)
  if (!globalThis.crypto?.subtle?.digest) {
    throw new Error('当前环境不支持 SHA-256 摘要校验')
  }
  const hash = await globalThis.crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('')
}
export function previewMatches(response, captured) {
  if (!response || typeof response !== 'object') return false
  const scope = response.scope, warning = response.warning
  if (!scope || typeof scope !== 'object' || !warning || typeof warning !== 'object') return false
  return scope.project_id === (captured.projectId ?? null)
    && scope.analysis_revision === captured.analysisRevision
    && scope.results_revision === captured.resultsRevision
    && typeof scope.data_version === 'string' && /^[0-9a-f]{64}$/.test(scope.data_version)
    && typeof scope.candidate_input_digest === 'string' && /^[0-9a-f]{64}$/.test(scope.candidate_input_digest)
    && scope.candidate_input_digest === captured.candidateInputDigest
    && warning.sample_id === captured.sampleId
}
export function isSyntheticStatus(status) {
  return status?.data_identity?.kind === 'synthetic'
    || status?.sample_meta?.data_kind === 'synthetic'
}
export const candidateStatusLabels = {
  pending_verification: '待核实',
  excluded: '已排除',
  pending_reference: '待补参考线',
  upstream: '可能位于上游（按用户确认参考线假设）',
  downstream: '位于下游（按用户确认参考线假设）',
  same_location: '与预警点位置相近',
  unknown: '待核实',
}
