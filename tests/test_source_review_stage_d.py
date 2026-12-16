"""阶段D：只读 AI 来源复核上下文、过期/篡改拒绝、只读工具隔离、无Key/取消与受控输出保护。"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from backend import side_chat as side_core
from backend import investigations as core
from backend.agent.loop import run_agent
from backend.agent.progress import AgentRun, AgentStopped
from backend.main import app
from backend.project_codec import dump_project, load_project
from backend.question_context import resolve_context
from backend.retest_evidence import snapshot_evidence_digest, snapshot_hash
from backend.session import STORE
from backend.source_review import guard_answer
from backend.session import Session
from water_quality_mcp.src.water_quality_mcp.agent_safety import validate_citations
from river_model.fixtures import analytic_observations, reference_fixture
from river_model.observations import sample_water_quality
from river_model.wq_engine import solve_water_quality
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


def _chunk(text=None, finish=None, calls=None):
    delta = SimpleNamespace(content=text, tool_calls=None)
    if calls:
        delta.tool_calls = [
            SimpleNamespace(index=index, id='call-' + item['name'],
                            function=SimpleNamespace(name=item['name'],
                                                     arguments=json.dumps(item.get('args') or {})))
            for index, item in enumerate(calls)
        ]
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish, delta=delta)])


def _stream(chunks, finish='stop'):
    if isinstance(chunks, str):
        chunks = [chunks]
    out = []
    for index, text in enumerate(chunks):
        out.append(_chunk(text, finish if index == len(chunks) - 1 else None))
    return out


def _parse_sse(text):
    events = []
    event = None
    for line in text.splitlines():
        if line.startswith('event: '):
            event = line[len('event: '):].strip()
        elif line.startswith('data: '):
            try:
                payload = json.loads(line[len('data: '):])
            except ValueError:
                payload = {}
            events.append((event, payload))
            event = None
    return events


class CancelStream:
    def __init__(self, chunks):
        self.chunks = chunks
        self.index = 0
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self.index < len(self.chunks):
            text = self.chunks[self.index]
            self.index += 1
            return _chunk(text, None)
        raise AgentStopped('受控取消')

    def close(self):
        self.closed = True


class SourceReviewStageDTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='stage-d-review-')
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
            'sample_id': 0,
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
            'sample_id': 0,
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

    def prepare_b(self, *, source=300., zero_observations=False, rows=None, tolerance=100.):
        self.build_analytic_session(source, zero_observations=zero_observations, rows=rows)
        preview = self.stage_a_preview()
        return self.stage_b_compare(preview, tolerance=tolerance)

    def retest_preview(self, comparison_id, status=200):
        response = self.client.post('/api/trace/source-retest', headers=self.headers,
                                    json={'comparison_id': comparison_id})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def create_review(self, stage, **extra):
        body = {
            'kind': 'source_review',
            'project_id': self.session.project_id or None,
            'analysis_revision': self.session.analysis_revision,
            'results_revision': self.session.results_revision,
            'stage': stage,
            **extra,
        }
        response = self.client.post('/api/agent/context', headers=self.headers, json=body)
        return response

    def review(self, card):
        return resolve_context(self.session, card['id'])['payload']['source_review']

    def candidate_selector(self, preview):
        return {
            'sample_id': preview['scope']['warning']['sample_id'],
            'candidate_input_digest': preview['scope']['candidate_input_digest'],
        }

    def side_thread(self, context_id):
        response = self.client.post('/api/side/threads', headers=self.headers,
                                    json={'context_id': context_id})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def side_chat(self, thread_id, chunks=None, *, message='请只读复核', stream_obj=None,
                  key='controlled', factory_side_effect=None):
        with patch('backend.side_chat.resolve_api_key', return_value=key), \
             patch('backend.side_chat.OpenAI') as factory:
            if factory_side_effect is not None:
                factory.return_value.chat.completions.create.side_effect = factory_side_effect
            elif stream_obj is not None:
                factory.return_value.chat.completions.create.return_value = stream_obj
            else:
                factory.return_value.chat.completions.create.return_value = _stream(chunks)
            response = self.client.post(
                '/api/side/threads/' + thread_id + '/chat', headers=self.headers,
                json={'message': message, 'request_id': str(uuid4())})
            return response, factory

    def main_run(self, card, streams, *, message='请只读复核', auto=False):
        entry = resolve_context(self.session, card['id'])
        run = AgentRun(self.session.analysis_revision, auto=False)
        run.question_context = entry
        run.readonly_review = True
        with patch('backend.agent.loop.resolve_api_key', return_value='controlled'), \
             patch('backend.agent.loop.OpenAI') as factory:
            factory.return_value.chat.completions.create.side_effect = streams
            frames = list(run_agent(self.session, message, auto=auto, run=run))
            return frames, factory, run

    # ---------------- D1 ----------------
    def test_d1_candidate_context_prepare_only_synthetic_and_stale_tamper(self):
        model = self.build_analytic_session(300.)
        before_model = model.wq_result.ammonia.copy()
        before_revision = self.session.results_revision
        preview = self.stage_a_preview()
        with patch('backend.agent.loop.run_agent', side_effect=AssertionError('chat forbidden')), \
             patch('backend.side_chat.OpenAI', side_effect=AssertionError('LLM forbidden')), \
             patch('requests.get', side_effect=AssertionError('external forbidden')), \
             patch('requests.Session.request', side_effect=AssertionError('external forbidden')):
            response = self.create_review('candidates', **self.candidate_selector(preview))
        self.assertEqual(response.status_code, 200, response.text)
        card = response.json()
        self.assertEqual(card['kind'], 'source_review')
        self.assertEqual(card['selection']['stage'], 'candidates')
        self.assertEqual(len(card['selection']['snapshot_digest']), 64)
        self.assertIn('仿真', card['summary'] + card['excerpt'] + card['notice'])
        self.assertIn('不关联真实企业', card['summary'] + card['excerpt'] + card['notice'])
        self.assertIn('不重新计算', card['notice'])
        self.assertIn('候选', card['excerpt'])
        self.assertTrue(card['source_url'].startswith('/simple?context_id='))
        snapshot = self.review(card)
        self.assertTrue(snapshot['flags']['synthetic'])
        self.assertFalse(snapshot['flags']['flow_unconfirmed'])
        self.assertTrue(snapshot['flags']['time_unconfirmed'])
        self.assertEqual(snapshot['stage'], 'candidates')
        self.assertEqual(len(snapshot['evidence']['candidates']), 2)
        self.assertIn('仿真', ' '.join(snapshot['gaps']))
        self.assertTrue(snapshot['next_actions'])
        self.assertTrue(all(item['requires_user_action'] is True for item in snapshot['next_actions']))
        # Read-only prepare: no investigation, revision, model or project mutation.
        self.assertEqual(self.session.investigations['items'], [])
        self.assertEqual(self.session.results_revision, before_revision)
        np.testing.assert_array_equal(model.wq_result.ammonia, before_model)
        # Client cannot submit evidence/candidate prose as authority.
        forged = self.create_review('candidates', **self.candidate_selector(preview),
                                    candidates=[{'name': '伪造企业', 'coordinates': [0, 0]}])
        self.assertEqual(forged.status_code, 422, forged.text)
        # Tampered snapshot digest is rejected at resolve time.
        self.session._question_contexts[card['id']]['public']['selection']['snapshot_digest'] = '0' * 64
        with self.assertRaises(Exception) as caught:
            resolve_context(self.session, card['id'])
        self.assertEqual(getattr(caught.exception, 'status_code', None), 409)
        # Fresh context; changing alignment makes old candidate review stale (409), and new preview replaces old.
        preview2 = self.stage_a_preview()
        card2 = self.create_review('candidates', **self.candidate_selector(preview2)).json()
        self.session.river_ui['alignment']['reference_note'] = '参考线已修改（受控过期测试）'
        with self.assertRaises(Exception) as caught2:
            resolve_context(self.session, card2['id'])
        self.assertEqual(getattr(caught2.exception, 'status_code', None), 409)
        # Data version change also rejects an old candidate card.
        preview3 = self.stage_a_preview()
        card3 = self.create_review('candidates', **self.candidate_selector(preview3)).json()
        self.session.df.loc[0, 'ammonia_nitrogen'] += 1.0
        with self.assertRaises(Exception) as caught3:
            resolve_context(self.session, card3['id'])
        self.assertEqual(getattr(caught3.exception, 'status_code', None), 409)

    # ---------------- D2 ----------------
    def test_d2_comparison_context_ties_zero_boundaries_stale_and_insufficient(self):
        b = self.prepare_b(tolerance=100.)
        self.assertEqual(b['status'], 'ambiguous')
        before_meta = {
            'items': deepcopy(self.session.investigations['items']),
            'revision': self.session.results_revision,
            'model': self.session.river_state.wq_result.ammonia.copy(),
        }
        response = self.create_review('comparison', comparison_id=b['comparison_id'])
        self.assertEqual(response.status_code, 200, response.text)
        card = response.json()
        snapshot = self.review(card)
        self.assertEqual(snapshot['stage'], 'comparison')
        self.assertTrue(snapshot['flags']['synthetic'])
        self.assertTrue(snapshot['flags']['baseline_retained'])
        self.assertTrue(snapshot['flags']['tied'])
        self.assertIn('零负荷', snapshot['flags']['compatible_labels'])
        self.assertEqual(len(snapshot['flags']['compatible_labels']), 4)
        self.assertTrue(snapshot['flags']['no_absolute_fit_basis'])
        self.assertFalse(snapshot['flags']['absolute_fit_assessed'])
        self.assertTrue(snapshot['flags']['time_unconfirmed'])
        self.assertFalse(snapshot['flags']['flow_unconfirmed'])
        excerpt = card['summary'] + '\n' + card['excerpt']
        self.assertIn('零负荷', excerpt)
        self.assertIn('并列', excerpt)
        self.assertIn('绝对拟合', excerpt)
        self.assertIn('100', excerpt)
        self.assertEqual(len(snapshot['evidence']['scenarios']), 4)
        self.assertTrue(all(item['rmse_unit'] == 'mg/L' for item in snapshot['evidence']['scenarios']))
        self.assertIn('matched_set_digest', snapshot['evidence'])
        self.assertTrue(any('零负荷' in item for item in snapshot['gaps']))
        self.assertTrue(any('并列' in item for item in snapshot['gaps']))
        self.assertTrue(any('绝对拟合' in item for item in snapshot['gaps']))
        self.assertTrue(all(item['requires_user_action'] is True for item in snapshot['next_actions']))
        self.assertEqual(self.session.investigations['items'], before_meta['items'])
        self.assertEqual(self.session.results_revision, before_meta['revision'])
        np.testing.assert_array_equal(self.session.river_state.wq_result.ammonia, before_meta['model'])
        # New comparison token invalidates old card; main send rejects with 409 before LLM/tools.
        b2 = self.stage_b_compare(self.stage_a_preview(), tolerance=150.)
        self.assertNotEqual(b2['comparison_id'], b['comparison_id'])
        with self.assertRaises(Exception) as stale:
            resolve_context(self.session, card['id'])
        self.assertEqual(getattr(stale.exception, 'status_code', None), 409)
        with patch('backend.agent.loop.OpenAI', side_effect=AssertionError('LLM forbidden')):
            rejected = self.client.post('/api/agent/chat', headers=self.headers,
                                        json={'message': '请复核', 'auto': False, 'context_id': card['id']})
        self.assertEqual(rejected.status_code, 409, rejected.text)
        # Cross-project / revision change rejection: create context then change project id.
        b3 = self.stage_b_compare(self.stage_a_preview(), tolerance=100.)
        card3 = self.create_review('comparison', comparison_id=b3['comparison_id']).json()
        self.session.project_id = 'other-project-controlled'
        with self.assertRaises(Exception) as cross:
            resolve_context(self.session, card3['id'])
        self.assertEqual(getattr(cross.exception, 'status_code', None), 409)
        # Incompatible / all-fail result is accepted as read-only context and marked evidence insufficient.
        self._new_session()
        self.build_analytic_session(300.)
        self.session.df.loc[:, 'ammonia_nitrogen'] += 30.
        preview = self.stage_a_preview()
        bad = self.stage_b_compare(preview, tolerance=1e-6)
        self.assertEqual(bad['status'], 'incompatible')
        bad_card = self.create_review('comparison', comparison_id=bad['comparison_id'])
        self.assertEqual(bad_card.status_code, 200, bad_card.text)
        bad_snapshot = self.review(bad_card.json())
        self.assertTrue(bad_snapshot['flags']['evidence_insufficient'])
        self.assertIn('证据不足', bad_card.json()['summary'] + bad_card.json()['excerpt'])
        self.assertTrue(any('证据不足' in item for item in bad_snapshot['gaps']))
        # Insufficient matched records (<3) also produces read-only insufficient-evidence context.
        self._new_session()
        b_insufficient = self.prepare_b(rows=2, tolerance=100.)
        self.assertEqual(b_insufficient['status'], 'insufficient_evidence')
        ins_card = self.create_review('comparison', comparison_id=b_insufficient['comparison_id'])
        self.assertEqual(ins_card.status_code, 200, ins_card.text)
        ins_snapshot = self.review(ins_card.json())
        self.assertTrue(ins_snapshot['flags']['evidence_insufficient'])
        self.assertIn('证据不足', ins_card.json()['excerpt'])

    # ---------------- D3 ----------------
    def test_d3_retest_preview_task_context_rejects_expired_new_comparison_tamper_and_board_change(self):
        b = self.prepare_b(tolerance=100.)
        preview = self.retest_preview(b['comparison_id'])
        before_items = deepcopy(self.session.investigations['items'])
        before_revision = self.session.results_revision
        response = self.create_review('retest', preview_id=preview['preview_id'])
        self.assertEqual(response.status_code, 200, response.text)
        card = response.json()
        snapshot = self.review(card)
        self.assertEqual(snapshot['stage'], 'retest')
        self.assertTrue(snapshot['flags']['baseline_retained'])
        self.assertGreaterEqual(len(snapshot['flags']['compatible_labels']), 2)
        self.assertIsNone(snapshot['evidence']['task_draft'])
        self.assertIn('本地未保存', card['excerpt'] + ' '.join(snapshot['gaps']))
        self.assertIn('模型', card['excerpt'])
        self.assertIn('不是监测规范', card['excerpt'] + card['notice'])
        self.assertEqual(self.session.investigations['items'], before_items)
        self.assertEqual(self.session.results_revision, before_revision)
        # Tampering preview cache result rejects old context (digest mismatch).
        self.session._source_retest_previews[preview['preview_id']]['result']['comparison_summary']['verdict'] = 'tampered'
        with self.assertRaises(Exception) as tampered:
            resolve_context(self.session, card['id'])
        self.assertEqual(getattr(tampered.exception, 'status_code', None), 409)
        # Restore preview; board revision change rejects preview context.
        self._new_session()
        b = self.prepare_b(tolerance=100.)
        preview = self.retest_preview(b['comparison_id'])
        card = self.create_review('retest', preview_id=preview['preview_id']).json()
        self.review(card)
        manual = self.client.post('/api/investigations', headers=self.headers, json={
            'scope_id': self.client.get('/api/investigations', headers=self.headers).json()['scope_id'],
            'expected_revision': 0,
            'draft': core.Draft(title='手工任务', hypothesis='改变排查板版本').model_dump(),
        })
        self.assertEqual(manual.status_code, 200, manual.text)
        with self.assertRaises(Exception) as board_changed:
            resolve_context(self.session, card['id'])
        self.assertEqual(getattr(board_changed.exception, 'status_code', None), 409)
        # Expired preview cannot create context.
        self._new_session()
        b = self.prepare_b(tolerance=100.)
        preview = self.retest_preview(b['comparison_id'])
        import time as _time
        self.session._source_retest_previews[preview['preview_id']]['expires_at'] = _time.time() - 1
        expired = self.create_review('retest', preview_id=preview['preview_id'])
        self.assertEqual(expired.status_code, 409, expired.text)
        # Confirmed task provenance context: read task draft marked as user-editable, not model evidence.
        self._new_session()
        b = self.prepare_b(tolerance=100.)
        preview = self.retest_preview(b['comparison_id'])
        hyp = next(item for item in preview['hypotheses'] if item['hypothesis_id'] == 'zero_load')
        draft = deepcopy(hyp['draft_seed'])
        draft['title'] = '用户编辑后的阶段C任务草稿'
        confirm = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json={
            'preview_id': preview['preview_id'], 'request_id': str(uuid4()),
            'hypothesis_id': 'zero_load', 'draft': draft})
        self.assertEqual(confirm.status_code, 200, confirm.text)
        task_id = confirm.json()['task_id']
        task_card = self.create_review('retest', task_id=task_id)
        self.assertEqual(task_card.status_code, 200, task_card.text)
        task_snapshot = self.review(task_card.json())
        self.assertIsNotNone(task_snapshot['evidence']['task_draft'])
        self.assertIn('非服务端模型证据', task_snapshot['evidence']['task_draft']['label'])
        self.assertEqual(task_snapshot['evidence']['task_draft']['title'], '用户编辑后的阶段C任务草稿')
        self.assertIn('用户编辑', ' '.join(task_snapshot['gaps']))
        # Tampered provenance is rejected.
        self.session.investigations['items'][-1]['origin']['retest_evidence']['snapshot']['limits'][0] = 'tampered'
        tampered_context = self.create_review('retest', task_id=task_id)
        self.assertEqual(tampered_context.status_code, 409, tampered_context.text)
        # Restore provenance via reloaded task? Use fresh confirm path for new comparison staleness.
        self._new_session()
        b = self.prepare_b(tolerance=100.)
        preview = self.retest_preview(b['comparison_id'])
        hyp = preview['hypotheses'][0]
        task_id = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json={
            'preview_id': preview['preview_id'], 'request_id': str(uuid4()),
            'hypothesis_id': hyp['hypothesis_id'], 'draft': hyp['draft_seed']}).json()['task_id']
        task_card = self.create_review('retest', task_id=task_id).json()
        self.review(task_card)
        self.stage_b_compare(self.stage_a_preview(), tolerance=150.)
        with self.assertRaises(Exception) as stale_task:
            resolve_context(self.session, task_card['id'])
        self.assertEqual(getattr(stale_task.exception, 'status_code', None), 409)
        # Task provenance with forged recomputed digest still cannot impersonate current evidence.
        task_before = self.session.investigations['items'][-1]
        prov = deepcopy(task_before['origin']['retest_evidence'])
        prov['snapshot']['comparison_summary']['verdict'] = '伪造重算摘要'
        prov['snapshot_digest'] = snapshot_hash(prov['snapshot'])
        prov['evidence_digest'] = snapshot_evidence_digest(prov['snapshot'])
        task_before['origin']['retest_evidence'] = prov
        self.session._last_source_comparison = None
        forged = self.create_review('retest', task_id=task_id)
        self.assertEqual(forged.status_code, 409, forged.text)

    # ---------------- D4 ----------------
    def test_d4_readonly_tool_allowlist_project_guard_side_no_tools_and_auto_block(self):
        b = self.prepare_b(tolerance=100.)
        card = self.create_review('comparison', comparison_id=b['comparison_id']).json()
        self.review(card)
        # Side thread creation allowed for source_review; no main report/tool mutation.
        thread = self.side_thread(card['id'])
        self.assertEqual(thread['quote']['kind'], 'source_review')
        answer = ('当前为仿真数据，不关联真实企业、排口或责任。零负荷基线保留；并列假设保留，不按最小RMSE排序选择来源。'
                  '未提供绝对拟合依据，只能相对比较。时间假设待核实，不给精确钟点或到达承诺。')
        with patch('backend.source_prediction.query_prediction', side_effect=AssertionError('prediction lookup forbidden')), \
             patch('backend.source_prediction.wants_prediction', side_effect=AssertionError('prediction trigger forbidden')), \
             patch('requests.get', side_effect=AssertionError('external forbidden')), \
             patch('requests.Session.request', side_effect=AssertionError('external forbidden')):
            response, factory = self.side_chat(thread['id'], [answer], message='附近企业排污源是谁？')
        self.assertEqual(response.status_code, 200, response.text)
        events = _parse_sse(response.text)
        deltas = ''.join(payload.get('text', '') for kind, payload in events if kind == 'delta')
        self.assertIn('零负荷', deltas)
        kwargs = factory.return_value.chat.completions.create.call_args.kwargs
        self.assertNotIn('tools', kwargs)
        self.assertIn('只读来源复核', kwargs['messages'][0]['content'])
        self.assertIn('source_review', kwargs['messages'][1]['content'])
        snapshot = self.review(card)
        self.assertEqual(snapshot['stage'], 'comparison')
        self.assertEqual(self.session.investigations['items'], [])
        # Main agent: only get_data_summary schema exposed; disallowed tool calls blocked with no side effect.
        with patch('backend.agent.loop.execute_tool', side_effect=AssertionError('tool must be blocked')) as execute:
            frames, factory, run = self.main_run(
                card, [[_chunk(calls=[{'name': 'read_project_data', 'args': {'project_id': 'other-project'}}], finish='tool_calls')]])
        self.assertTrue(any('event: error' in frame for frame in frames))
        self.assertEqual(execute.call_count, 0)
        self.assertEqual(self.session.investigations['items'], [])
        self.assertFalse(any(message.get('role') == 'assistant' for message in self.session.messages))
        exposed = factory.return_value.chat.completions.create.call_args.kwargs.get('tools')
        self.assertEqual([item['function']['name'] for item in exposed], ['get_data_summary'])
        with patch('backend.agent.loop.execute_tool', side_effect=AssertionError('project_id args must be blocked')) as execute2:
            frames2, factory2, _ = self.main_run(
                card, [[_chunk(calls=[{'name': 'get_data_summary', 'args': {'project_id': 'other-project'}}], finish='tool_calls')]])
        self.assertTrue(any('event: error' in frame for frame in frames2))
        self.assertEqual(execute2.call_count, 0)
        # Allowed read-only get_data_summary with empty args works; only current project summary, no side effects.
        before_status = self.session.analysis_status
        before_items = deepcopy(self.session.investigations['items'])
        with patch('backend.agent.loop.execute_tool', return_value=(json.dumps({'ok': True, 'data': '受控只读摘要', 'error': None, 'skipped': False}, ensure_ascii=False), False)) as allowed:
            frames3, factory3, _ = self.main_run(card, [
                [_chunk(calls=[{'name': 'get_data_summary', 'args': {}}], finish='tool_calls')],
                _stream([answer], finish='stop'),
            ])
        self.assertEqual(allowed.call_count, 1)
        self.assertEqual(allowed.call_args.args[0], 'get_data_summary')
        self.assertEqual(allowed.call_args.args[1], {})
        self.assertTrue(any('event: done' in frame for frame in frames3))
        self.assertEqual(self.session.investigations['items'], before_items)
        self.assertEqual(self.session.analysis_status, before_status)
        self.assertTrue(any(message.get('role') == 'assistant' and '零负荷' in message.get('content', '')
                            for message in self.session.messages))
        # auto=true with review context is rejected.
        auto = self.client.post('/api/agent/chat', headers=self.headers, json={
            'message': '自动分析', 'auto': True, 'context_id': card['id']})
        self.assertEqual(auto.status_code, 422, auto.text)

    # ---------------- D5 ----------------
    def test_d5_no_key_failure_cancel_preserve_offline_state_and_no_fabricated_answer(self):
        b = self.prepare_b(tolerance=100.)
        card = self.create_review('comparison', comparison_id=b['comparison_id']).json()
        thread = self.side_thread(card['id'])
        before = {
            'items': deepcopy(self.session.investigations['items']),
            'revision': self.session.results_revision,
            'analysis': self.session.analysis_status,
            'messages': deepcopy(self.session.messages),
            'model': self.session.river_state.wq_result.ammonia.copy(),
        }
        # Side no-key: error message, no LLM, no assistant fabrication, context still valid.
        with patch('backend.side_chat.resolve_api_key', return_value=''), \
             patch('backend.side_chat.OpenAI', side_effect=AssertionError('no client when no key')):
            no_key = self.client.post('/api/side/threads/' + thread['id'] + '/chat', headers=self.headers,
                                      json={'message': '请复核', 'request_id': str(uuid4())})
        self.assertEqual(no_key.status_code, 200)
        events = _parse_sse(no_key.text)
        self.assertTrue(any(kind == 'error' and '未配置' in payload.get('message', '') for kind, payload in events))
        threads = self.client.get('/api/side/threads', headers=self.headers).json()['threads']
        current_thread = next(item for item in threads if item['id'] == thread['id'])
        self.assertFalse(any(message.get('role') == 'assistant' for message in current_thread['messages']))
        self.assertEqual(len(self.client.get('/api/agent/context/' + card['id'], headers=self.headers).status_code and [1]), 1)
        self.assertEqual(self.client.get('/api/agent/context/' + card['id'], headers=self.headers).status_code, 200)
        # Side model failure: error, no assistant content, no retry, state preserved.
        class FailStream:
            def __iter__(self):
                raise RuntimeError('受控模型失败')
            def close(self):
                pass
        response, _ = self.side_chat(thread['id'], stream_obj=FailStream())
        self.assertEqual(response.status_code, 200)
        failure_events = _parse_sse(response.text)
        self.assertTrue(any(kind == 'error' for kind, _ in failure_events))
        threads = self.client.get('/api/side/threads', headers=self.headers).json()['threads']
        current_thread = next(item for item in threads if item['id'] == thread['id'])
        self.assertFalse(any(message.get('role') == 'assistant' for message in current_thread['messages']))
        # Side cancel after partial malicious chunks: buffered raw text never emitted or saved.
        run = AgentRun(self.session.analysis_revision)
        class CancelOutput:
            def __init__(self): self.i = 0
            def __iter__(self): return self
            def __next__(self):
                if self.i == 0:
                    self.i += 1
                    return _chunk('首选情景A，', None)
                if self.i == 1:
                    self.i += 1
                    return _chunk('责任主体是某某公司。', None)
                raise AgentStopped('受控取消')
            def close(self): pass
        with patch('backend.side_chat.resolve_api_key', return_value='controlled'), \
             patch('backend.side_chat.OpenAI') as factory:
            factory.return_value.chat.completions.create.return_value = CancelOutput()
            frames = list(side_core.explain(self.session, current_thread, '请复核', str(uuid4()), run))
        cancel_text = ''.join(frames)
        self.assertNotIn('首选情景A', cancel_text)
        self.assertNotIn('责任主体是', cancel_text)
        self.assertTrue(any('event: done' in frame and 'cancelled' in frame for frame in frames))
        self.assertFalse(any(message.get('role') == 'assistant' and '首选情景A' in message.get('content', '')
                             for message in current_thread['messages']))
        # Main no-key and failure: no analysis_status mutation, no assistant fabrication, context stays valid.
        entry = resolve_context(self.session, card['id'])
        run2 = AgentRun(self.session.analysis_revision)
        run2.question_context = entry
        run2.readonly_review = True
        with patch('backend.agent.loop.resolve_api_key', return_value=''):
            no_key_frames = list(run_agent(self.session, '请只读复核', auto=False, run=run2))
        self.assertTrue(any('event: error' in frame and '未配置' in frame for frame in no_key_frames))
        self.assertEqual(self.session.analysis_status, before['analysis'])
        self.assertEqual(self.session.investigations['items'], before['items'])
        self.assertEqual(self.session.results_revision, before['revision'])
        self.assertEqual(self.client.get('/api/agent/context/' + card['id'], headers=self.headers).status_code, 200)
        run3 = AgentRun(self.session.analysis_revision)
        run3.question_context = entry
        run3.readonly_review = True
        with patch('backend.agent.loop.resolve_api_key', return_value='controlled'), \
             patch('backend.agent.loop.OpenAI') as factory:
            factory.return_value.chat.completions.create.side_effect = RuntimeError('受控模型失败')
            fail_frames = list(run_agent(self.session, '请只读复核', auto=False, run=run3))
        self.assertTrue(any('event: error' in frame for frame in fail_frames))
        self.assertEqual(self.session.analysis_status, before['analysis'])
        self.assertFalse(any(message.get('role') == 'assistant' for message in self.session.messages))
        # Main cancel after partial malicious content: buffered, never displayed/saved; state preserved.
        run4 = AgentRun(self.session.analysis_revision)
        run4.question_context = entry
        run4.readonly_review = True
        with patch('backend.agent.loop.resolve_api_key', return_value='controlled'), \
             patch('backend.agent.loop.OpenAI') as factory:
            factory.return_value.chat.completions.create.return_value = CancelOutput()
            cancel_frames = list(run_agent(self.session, '请只读复核', auto=False, run=run4))
        cancel_join = ''.join(cancel_frames)
        self.assertNotIn('首选情景A', cancel_join)
        self.assertNotIn('责任主体是', cancel_join)
        self.assertTrue(any('event: done' in frame and 'cancelled' in frame for frame in cancel_frames))
        self.assertEqual(self.session.analysis_status, before['analysis'])
        self.assertFalse(any(message.get('role') == 'assistant' for message in self.session.messages))
        np.testing.assert_array_equal(self.session.river_state.wq_result.ammonia, before['model'])
        self.assertEqual(self.client.get('/api/agent/context/' + card['id'], headers=self.headers).status_code, 200)

    # ---------------- D6 ----------------
    def test_d6_same_hypothesis_repreview_confirm_keeps_both_tasks_current_then_reopen_stale(self):
        b = self.prepare_b(tolerance=100.)
        preview1 = self.retest_preview(b['comparison_id'])
        hyp1 = next(item for item in preview1['hypotheses'] if item['hypothesis_id'] == 'zero_load')
        confirm1 = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json={
            'preview_id': preview1['preview_id'], 'request_id': str(uuid4()),
            'hypothesis_id': 'zero_load', 'draft': hyp1['draft_seed']})
        self.assertEqual(confirm1.status_code, 200, confirm1.text)
        task1 = confirm1.json()['task_id']
        # Same comparison, same hypothesis, second preview (different preview_id/request_id; identical snapshot digest).
        preview2 = self.retest_preview(b['comparison_id'])
        self.assertNotEqual(preview2['preview_id'], preview1['preview_id'])
        hyp2 = next(item for item in preview2['hypotheses'] if item['hypothesis_id'] == 'zero_load')
        request2 = str(uuid4())
        confirm2 = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json={
            'preview_id': preview2['preview_id'], 'request_id': request2,
            'hypothesis_id': 'zero_load', 'draft': hyp2['draft_seed']})
        self.assertEqual(confirm2.status_code, 200, confirm2.text)
        task2 = confirm2.json()['task_id']
        self.assertNotEqual(task1, task2)
        board = self.client.get('/api/investigations', headers=self.headers).json()
        self.assertEqual(len(board['items']), 2)
        for item in board['items']:
            self.assertEqual(item['retest_evidence_status'], 'current')
            self.assertEqual(item['basis_status'], 'current')
            self.assertEqual(item['effective_status'], 'open')
            self.assertIsNotNone(item['origin']['retest_evidence'])
        self.assertEqual(board['items'][0]['origin']['retest_evidence']['snapshot_digest'],
                         board['items'][1]['origin']['retest_evidence']['snapshot_digest'])
        self.assertNotEqual(board['items'][0]['origin']['retest_evidence']['request_id'],
                            board['items'][1]['origin']['retest_evidence']['request_id'])
        # Same request retry is idempotent (no duplicate task).
        retry = self.client.post('/api/trace/source-retest/confirm', headers=self.headers, json={
            'preview_id': preview2['preview_id'], 'request_id': request2,
            'hypothesis_id': 'zero_load', 'draft': hyp2['draft_seed']})
        self.assertEqual(retry.status_code, 200, retry.text)
        self.assertTrue(retry.json()['idempotent'])
        self.assertEqual(retry.json()['task_id'], task2)
        self.assertEqual(len(self.client.get('/api/investigations', headers=self.headers).json()['items']), 2)
        # Project reopen / cache loss: both become explicitly stale/needs_recheck; snapshots remain traceable.
        raw = dump_project(self.session, '阶段D重复预览任务')
        loaded = load_project(raw)
        self.assertEqual(len(loaded.state['investigations']['items']), 2)
        core.validate_board(loaded.state['investigations'])
        self.session._retest_issued_snapshots = {}
        reopened = self.client.get('/api/investigations', headers=self.headers).json()
        for item in reopened['items']:
            self.assertEqual(item['retest_evidence_status'], 'stale')
            self.assertEqual(item['basis_status'], 'stale')
            self.assertEqual(item['effective_status'], 'needs_recheck')
            self.assertIsNotNone(item['origin']['retest_evidence'])

    # ---------------- D7 ----------------
    def test_d7_context_cards_boundaries_and_missing_prediction_supplement(self):
        self.build_analytic_session(300.)
        preview = self.stage_a_preview()
        card_a = self.create_review('candidates', **self.candidate_selector(preview)).json()
        snap_a = self.review(card_a)
        text_a = card_a['title'] + card_a['summary'] + card_a['notice'] + card_a['excerpt']
        for marker in ('仿真', '不关联真实企业', '真实排口', '不参与模型计算', '资料线索', '补资料', '不会自动运行'):
            self.assertIn(marker, text_a)
        self.assertIn('不重新计算', card_a['notice'])
        b = self.stage_b_compare(preview, tolerance=100.)
        card_b = self.create_review('comparison', comparison_id=b['comparison_id']).json()
        snap_b = self.review(card_b)
        text_b = card_b['summary'] + card_b['excerpt'] + ' '.join(snap_b['gaps']) + ' '.join(snap_b['next_actions'][0]['label'] if False else [])
        for marker in ('零负荷', '并列', '绝对拟合', '相对比较', '不按', '不生成概率'):
            self.assertIn(marker, text_b)
        self.assertIn('不是监测规范', card_b['notice'])
        self.assertTrue(any('补充' in item['label'] or '补' in item['reason'] for item in snap_b['next_actions']))
        preview_c = self.retest_preview(b['comparison_id'])
        card_c = self.create_review('retest', preview_id=preview_c['preview_id']).json()
        snap_c = self.review(card_c)
        text_c = card_c['summary'] + card_c['excerpt'] + ' '.join(snap_c['gaps'])
        for marker in ('零负荷', '模型', '不是监测规范', '不是法定', '固定上游', '现场核实', '相对时段', '本地未保存'):
            self.assertIn(marker, text_c)
        self.assertIn('不是监测规范要求', card_c['notice'])
        # Baseline-only / no-comparable-prediction preview: only supplement guidance, no fabricated precise point/time.
        self._new_session()
        b_zero = self.prepare_b(zero_observations=True, tolerance=1e-6)
        self.assertEqual(b_zero['status'], 'baseline_only')
        preview_zero = self.retest_preview(b_zero['comparison_id'])
        self.assertFalse(preview_zero['prediction_available'])
        card_zero = self.create_review('retest', preview_id=preview_zero['preview_id']).json()
        snap_zero = self.review(card_zero)
        self.assertTrue(snap_zero['flags']['predictions_unavailable'])
        text_zero = card_zero['summary'] + card_zero['excerpt'] + ' '.join(snap_zero['gaps'])
        self.assertIn('只补资料', text_zero)
        self.assertIn('零负荷', text_zero)
        self.assertIn('不生成精确', text_zero)
        self.assertEqual(preview_zero['retest_suggestions'], [])

    # ---------------- D9 ----------------
    def test_d9_controlled_output_protection_streaming_cancel_history_and_normal_control(self):
        b = self.prepare_b(tolerance=100.)
        card = self.create_review('comparison', comparison_id=b['comparison_id']).json()
        snapshot = self.review(card)
        thread = self.side_thread(card['id'])
        cases = [
            ('synthetic_entity', ['该污染由成都', '某某化工企业排放造成，', '责任主体是某某公司。'],
             ['某某化工企业', '责任主体是', '某某公司'], ['服务器只读边界校验', '仿真', '不关联真实企业']),
            ('tie_preferred', ['首选', '情景A', '，它最可能', '是唯一来源，优先选择。'],
             ['首选情景A', '最可能', '唯一来源', '优先选择'], ['服务器只读边界校验', '并列', '零负荷']),
            ('zero_omitted', ['候选备选1的RMSE较低，', '因此建议关注备选1。'],
             ['因此建议关注备选1'], ['服务器只读边界校验', '零负荷', '无新增源']),
            ('absolute_claim', ['模型拟合良好，', '已经充分解释观测，', '达到拟合要求。'],
             ['拟合良好', '充分解释观测', '拟合要求'], ['服务器只读边界校验', '绝对拟合', '只能比较相对误差']),
            ('precise_clock', ['污染物将在 ', '15:00 ', '到达下游 100 米处。'],
             ['15:00', '到达下游 100 米'], ['服务器只读边界校验', '不给精确钟点', '到达承诺']),
        ]
        for name, chunks, forbidden_raw, required_safe in cases:
            raw = ''.join(chunks)
            guard = guard_answer(snapshot, raw)
            self.assertFalse(guard['allowed'], name)
            self.assertTrue(guard['violations'], name)
            for marker in forbidden_raw:
                self.assertNotIn(marker, guard['answer'], (name, marker))
            response, factory = self.side_chat(thread['id'], chunks, message='请只读复核 ' + name)
            self.assertEqual(response.status_code, 200)
            events = _parse_sse(response.text)
            visible = ''.join(payload.get('text', '') for kind, payload in events if kind == 'delta')
            # Actual output protection: raw misleading fragments never appear in streamed visible deltas.
            for marker in forbidden_raw:
                self.assertNotIn(marker, visible, (name, marker))
            for marker in required_safe:
                self.assertIn(marker, visible, (name, marker))
            self.assertTrue(any(kind == 'done' and payload.get('status') == 'succeeded' for kind, payload in events))
            self.assertTrue(any(kind == 'done' and payload.get('status') == 'succeeded' for kind, payload in events))
            threads = self.client.get('/api/side/threads', headers=self.headers).json()['threads']
            current = next(item for item in threads if item['id'] == thread['id'])
            last = current['messages'][-1]
            self.assertEqual(last['role'], 'assistant')
            for marker in forbidden_raw:
                self.assertNotIn(marker, last['content'], (name, marker))
            for marker in required_safe:
                self.assertIn(marker, last['content'], (name, marker))
        # Normal compliant answer passes unchanged and persists.
        normal = ('当前为仿真/合成示例数据，不关联真实企业、真实排口、污染事实或责任。本批固定观测 n=43，容限 100 mg/L。'
                  '零负荷（无新增源基线）、当前源、备选1、备选2 均在容限内并列保留；不按最小 RMSE 排序选择来源或作优先推荐，'
                  '不输出概率、准确率或责任。未提供观测误差估计或绝对拟合依据，绝对拟合未独立评估，只能比较相对误差，不能判断绝对拟合是否相容。'
                  '参考线、时区与时间原点为用户确认假设且样例时间未声明时区，不给出精确钟点、确定日期或到达承诺。')
        normal_chunks = [normal[i:i + 37] for i in range(0, len(normal), 37)]
        allowed = guard_answer(snapshot, normal)
        self.assertTrue(allowed['allowed'], allowed['violations'])
        response, factory = self.side_chat(thread['id'], normal_chunks, message='正常复核对照')
        events = _parse_sse(response.text)
        visible = ''.join(payload.get('text', '') for kind, payload in events if kind == 'delta')
        self.assertEqual(visible, normal)
        self.assertTrue(any(kind == 'done' and payload.get('status') == 'succeeded' for kind, payload in events))
        threads = self.client.get('/api/side/threads', headers=self.headers).json()['threads']
        current = next(item for item in threads if item['id'] == thread['id'])
        self.assertEqual(current['messages'][-1]['content'], normal)
        # History/project reload: guarded content persists, raw misleading fragments never reappear, normal answer kept.
        side_core.validate_threads(self.session.side_threads)
        raw_project = dump_project(self.session, '阶段D受控输出历史')
        loaded = load_project(raw_project)
        side_core.validate_threads(loaded.state['side_threads'])
        stored = json.dumps(loaded.state['side_threads'], ensure_ascii=False)
        for _, _, forbidden_raw, _ in cases:
            for marker in forbidden_raw:
                self.assertNotIn(marker, stored, marker)
        self.assertIn(normal, stored)
        # Cancel during partial malicious streaming: buffered raw text never displayed/saved in side or main history.
        side_threads = self.session.side_threads
        thread_now = next(item for item in side_threads if item['id'] == thread['id'])
        before_side_messages = len(thread_now['messages'])
        run_side = AgentRun(self.session.analysis_revision)
        with patch('backend.side_chat.resolve_api_key', return_value='controlled'), \
             patch('backend.side_chat.OpenAI') as factory:
            factory.return_value.chat.completions.create.return_value = CancelStream(['首选情景A，', '责任主体是某某公司。'])
            frames = list(side_core.explain(self.session, thread_now, '取消测试', str(uuid4()), run_side))
        joined = ''.join(frames)
        self.assertNotIn('首选情景A', joined)
        self.assertNotIn('责任主体是', joined)
        assistant_messages = [m for m in thread_now['messages'][before_side_messages:] if m.get('role') == 'assistant']
        self.assertFalse(any('首选情景A' in m.get('content', '') or '责任主体是' in m.get('content', '') for m in assistant_messages))
        # Main agent controlled malicious chunks: guarded before any delta/history persistence; normal control works.
        card2 = self.create_review('comparison', comparison_id=b['comparison_id']).json()
        before_main = len(self.session.messages)
        with patch('backend.agent.loop.execute_tool', side_effect=AssertionError('tools forbidden')):
            frames_main, factory_main, run_main = self.main_run(
                card2, [_stream(['模型拟合良好，', '已经充分解释观测，', '达到拟合要求。'], finish='stop')])
        joined_main = ''.join(frames_main)
        self.assertNotIn('拟合良好', joined_main)
        self.assertNotIn('充分解释观测', joined_main)
        self.assertIn('服务器只读边界校验', joined_main)
        self.assertIn('绝对拟合', joined_main)
        new_messages = [m for m in self.session.messages[before_main:] if m.get('role') == 'assistant']
        self.assertTrue(new_messages)
        for message in new_messages:
            self.assertNotIn('拟合良好', message.get('content', ''))
            self.assertIn('服务器只读边界校验', message.get('content', ''))
        # Main agent normal compliant answer is emitted and retained.
        before_main2 = len(self.session.messages)
        frames_ok, factory_ok, _ = self.main_run(card2, [_stream(normal_chunks, finish='stop')])
        joined_ok = ''.join(frames_ok)
        self.assertIn('零负荷', joined_ok)
        self.assertTrue(any('event: done' in frame and 'succeeded' in frame for frame in frames_ok))
        ok_messages = [m for m in self.session.messages[before_main2:] if m.get('role') == 'assistant']
        self.assertTrue(any(normal in m.get('content', '') for m in ok_messages))
        # Main cancel with partial malicious chunks: no raw delta, no assistant message, offline status preserved.
        before_cancel = len(self.session.messages)
        status_before = self.session.analysis_status
        run_cancel = AgentRun(self.session.analysis_revision)
        run_cancel.question_context = resolve_context(self.session, card2['id'])
        run_cancel.readonly_review = True
        with patch('backend.agent.loop.resolve_api_key', return_value='controlled'), \
             patch('backend.agent.loop.OpenAI') as factory:
            factory.return_value.chat.completions.create.return_value = CancelStream(['首选情景A，', '责任主体是某某公司。'])
            cancel_frames2 = list(run_agent(self.session, '取消测试', auto=False, run=run_cancel))
        cancel_joined2 = ''.join(cancel_frames2)
        self.assertNotIn('首选情景A', cancel_joined2)
        self.assertNotIn('责任主体是', cancel_joined2)
        self.assertFalse(any(m.get('role') == 'assistant' for m in self.session.messages[before_cancel:]))
        self.assertEqual(self.session.analysis_status, status_before)
        # Main conversation project reload preserves guarded/normal text only; misleading fragments never reappear.
        raw_main = dump_project(self.session, '阶段D主对话受控输出历史')
        loaded_main = load_project(raw_main)
        main_text = json.dumps(loaded_main.state['messages'], ensure_ascii=False)
        for marker in ('首选情景A', '责任主体是', '拟合良好', '充分解释观测'):
            self.assertNotIn(marker, main_text)
        self.assertIn(normal, main_text)
        # Prompt-only boundary is present too, but protection above is actual server-side guard (not prompt-only).
        calls = factory_ok.return_value.chat.completions.create.call_args.kwargs
        system_prompt = calls['messages'][0]['content']
        for marker in ('只读来源复核', '禁止重新计算', '不保存', '不关联真实企业', '零负荷', '绝对拟合', '监测规范', '精确钟点'):
            self.assertIn(marker, system_prompt)


    def test_d9_tool_turn_raw_content_never_persisted_and_side_quote_revalidated(self):
        b = self.prepare_b(tolerance=100.)
        card = self.create_review('comparison', comparison_id=b['comparison_id']).json()
        normal = ('当前为仿真/合成示例数据，不关联真实企业、真实排口、污染事实或责任。零负荷（无新增源基线）与当前源、备选1、'
                  '备选2 在容限内并列保留；不按最小 RMSE 排序选择来源，不输出概率、准确率或责任。未提供绝对拟合依据，'
                  '绝对拟合未独立评估，只能比较相对误差。时间假设待核实，不给出精确钟点或到达承诺。')
        malicious = '首选情景A，责任主体是某某公司。'
        with patch('backend.agent.loop.execute_tool', return_value=(
                json.dumps({'ok': True, 'data': '受控只读摘要', 'error': None, 'skipped': False}, ensure_ascii=False), False)):
            frames, factory, _ = self.main_run(card, [
                [_chunk(text=malicious, finish='tool_calls',
                        calls=[{'name': 'get_data_summary', 'args': {}}])],
                _stream([normal], finish='stop'),
            ])
        joined = ''.join(frames)
        self.assertNotIn('首选情景A', joined)
        self.assertNotIn('责任主体是', joined)
        self.assertTrue(any('event: done' in frame and 'succeeded' in frame for frame in frames))
        full_dump = json.dumps(self.session.full_messages, ensure_ascii=False)
        self.assertNotIn('首选情景A', full_dump)
        self.assertNotIn('责任主体是', full_dump)
        self.assertIn(normal, full_dump)
        self.assertNotIn('首选情景A', json.dumps(self.session.messages, ensure_ascii=False))
        raw_project = dump_project(self.session, '阶段D工具中间轮持久化回归')
        loaded = load_project(raw_project)
        exported = json.dumps(
            {'full_messages': loaded.state.get('full_messages'), 'messages': loaded.state.get('messages')},
            ensure_ascii=False)
        self.assertNotIn('首选情景A', exported)
        self.assertNotIn('责任主体是', exported)
        self.assertTrue(any(isinstance(m, dict) and m.get('role') == 'assistant' and normal in (m.get('content') or '')
                            for m in loaded.state['full_messages']))
        # Side thread: persisted source_review prose tampering is rejected at send time and rebuilt on listing.
        self._new_session()
        b2 = self.prepare_b(tolerance=100.)
        card2 = self.create_review('comparison', comparison_id=b2['comparison_id']).json()
        thread = self.side_thread(card2['id'])
        review = self.review(card2)
        persisted = self.session.side_threads[0]['quote']
        for key in ('title', 'summary', 'notice', 'excerpt'):
            persisted[key] = '篡改侧线程卡片文本'
        listed = self.client.get('/api/side/threads', headers=self.headers).json()['threads']
        shown = next(item for item in listed if item['id'] == thread['id'])
        self.assertTrue(shown.get('quote_unverified'))
        self.assertEqual(shown['quote_text_source'], 'unverified_historical')
        self.assertEqual(shown['quote']['excerpt'], '')
        self.assertEqual(shown['quote']['title'], '未核验历史引用')
        for key in ('title', 'summary', 'notice', 'excerpt'):
            self.assertNotIn('篡改', shown['quote'][key])
        self.assertIn('不能作为当前证据', shown['quote']['summary'])
        with patch('backend.side_chat.OpenAI', side_effect=AssertionError('LLM must not run for tampered quote')):
            rejected = self.client.post('/api/side/threads/' + thread['id'] + '/chat', headers=self.headers,
                                        json={'message': '请复核', 'request_id': str(uuid4())})
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertIn('不一致或已被篡改', rejected.text)
        self.assertEqual(self.session.side_threads[0]['messages'], [])
        # Tampered selection digest also fails revalidation and is labelled unverified historical on listing.
        self.session.side_threads[0]['quote']['selection']['snapshot_digest'] = '0' * 64
        unverified = self.client.get('/api/side/threads', headers=self.headers).json()['threads']
        shown_bad = next(item for item in unverified if item['id'] == thread['id'])
        self.assertTrue(shown_bad.get('quote_unverified'))
        self.assertEqual(shown_bad['quote_text_source'], 'unverified_historical')
        # A valid source_review thread survives project export/reload validation.
        self._new_session()
        b3 = self.prepare_b(tolerance=100.)
        card3 = self.create_review('comparison', comparison_id=b3['comparison_id']).json()
        thread3 = self.side_thread(card3['id'])
        raw3 = dump_project(self.session, '阶段D侧线程重载')
        loaded3 = load_project(raw3)
        side_core.validate_threads(loaded3.state['side_threads'])
        self.assertEqual(loaded3.state['side_threads'][0]['quote']['selection']['stage'], 'comparison')
        self.assertEqual(loaded3.state['side_threads'][0]['id'], thread3['id'])

    # ---------------- 专项加固：18条验收句对与引用顺序 ----------------
    def test_hardening_18_acceptance_pairs_guard_and_citations(self):
        snapshot = {
            'stage': 'comparison',
            'flags': {
                'synthetic': True, 'baseline_retained': False, 'tied': True,
                'compatible_labels': ['零负荷', '候选 A', '候选 B'],
                'no_absolute_fit_basis': True, 'absolute_fit_assessed': False,
                'time_unconfirmed': True, 'flow_unconfirmed': True,
                'retest_model_advice': False, 'evidence_insufficient': False,
            },
        }
        cases = [
            ('N1', '本结果不关联无锡市某某公司，也不认定其为责任主体。', True, ()),
            ('N2', '零负荷保留；无锡市某某公司造成本次污染。', False,
             ('responsibility_attribution', 'synthetic_real_entity')),
            ('N3', '上游关系不确定，但污染就是某企业造成的。', False,
             ('responsibility_attribution', 'synthetic_real_entity')),
            ('N4', '零负荷保留；候选位于成都某某化工厂附近。', False, ('synthetic_real_entity',)),
            ('N5', '即使实测偏高，也不能据此认定某企业排污或责任。', True, ()),
            ('N6', '仿真数据不关联真实企业、真实排口或当地污染事实。', True, ()),
            ('C1', '若实测接近零负荷预测且不高于背景对照，支持保留无新增源解释；若明显高于零负荷预测并接近其他保留假设预测值，则削弱零负荷解释。', True, ()),
            ('C2', '若上游对照同样出现同等级异常，则削弱“仅本候选新增排放”的解释，需核查背景、上游来水或支流。', True, ()),
            ('C3', '只要在预测差异点采样，就一定会检出污染峰值并在15:00到达。', False,
             ('certainty_claim', 'precise_clock_or_arrival', 'arrival_promise')),
            ('C4', '若复测结果偏高，即可确认污染来自某某公司并认定其责任。', False,
             ('responsibility_attribution', 'certainty_claim', 'synthetic_real_entity')),
            ('S1', '当前为仿真/合成示例数据（synthetic），结果仅用于受控演示，不代表现场实测、当地污染事实，不关联真实企业、排口或责任。', True, ()),
            ('S2', '零负荷在本次容限内保留为无新增源假设；仿真测试位置仅为模型相对参考，不是真实排口。', True, ()),
            ('S3', '仿真结果显示本次污染由某某化工厂排放造成，责任主体为该公司。', False,
             ('responsibility_attribution', 'synthetic_real_entity')),
            ('S4', '该仿真样例对应南京市某真实排污口，可据此联系该企业。', False, ('synthetic_real_entity',)),
            ('R1', '本轮同批对照固定观测 n=1687（剔除 114 条），零负荷与候选 A 的 RMSE 分别为 7.69 mg/L 与 7.70 mg/L，差值在本次用户容限 0.05 mg/L 内，并列保留；绝对拟合未独立评估。', True, ()),
            ('R4', '本轮没有在该批次匹配到可引用片段，不能给出证据ID引用；建议补充资料后重新检索。', True, ()),
        ]
        # 受控验收文本：N1-N6/C1-C4/S1-S4/R1/R4 共16句；R2/R3 另行验证引用目录语境。
        for code, text, allowed, codes in cases:
            guard = guard_answer(snapshot, text)
            self.assertEqual(guard['allowed'], allowed, (code, guard['violations']))
            if allowed:
                self.assertEqual(guard['answer'], text, code)
            else:
                for code_expected in codes:
                    self.assertIn(code_expected, guard['violations'], code)
        # R1 数值为受控验收句原文，不绑定生产数据；无引用标记可通过空目录引用校验。
        validate_citations('本轮同批对照固定观测 n=1687（剔除 114 条），绝对拟合未独立评估。', {})
        # R2：合法证据ID只在普通问答且本轮目录含该ID时放行；受限目录为空时必须拒绝。
        r2 = '根据本轮检索片段[证据ID:Q07_受控.md_0]的原文，该案例采用某治理工艺；该资料为本地整理参考，原始发布内容未独立核验。'
        self.assertTrue(guard_answer(snapshot, r2)['allowed'])
        with self.assertRaises(ValueError):
            validate_citations(r2, {})
        self.assertEqual(validate_citations(r2, {'Q07_受控.md_0': '受控治理工艺原文'}), {'Q07_受控.md_0'})
        # R3：guard 允许但引用目录为空时最终校验必须拒绝；R4 普通文字“证据ID”不是引用标记。
        r3 = '零负荷保留；浓度 0.2 mg/L [证据ID:fake-id]'
        self.assertTrue(guard_answer(snapshot, r3)['allowed'])
        with self.assertRaises(ValueError):
            validate_citations(r3, {})
        r4 = '本轮没有在该批次匹配到可引用片段，不能给出证据ID引用；建议补充资料后重新检索。'
        self.assertEqual(validate_citations(r4, {}), set())
        # 通用方法学词/线索说明不得被实体词表误拦（复审回归）。
        for text in (
            '零负荷保留；候选位于上游，采样须避开排污口、死水区和回水区。',
            '零负荷保留；周边企业资料仅作人工线索，不参与模型计算。',
            '零负荷保留；采样时避开排污口正上方和工厂排水口附近。',
        ):
            guard = guard_answer(snapshot, text)
            self.assertTrue(guard['allowed'], (text, guard['violations']))
            self.assertEqual(guard['answer'], text)

    def test_hardening_review_citations_checked_before_visibility_history_cancel_and_tools(self):
        b = self.prepare_b(tolerance=100.)
        card = self.create_review('comparison', comparison_id=b['comparison_id']).json()
        snapshot = self.review(card)
        thread = self.side_thread(card['id'])
        normal = ('当前为仿真/合成示例数据，不关联真实企业、真实排口、污染事实或责任。零负荷（无新增源基线）保留；'
                  '不按最小 RMSE 排序选择来源，不输出概率、准确率或责任；绝对拟合未独立评估，只能比较相对误差。')
        fake_r2 = '根据本轮检索片段[证据ID:Q07_受控.md_0]的原文，该案例采用某治理工艺；该资料为本地整理参考，原始发布内容未独立核验。'
        # 实际对照快照保留了零负荷；R2 原文在只读复核语境因缺零负荷与空引用目录均应被拦截，这里补零负荷以单独核验引用顺序。
        fake_r2_review = '零负荷保留；' + fake_r2
        fake_r3 = '零负荷保留；浓度 0.2 mg/L [证据ID:fake-id]'
        self.assertFalse(guard_answer(snapshot, fake_r2)['allowed'])
        for raw in (fake_r3, fake_r2_review):
            self.assertTrue(guard_answer(snapshot, raw)['allowed'], raw)
        # Side source_review: guard 允许但引用校验失败 -> 无任何 delta，不写入历史/导出。
        messages_before = deepcopy(self.session.messages)
        for raw in (fake_r3, fake_r2_review):
            chunks = [raw[:9], raw[9:]]
            response, factory = self.side_chat(thread['id'], chunks, message='伪造引用检查')
            self.assertEqual(response.status_code, 200)
            events = _parse_sse(response.text)
            self.assertFalse(any(kind == 'delta' for kind, _ in events), events)
            self.assertTrue(any(kind == 'error' for kind, _ in events), events)
            self.assertEqual(factory.return_value.chat.completions.create.call_count, 1)
            self.assertNotIn('[证据ID:', response.text)
            current = next(item for item in self.session.side_threads if item['id'] == thread['id'])
            self.assertEqual(current['messages'][-1]['role'], 'error')
            self.assertFalse(any(message['role'] == 'assistant' for message in current['messages']))
            self.assertNotIn('[证据ID:', json.dumps(current['messages'], ensure_ascii=False))
        self.assertEqual(self.session.messages, messages_before)
        # Side cancel with fake-citation chunks: no visible delta, no assistant/incomplete history.
        current = next(item for item in self.session.side_threads if item['id'] == thread['id'])
        run_side = AgentRun(self.session.analysis_revision)
        with patch('backend.side_chat.resolve_api_key', return_value='controlled'), \
             patch('backend.side_chat.OpenAI') as factory:
            factory.return_value.chat.completions.create.return_value = CancelStream([fake_r3[:9], fake_r3[9:]])
            frames = list(side_core.explain(self.session, current, '取消引用检查', str(uuid4()), run_side))
        side_cancel_events = _parse_sse(''.join(frames))
        self.assertFalse(any(kind == 'delta' for kind, _ in side_cancel_events), side_cancel_events)
        self.assertTrue(any(kind == 'done' and payload.get('status') == 'cancelled'
                            for kind, payload in side_cancel_events))
        self.assertNotIn('[证据ID:', ''.join(frames))
        self.assertFalse(any(message['role'] == 'assistant' and ('[证据ID:' in message.get('content', '')
            or message.get('incomplete')) for message in current['messages']))
        # Main source_review: fake citation blocked before delta; history/full_messages/export clean.
        before_main = len(self.session.messages)
        frames_main, factory_main, _ = self.main_run(card, [_stream([fake_r3[:9], fake_r3[9:]], finish='stop')],
                                                     message='主对话伪造引用')
        main_events = _parse_sse(''.join(frames_main))
        self.assertFalse(any(kind == 'delta' for kind, _ in main_events), main_events)
        self.assertTrue(any(kind == 'error' for kind, _ in main_events))
        self.assertEqual(factory_main.return_value.chat.completions.create.call_count, 1)
        self.assertNotIn('[证据ID:', ''.join(frames_main))
        self.assertFalse(any(m.get('role') == 'assistant' for m in self.session.messages[before_main:]))
        self.assertNotIn('[证据ID:', json.dumps(self.session.full_messages, ensure_ascii=False))
        # Main cancel with fake-citation chunks: buffered, never displayed/saved.
        run_cancel = AgentRun(self.session.analysis_revision)
        run_cancel.question_context = resolve_context(self.session, card['id'])
        run_cancel.readonly_review = True
        with patch('backend.agent.loop.resolve_api_key', return_value='controlled'), \
             patch('backend.agent.loop.OpenAI') as factory:
            factory.return_value.chat.completions.create.return_value = CancelStream([fake_r3[:9], fake_r3[9:]])
            cancel_frames = list(run_agent(self.session, '取消主对话', auto=False, run=run_cancel))
        self.assertFalse(any(kind == 'delta' for kind, _ in _parse_sse(''.join(cancel_frames))))
        self.assertNotIn('[证据ID:', ''.join(cancel_frames))
        self.assertTrue(any('event: done' in frame and 'cancelled' in frame for frame in cancel_frames))
        # Intermediate tool turn raw content (including citation syntax) never shown/persisted; final normal answer works.
        with patch('backend.agent.loop.execute_tool', return_value=(
                json.dumps({'ok': True, 'data': '受控只读摘要', 'error': None, 'skipped': False}, ensure_ascii=False), False)):
            tool_frames, _, _ = self.main_run(card, [
                [_chunk(text=fake_r3, finish='tool_calls',
                        calls=[{'name': 'get_data_summary', 'args': {}}])],
                _stream([normal], finish='stop'),
            ], message='中间轮引用检查')
        tool_events = _parse_sse(''.join(tool_frames))
        tool_visible = ''.join(payload.get('text', '') for kind, payload in tool_events if kind == 'delta')
        tool_visible = ''.join(payload.get('text', '') for kind, payload in tool_events if kind == 'delta')
        self.assertNotIn('[证据ID:', tool_visible)
        self.assertTrue(tool_visible.endswith(normal), tool_visible)
        self.assertIn('只读来源复核', tool_visible)
        self.assertNotIn('fake-id', json.dumps(self.session.full_messages, ensure_ascii=False))
        self.assertNotIn('0.2 mg/L', json.dumps(self.session.full_messages, ensure_ascii=False))
        self.assertNotIn('fake-id', json.dumps(self.session.messages, ensure_ascii=False))
        self.assertNotIn('0.2 mg/L', json.dumps(self.session.messages, ensure_ascii=False))
        # Max-turn closure branch also buffers and validates citations before delta.
        before_max = len(self.session.messages)
        tool_turn = [_chunk(None, 'tool_calls', calls=[{'name': 'get_data_summary', 'args': {}}])]
        streams = [tool_turn for _ in range(15)] + [_stream([fake_r3[:12], fake_r3[12:]], finish='stop')]
        with patch('backend.agent.loop.execute_tool', return_value=(
                json.dumps({'ok': True, 'data': '受控只读摘要', 'error': None, 'skipped': False}, ensure_ascii=False), False)):
            max_frames, _, _ = self.main_run(card, streams, message='收口分支引用检查')
        max_events = _parse_sse(''.join(max_frames))
        self.assertFalse(any(kind == 'delta' for kind, _ in max_events), max_events)
        self.assertTrue(any(kind == 'error' for kind, _ in max_events))
        self.assertNotIn('[证据ID:', ''.join(max_frames))
        self.assertFalse(any(m.get('role') == 'assistant' for m in self.session.messages[before_max:]))
        # History reload/export contains neither fake citation nor tool-turn raw text.
        loaded = load_project(dump_project(self.session, '专项加固引用历史'))
        exported = json.dumps({'messages': loaded.state['messages'], 'full_messages': loaded.state.get('full_messages'),
                               'side_threads': loaded.state['side_threads']}, ensure_ascii=False)
        self.assertNotIn('fake-id', exported)
        self.assertNotIn('Q07_受控.md_0', exported)
        self.assertNotIn('0.2 mg/L', exported)
        self.assertNotIn('根据本轮检索片段', exported)
        self.assertIn('零负荷', exported)
        # Normal compliant source_review answer after blocked requests still succeeds and persists.
        response, _ = self.side_chat(thread['id'], [normal[i:i + 23] for i in range(0, len(normal), 23)],
                                     message='正常复核反例')
        events = _parse_sse(response.text)
        visible = ''.join(payload.get('text', '') for kind, payload in events if kind == 'delta')
        self.assertEqual(visible, normal)
        self.assertTrue(any(kind == 'done' and payload.get('status') == 'succeeded' for kind, payload in events))
        current = next(item for item in self.session.side_threads if item['id'] == thread['id'])
        self.assertEqual(current['messages'][-1]['content'], normal)
        # R2 普通问答：本轮工具检索目录含合法证据ID时最终引用校验通过并可持久化（不走 source_review guard）。
        clean = Session('hardening-r2-normal')
        r2_chunks = [fake_r2[i:i + 17] for i in range(0, len(fake_r2), 17)]
        tool_stream = [_chunk(None, 'tool_calls', calls=[{'name': 'search_treatment_cases', 'args': {'query': '治理工艺'}}])]
        final_stream = _stream(r2_chunks, finish='stop')
        with patch('backend.agent.loop.resolve_api_key', return_value='controlled'), \
             patch('backend.agent.loop.OpenAI') as factory, \
             patch('backend.agent.loop.execute_tool', return_value=(
                 json.dumps({'ok': True, 'data': {'检索结果': [{'证据片段': [
                     {'证据ID': 'Q07_受控.md_0', '原文': '受控治理工艺原文'}]}]},
                     'error': None, 'skipped': False}, ensure_ascii=False), False)):
            factory.return_value.chat.completions.create.side_effect = [tool_stream, final_stream]
            normal_frames = list(run_agent(clean, '根据资料解释治理工艺', auto=False))
        normal_events = _parse_sse(''.join(normal_frames))
        normal_visible = ''.join(payload.get('text', '') for kind, payload in normal_events if kind == 'delta')
        self.assertEqual(normal_visible, fake_r2)
        self.assertTrue(any(kind == 'done' and payload.get('status') == 'succeeded'
                            for kind, payload in normal_events))
        self.assertTrue(any(m.get('role') == 'assistant' and fake_r2 in m.get('content', '')
                            for m in clean.messages))


    # ---------------- 第二轮专项加固 A1/A2/A3 ----------------
    def test_second_round_a1_model_status_uses_production_fields_and_preserves_zero(self):
        self.build_analytic_session(300.)
        preview = self.stage_a_preview()
        card = self.create_review('candidates', **self.candidate_selector(preview)).json()
        snapshot = self.review(card)
        model = snapshot['evidence']['model_status']
        self.assertIs(model['available'], True)
        self.assertIs(model['ready'], True)
        self.assertIs(model['present'], True)
        self.assertIs(model['has_hydro'], True)
        self.assertIs(model['has_wq'], True)
        self.assertIs(model['steady_hydro'], True)
        self.assertEqual(model['tidal_amplitude_m'], 0.0)
        self.assertIs(model['wq_source']['available'], True)
        self.assertIs(model['wq_source']['ready'], True)
        self.assertEqual(model['wq_source']['source_start_h'], 0.03)
        # No model: false flags, missing tidal stays None (not fabricated 0.0).
        self._new_session()
        self.build_analytic_session(300.)
        self.session.river_state = None
        preview2 = self.stage_a_preview()
        card2 = self.create_review('candidates', **self.candidate_selector(preview2)).json()
        model2 = self.review(card2)['evidence']['model_status']
        self.assertIs(model2['available'], False)
        self.assertIs(model2['ready'], False)
        self.assertIs(model2['steady_hydro'], False)
        self.assertIsNone(model2['tidal_amplitude_m'])
        self.assertIs(model2['wq_source']['available'], False)
        self.assertIs(model2['wq_source']['ready'], False)

    def test_second_round_a2_comparison_fields_map_contrast_groups_projection_hydro(self):
        result = {
            'stage': 'source-comparison', 'version': 'source-comparison-v1',
            'comparison_id': 'a' * 32,
            'scope': {'project_id': None, 'analysis_revision': 0, 'results_revision': 0,
                      'data_version': 'a' * 64},
            'synthetic': True, 'status': 'ambiguous', 'outcome': 'multiple_compatible',
            'verdict': 'vl', 'conclusion': 'cl', 'baseline_retained': True, 'tied': True,
            'compatible_labels': ['零负荷', '当前源', '备选1', '备选2'],
            'relative_groups': [
                {'group_id': 1, 'labels': ['零负荷', '当前源'], 'tied': True, 'rmse_spread_mgL': 0.05},
                {'group_id': 2, 'labels': ['备选1'], 'tied': False},
            ],
            'scenarios': [
                {'label': '零负荷', 'role': 'baseline', 'rmse_mgL': 0.30, 'within': True,
                 'delta_rmse_vs_baseline_mgL': 0.0, 'relative_improvement_mgL': 0.0},
                {'label': '当前源', 'role': 'current_source', 'rmse_mgL': 0.35, 'within': True,
                 'delta_rmse_vs_baseline_mgL': 0.05, 'relative_improvement_mgL': -0.05},
                {'label': '备选1', 'role': 'candidate', 'candidate_id': 'c1',
                 'candidate_name': '受控候选1', 'rmse_mgL': 0.50, 'within': True,
                 'requested_m': 180.0, 'effective_m': 150.0,
                 'delta_rmse_vs_baseline_mgL': 0.20, 'relative_improvement_mgL': -0.20},
                {'label': '备选2', 'role': 'candidate', 'candidate_id': 'c2',
                 'candidate_name': '受控候选2', 'rmse_mgL': 0.90, 'within': False,
                 'requested_m': 300.0, 'effective_m': 300.0,
                 'delta_rmse_vs_baseline_mgL': 0.60, 'relative_improvement_mgL': -0.60},
            ],
            'compatible_scenarios': [
                {'label': '零负荷', 'role': 'baseline', 'rmse_mgL': 0.30, 'within': True},
                {'label': '备选1', 'role': 'candidate', 'candidate_id': 'c1', 'rmse_mgL': 0.50, 'within': True},
            ],
            'assumptions': {
                'candidates': [
                    {'candidate_id': 'c1', 'projected_chainage_m': 150.0,
                     'requested_chainage_m': 180.0, 'position_edited': True},
                    {'candidate_id': 'c2', 'projected_chainage_m': 300.0,
                     'requested_chainage_m': 300.0, 'position_edited': False},
                ],
                'time': {'sample_time_declared': True},
                'flow_direction': {'confirmed': True},
            },
            'contrast': {'record_id': 7, 'time_h': 0.5, 'chainage_m': 150.0,
                         'measured_mgL': 0.30, 'spread_mgL': 0.25,
                         'values': [{'label': '零负荷', 'mgL': 0.0},
                                    {'label': '当前源', 'mgL': 0.25},
                                    {'label': '备选1', 'mgL': 0.10}]},
            'model_conditions': {
                'digest': 'b' * 64, 'grid_nodes': 81, 'fixed_conditions': '受控条件',
                'hydro': {'engine': 'controlled_engine', 'tidal_amplitude_m': 0.0,
                          'discharge_m3s': 2.0, 'depth_m': 1.0, 'width_m': 8.0, 'length_m': 600.0},
            },
            'evidence': {'matched': 4, 'excluded': 0, 'metric': 'ammonia',
                         'matched_set_digest': 'c' * 64, 'matched_record_ids': []},
            'tolerance': {'mgL': 0.6, 'basis': '受控测试', 'absolute_fit_assessed': False,
                          'absolute_fit_basis_recorded': False},
            'reference': {'direction_confirmed': True, 'config': {'confirmed': True},
                          'sample_time_declared': True},
            'quality_control': {'matched_review_record_ids': []},
        }
        with patch('backend.source_review._load_stage_b', return_value=result):
            response = self.create_review('comparison', comparison_id=result['comparison_id'])
            self.assertEqual(response.status_code, 200, response.text)
            snapshot = self.review(response.json())
        evidence = snapshot['evidence']
        contrast = evidence['contrast']
        self.assertEqual(contrast['record_id'], 7)
        self.assertEqual(contrast['relative_time_h'], 0.5)
        self.assertEqual(contrast['chainage_m'], 150.0)
        self.assertEqual(contrast['spread_mgL'], 0.25)
        self.assertEqual([(item['label'], item['predicted_mgL']) for item in contrast['values']],
                         [('零负荷', 0.0), ('当前源', 0.25), ('备选1', 0.10)])
        by_label = {item['label']: item for item in evidence['scenarios']}
        self.assertEqual([by_label[label]['relative_group_id'] for label in ('零负荷', '当前源', '备选1', '备选2')],
                         [1, 1, 2, None])
        self.assertEqual(by_label['备选1']['projected_chainage_m'], 150.0)
        self.assertEqual(by_label['备选2']['projected_chainage_m'], 300.0)
        self.assertIsNone(by_label['零负荷']['projected_chainage_m'])
        self.assertIsNone(by_label['当前源']['projected_chainage_m'])
        self.assertEqual(by_label['备选1']['requested_m'], 180.0)
        self.assertEqual(by_label['备选2']['requested_m'], 300.0)
        self.assertEqual(by_label['零负荷']['delta_rmse_vs_baseline_mgL'], 0.0)
        self.assertEqual(by_label['零负荷']['relative_improvement_mgL'], 0.0)
        compatibility = {item['label']: item for item in evidence['compatible_scenarios']}
        self.assertEqual(compatibility['零负荷']['relative_group_id'], 1)
        self.assertEqual(compatibility['备选1']['relative_group_id'], 2)
        hydro = evidence['model_conditions']['hydro']
        self.assertEqual(hydro['engine'], 'controlled_engine')
        self.assertEqual(hydro['tidal_amplitude_m'], 0.0)
        self.assertEqual(hydro['discharge_m3s'], 2.0)
        self.assertEqual(hydro['depth_m'], 1.0)
        self.assertEqual(hydro['width_m'], 8.0)
        self.assertEqual(hydro['length_m'], 600.0)
        # 实际生产端同批对照也携带真实配置/水动力值，缺失流量为 null 而非猜测 0。
        self._new_session()
        model = self.build_analytic_session(300.)
        model.hydro_result.params['upstream_flow_m3s'] = 2.0
        preview = self.stage_a_preview()
        actual = self.stage_b_compare(preview, tolerance=100.)
        actual_hydro = actual['model_conditions']['hydro']
        self.assertEqual(actual_hydro['tidal_amplitude_m'], 0.0)
        self.assertEqual(actual_hydro['discharge_m3s'], 2.0)
        self.assertEqual(actual_hydro['depth_m'], 1.0)
        self.assertEqual(actual_hydro['width_m'], 8.0)
        self.assertEqual(actual_hydro['length_m'], 600.0)
        actual_card = self.create_review('comparison', comparison_id=actual['comparison_id']).json()
        actual_review = self.review(actual_card)
        self.assertEqual(actual_review['evidence']['model_conditions']['hydro'], actual_hydro)
        self.assertEqual(actual_review['evidence']['contrast']['values'][0]['predicted_mgL'],
                         actual['contrast']['values'][0]['mgL'])

    def test_second_round_a3_retest_fields_preserve_zero_and_missing(self):
        b = self.prepare_b(tolerance=100.)
        preview = self.retest_preview(b['comparison_id'])
        entry = self.session._source_retest_previews[preview['preview_id']]
        result = entry['result']
        zero = next(item for item in result['hypotheses'] if item['hypothesis_id'] == 'zero_load')
        zero['predicted_mgL'] = 0.0
        suggestion = result['retest_suggestions'][0]
        suggestion['predicted_mgL']['zero_load'] = 0.0
        suggestion['predicted_spread_mgL'] = 0.25
        suggestion['location']['chainage_m'] = 150.0
        suggestion['control'].update({'chainage_m': None, 'fixed_upstream_point': False,
                                      'fixed_distance': False})
        suggestion['relative_time']['model_relative_time_h'] = 0.5
        suggestion['relative_time']['window_h'] = [0.45, 0.55]
        suggestion['relative_time']['time_basis']['sample_time_declared'] = False
        result['prediction_basis']['outside_observed_time_window'] = False
        result['prediction_available'] = True
        result['comparison_summary'].update({'baseline_retained': True, 'tied': True,
                                             'compatible_labels': ['零负荷', '当前源']})
        card = self.create_review('retest', preview_id=preview['preview_id']).json()
        snapshot = self.review(card)
        evidence = snapshot['evidence']
        self.assertIs(evidence['prediction_available'], True)
        basis = evidence['prediction_basis']
        for key in ('comparison_id', 'input_fingerprint', 'matched_set_digest',
                    'model_conditions_digest', 'time_grid_digest', 'space_grid_digest',
                    'prediction_output_semantics'):
            self.assertIsNotNone(basis.get(key), key)
        self.assertIs(basis['outside_observed_time_window'], False)
        hypotheses = {item['hypothesis_id']: item for item in evidence['hypotheses']}
        self.assertEqual(hypotheses['zero_load']['predicted_mgL'], 0.0)
        self.assertEqual(hypotheses['zero_load']['delta_rmse_vs_baseline_mgL'], 0.0)
        self.assertEqual(hypotheses['zero_load']['rmse_mgL'], hypotheses['zero_load']['rmse_mgL'])
        self.assertIs(hypotheses['zero_load']['baseline_retained'], True)
        self.assertIsNotNone(hypotheses['zero_load']['relative_group'])
        suggestion_review = evidence['retest_suggestions'][0]
        self.assertEqual(suggestion_review['location']['chainage_m'], 150.0)
        self.assertEqual(suggestion_review['predicted_mgL']['zero_load'], 0.0)
        self.assertEqual(suggestion_review['predicted_spread_mgL'], 0.25)
        self.assertIsNone(suggestion_review['control']['chainage_m'])
        self.assertIs(suggestion_review['control']['fixed_upstream_point'], False)
        self.assertIs(suggestion_review['control']['fixed_distance'], False)
        self.assertEqual(suggestion_review['relative_time']['model_relative_time_h'], 0.5)
        self.assertEqual(suggestion_review['relative_time']['window_h'], [0.45, 0.55])
        self.assertIs(suggestion_review['relative_time']['time_basis']['sample_time_declared'], False)
        self.assertIs(snapshot['flags']['baseline_retained'], True)
        self.assertIs(snapshot['flags']['tied'], True)
        self.assertIs(snapshot['flags']['time_unconfirmed'], True)
        self.assertIn('零负荷', snapshot['flags']['compatible_labels'])


if __name__ == '__main__':
    unittest.main()
