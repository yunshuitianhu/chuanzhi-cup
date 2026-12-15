"""阶段C：反证分析与复测草稿预览/确认回归（C1–C8）。"""
from __future__ import annotations

from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from hashlib import sha256
from uuid import uuid4

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from backend import investigations as core
from backend.main import app
from backend.project_codec import dump_project, load_project, ProjectError
from backend.retest_evidence import snapshot_evidence_digest, snapshot_hash, validate_provenance
from backend.session import STORE
from river_model.fixtures import analytic_observations, reference_fixture
from river_model.observations import sample_water_quality
from river_model.wq_engine import solve_water_quality
from scripts.validate_scenario_comparison import DOCUMENTED_RMSE
from water_quality_mcp.src.water_quality_mcp.detection_support import DETECTION_VERSION
from water_quality_mcp.src.water_quality_mcp.evidence import EVIDENCE_VERSION


def alignment_config(**overrides):
    data = {
        'reference_path': [[0., 0.], [0., .00539]],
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


class SourceRetestStageCTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='stage-c-retest-')
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {'WQ_PROJECT_HOME': str(Path(self.tmp.name) / 'home')})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self._new_session()

    def _new_session(self):
        self.sid = self.client.get('/api/session').headers['X-Session-Id']
        self.headers = {'X-Session-Id': self.sid}
        self.session = STORE.get(self.sid)
        self.addCleanup(STORE.drop, self.sid)
        self.warning_id = 0

    def build_analytic_session(self, source=300., *, zero_observations=False, rows=None):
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
        if zero_observations:
            field = solve_water_quality(
                config, hydro, chainage_m=300., load_kg=0., duration_min=3.,
                simulation_hours=.5, source_start_h=.03, wq_refinement=4,
                output_interval_s=10.)
            values = sample_water_quality(field, times, xs, 'ammonia')
        else:
            values = analytic_observations(
                times, xs, width=8., depth=1., speed=.25, source=source,
                mass=.5, start=.03, duration=3., order=128)
        if rows is not None:
            times, xs, values = times[:rows], xs[:rows], values[:rows]
        self.session.df = pd.DataFrame(dict(
            datetime=pd.date_range('2025-01-01 00:03:00', periods=len(times), freq='30s'),
            latitude=0., longitude=np.degrees(xs / 6371000.),
            ammonia_nitrogen=values, dissolved_oxygen=7.0))
        self.session.data_filename = 'synthetic_controlled.csv'
        self.session.df.attrs['sample_meta'] = {
            'id': 'T', 'data_kind': 'synthetic', 'title': '受控解析算例', 'version': 'test'}
        self.session.df.attrs['data_identity'] = {'kind': 'synthetic'}
        self.session.black_spots = pd.DataFrame([{
            'black_score': 2.0, 'nemerow_raw': 2.0, 'severity': 'mild',
            'severity_label': '预警', 'cluster_id': -1}], index=[0])
        self.session.black_spots_json = json.dumps({
            '算法版本': DETECTION_VERSION, '证据版本': EVIDENCE_VERSION})
        self.session.river_ui = {'alignment': alignment_config()}
        return model

    def stage_a_preview(self):
        response = self.client.post('/api/trace/source-candidates', headers=self.headers, json={
            'sample_id': self.warning_id,
            'project_id': self.session.project_id or None,
            'analysis_revision': self.session.analysis_revision,
            'results_revision': self.session.results_revision,
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def stage_b_compare(self, preview, *, tolerance, delta=None, candidates=None):
        scope = preview['scope']
        if candidates is None:
            ids = [c['candidate_id'] for c in preview['candidates'][:2]]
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
            'tolerance_mgL': tolerance,
            'tolerance_basis': '按受控解析算例预设的测试容限',
            'confirmed': True,
        }
        if delta is not None:
            body['delta_tolerance_mgL'] = delta
        response = self.client.post('/api/trace/source-comparison', headers=self.headers, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def retest_preview(self, comparison_id, status=200):
        response = self.client.post('/api/trace/source-retest', headers=self.headers,
                                    json={'comparison_id': comparison_id})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def prepare_b(self, *, source=300., zero_observations=False, rows=None,
                  tolerance=100., delta=None):
        self.build_analytic_session(source, zero_observations=zero_observations, rows=rows)
        preview = self.stage_a_preview()
        return self.stage_b_compare(preview, tolerance=tolerance, delta=delta)

    def _no_external_patches(self):
        return [
            patch('requests.get', side_effect=AssertionError('external HTTP forbidden')),
            patch('requests.Session.request', side_effect=AssertionError('external HTTP forbidden')),
            patch('water_quality_mcp.src.water_quality_mcp.trace_engine.multi_source_trace',
                  side_effect=AssertionError('external trace forbidden')),
            patch('water_quality_mcp.src.water_quality_mcp.source_prediction.predict_sources',
                  side_effect=AssertionError('enterprise prediction forbidden')),
            patch('backend.agent.loop.run_agent', side_effect=AssertionError('chat forbidden')),
            patch('water_quality_mcp.src.water_quality_mcp.config.resolve_api_key',
                  return_value='configured-key-for-controlled-test'),
        ]

    def test_c1_tie_retained_hypotheses_and_comparable_prediction_evidence(self):
        b = self.prepare_b(tolerance=100.)
        self.assertEqual(b['status'], 'ambiguous')
        self.assertEqual(len(b['compatible_labels']), 4)
        model = self.session.river_state
        ammonia_before = model.wq_result.ammonia.copy()
        revision_before = self.session.results_revision
        patches = self._no_external_patches()
        started = [p.start() for p in patches]
        self.addCleanup(lambda: [p.stop() for p in patches])
        data = self.retest_preview(b['comparison_id'])
        self.assertEqual(data['stage'], 'source-retest')
        self.assertEqual(data['comparison_id'], b['comparison_id'])
        self.assertEqual(data['scope']['input_fingerprint'], b['scope']['input_fingerprint'])
        self.assertTrue(data['synthetic'])
        self.assertIn('仿真', data['synthetic_notice'])
        self.assertIn('不是监测规范要求', data['advice_boundary'])
        self.assertIn('不是法定或执法依据', data['advice_boundary'])
        self.assertTrue(data['not_monitoring_standard'])
        self.assertRegex(data['preview_id'], r'^[0-9a-f-]{36}$')
        self.assertEqual(len(data['hypotheses']), 4)
        ids = {h['hypothesis_id'] for h in data['hypotheses']}
        self.assertIn('zero_load', ids)
        self.assertIn('current_source', ids)
        zero = next(h for h in data['hypotheses'] if h['hypothesis_id'] == 'zero_load')
        self.assertTrue(zero['baseline'])
        self.assertTrue(zero['retained'])
        self.assertTrue(zero['baseline_retained'])
        self.assertIn('零负荷', zero['display_label'])
        digest = b['evidence']['matched_set_digest']
        for h in data['hypotheses']:
            self.assertTrue(h['retained'])
            self.assertTrue(h['support'])
            self.assertTrue(h['counterevidence'])
            self.assertTrue(h['unknowns'])
            self.assertEqual(h['evidence_refs']['comparison_id'], b['comparison_id'])
            self.assertEqual(h['evidence_refs']['input_fingerprint'], b['scope']['input_fingerprint'])
            self.assertEqual(h['evidence_refs']['matched_set_digest'], digest)
            self.assertEqual(h['evidence_refs']['tolerance_basis'], '按受控解析算例预设的测试容限')
            self.assertIn('不是监测规范要求', h['boundary'])
            self.assertTrue(any(digest in line for line in h['support']))
            self.assertTrue(any('绝对拟合' in line or '统一数值阈值' in line for line in h['counterevidence']))
            draft = h['draft_seed']
            core.Draft.model_validate(draft)
            self.assertEqual(draft['status'], 'open')
            self.assertEqual(draft['retest']['observed_at'], '')
            self.assertEqual(draft['retest']['result'], '')
            self.assertEqual(draft['review'], {'outcome': '', 'reviewer': '', 'notes': ''})
            self.assertIn('模型建议', draft['title'])
            self.assertIn('不是监测规范要求', draft['hypothesis'])
            self.assertIn('不是监测规范要求', draft['retest']['plan'])
            self.assertNotRegex(json.dumps(draft, ensure_ascii=False), r'20\d\d-\d\d-\d\d')
            self.assertNotIn('2025-01-01 00:03:00', json.dumps(draft, ensure_ascii=False))
            self.assertIsNone(draft['retest']['latitude'])
            self.assertIsNone(draft['retest']['longitude'])
        self.assertTrue(zero['draft_seed']['hypothesis'].find('零负荷') >= 0)
        self.assertIn('无新增源', zero['draft_seed']['hypothesis'] + zero['draft_seed']['retest']['plan'])
        self.assertTrue(data['prediction_available'])
        self.assertTrue(data['comparable_prediction_available'])
        self.assertEqual(len(data['retest_suggestions']), 1)
        suggestion = data['retest_suggestions'][0]
        self.assertIn('不是监测规范要求', suggestion['boundary'])
        self.assertTrue(suggestion['not_monitoring_standard'])
        self.assertTrue(suggestion['model_suggestion_only'])
        self.assertEqual(set(suggestion['target_hypothesis_ids']), ids)
        self.assertGreater(suggestion['location']['chainage_m'], 0)
        self.assertIn('采样可达性', suggestion['location']['label'])
        self.assertIn('混匀', suggestion['location']['label'])
        self.assertIn('安全', suggestion['location']['label'])
        self.assertIn('采样可达性', json.dumps(suggestion['field_verification_required'], ensure_ascii=False))
        self.assertIsNone(suggestion['control']['chainage_m'])
        self.assertFalse(suggestion['control']['fixed_upstream_point'])
        self.assertFalse(suggestion['control']['fixed_distance'])
        self.assertIn('background_or_candidate_upstream_reference', suggestion['control']['role'])
        self.assertIn('双向采样', suggestion['control']['label'])
        self.assertIn('不是监测规范', suggestion['control']['label'])
        self.assertIn('模型相对时段', suggestion['relative_time']['label'])
        self.assertIn('不是历史观测时刻', suggestion['relative_time']['label'])
        self.assertIn('不承诺到达', suggestion['relative_time']['notice'])
        self.assertEqual(suggestion['relative_time']['time_basis']['status'],
                         'pending_verification_sample_timezone_undeclared')
        self.assertNotRegex(json.dumps(suggestion, ensure_ascii=False), r'20\d\d-\d\d-\d\d')
        self.assertNotIn('2025-01-01 00:03:00', json.dumps(suggestion, ensure_ascii=False))
        self.assertEqual(suggestion['indicator'], {'key': 'ammonia', 'label': '氨氮', 'unit': 'mg/L'})
        self.assertIn('瞬时', suggestion['sample_type']['model_output'])
        self.assertIn('混合样', suggestion['sample_type']['field_guidance'])
        self.assertEqual(set(suggestion['predicted_mgL']), ids)
        self.assertTrue(all(isinstance(v, (int, float)) for v in suggestion['predicted_mgL'].values()))
        self.assertGreater(suggestion['predicted_spread_mgL'], 0)
        self.assertEqual(len(suggestion['weakening']), 4)
        self.assertTrue(all('测什么' in item['condition'] and '削弱' in item['condition']
                            for item in suggestion['weakening']))
        self.assertIn('零负荷', ' '.join(item['label'] for item in suggestion['weakening']))
        patterns = ' '.join(item['pattern'] + item['effect'] for item in suggestion['interpretation'])
        self.assertIn('上游/背景对照同时段同指标同样异常', patterns)
        self.assertIn('仅支持下游河段', patterns)
        self.assertIn('零负荷', patterns)
        self.assertIn('潮汐', json.dumps(suggestion['model_applicability'], ensure_ascii=False))
        self.assertIn('input_fingerprint', data['prediction_basis'])
        self.assertIn('time_grid_digest', data['prediction_basis'])
        self.assertIn('space_grid_digest', data['prediction_basis'])
        self.assertIn('不能拼成固定点时序', data['prediction_basis']['historical_predictions_note'])
        # Preview is read-only: no investigation created, no model/revision mutation.
        self.assertEqual(self.session.investigations['items'], [])
        self.assertEqual(self.session.investigations['revision'], 0)
        self.assertEqual(self.session.results_revision, revision_before)
        np.testing.assert_array_equal(model.wq_result.ammonia, ammonia_before)

    def test_c2_zero_load_and_single_hypothesis_boundaries(self):
        b = self.prepare_b(tolerance=100.)
        # baseline_only: zero-load observations with tight tolerance -> only zero-load retained.
        b_zero = self.prepare_b(zero_observations=True, tolerance=1e-6)
        self.assertEqual(b_zero['status'], 'baseline_only')
        data = self.retest_preview(b_zero['comparison_id'])
        self.assertEqual(len(data['hypotheses']), 1)
        self.assertEqual(data['hypotheses'][0]['hypothesis_id'], 'zero_load')
        self.assertTrue(data['hypotheses'][0]['baseline_retained'])
        self.assertFalse(data['prediction_available'])
        self.assertFalse(data['comparable_prediction_available'])
        self.assertEqual(data['retest_suggestions'], [])
        self.assertIn('insufficient_retained_hypotheses', [m['code'] for m in data['missing']])
        self.assertIn('仅保留零负荷', json.dumps(data['missing'], ensure_ascii=False))
        draft = data['hypotheses'][0]['draft_seed']
        self.assertEqual(draft['retest']['location'], '')
        self.assertNotRegex(draft['retest']['plan'], r'\d{4}-\d{2}-\d{2}')
        self.assertIn('不虚构精确时间', draft['retest']['plan'])
        # zero-load tied with current source: both retained and included in suggestion.
        self._new_session()
        b_tie = self.prepare_b(source=300., tolerance=.05)
        self.assertEqual(b_tie['status'], 'ambiguous')
        self.assertEqual(b_tie['compatible_labels'], ['零负荷', '当前源'])
        data_tie = self.retest_preview(b_tie['comparison_id'])
        self.assertEqual({h['hypothesis_id'] for h in data_tie['hypotheses']},
                         {'zero_load', 'current_source'})
        self.assertTrue(data_tie['prediction_available'])
        suggestion = data_tie['retest_suggestions'][0]
        self.assertEqual(set(suggestion['target_hypothesis_ids']), {'zero_load', 'current_source'})
        self.assertIn('zero_load', suggestion['predicted_mgL'])
        self.assertTrue(any('零负荷' in item['label'] for item in suggestion['weakening']))
        # single_compatible keeps only its single retained hypothesis; no fabricated competitor.
        self._new_session()
        b_single = self.prepare_b(source=90., tolerance=.05)
        self.assertEqual(b_single['status'], 'single_compatible')
        data_single = self.retest_preview(b_single['comparison_id'])
        self.assertEqual(len(data_single['hypotheses']), 1)
        self.assertNotEqual(data_single['hypotheses'][0]['hypothesis_id'], 'zero_load')
        self.assertFalse(data_single['prediction_available'])
        self.assertEqual(data_single['retest_suggestions'], [])
        self.assertIn('insufficient_retained_hypotheses', [m['code'] for m in data_single['missing']])
        draft_single = data_single['hypotheses'][0]['draft_seed']
        self.assertIn('未提供观测误差估计', ' '.join(data_single['hypotheses'][0]['counterevidence']))
        self.assertEqual(draft_single['retest']['location'], '')

    def test_c3_incompatible_and_insufficient_matched_only_supplement(self):
        self.build_analytic_session(300.)
        self.session.df.loc[:, 'ammonia_nitrogen'] += 30.
        preview = self.stage_a_preview()
        b = self.stage_b_compare(preview, tolerance=1e-6)
        self.assertEqual(b['status'], 'incompatible')
        data = self.retest_preview(b['comparison_id'])
        self.assertEqual(data['hypotheses'], [])
        self.assertFalse(data['prediction_available'])
        self.assertFalse(data['comparable_prediction_available'])
        self.assertEqual(data['retest_suggestions'], [])
        missing = data['missing']
        self.assertEqual(missing[0]['code'], 'comparison_evidence_insufficient')
        self.assertIn('补充', missing[0]['detail'])
        self.assertNotIn('retest_suggestions', json.dumps(data.get('draft_seed', None)))
        self.assertNotIn('链式', json.dumps(data, ensure_ascii=False))
        # Insufficient matched records (<3) -> evidence insufficient only, no hypotheses/time.
        self._new_session()
        b_insufficient = self.prepare_b(rows=2, tolerance=100.)
        self.assertEqual(b_insufficient['status'], 'insufficient_evidence')
        data_insufficient = self.retest_preview(b_insufficient['comparison_id'])
        self.assertEqual(data_insufficient['hypotheses'], [])
        self.assertFalse(data_insufficient['prediction_available'])
        self.assertEqual(data_insufficient['retest_suggestions'], [])
        self.assertEqual(data_insufficient['missing'][0]['code'], 'comparison_evidence_insufficient')

    def test_c4_c8_missing_flow_time_tidal_prediction_degrades_safely(self):
        b = self.prepare_b(tolerance=100.)
        real_latest = __import__('backend.question_context', fromlist=['_latest_comparison'])._latest_comparison

        def patched_latest(mutator):
            def inner(session, comparison_id):
                value = deepcopy(real_latest(session, comparison_id))
                mutator(value)
                return value
            return inner

        # Flow direction / geometry_only unconfirmed -> no fixed upstream point or time.
        def no_flow(value):
            value['reference']['direction_confirmed'] = False
            value['assumptions']['alignment']['confirmed'] = False
            value['assumptions']['alignment']['reference_path'] = []

        with patch('backend.source_retest._latest_comparison', side_effect=patched_latest(no_flow)):
            data = self.retest_preview(b['comparison_id'])
        self.assertFalse(data['prediction_available'])
        self.assertEqual(data['retest_suggestions'], [])
        self.assertIn('flow_direction_unconfirmed', [m['code'] for m in data['missing']])
        self.assertTrue(all(h['draft_seed']['retest']['location'] == '' for h in data['hypotheses']))
        detail = ' '.join(m['detail'] for m in data['missing'])
        self.assertIn('不指定固定上游点', detail)
        self.assertIn('补充资料', detail)
        # Time origin / timezone unconfirmed -> no precise relative suggestions.
        def no_time(value):
            value['assumptions']['alignment']['model_origin'] = ''
            value['assumptions']['alignment']['monitoring_timezone'] = 'Invalid/Zone'

        with patch('backend.source_retest._latest_comparison', side_effect=patched_latest(no_time)):
            data = self.retest_preview(b['comparison_id'])
        self.assertFalse(data['prediction_available'])
        self.assertEqual(data['retest_suggestions'], [])
        self.assertIn('time_origin_or_timezone_unconfirmed', [m['code'] for m in data['missing']])
        self.assertIn('不提供精确钟点', ' '.join(m['detail'] for m in data['missing']))
        # Tidal / non-steady return -> no fixed upstream point, mention two-way sampling as non-standard thought.
        def tidal(value):
            value['model_conditions']['hydro']['tidal_amplitude_m'] = 0.3

        with patch('backend.source_retest._latest_comparison', side_effect=patched_latest(tidal)):
            data = self.retest_preview(b['comparison_id'])
        self.assertFalse(data['prediction_available'])
        self.assertEqual(data['retest_suggestions'], [])
        self.assertIn('tidal_or_nonsteady_flow', [m['code'] for m in data['missing']])
        detail = ' '.join(m['detail'] for m in data['missing'])
        self.assertIn('双向采样', detail)
        self.assertIn('非监测规范要求', detail)
        # Solver failure: no fabricated point/time, only supplement.
        with patch('backend.source_retest.solve_water_quality', side_effect=ValueError('受控失败')):
            data = self.retest_preview(b['comparison_id'])
        self.assertFalse(data['prediction_available'])
        self.assertEqual(data['retest_suggestions'], [])
        self.assertIn('prediction_solve_failed', [m['code'] for m in data['missing']])
        self.assertTrue(all(h['draft_seed']['retest']['location'] == '' for h in data['hypotheses']))

    def test_c5_c6_preview_readonly_confirm_idempotent_and_stale(self):
        b = self.prepare_b(tolerance=100.)
        board = self.client.get('/api/investigations', headers=self.headers).json()
        manual = self.client.post('/api/investigations', headers=self.headers, json={
            'scope_id': board['scope_id'], 'expected_revision': board['revision'],
            'draft': core.Draft(title='原有人工草稿', hypothesis='原草稿保持不动').model_dump(),
        })
        self.assertEqual(manual.status_code, 200, manual.text)
        original_task_id = manual.json()['task_id']
        original_board = self.client.get('/api/investigations', headers=self.headers).json()
        original_item = deepcopy(original_board['items'][0])
        before_results = self.session.results_revision
        data = self.retest_preview(b['comparison_id'])
        self.assertEqual(data['expected_revision'], original_board['revision'])
        self.assertEqual(data['scope_id'], original_board['scope_id'])
        after_preview = self.client.get('/api/investigations', headers=self.headers).json()
        self.assertEqual(after_preview['revision'], original_board['revision'])
        self.assertEqual(after_preview['items'], original_board['items'])
        self.assertEqual(self.session.results_revision, before_results)
        hypothesis = next(h for h in data['hypotheses'] if h['hypothesis_id'] == 'zero_load')
        draft = deepcopy(hypothesis['draft_seed'])
        draft['title'] = '用户编辑后的零负荷复测草稿'
        draft['supporting_notes'] += '\n· 用户核对：保留零负荷假设，进入第4步显式确认。'
        draft['retest']['plan'] += '\n用户补充：采样前先现场确认流向、混浊样类型与可达性。'
        request_id = str(uuid4())
        payload = {
            'preview_id': data['preview_id'], 'request_id': request_id,
            'hypothesis_id': 'zero_load', 'draft': draft,
        }
        # Malformed/tampered confirm requests are rejected without creating tasks.
        self.assertEqual(self.client.post('/api/trace/source-retest/confirm', headers=self.headers,
            json={**payload, 'provenance': {'fake': True}}).status_code, 422)
        self.assertEqual(self.client.post('/api/trace/source-retest/confirm', headers=self.headers,
            json={**payload, 'hypothesis_id': 'not-in-preview'}).status_code, 409)
        for change in ({'status': 'planned'}, {'observed_at': '2025-01-01T00:00:00+08:00'},
                       {'result': '伪造结果'}, {'review': {'outcome': 'supported', 'reviewer': 'x', 'notes': 'y'}}):
            bad = deepcopy(draft)
            bad['retest'].update({k: v for k, v in change.items() if k == 'observed_at' or k == 'result'})
            if 'status' in change:
                bad['status'] = change['status']
            if 'review' in change:
                bad['review'] = change['review']
            self.assertEqual(self.client.post('/api/trace/source-retest/confirm', headers=self.headers,
                json={**payload, 'draft': bad}).status_code, 422)
        # Invalid provenance injection through ordinary investigations endpoint is rejected.
        forged = {'scope_id': data['scope_id'], 'expected_revision': data['expected_revision'],
                  'draft': draft, 'retest_evidence': {'fake': True}}
        self.assertEqual(self.client.post('/api/investigations', headers=self.headers, json=forged).status_code, 422)

        confirm = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json=payload)
        self.assertEqual(confirm.status_code, 200, confirm.text)
        saved = confirm.json()
        self.assertFalse(saved['idempotent'])
        task_id = saved['task_id']
        board_after = self.client.get('/api/investigations', headers=self.headers).json()
        self.assertEqual(len(board_after['items']), 2)
        old_item = next(item for item in board_after['items'] if item['id'] == original_task_id)
        self.assertEqual(old_item, original_item)
        new_item = next(item for item in board_after['items'] if item['id'] == task_id)
        self.assertEqual(new_item['draft']['status'], 'open')
        self.assertEqual(new_item['draft']['retest']['observed_at'], '')
        self.assertEqual(new_item['draft']['retest']['result'], '')
        self.assertEqual(new_item['draft']['review'], {'outcome': '', 'reviewer': '', 'notes': ''})
        provenance = validate_provenance(new_item['origin']['retest_evidence'])
        self.assertEqual(provenance['preview_id'], data['preview_id'])
        self.assertEqual(provenance['request_id'], request_id)
        self.assertEqual(provenance['hypothesis_id'], 'zero_load')
        self.assertEqual(provenance['comparison_id'], b['comparison_id'])
        self.assertTrue(provenance['synthetic'])
        self.assertEqual(new_item['origin']['retest_evidence']['snapshot']['hypothesis']['hypothesis_id'], 'zero_load')
        self.assertIn('不是监测规范要求', new_item['origin']['retest_evidence']['snapshot']['hypothesis']['boundary'])
        self.assertEqual(new_item['origin_label'], '阶段C模型复测建议，经用户编辑确认加入（非监测规范要求）')
        self.assertEqual(new_item['retest_evidence_status'], 'current')
        self.assertEqual(new_item['ai_assisted'], False)
        self.assertTrue(new_item['retest_assisted'])
        revision_after_confirm = board_after['revision']
        # Same request/content retry is idempotent and creates no duplicate task.
        retry = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json=payload)
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertTrue(retry.json()['idempotent'])
        self.assertEqual(retry.json()['task_id'], task_id)
        board_retry = self.client.get('/api/investigations', headers=self.headers).json()
        self.assertEqual(board_retry['revision'], revision_after_confirm)
        self.assertEqual(len(board_retry['items']), 2)
        # Same preview+hypothesis different draft content -> 409, original task protected.
        changed = deepcopy(draft)
        changed['title'] = '修改后的另一草稿'
        conflict = self.client.post('/api/trace/source-retest/confirm', headers=self.headers,
            json={**payload, 'request_id': str(uuid4()), 'draft': changed})
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertEqual(len(self.client.get('/api/investigations', headers=self.headers).json()['items']), 2)
        # Another retained hypothesis from the same preview can be separately confirmed.
        other = next(h for h in data['hypotheses'] if h['hypothesis_id'] != 'zero_load')
        second = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json={
            'preview_id': data['preview_id'], 'request_id': str(uuid4()),
            'hypothesis_id': other['hypothesis_id'], 'draft': other['draft_seed']})
        self.assertEqual(second.status_code, 200, second.text)
        self.assertNotEqual(second.json()['task_id'], task_id)
        self.assertEqual(len(self.client.get('/api/investigations', headers=self.headers).json()['items']), 3)
        # New comparison invalidates old preview confirmation and marks old Stage C task stale.
        new_b = self.stage_b_compare(self.stage_a_preview(), tolerance=150.)
        self.assertNotEqual(new_b['comparison_id'], b['comparison_id'])
        old_preview_confirm = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json={
            'preview_id': data['preview_id'], 'request_id': str(uuid4()),
            'hypothesis_id': other['hypothesis_id'], 'draft': changed})
        self.assertEqual(old_preview_confirm.status_code, 409, old_preview_confirm.text)
        stale_board = self.client.get('/api/investigations', headers=self.headers).json()
        for item_id in (task_id, second.json()['task_id']):
            item = next(i for i in stale_board['items'] if i['id'] == item_id)
            self.assertEqual(item['basis_status'], 'stale')
            self.assertEqual(item['retest_evidence_status'], 'stale')
            self.assertEqual(item['effective_status'], 'needs_recheck')
            self.assertIsNotNone(item['origin']['retest_evidence'])
        # Old task idempotent retry after new comparison is rejected as stale.
        stale_retry = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json=payload)
        self.assertEqual(stale_retry.status_code, 409, stale_retry.text)
        old_manual = next(i for i in stale_board['items'] if i['id'] == original_task_id)
        self.assertEqual(old_manual['basis_status'], 'current')
        self.assertEqual(old_manual['draft']['title'], '原有人工草稿')

    def test_c8_same_prediction_pairs_are_marked_indistinguishable(self):
        self.build_analytic_session(300.)
        preview = self.stage_a_preview()
        ids = [c['candidate_id'] for c in preview['candidates'][:2]]
        b = self.stage_b_compare(preview, tolerance=100.)
        self.assertIn(b['status'], ('ambiguous', 'distinguishable_groups'))
        real_solver = solve_water_quality

        def same_prediction_solver(config, hydro, **kwargs):
            # Controlled test: two distinct confirmed candidate chainages produce identical far-field predictions
            # (e.g. after full mixing / model grid equivalence) while B allowed their distinct chainages.
            if float(kwargs.get('load_kg') or 0) > 0 and float(kwargs.get('chainage_m') or 0) in (90., 150.):
                kwargs = {**kwargs, 'chainage_m': 90.}
            return real_solver(config, hydro, **kwargs)

        with patch('backend.source_retest.solve_water_quality', side_effect=same_prediction_solver):
            data = self.retest_preview(b['comparison_id'])
        self.assertTrue(data['prediction_available'])
        suggestion = data['retest_suggestions'][0]
        self.assertTrue(suggestion['indistinguishable_groups'])
        candidate_pair = {ids[0], ids[1]}
        label_pair = {h['display_label'] for h in data['hypotheses'] if h['hypothesis_id'] in candidate_pair}
        group = next(g for g in suggestion['indistinguishable_groups']
                     if set(g['hypothesis_ids']) == candidate_pair)
        self.assertEqual(set(group['labels']), label_pair)
        self.assertIn('无法用一次采样区分', group['reason'])
        self.assertTrue(any(set(p['hypothesis_ids']) == candidate_pair
                            for p in suggestion['indistinguishable_pairs']))
        self.assertIn('无法用一次采样区分', suggestion['measurement_plan'])
        self.assertIn('一次采样无法区分', ' '.join(suggestion['limitations']))
        self.assertTrue(any('预测相同' in item['pattern'] and '整组' in item['effect']
                            for item in suggestion['interpretation']))
        covered = {hid for g in suggestion['indistinguishable_groups'] for hid in g['hypothesis_ids']}
        self.assertTrue(candidate_pair <= covered)
        for item in suggestion['weakening']:
            if item['hypothesis_id'] in covered:
                self.assertIn('无法用一次采样区分', item['condition'])
                self.assertIn('不能在组内选优或归责', item['condition'])
            else:
                self.assertIn('预测相同不可区分提示', item['condition'])
        for hypothesis in data['hypotheses']:
            if hypothesis['hypothesis_id'] in candidate_pair:
                plan = hypothesis['draft_seed']['retest']['plan']
                self.assertIn('不可区分保留假设组', plan)
                self.assertIn('一次采样无法区分', plan)
        confirm = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json={
            'preview_id': data['preview_id'], 'request_id': str(uuid4()),
            'hypothesis_id': data['hypotheses'][0]['hypothesis_id'],
            'draft': data['hypotheses'][0]['draft_seed']})
        self.assertEqual(confirm.status_code, 200, confirm.text)
        saved = next(item for item in self.session.investigations['items']
                     if item['id'] == confirm.json()['task_id'])
        saved_snapshot = saved['origin']['retest_evidence']['snapshot']
        self.assertTrue(saved_snapshot['retest_suggestion']['indistinguishable_groups'])
        self.assertTrue(saved_snapshot['hypothesis']['boundary'])

    def test_c7_export_import_migration_validation_and_provenance_tamper(self):
        b = self.prepare_b(tolerance=100.)
        data = self.retest_preview(b['comparison_id'])
        hypothesis = data['hypotheses'][0]
        confirm = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json={
            'preview_id': data['preview_id'], 'request_id': str(uuid4()),
            'hypothesis_id': hypothesis['hypothesis_id'], 'draft': hypothesis['draft_seed']})
        self.assertEqual(confirm.status_code, 200, confirm.text)
        board = deepcopy(self.session.investigations)
        core.validate_board(board)
        provenance = board['items'][0]['origin']['retest_evidence']
        self.assertEqual(provenance['version'], 'source-retest-evidence-v1')
        # Round-trip project package with Stage C provenance; schema stays backwards compatible 4.
        raw = dump_project(self.session, '阶段C来源导出')
        loaded = load_project(raw)
        loaded_item = loaded.state['investigations']['items'][0]
        self.assertEqual(loaded_item['id'], confirm.json()['task_id'])
        self.assertEqual(validate_provenance(loaded_item['origin']['retest_evidence']),
                         provenance)
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            manifest = json.loads(archive.read('manifest.json'))
        self.assertEqual(manifest['schema_version'], 4)
        # Old board without retest_evidence still validates; old schema 1 migration still works.
        old_board = deepcopy(board)
        old_board['items'][0]['origin'].pop('retest_evidence')
        core.validate_board(old_board)
        # Tampered snapshot/digest/version and duplicate provenance are rejected.
        for mutator in (
            lambda board_: board_['items'][0]['origin']['retest_evidence']['snapshot']
                ['comparison_summary'].__setitem__('status', 'tampered'),
            lambda board_: board_['items'][0]['origin']['retest_evidence'].__setitem__(
                'snapshot_digest', '0' * 64),
            lambda board_: board_['items'][0]['origin']['retest_evidence'].__setitem__(
                'version', 'fake-v1'),
            lambda board_: board_['items'][0]['origin']['retest_evidence'].__setitem__(
                'draft_hash', 'f' * 64),
        ):
            tampered = deepcopy(board)
            mutator(tampered)
            with self.assertRaises(ValueError):
                core.validate_board(tampered)
        duplicate = deepcopy(board)
        copied = deepcopy(duplicate['items'][0])
        copied['id'] = str(uuid4())
        duplicate['items'].append(copied)
        with self.assertRaises(ValueError):
            core.validate_board(duplicate)
        both_origins = deepcopy(board)
        both_origins['items'][0]['origin']['analysis_card'] = {'fake': True}
        with self.assertRaises(ValueError):
            core.validate_board(both_origins)
        # Cross-field tampering inside snapshot/evidence_refs is rejected even without rehashing.
        for mutator in (
            lambda b: b['items'][0]['origin']['retest_evidence']['snapshot']['hypothesis']
                ['evidence_refs'].__setitem__('matched_set_digest', '1' * 64),
            lambda b: b['items'][0]['origin']['retest_evidence']['snapshot'].__setitem__(
                'model_conditions_digest', '2' * 64),
            lambda b: b['items'][0]['origin']['retest_evidence']['snapshot']['hypothesis'].pop('boundary'),
        ):
            tampered = deepcopy(board)
            mutator(tampered)
            with self.assertRaises(ValueError):
                core.validate_board(tampered)
        # Rehashed forged snapshot still cannot impersonate server-issued current evidence after import/reopen.
        forged_board = deepcopy(board)
        forged_prov = forged_board['items'][0]['origin']['retest_evidence']
        forged_snapshot = deepcopy(forged_prov['snapshot'])
        forged_snapshot['comparison_summary']['verdict'] = '伪造对照摘要（重算摘要）'
        forged_prov['snapshot'] = forged_snapshot
        forged_prov['snapshot_digest'] = snapshot_hash(forged_snapshot)
        forged_prov['evidence_digest'] = snapshot_evidence_digest(forged_snapshot)
        validate_provenance(forged_prov)
        core.validate_board(forged_board)
        self.session.investigations = forged_board
        public = self.client.get('/api/investigations', headers=self.headers).json()
        self.assertEqual(public['items'][0]['retest_evidence_status'], 'stale')
        self.assertEqual(public['items'][0]['effective_status'], 'needs_recheck')
        self.assertIn('不能当作当前证据', public['items'][0]['retest_evidence_reason'])
        # Even with valid rehashed provenance, clearing server-issued registry (project reopen) marks stale.
        self.session.investigations = board
        self.session._retest_issued_snapshots = {}
        reopened = self.client.get('/api/investigations', headers=self.headers).json()
        self.assertEqual(reopened['items'][0]['retest_evidence_status'], 'stale')
        self.assertEqual(reopened['items'][0]['basis_status'], 'stale')
        self.session._retest_issued_snapshots = {}
        self.session.investigations = board
        # Tampered package fails load_project.
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        state_bytes = entries['state.json']
        mutated = state_bytes.replace(b'"ambiguous"', b'"tampered9"', 1)
        if mutated == state_bytes:
            mutated = state_bytes.replace(b'"source-retest-evidence-v1"', b'"source-retest-evidence-v9"', 1)
        self.assertNotEqual(mutated, state_bytes)
        entries['state.json'] = mutated
        manifest = json.loads(entries['manifest.json'])
        manifest['contents']['state.json'] = {'bytes': len(mutated), 'sha256': sha256(mutated).hexdigest()}
        entries['manifest.json'] = json.dumps(manifest, ensure_ascii=False).encode('utf-8')
        tamp = BytesIO()
        with zipfile.ZipFile(tamp, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        with self.assertRaises(ProjectError):
            load_project(tamp.getvalue())

    def test_preview_expiry_rejects_confirmation_without_creating_task(self):
        b = self.prepare_b(tolerance=100.)
        data = self.retest_preview(b['comparison_id'])
        import time as _time
        cache = getattr(self.session, '_source_retest_previews', {})
        cache[data['preview_id']]['expires_at'] = _time.time() - 1
        response = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json={
            'preview_id': data['preview_id'], 'request_id': str(uuid4()),
            'hypothesis_id': data['hypotheses'][0]['hypothesis_id'],
            'draft': data['hypotheses'][0]['draft_seed']})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('过期', response.json()['detail'])
        self.assertEqual(self.session.investigations['items'], [])


if __name__ == '__main__':
    unittest.main()
