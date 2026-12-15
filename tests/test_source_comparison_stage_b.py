"""阶段B：确认后自动同批情景对照的回归与验收夹具（B1–B8）。"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from backend import sample_catalog
from backend.data_service import apply_monitoring, parse_monitoring
from backend.deps import BUSY_DETAIL
from backend.main import app
from backend.session import STORE
from river_model.fixtures import analytic_observations, reference_fixture
from river_model.observations import sample_water_quality
from river_model.wq_engine import solve_water_quality
from scripts.validate_scenario_comparison import DOCUMENTED_RMSE
from water_quality_mcp.src.water_quality_mcp.detection_support import DETECTION_VERSION
from water_quality_mcp.src.water_quality_mcp.evidence import EVIDENCE_VERSION


def alignment_config(path=None, **overrides):
    data = {
        'reference_path': path or [[0., 0.], [0., .00539]],
        'model_origin': '2025-01-01T00:00:00+08:00',
        'monitoring_timezone': 'Asia/Shanghai',
        'time_offset_s': 0.,
        'max_distance_m': 50.,
        'ambiguity_m': 5.,
        'max_speed_mps': 10.,
        'confirmed': True,
        'reference_note': '受控解析算例，赤道直线',
        'constituent': 'ammonia',
    }
    data.update(overrides)
    return data


class SourceComparisonStageBTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='stage-b-comparison-')
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {'WQ_PROJECT_HOME': str(Path(self.tmp.name) / 'home')})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.sid = self.client.get('/api/session').headers['X-Session-Id']
        self.headers = {'X-Session-Id': self.sid}
        self.session = STORE.get(self.sid)
        self.addCleanup(STORE.drop, self.sid)
        self.warning_id = 0

    def build_analytic_session(self, source=90., *, zero_load_observations=False,
                               synthetic=True):
        config, hydro, *_ = reference_fixture(nodes=50)
        model = self.session.get_river_state()
        model.config = config
        model.hydro_result = hydro
        model.wq_result = solve_water_quality(
            config, hydro, chainage_m=300., load_kg=.5, duration_min=3.,
            simulation_hours=.5, source_start_h=.03, wq_refinement=4,
            output_interval_s=10.)
        times = np.arange(180, 1441, 30) / 3600
        xs = np.linspace(210, 400, len(times))
        if zero_load_observations:
            field = solve_water_quality(
                config, hydro, chainage_m=300., load_kg=0., duration_min=3.,
                simulation_hours=.5, source_start_h=.03, wq_refinement=4,
                output_interval_s=10.)
            values = sample_water_quality(field, times, xs, 'ammonia')
        else:
            values = analytic_observations(
                times, xs, width=8., depth=1., speed=.25, source=source,
                mass=.5, start=.03, duration=3., order=128)
        self.session.df = pd.DataFrame(dict(
            datetime=pd.date_range('2025-01-01 00:03:00', periods=len(times), freq='30s'),
            latitude=0., longitude=np.degrees(xs / 6371000.),
            ammonia_nitrogen=values, dissolved_oxygen=7.0))
        self.session.data_filename = ('synthetic_controlled.csv' if synthetic
                                      else 'controlled_observation.csv')
        self.session.df.attrs['sample_meta'] = {
            'id': 'T', 'data_kind': 'synthetic' if synthetic else 'declared_observation',
            'title': '受控解析算例', 'version': 'test'}
        self.session.df.attrs['data_identity'] = {
            'kind': 'synthetic' if synthetic else 'declared_observation'}
        self.session.black_spots = pd.DataFrame([{
            'black_score': 2.0, 'nemerow_raw': 2.0, 'severity': 'mild',
            'severity_label': '预警', 'cluster_id': -1}], index=[0])
        self.session.black_spots_json = json.dumps({
            '算法版本': DETECTION_VERSION, '证据版本': EVIDENCE_VERSION})
        self.session.river_ui = {'alignment': alignment_config()}
        return model

    def preview(self, csv_text=None):
        body = {
            'sample_id': self.warning_id,
            'project_id': self.session.project_id or None,
            'analysis_revision': self.session.analysis_revision,
            'results_revision': self.session.results_revision,
        }
        if csv_text is not None:
            body['candidates_csv'] = csv_text
        response = self.client.post('/api/trace/source-candidates', headers=self.headers, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def comparison_body(self, preview, candidates=None, **overrides):
        scope = preview['scope']
        if candidates is None:
            ids = [candidate['candidate_id'] for candidate in preview['candidates'][:2]]
            candidates = [
                {'candidate_id': ids[0], 'chainage_m': 90., 'position_edited': True},
                {'candidate_id': ids[1], 'chainage_m': 150., 'position_edited': True},
            ]
        body = {
            'sample_id': self.warning_id,
            'project_id': scope['project_id'],
            'analysis_revision': scope['analysis_revision'],
            'results_revision': scope['results_revision'],
            'data_version': scope['data_version'],
            'preview_alignment_fingerprint': scope['alignment_fingerprint'],
            'candidate_input_digest': scope['candidate_input_digest'],
            'candidates': candidates,
            'tolerance_mgL': .05,
            'tolerance_basis': '按独立解析算例预先设定的测试容限 0.05 mg/L',
            'confirmed': True,
        }
        body.update(overrides)
        return body

    def compare(self, preview, candidates=None, status=200, **overrides):
        body = self.comparison_body(preview, candidates, **overrides)
        response = self.client.post('/api/trace/source-comparison',
                                    headers=self.headers, json=body)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_b2_independent_rmse_units_matched_exclusions_coverage_and_no_mutation(self):
        model = self.build_analytic_session(source=90.)
        preview = self.preview()
        wq_before = model.wq_result.ammonia.copy()
        params_before = deepcopy(model.wq_result.params)
        alignment_before = deepcopy(self.session.river_ui)
        revision_before = self.session.results_revision
        with patch('requests.get', side_effect=AssertionError('external HTTP forbidden')), \
             patch('requests.Session.request', side_effect=AssertionError('external HTTP forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.trace_engine.multi_source_trace',
                   side_effect=AssertionError('external trace forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.source_prediction.predict_sources',
                   side_effect=AssertionError('enterprise prediction forbidden')), \
             patch('backend.agent.loop.run_agent', side_effect=AssertionError('chat forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.config.resolve_api_key',
                   return_value='configured-key-for-controlled-test'):
            data = self.compare(preview, tolerance_mgL=.05)
        self.assertTrue(data['synthetic'])
        self.assertEqual([s['label'] for s in data['scenarios']],
                         ['零负荷', '当前源', '备选1', '备选2'])
        self.assertEqual([s['role'] for s in data['scenarios']],
                         ['baseline', 'current_source', 'candidate', 'candidate'])
        self.assertEqual(data['matched'], 43)
        for scenario, documented in zip(data['scenarios'], DOCUMENTED_RMSE[90.]):
            self.assertAlmostEqual(scenario['rmse_mgL'], documented, delta=5e-5 + 1e-12)
            self.assertEqual(scenario['rmse_unit'], 'mg/L')
            self.assertEqual(scenario['matched_n'], 43)
            self.assertIn('delta_rmse_vs_baseline_mgL', scenario)
            self.assertIn('relative_improvement_mgL', scenario)
            self.assertIn('worst', scenario)
            self.assertIn('record_id', scenario['worst'])
        evidence = data['evidence']
        self.assertEqual(evidence['matched'], 43)
        self.assertEqual(evidence['records'], 43)
        self.assertEqual(len(evidence['matched_record_ids']), 43)
        self.assertEqual(len(evidence['matched_set_digest']), 64)
        self.assertEqual(evidence['fixed_observation_set'], True)
        self.assertEqual(evidence['metric'], 'ammonia')
        self.assertEqual(evidence['statuses'].get('matched'), 43)
        self.assertIsInstance(evidence['excluded_reasons'], list)
        self.assertEqual(evidence['coverage']['matched_records'], 43)
        self.assertEqual(evidence['coverage']['total_records'], 43)
        self.assertIn('time_coverage', evidence)
        self.assertIn('space_coverage', evidence)
        self.assertIn('metric_coverage', evidence)
        tc = evidence['time_coverage']
        self.assertEqual(tc['pre_emission_records'] + tc['during_emission_records']
                         + tc['post_emission_records'], 43)
        sc = evidence['space_coverage']
        self.assertEqual(sc['upstream'] + sc['at_position'] + sc['downstream'], 43)
        self.assertEqual(evidence['metric_coverage']['matched_n'], 43)
        self.assertEqual(evidence['metric_coverage']['unit'], 'mg/L')
        self.assertIsNotNone(evidence['metric_coverage']['min_measured_mgL'])
        self.assertIsNotNone(evidence['metric_coverage']['max_measured_mgL'])
        quality = data['quality_control']
        self.assertTrue(quality['available'])
        self.assertIn('matched_flag_counts', quality)
        self.assertIn('notice', quality)
        self.assertFalse(data['absolute_fit_assessed'])
        self.assertFalse(data['tolerance']['absolute_fit_quality']['assessed'])
        self.assertEqual(data['tolerance']['absolute_fit_quality']['status'],
                         'not_assessed_no_basis')
        self.assertEqual(data['tolerance']['basis'], '按独立解析算例预先设定的测试容限 0.05 mg/L')
        self.assertEqual(data['assessment_scope'], 'relative_only')
        self.assertEqual(data['status'], 'single_compatible')
        self.assertEqual(data['outcome'], 'single_within_tolerance')
        self.assertEqual(data['compatible_labels'], ['备选1'])
        self.assertNotIn('preferred', data)
        self.assertNotIn('probability', data)
        self.assertIn('scope', data)
        self.assertEqual(data['scope']['input_fingerprint'], data['scope']['input_fingerprint'])
        self.assertRegex(data['scope']['input_fingerprint'], r'^[0-9a-f]{64}$')
        self.assertRegex(data['comparison_id'], r'^[0-9a-f]{32}$')
        self.assertEqual(data['side_effects'],
                         {'model_modified': False, 'project_saved': False, 'chat_called': False})
        # Model, alignment and project revisions untouched.
        np.testing.assert_array_equal(model.wq_result.ammonia, wq_before)
        self.assertEqual(model.wq_result.params['load_kg'], params_before['load_kg'])
        self.assertEqual(self.session.river_ui, alignment_before)
        self.assertEqual(self.session.results_revision, revision_before)

    def test_b1_zero_load_retained_and_baseline_only(self):
        self.build_analytic_session(source=300.)
        preview = self.preview()
        tie = self.compare(preview, tolerance_mgL=.05)
        self.assertEqual([s['label'] for s in tie['scenarios']],
                         ['零负荷', '当前源', '备选1', '备选2'])
        zero = tie['scenarios'][0]
        current = tie['scenarios'][1]
        self.assertTrue(zero['within'])
        self.assertTrue(current['within'])
        self.assertFalse(tie['scenarios'][2]['within'])
        self.assertFalse(tie['scenarios'][3]['within'])
        self.assertEqual(tie['status'], 'ambiguous')
        self.assertEqual(tie['outcome'], 'multiple_compatible')
        self.assertTrue(tie['tied'])
        self.assertTrue(tie['baseline_retained'])
        self.assertIn('零负荷', tie['compatible_labels'])
        self.assertIn('无法', tie['verdict']); self.assertIn('区分', tie['verdict'])
        self.assertIn('无新增源', tie['conclusion'])
        self.assertIn('baseline_definition', tie['tolerance'])
        self.assertIn('零负荷情景', tie['tolerance']['baseline_definition'])
        # Baseline-only: zero-load observations with a tiny pre-set tolerance.
        STORE.drop(self.sid)
        self.sid = self.client.get('/api/session').headers['X-Session-Id']
        self.headers = {'X-Session-Id': self.sid}
        self.session = STORE.get(self.sid)
        self.build_analytic_session(source=300., zero_load_observations=True)
        preview_zero = self.preview()
        baseline_only = self.compare(preview_zero, tolerance_mgL=1e-6)
        self.assertTrue(baseline_only['scenarios'][0]['within'])
        self.assertFalse(baseline_only['scenarios'][1]['within'])
        self.assertEqual(baseline_only['status'], 'baseline_only')
        self.assertEqual(baseline_only['outcome'], 'baseline_retained')
        self.assertTrue(baseline_only['baseline_retained'])
        self.assertFalse(baseline_only['tied'])
        self.assertIn('仅零负荷', baseline_only['verdict'])
        self.assertIn('无新增源', baseline_only['conclusion'])
        self.assertEqual(baseline_only['compatible_labels'], ['零负荷'])
        for scenario in baseline_only['scenarios']:
            self.assertIn('rmse_mgL', scenario)
            self.assertEqual(scenario['rmse_unit'], 'mg/L')
            self.assertEqual(scenario['matched_n'], baseline_only['matched'])

    def test_b3_tie_no_preferred_and_b4_all_poor_insufficient(self):
        self.build_analytic_session(source=300.)
        preview = self.preview()
        tied = self.compare(preview, tolerance_mgL=100.)
        self.assertEqual(tied['status'], 'ambiguous')
        self.assertEqual(tied['outcome'], 'multiple_compatible')
        self.assertTrue(tied['tied'])
        self.assertEqual(len(tied['compatible_labels']), 4)
        self.assertEqual([s['label'] for s in tied['scenarios']],
                         ['零负荷', '当前源', '备选1', '备选2'])
        self.assertIn('无法', tied['verdict']); self.assertIn('区分', tied['verdict'])
        self.assertEqual(tied['assessment_scope'], 'relative_only')
        self.assertIsNotNone(tied['contrast'])
        self.assertEqual(len(tied['contrast']['values']), 4)
        self.assertNotIn('preferred', tied)
        # Shift all observations high: all scenarios fail the pre-set tolerance.
        self.session.df.loc[:, 'ammonia_nitrogen'] += 30.
        preview_bad = self.preview()
        bad = self.compare(preview_bad, tolerance_mgL=1e-6)
        self.assertEqual(bad['status'], 'incompatible')
        self.assertEqual(bad['outcome'], 'all_exceed_tolerance')
        self.assertTrue(bad['evidence_insufficient'])
        self.assertTrue(bad['evidence_status'] == 'insufficient')
        self.assertFalse(bad['baseline_retained'])
        self.assertFalse(bad['tied'])
        self.assertEqual(bad['compatible_labels'], [])
        self.assertIn('均超出', bad['verdict'])
        self.assertIn('证据不足', bad['conclusion'])
        self.assertEqual(len(bad['scenarios']), 4)
        self.assertTrue(all(s['rmse_mgL'] > 1 and not s['within'] for s in bad['scenarios']))
        self.assertTrue(all(s['rmse_unit'] == 'mg/L' for s in bad['scenarios']))
        self.assertTrue(all(s['matched_n'] == bad['matched'] for s in bad['scenarios']))
        self.assertFalse(any('preferred' in s for s in bad['scenarios']))
        self.assertEqual(bad['matched'], 43)
        self.assertEqual(bad['evidence']['matched_set_digest'],
                         bad['scenarios'][0].get('matched_set_digest', bad['evidence']['matched_set_digest']))
        self.assertGreater(bad['evidence']['metric_coverage']['min_measured_mgL'], 30)
        self.assertIsNotNone(bad['quality_control'])
        # No fabricated universal threshold wording in positive claims.
        serialized = json.dumps(bad, ensure_ascii=False)
        self.assertIn('证据不足', serialized)
        self.assertNotIn('preferred_source', serialized)

    def test_b5_stale_versions_and_tamper_rejected_and_latest_token_only(self):
        self.build_analytic_session(source=90.)
        preview = self.preview()
        first = self.compare(preview, tolerance_mgL=.05)
        scope = first['scope']
        context_body = {
            'kind': 'scenario', 'comparison_id': first['comparison_id'],
            'project_id': scope['project_id'],
            'analysis_revision': scope['analysis_revision'],
            'results_revision': scope['results_revision'],
        }
        card = self.client.post('/api/agent/context', headers=self.headers, json=context_body)
        self.assertEqual(card.status_code, 200, card.text)
        card_id = card.json()['id']
        # Extra/tampered client fields are rejected by strict schema.
        forged = {**self.comparison_body(preview), 'scenarios': [{'label': '伪造', 'rmse_mgL': 0}]}
        self.assertEqual(self.client.post('/api/trace/source-comparison', headers=self.headers, json=forged).status_code, 422)
        # Unknown/lead candidate IDs cannot be injected.
        bad_candidate = self.comparison_body(preview, candidates=[{'candidate_id': 'lead-1', 'chainage_m': 90., 'position_edited': True}])
        response = self.client.post('/api/trace/source-comparison', headers=self.headers, json=bad_candidate)
        self.assertEqual(response.status_code, 422, response.text)
        # A new comparison replaces the latest token; old scenario card is expired.
        second = self.compare(preview, tolerance_mgL=.2)
        self.assertNotEqual(first['comparison_id'], second['comparison_id'])
        old_card = self.client.get('/api/agent/context/' + card_id, headers=self.headers)
        self.assertEqual(old_card.status_code, 409)
        # Data mutation changes data_version and expires scope plus scenario token.
        self.session.df.loc[0, 'ammonia_nitrogen'] += 1.
        stale = self.compare(preview, status=409)
        self.assertIn('数据', stale.get('detail', ''))
        new_context = self.client.post('/api/agent/context', headers=self.headers, json={
            **context_body, 'comparison_id': second['comparison_id']})
        self.assertEqual(new_context.status_code, 409)
        # Revision mismatch is rejected before computation.
        self.session.analysis_revision += 1
        self.compare(preview, status=409)

    def test_b5_token_validator_checks_model_and_warning(self):
        model = self.build_analytic_session(source=90.)
        preview = self.preview()
        first = self.compare(preview, tolerance_mgL=.05)
        scope = first['scope']
        context_body = {
            'kind': 'scenario', 'comparison_id': first['comparison_id'],
            'project_id': scope['project_id'],
            'analysis_revision': scope['analysis_revision'],
            'results_revision': scope['results_revision'],
        }
        card = self.client.post('/api/agent/context', headers=self.headers, json=context_body)
        self.assertEqual(card.status_code, 200, card.text)
        # Mutating model conditions without bumping revisions still invalidates token.
        model.wq_result.params['load_kg'] = .6
        response = self.client.get('/api/agent/context/' + card.json()['id'], headers=self.headers)
        self.assertEqual(response.status_code, 409)
        # Restore model params; warning mutation invalidates validator too.
        model.wq_result.params['load_kg'] = .5
        # Recompute a fresh comparison/token after restoring model state.
        fresh = self.compare(preview, tolerance_mgL=.05)
        fresh_context = self.client.post('/api/agent/context', headers=self.headers, json={
            **context_body, 'comparison_id': fresh['comparison_id']})
        self.assertEqual(fresh_context.status_code, 200, fresh_context.text)
        self.session.df.loc[0, 'ammonia_nitrogen'] += .5
        invalid = self.client.get('/api/agent/context/' + fresh_context.json()['id'], headers=self.headers)
        self.assertEqual(invalid.status_code, 409)

    def test_b6_duplicate_confirmation_is_idempotent_and_lock_busy_is_409(self):
        self.build_analytic_session(source=90.)
        preview = self.preview()
        body = self.comparison_body(preview, tolerance_mgL=.05)
        with patch('backend.scenario_comparison.solve_water_quality',
                   wraps=solve_water_quality) as solve:
            first = self.client.post('/api/trace/source-comparison', headers=self.headers, json=body)
            self.assertEqual(first.status_code, 200, first.text)
            first_calls = solve.call_count
            self.assertGreater(first_calls, 0)
            second = self.client.post('/api/trace/source-comparison', headers=self.headers, json=body)
            self.assertEqual(second.status_code, 200, second.text)
            self.assertEqual(solve.call_count, first_calls)
        self.assertEqual(first.json()['comparison_id'], second.json()['comparison_id'])
        self.assertEqual(first.json()['scope']['input_fingerprint'],
                         second.json()['scope']['input_fingerprint'])
        # Same operation lock used by writes: preview waits nowhere, returns explicit 409 busy.
        acquired = self.session.operation_lock.acquire(blocking=False)
        self.assertTrue(acquired)
        try:
            busy = self.client.post('/api/trace/source-comparison', headers=self.headers, json=body)
            self.assertEqual(busy.status_code, 409, busy.text)
            self.assertEqual(busy.json()['detail'], BUSY_DETAIL)
            self.assertEqual(busy.headers.get('X-Session-Conflict'), 'busy')
        finally:
            self.session.operation_lock.release()
        recovered = self.client.post('/api/trace/source-comparison', headers=self.headers, json=body)
        self.assertEqual(recovered.status_code, 200, recovered.text)

    def test_b7_editable_assumptions_override_without_mutating_model(self):
        model = self.build_analytic_session(source=90.)
        preview = self.preview()
        original = self.compare(preview, tolerance_mgL=.05)
        original_current_rmse = original['scenarios'][1]['rmse_mgL']
        params_before = deepcopy(model.wq_result.params)
        ammonia_before = model.wq_result.ammonia.copy()
        revision_before = self.session.results_revision
        stored_alignment_before = deepcopy(self.session.river_ui['alignment'])
        edited_alignment = alignment_config(
            model_origin='2025-01-01T00:00:02+08:00',
            reference_note='阶段B用户编辑后的参考线来源说明')
        edited = self.compare(
            preview,
            tolerance_mgL=.05,
            tolerance_basis='按测试预设容限与误差范围说明',
            load_kg=1.0, source_start_h=0.0, duration_min=5.0,
            alignment=edited_alignment)
        self.assertEqual(edited['reference']['alignment_source'], 'request_override')
        self.assertEqual(edited['reference']['config']['reference_note'],
                         '阶段B用户编辑后的参考线来源说明')
        self.assertEqual(edited['reference']['config']['model_origin'],
                         '2025-01-01T00:00:02+08:00')
        assumptions = edited['assumptions']
        self.assertEqual(assumptions['load_kg'], 1.0)
        self.assertTrue(assumptions['load_edited'])
        self.assertEqual(assumptions['original_load_kg'], .5)
        self.assertEqual(assumptions['source_start_h'], 0.0)
        self.assertTrue(assumptions['source_start_edited'])
        self.assertEqual(assumptions['duration_min'], 5.0)
        self.assertTrue(assumptions['duration_edited'])
        self.assertEqual(assumptions['tolerance_basis'], '按测试预设容限与误差范围说明')
        self.assertEqual(assumptions['alignment_source'], 'request_override')
        self.assertNotEqual(edited['scenarios'][1]['rmse_mgL'], original_current_rmse)
        self.assertEqual(edited['evidence']['time_coverage']['emission_window_h'],
                         [0.0, 5.0 / 60.0])
        # Current model, stored alignment and revisions are untouched.
        np.testing.assert_array_equal(model.wq_result.ammonia, ammonia_before)
        self.assertEqual(model.wq_result.params['load_kg'], params_before['load_kg'])
        self.assertEqual(model.wq_result.params['duration_min'], params_before['duration_min'])
        self.assertEqual(model.wq_result.params['source_start_h'], params_before['source_start_h'])
        self.assertEqual(self.session.river_ui['alignment'], stored_alignment_before)
        self.assertEqual(self.session.results_revision, revision_before)
        # Evidence metrics are recomputed under effective assumptions, not reused from old model.
        effective_metrics = edited['evidence']['comparison_metrics']
        self.assertEqual(effective_metrics['source'], 'effective_scenario_current_source')
        self.assertEqual(effective_metrics['rmse_mgL'], edited['scenarios'][1]['rmse_mgL'])
        self.assertNotEqual(effective_metrics['rmse_mgL'], original_current_rmse)
        self.assertEqual(effective_metrics['assumptions']['load_kg'], 1.0)
        self.assertEqual(effective_metrics['assumptions']['source_start_h'], 0.0)
        self.assertEqual(effective_metrics['assumptions']['duration_min'], 5.0)
        self.assertEqual(edited['evidence']['comparison_metrics_status'],
                         'effective_assumptions_recomputed')
        # Identical alignment payload is recorded as stored_alignment, not a fake override.
        same_alignment = self.compare(preview, tolerance_mgL=.05,
                                      alignment=alignment_config())
        self.assertEqual(same_alignment['reference']['alignment_source'], 'stored_alignment')
        # Reversing the editable reference path without sending old chainage must reproject candidates.
        original_projected = [
            c['chainage_conversion']['value_m'] for c in preview['candidates'][:2]]
        reversed_path = list(reversed(edited_alignment['reference_path']))
        ids = [c['candidate_id'] for c in preview['candidates'][:2]]
        reversed_result = self.compare(
            preview, tolerance_mgL=.05, tolerance_basis='反向流向测试预设',
            candidates=[{'candidate_id': ids[0]}, {'candidate_id': ids[1]}],
            alignment=alignment_config(path=reversed_path,
                                       reference_note='阶段B浏览器反向流向测试'))
        self.assertEqual(reversed_result['reference']['alignment_source'], 'request_override')
        self.assertEqual(reversed_result['reference']['config']['reference_path'], reversed_path)
        for idx, candidate in enumerate(reversed_result['assumptions']['candidates']):
            self.assertIs(candidate['position_edited'], False)
            self.assertEqual(candidate['requested_chainage_m'], candidate['projected_chainage_m'])
            self.assertNotAlmostEqual(candidate['projected_chainage_m'], original_projected[idx], places=3)
        # Sending a chainage that disagrees with current projection without explicit edit flag is rejected.
        unmarked = self.comparison_body(preview, candidates=[
            {'candidate_id': ids[0], 'chainage_m': 90.}])
        unmarked_response = self.client.post('/api/trace/source-comparison',
                                             headers=self.headers, json=unmarked)
        self.assertEqual(unmarked_response.status_code, 422, unmarked_response.text)
        self.assertIn('人工编辑', unmarked_response.json()['detail'])
        self.assertEqual(self.session.river_ui['alignment'], stored_alignment_before)
        self.assertEqual(self.session.results_revision, revision_before)

    def test_min_anchor_grouping_chain_example_order_equality_and_zero_baseline(self):
        from backend.source_comparison import _assess_outcome

        def scenarios(values):
            labels = ['零负荷', '当前源', '备选1']
            roles = ['baseline', 'current_source', 'candidate']
            return [{'label': labels[i], 'role': roles[i],
                     'candidate_id': ('cand-1' if i == 2 else None),
                     'candidate_name': ('候选1' if i == 2 else None),
                     'rmse_mgL': value, 'within': True}
                    for i, value in enumerate(values)]

        def assess(values, delta):
            tolerance = {
                'relative_error_difference': {'delta_tolerance_mgL': delta},
                'absolute_fit_basis_recorded': False,
                'assessment_scope': 'relative_only',
            }
            return _assess_outcome(scenarios(values), tolerance)

        # 1 / 1.08 / 1.16 with delta 0.10: min anchor 1.0 includes 1.08, but 1.16 starts a new group.
        chain = assess([1.0, 1.08, 1.16], 0.10)
        self.assertEqual(chain['outcome'], 'relative_groups_distinguishable')
        self.assertEqual(len(chain['relative_groups']), 2)
        grouped = [set(group['labels']) for group in chain['relative_groups']]
        self.assertIn({'零负荷', '当前源'}, grouped)
        self.assertIn({'备选1'}, grouped)
        self.assertNotIn('无法按此条件区分', chain['verdict'])
        self.assertIn('不表示跨组任意两项均可区分', chain['verdict'])
        self.assertIn('不表示跨组任意两项均可区分', chain['conclusion'])
        # Unordered input still groups by min RMSE anchors, not input order.
        unordered = assess([1.16, 1.0, 1.08], 0.10)
        self.assertEqual(unordered['outcome'], 'relative_groups_distinguishable')
        self.assertEqual(len(unordered['relative_groups']), 2)
        grouped_unordered = [set(group['labels']) for group in unordered['relative_groups']]
        self.assertIn({'当前源', '备选1'}, grouped_unordered)
        self.assertIn({'零负荷'}, grouped_unordered)
        # Equality boundary <= delta stays in one group; just below splits.
        equal = assess([1.0, 1.1], 0.10)
        self.assertEqual(len(equal['relative_groups']), 1)
        self.assertEqual(equal['outcome'], 'multiple_compatible')
        self.assertTrue(equal['tied'])
        split = assess([1.0, 1.1], 0.10 - 1e-4)
        self.assertEqual(len(split['relative_groups']), 2)
        self.assertEqual(split['outcome'], 'relative_groups_distinguishable')
        # Zero-load retained in its anchor group and at hypothesis level.
        zero = assess([1.0, 1.05, 1.2], 0.10)
        self.assertEqual(len(zero['relative_groups']), 2)
        self.assertTrue(zero['baseline_retained'])
        self.assertIn('零负荷', zero['compatible_labels'])
        self.assertIn('保留无新增源假设', zero['verdict'])
        self.assertIn('保留无新增源假设', zero['conclusion'])
        self.assertEqual(zero['assessment_scope'], 'relative_only')

    def test_delta_rmse_tolerance_controls_relative_tie_boundaries_and_zero_baseline(self):
        self.build_analytic_session(source=300.)
        preview = self.preview()
        base = self.compare(preview, tolerance_mgL=100.)
        self.assertEqual(base['status'], 'ambiguous')
        self.assertTrue(base['tied'])
        self.assertEqual(len(base['relative_groups']), 1)
        values = sorted(s['rmse_mgL'] for s in base['scenarios'])
        full_span = values[-1] - values[0]
        # Equality boundary: full RMSE span equals delta tolerance -> one tied group.
        at_equal = self.compare(preview, tolerance_mgL=100., delta_tolerance_mgL=full_span)
        self.assertEqual(at_equal['outcome'], 'multiple_compatible')
        self.assertTrue(at_equal['tied'])
        self.assertEqual(len(at_equal['relative_groups']), 1)
        self.assertEqual(at_equal['grouping_rule'], 'delta_rmse_tolerance_min_anchor_max_span')
        self.assertIn('最小RMSE为锚', at_equal['grouping_rule_label'])
        # Just below the span: multiple groups; verdict must not contradict status.
        below = self.compare(preview, tolerance_mgL=100., delta_tolerance_mgL=full_span - 1e-4)
        self.assertEqual(below['status'], 'distinguishable_groups')
        self.assertEqual(below['outcome'], 'relative_groups_distinguishable')
        self.assertGreater(len(below['relative_groups']), 1)
        self.assertTrue(below['baseline_retained'])
        self.assertIn('零负荷', below['compatible_labels'])
        self.assertEqual(below['assessment_scope'], 'relative_only')
        self.assertFalse(below['absolute_fit_assessed'])
        self.assertNotIn('preferred', below)
        self.assertNotIn('无法按此条件区分', below['verdict'])
        self.assertIn('判别容限', below['verdict'])
        self.assertIn('不表示跨组任意两项均可区分', below['verdict'])
        self.assertIn('不表示跨组任意两项均可区分', below['conclusion'])
        self.assertIn('无法按此条件区分', below['base_verdict'])
        # Just above the span: one tied group again.
        above = self.compare(preview, tolerance_mgL=100., delta_tolerance_mgL=full_span + 1e-4)
        self.assertEqual(above['outcome'], 'multiple_compatible')
        self.assertTrue(above['tied'])
        self.assertEqual(len(above['relative_groups']), 1)
        # Zero-load near tie with only zero-load/current within user RMSE tolerance.
        partial = self.compare(preview, tolerance_mgL=.05)
        zero_rmse = partial['scenarios'][0]['rmse_mgL']
        current_rmse = partial['scenarios'][1]['rmse_mgL']
        diff = abs(zero_rmse - current_rmse)
        zero_tied = self.compare(preview, tolerance_mgL=.05, delta_tolerance_mgL=diff)
        self.assertEqual(zero_tied['status'], 'ambiguous')
        self.assertTrue(zero_tied['tied'])
        self.assertTrue(zero_tied['baseline_retained'])
        self.assertEqual(zero_tied['compatible_labels'], ['零负荷', '当前源'])
        self.assertFalse(zero_tied['absolute_fit_assessed'])
        self.assertEqual(zero_tied['assessment_scope'], 'relative_only')
        zero_split = self.compare(preview, tolerance_mgL=.05, delta_tolerance_mgL=diff - 1e-4)
        self.assertEqual(zero_split['outcome'], 'relative_groups_distinguishable')
        self.assertTrue(zero_split['baseline_retained'])
        self.assertFalse(zero_split['tied'])
        self.assertEqual(len(zero_split['relative_groups']), 2)

    def test_b7_validation_missing_fields_and_near_branch_candidates(self):
        model = self.build_analytic_session(source=90., synthetic=False)
        lon90 = float(np.degrees(90. / 6371000.))
        lon120 = float(np.degrees(120. / 6371000.))
        csv_text = (
            '名称,类型,纬度,经度,坐标系,数据来源,人工确认\n'
            f'主槽候选,排口,0.0,{lon120},WGS84,现场核实,是\n'
            f'近距支流点,排口,{25. / 111195.},{lon90},WGS84,现场核实,是\n'
            f'外点,排口,{60. / 111195.},{lon90},WGS84,现场核实,是\n'
            f'未确认候选,排口,0.0,{np.degrees(130. / 6371000.)},WGS84,现场核实,否\n')
        preview = self.preview(csv_text)
        self.assertFalse(preview['synthetic'])
        csv_fields = {'candidates_csv': csv_text,
                      'candidate_input_digest': hashlib.sha256(csv_text.encode('utf-8')).hexdigest()}
        candidates = {c['name']: c for c in preview['candidates']}
        self.assertEqual(candidates['近距支流点']['screen_status'], 'pending_verification')
        self.assertEqual(candidates['外点']['screen_status'], 'excluded')
        main = candidates['主槽候选']
        response = self.client.post('/api/trace/source-comparison', headers=self.headers,
            json=self.comparison_body(preview, candidates=[
                {'candidate_id': main['candidate_id'], 'chainage_m': 120., 'position_edited': True}],
                tolerance_mgL=.5, tolerance_basis='单元测试预设容限', **csv_fields))
        self.assertEqual(response.status_code, 200, response.text)
        # Near-branch/off-main-corridor candidate cannot be automatically included.
        near = candidates['近距支流点']
        near_body = self.comparison_body(preview, candidates=[
            {'candidate_id': near['candidate_id'], 'chainage_m': 90., 'position_edited': True}], **csv_fields)
        near_resp = self.client.post('/api/trace/source-comparison', headers=self.headers, json=near_body)
        self.assertEqual(near_resp.status_code, 422, near_resp.text)
        self.assertIn('同河段', near_resp.json()['detail'])
        far = candidates['外点']
        far_body = self.comparison_body(preview, candidates=[
            {'candidate_id': far['candidate_id'], 'chainage_m': 90., 'position_edited': True}], **csv_fields)
        far_resp = self.client.post('/api/trace/source-comparison', headers=self.headers, json=far_body)
        self.assertEqual(far_resp.status_code, 422, far_resp.text)
        unconfirmed = candidates['未确认候选']
        unconfirmed_body = self.comparison_body(preview, candidates=[
            {'candidate_id': unconfirmed['candidate_id'], 'chainage_m': 130., 'position_edited': True}], **csv_fields)
        unconfirmed_resp = self.client.post('/api/trace/source-comparison',
                                            headers=self.headers, json=unconfirmed_body)
        self.assertEqual(unconfirmed_resp.status_code, 422, unconfirmed_resp.text)
        self.assertIn('未人工确认', unconfirmed_resp.json()['detail'])
        # Strict request validation: missing/blank tolerance basis, unconfirmed, over-limit candidates.
        base_body = self.comparison_body(preview, candidates=[
            {'candidate_id': main['candidate_id'], 'chainage_m': 120., 'position_edited': True}], **csv_fields)
        for change in ({'tolerance_basis': '   '}, {'confirmed': False}, {'tolerance_mgL': 0},
                       {'load_kg': 0}, {'source_start_h': .5},
                       {'candidates': [{'candidate_id': main['candidate_id']}] * 4}):
            bad = {**base_body, **change}
            response = self.client.post('/api/trace/source-comparison', headers=self.headers, json=bad)
            self.assertEqual(response.status_code, 422, f'{change}: {response.text}')
        # Missing alignment/time prerequisite returns clear guidance, not a silent old-model run.
        self.session.river_ui['alignment'] = None
        missing = self.client.post('/api/trace/source-comparison', headers=self.headers, json=base_body)
        self.assertEqual(missing.status_code, 409, missing.text)
        self.assertIn('参考线', missing.json()['detail'])

    def test_legacy_compare_route_also_holds_session_lock_and_releases(self):
        self.build_analytic_session(source=90.)
        body = {'alternatives_m': [90., 150.], 'tolerance_mgL': .05,
                'revision': self.session.results_revision}
        acquired = self.session.operation_lock.acquire(blocking=False)
        self.assertTrue(acquired)
        try:
            busy = self.client.post('/api/river/alignment/compare', headers=self.headers, json=body)
            self.assertEqual(busy.status_code, 409, busy.text)
            self.assertEqual(busy.json()['detail'], BUSY_DETAIL)
            self.assertEqual(busy.headers.get('X-Session-Conflict'), 'busy')
        finally:
            self.session.operation_lock.release()
        ok = self.client.post('/api/river/alignment/compare', headers=self.headers, json=body)
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()['matched'], 43)

    def test_b8_s04_offline_synthetic_flow_no_external_or_chat(self):
        item, raw = sample_catalog.get_sample('S04')
        df, report = parse_monitoring(raw, item['file'])
        self.assertIsNotNone(df, report)
        apply_monitoring(self.session, df, item['file'])
        self.session.df.attrs['sample_meta'] = {
            'id': item['id'], 'version': item['version'], 'title': item['title'],
            'data_kind': item['data_kind'], 'source_reference': item['source_reference']}
        self.session.df.attrs['data_identity'] = {'kind': 'synthetic'}
        from water_quality_mcp.src.water_quality_mcp.analysis import find_black_spots
        raw_detection, black = find_black_spots(self.session.df, self.session.analysis_config)
        self.session.set_detection(raw_detection, black)
        from backend.source_candidates import warning_rows_by_position
        from water_quality_mcp.src.water_quality_mcp.data_quality import coordinate_mask
        located = coordinate_mask(self.session.df).to_numpy(dtype=bool)
        warning_ids = [pos for pos in warning_rows_by_position(self.session.df, black) if located[pos]]
        self.assertTrue(warning_ids)
        self.warning_id = warning_ids[0]
        from scripts.generate_synthetic_monitoring import ROUTES, route_coordinates
        path = route_coordinates(ROUTES['chengdu'])[0][:, [1, 0]].tolist()
        self.session.river_ui = {'alignment': alignment_config(
            path=path, model_origin='2026-10-24T09:00:00+08:00',
            reference_note='受控仿真航线参考线（非现场实测）')}
        model = self.session.get_river_state()
        from river_model.config import RiverConfig
        from river_model.fixtures import uniform_hydro
        model.config = RiverConfig(river_name='受控测试段', length_m=600., width_avg_m=20.,
                                   depth_avg_m=1.5, avg_discharge_m3s=6., ammonia_nh3_mgL=.3,
                                   dissolved_oxygen_mgL=7., bod_cbod_mgL=2., water_temp_C=20.)
        model.hydro_result = uniform_hydro(600., 20., 1.5, .2, 20)
        model.hydro_result.params['engine'] = 'controlled_test'
        model.wq_result = solve_water_quality(
            model.config, model.hydro_result, chainage_m=300., load_kg=1.,
            duration_min=10., simulation_hours=1., source_start_h=0.,
            output_interval_s=120., wq_refinement=1)
        model.wq_result.params.update(hydro_engine='controlled_test',
                                      hydro_tidal_amplitude_m=0.0)
        model.model_initialized = True
        preview = self.preview()
        self.assertTrue(preview['synthetic'])
        revision_before = self.session.results_revision
        ammonia_before = model.wq_result.ammonia.copy()
        ids = [c['candidate_id'] for c in preview['candidates']]
        body = self.comparison_body(preview, candidates=[
            {'candidate_id': ids[0], 'chainage_m': 120., 'position_edited': True},
            {'candidate_id': ids[1], 'chainage_m': 450., 'position_edited': True},
        ], tolerance_mgL=100., tolerance_basis='S04 受控演示预设宽容限（仅测试相对比较）')
        with patch('requests.get', side_effect=AssertionError('external HTTP forbidden')), \
             patch('requests.Session.request', side_effect=AssertionError('external HTTP forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.trace_engine.multi_source_trace',
                   side_effect=AssertionError('external trace forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.source_prediction.predict_sources',
                   side_effect=AssertionError('enterprise prediction forbidden')), \
             patch('backend.agent.loop.run_agent', side_effect=AssertionError('chat forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.config.resolve_api_key',
                   return_value='configured-key-for-controlled-test'):
            response = self.client.post('/api/trace/source-comparison', headers=self.headers, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data['synthetic'])
        self.assertIn('仿真', data['synthetic_notice'])
        self.assertEqual(data['warning']['sample_id'], self.warning_id)
        self.assertGreaterEqual(data['matched'], 3)
        self.assertTrue(all(c['source_kind'] == 'synthetic_test_position'
                            for c in data['assumptions']['candidates']))
        self.assertEqual(data['side_effects'],
                         {'model_modified': False, 'project_saved': False, 'chat_called': False})
        self.assertEqual(self.session.results_revision, revision_before)
        np.testing.assert_array_equal(model.wq_result.ammonia, ammonia_before)
        serialized = json.dumps(data, ensure_ascii=False)
        self.assertNotIn('真实感企业', serialized)
        self.assertNotIn('真实感排口', serialized)


if __name__ == '__main__':
    unittest.main()
