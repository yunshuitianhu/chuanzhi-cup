/** 阶段B候选对照的客户端预检与作用域校验；服务端仍为最终校验。 */
export const STRICT_CORRIDOR_M = 10
export const SOURCE_KINDS = ['synthetic_test_position', 'user_marker', 'user_provided_outfall']

export function candidateEligibility(candidate, preview) {
  if (!candidate || typeof candidate !== 'object') {
    return {eligible: false, reason: '候选不存在'}
  }
  if (!SOURCE_KINDS.includes(candidate.source_kind)) {
    return {eligible: false, reason: '资料线索不能自动纳入对照'}
  }
  if (candidate.screen_status === 'excluded') {
    return {eligible: false, reason: '候选已排除，不可纳入对照'}
  }
  if (preview?.synthetic !== true && candidate.source_kind !== 'synthetic_test_position'
      && candidate.manual_confirmation?.confirmed !== true) {
    return {eligible: false, reason: '候选未人工确认，不可自动纳入对照'}
  }
  if (preview?.reference?.direction_confirmed !== true
      || candidate.reference_line?.status !== 'projected'
      || candidate.chainage_conversion?.value_m === null
      || candidate.chainage_conversion?.value_m === undefined) {
    return {eligible: false, reason: '缺少已确认流向或参考线桩号，不能纳入对照'}
  }
  if (candidate.reference_line?.ambiguous) {
    return {eligible: false, reason: '参考线投影存在歧义，需先核实同河段'}
  }
  const distance = Number(candidate.reference_line?.distance_to_reference_m)
  if (!Number.isFinite(distance)) {
    return {eligible: false, reason: '缺少到参考线的距离，无法核对同河段'}
  }
  if (distance > STRICT_CORRIDOR_M) {
    return {
      eligible: false,
      reason: `距参考线 ${distance.toFixed(1)} m，可能为支流、对岸或定位偏差；尚未核实同河段，不能自动纳入同批对照`,
    }
  }
  return {eligible: true, reason: ''}
}

export function comparisonMatches(response, captured) {
  if (!response || typeof response !== 'object') return false
  const scope = response.scope
  if (!scope || typeof scope !== 'object') return false
  if (scope.project_id !== (captured.projectId ?? null)) return false
  if (scope.analysis_revision !== captured.analysisRevision) return false
  if (scope.results_revision !== captured.resultsRevision) return false
  if (scope.data_version !== captured.dataVersion) return false
  if (scope.preview_alignment_fingerprint !== (captured.previewAlignmentFingerprint ?? null)) return false
  if (scope.candidate_input_digest !== captured.candidateInputDigest) return false
  if (scope.warning?.sample_id !== captured.sampleId) return false
  if (typeof scope.input_fingerprint !== 'string' || !/^[0-9a-f]{64}$/.test(scope.input_fingerprint)) return false
  if (captured.synthetic === true && response.synthetic !== true) return false
  if (!Array.isArray(scope.candidates) || scope.candidates.length !== captured.candidates.length) return false
  for (let i = 0; i < captured.candidates.length; i++) {
    const a = scope.candidates[i], b = captured.candidates[i]
    if (a?.candidate_id !== b.candidate_id) return false
    if (b.chainage_m !== undefined) {
      if (a?.position_edited !== true) return false
      if (Math.abs(Number(a?.requested_chainage_m) - Number(b.chainage_m)) > 1e-9) return false
    } else {
      if (a?.position_edited !== false) return false
      if (Math.abs(Number(a?.requested_chainage_m) - Number(a?.projected_chainage_m)) > 1e-9) return false
    }
  }
  if (Number(scope.tolerance_mgL) !== captured.toleranceMgL) return false
  if (scope.tolerance_basis !== captured.toleranceBasis) return false
  if ((scope.delta_tolerance_mgL ?? null) !== (captured.deltaToleranceMgL ?? null)) return false
  const assumptions = response.assumptions
  if (!assumptions || typeof assumptions !== 'object') return false
  if (Number(assumptions.load_kg) !== captured.loadKg) return false
  if (Number(assumptions.source_start_h) !== captured.sourceStartH) return false
  if (Number(assumptions.duration_min) !== captured.durationMin) return false
  if ((assumptions.absolute_fit_basis ?? null) !== (captured.absoluteFitBasis ?? null)) return false
  const alignment = assumptions.alignment
  if (!alignment || typeof alignment !== 'object') return false
  if (JSON.stringify(alignment.reference_path) !== JSON.stringify(captured.referencePath)) return false
  if (alignment.model_origin !== captured.modelOrigin) return false
  if (alignment.monitoring_timezone !== captured.monitoringTimezone) return false
  if (Number(alignment.time_offset_s) !== captured.timeOffset) return false
  if (alignment.reference_note !== captured.referenceNote) return false
  if (Number(alignment.max_distance_m) !== captured.maxDistanceM) return false
  if (Number(alignment.ambiguity_m) !== captured.ambiguityM) return false
  if (Number(alignment.max_speed_mps) !== captured.maxSpeedMps) return false
  if (alignment.constituent !== captured.constituent) return false
  if (alignment.confirmed !== true) return false
  if (typeof response.absolute_fit_assessed !== 'boolean') return false
  return true
}
