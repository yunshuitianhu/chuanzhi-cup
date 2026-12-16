"""专项加固批次2：长引用真实可达路径、统一上限、旧格式兼容与不静默截断。"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import side_chat as side_core
from backend.main import app
from backend.project_codec import dump_project, load_project
from backend.question_context import register_retrieval, scope
from backend.session import STORE
from backend.source_review import _review_excerpt
from backend.text_sources import MAX_QUOTE, MAX_RAG_QUOTE, MAX_SOURCE_REVIEW_QUOTE


class QuoteLimitHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='quote-limits-')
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

    def _new_session(self):
        response = self.client.get('/api/session')
        sid = response.headers['X-Session-Id']
        self.addCleanup(STORE.drop, sid)
        return sid, {'X-Session-Id': sid}, STORE.get(sid)

    def _quote(self, scope_value, kind, selection, excerpt=None):
        quote = {'id': 'a' * 32, 'kind': kind, 'title': '标题', 'summary': '摘要',
                 'notice': '说明', 'source_url': '/chat', 'scope': scope_value, 'selection': selection}
        if excerpt is not None:
            quote['excerpt'] = excerpt
        return quote

    def _thread(self, quote):
        return {'id': 'b' * 32, 'quote': quote, 'messages': [], 'requests': [], 'updated_at': '2026-12-16'}

    def test_validate_threads_limits_boundaries_by_quote_kind(self):
        scope_value = {'project_id': None, 'analysis_revision': 0, 'results_revision': 0,
                       'data_version': 'd' * 64}
        source = {'kind': 'help', 'help_id': 'rag_help'}
        text_quote = lambda n: self._thread(self._quote(
            scope_value, 'text_quote', {'text': 'x' * n, 'source': source}, 'x' * n))
        for n in (2999, MAX_QUOTE):
            side_core.validate_threads([text_quote(n)])
        with self.assertRaises(ValueError):
            side_core.validate_threads([text_quote(MAX_QUOTE + 1)])
        review_selection = {'stage': 'candidates', 'sample_id': 0,
                            'candidate_input_digest': 'c' * 64, 'snapshot_digest': 'e' * 64}
        review_quote = lambda n: self._thread(self._quote(scope_value, 'source_review', review_selection, 'x' * n))
        for n in (2999, 3000, 3001, MAX_SOURCE_REVIEW_QUOTE):
            side_core.validate_threads([review_quote(n)])
        with self.assertRaises(ValueError):
            side_core.validate_threads([review_quote(MAX_SOURCE_REVIEW_QUOTE + 1)])
        for kind, selection in (
            ('video_frame', {'frame_id': 0, 'video_revision': 'f' * 64}),
            ('image_asset', {'asset_id': '1' * 32, 'asset_revision': '2' * 64}),
        ):
            side_core.validate_threads([self._thread(self._quote(scope_value, kind, selection))])
            side_core.validate_threads([self._thread(self._quote(scope_value, kind, selection, 'x' * MAX_QUOTE))])
            with self.assertRaises(ValueError):
                side_core.validate_threads([self._thread(self._quote(scope_value, kind, selection, 'x' * (MAX_QUOTE + 1)))])
        # rag_excerpt 只作为主对话问题上下文，不属于侧边线程类型。
        with self.assertRaises(ValueError):
            side_core.validate_threads([self._thread(self._quote(scope_value, 'rag_excerpt', {'retrieval_id': 'a' * 32, 'evidence_id': 'e'}, 'x'))])

    def _long_comparison_result(self):
        current = scope(self.session)
        labels = [f'候选{i:02d}_' + '长' * 190 for i in range(10)]
        return {
            'stage': 'source-comparison', 'version': 'source-comparison-v1',
            'comparison_id': 'a' * 32,
            'scope': {
                'project_id': self.session.project_id or None,
                'analysis_revision': self.session.analysis_revision,
                'results_revision': self.session.results_revision,
                'data_version': current['data_version'],
                'input_fingerprint': '1' * 64, 'alignment_fingerprint': '2' * 64,
                'warning': {'sample_id': 0, 'label': '受控预警', 'time': '2025-01-01 00:03', 'grade': '预警'},
                'model_conditions_digest': '3' * 64, 'confirmed': True,
            },
            'warning': {'sample_id': 0, 'label': '受控预警', 'time': '2025-01-01 00:03', 'grade': '预警'},
            'synthetic': True, 'status': 'ambiguous', 'outcome': 'multiple_compatible',
            'verdict': '受控对照结论' + 'v' * 480,
            'compatible_labels': labels, 'baseline_retained': True, 'tied': True,
            'evidence': {'matched': 43, 'excluded': 12, 'metric': 'ammonia',
                         'matched_set_digest': '4' * 64, 'matched_record_ids': ['r1'],
                         'excluded_reasons': [], 'time_coverage': {}, 'space_coverage': {},
                         'metric_coverage': {}, 'comparison_metrics': {}},
            'tolerance': {'mgL': 100.0, 'basis': '受控容限依据' * 100,
                          'absolute_fit_assessed': False, 'absolute_fit_basis_recorded': False},
            'assumptions': {'tolerance_basis': '受控容限依据' * 100,
                            'time': {'sample_time_declared': True},
                            'flow_direction': {'confirmed': True}},
            'reference': {'direction_confirmed': True, 'config': {'confirmed': True},
                          'sample_time_declared': True, 'alignment_source': '受控'},
            'model_conditions': {'digest': '3' * 64, 'hydro': {}, 'fixed_conditions': '受控条件'},
            'scenarios': [], 'quality_control': {'matched_review_record_ids': []},
            'notices': [], 'side_effects': {},
        }

    def _create_review_card(self, result):
        body = {'kind': 'source_review', 'project_id': self.session.project_id or None,
                'analysis_revision': self.session.analysis_revision,
                'results_revision': self.session.results_revision,
                'stage': 'comparison', 'comparison_id': result['comparison_id']}
        with patch('backend.source_review._load_stage_b', return_value=result):
            response = self.client.post('/api/agent/context', headers=self.headers, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_source_review_long_excerpt_side_thread_save_export_import_roundtrip(self):
        result = self._long_comparison_result()
        card = self._create_review_card(result)
        self.assertGreater(len(card['excerpt']), MAX_QUOTE)
        self.assertLessEqual(len(card['excerpt']), MAX_SOURCE_REVIEW_QUOTE)
        self.assertFalse(card.get('excerpt_truncated'))
        with patch('backend.source_review._load_stage_b', return_value=result):
            created = self.client.post('/api/side/threads', headers=self.headers, json={'context_id': card['id']})
            self.assertEqual(created.status_code, 200, created.text)
            thread = created.json()
            self.assertGreater(len(thread['quote']['excerpt']), MAX_QUOTE)
            self.assertFalse(thread['quote'].get('excerpt_truncated'))
            side_core.validate_threads(self.session.side_threads)
            selected = side_core.check_quote(self.session, self.session.side_threads[0]['quote'])
            self.assertEqual(selected['excerpt'], thread['quote']['excerpt'])
            # 完整证据快照仍保留较长容限依据（excerpt 中按显示上限裁剪），未因卡片摘要丢失证据。
            review = selected['payload']['source_review']
            self.assertEqual(len(review['evidence']['tolerance']['basis']), 500)
            listing = self.client.get('/api/side/threads', headers=self.headers).json()['threads']
            self.assertEqual(listing[0]['quote_text_source'], 'server_revalidated')
            self.assertEqual(listing[0]['quote']['excerpt'], thread['quote']['excerpt'])
        # 项目保存、导出、导入均通过同一 validate_threads 上限。
        saved = self.client.post('/api/projects', headers=self.headers,
                                 json={'name': '长引用项目', 'from_current': True})
        self.assertEqual(saved.status_code, 200, saved.text)
        project_id = saved.json()['current']['id']
        exported = self.client.post(f'/api/projects/{project_id}/export', headers=self.headers, json={})
        self.assertEqual(exported.status_code, 200, exported.text)
        loaded = load_project(exported.content)
        self.assertEqual(len(loaded.state['side_threads'][0]['quote']['excerpt']), len(thread['quote']['excerpt']))
        sid2, headers2, session2 = self._new_session()
        imported = self.client.post('/api/projects/import', headers=headers2,
                                    files={'file': ('long-quote.wqproj', exported.content)})
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertEqual(len(session2.side_threads), 1)
        self.assertEqual(len(session2.side_threads[0]['quote']['excerpt']), len(thread['quote']['excerpt']))

    def test_side_create_rejects_over_limit_and_truncation_marker_is_explicit(self):
        result = self._long_comparison_result()
        card = self._create_review_card(result)
        cache = getattr(self.session, '_question_contexts')
        cache[card['id']]['public']['excerpt'] = 'x' * (MAX_SOURCE_REVIEW_QUOTE + 1)
        with patch('backend.source_review._load_stage_b', return_value=result):
            rejected = self.client.post('/api/side/threads', headers=self.headers, json={'context_id': card['id']})
        self.assertEqual(rejected.status_code, 422, rejected.text)
        self.assertIn('长度无效', rejected.text)
        self.assertEqual(self.session.side_threads, [])
        boundary, truncated = _review_excerpt(['a' * MAX_SOURCE_REVIEW_QUOTE])
        self.assertFalse(truncated)
        self.assertEqual(len(boundary), MAX_SOURCE_REVIEW_QUOTE)
        text, truncated = _review_excerpt(['a' * 6000, 'b' * 6000])
        self.assertTrue(truncated)
        self.assertLessEqual(len(text), MAX_SOURCE_REVIEW_QUOTE)
        self.assertIn('截断', text)
        self.assertIn('完整有界证据', text)

    def test_excerpt_truncated_true_propagates_to_card_quote_and_project(self):
        result = self._long_comparison_result()
        marker_text = ('阶段B同批对照复核摘要（服务端只读快照）\n摘要示例\n'
                       '…（卡片摘要在上限内截断；完整有界证据仍保存在只读复核快照的 evidence、gaps、next_actions、safe_summary 字段）')

        def fake_review_excerpt(lines):
            return marker_text, True

        with patch('backend.source_review._review_excerpt', side_effect=fake_review_excerpt), \
             patch('backend.source_review._load_stage_b', return_value=result):
            body = {'kind': 'source_review', 'project_id': None, 'analysis_revision': 0,
                    'results_revision': 0, 'stage': 'comparison', 'comparison_id': result['comparison_id']}
            card_response = self.client.post('/api/agent/context', headers=self.headers, json=body)
            self.assertEqual(card_response.status_code, 200, card_response.text)
            card = card_response.json()
            self.assertEqual(card['excerpt'], marker_text)
            self.assertIs(card.get('excerpt_truncated'), True)
            thread_response = self.client.post('/api/side/threads', headers=self.headers,
                                               json={'context_id': card['id']})
            self.assertEqual(thread_response.status_code, 200, thread_response.text)
            thread = thread_response.json()
            self.assertIs(thread['quote'].get('excerpt_truncated'), True)
            self.assertEqual(thread['quote']['excerpt'], marker_text)
            selected = side_core.check_quote(self.session, self.session.side_threads[0]['quote'])
            self.assertEqual(selected['excerpt'], marker_text)
            listed = self.client.get('/api/side/threads', headers=self.headers).json()['threads']
            self.assertIs(listed[0]['quote'].get('excerpt_truncated'), True)
        loaded = load_project(dump_project(self.session, '截断标记传播'))
        self.assertIs(loaded.state['side_threads'][0]['quote'].get('excerpt_truncated'), True)
        saved = self.client.post('/api/projects', headers=self.headers,
                                 json={'name': '截断标记项目', 'from_current': True})
        self.assertEqual(saved.status_code, 200, saved.text)
        pid = saved.json()['current']['id']
        exported = self.client.post(f'/api/projects/{pid}/export', headers=self.headers, json={})
        self.assertEqual(exported.status_code, 200, exported.text)
        self.assertIs(load_project(exported.content).state['side_threads'][0]['quote'].get('excerpt_truncated'), True)
        _, headers2, session2 = self._new_session()
        imported = self.client.post('/api/projects/import', headers=headers2,
                                    files={'file': ('truncated-marker.wqproj', exported.content)})
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertIs(session2.side_threads[0]['quote'].get('excerpt_truncated'), True)

    def test_text_quote_3000_and_rag_4000_paths(self):
        base = {'project_id': None, 'analysis_revision': 0, 'results_revision': 0}
        response = self.client.post('/api/agent/context', headers=self.headers, json={
            **base, 'kind': 'text_quote', 'text': 'x' * MAX_QUOTE,
            'source': {'kind': 'page', 'path': '/chat', 'anchor': 'main-content'}})
        self.assertEqual(response.status_code, 200, response.text)
        card = response.json()
        self.assertEqual(len(card['excerpt']), MAX_QUOTE)
        thread = self.client.post('/api/side/threads', headers=self.headers, json={'context_id': card['id']})
        self.assertEqual(thread.status_code, 200, thread.text)
        over = self.client.post('/api/agent/context', headers=self.headers, json={
            **base, 'kind': 'text_quote', 'text': 'x' * (MAX_QUOTE + 1),
            'source': {'kind': 'page', 'path': '/chat', 'anchor': 'main-content'}})
        self.assertEqual(over.status_code, 422, over.text)
        loaded = load_project(dump_project(self.session, '文字引用边界'))
        self.assertEqual(len(loaded.state['side_threads'][0]['quote']['excerpt']), MAX_QUOTE)
        # RAG 检索片段 4000 作为主对话上下文，不创建侧边线程；4001 检索时明确拒绝。
        rag_result = {'检索结果': [{'标题': '受控资料', '来源文件': 'controlled.md', '证据片段': [
            {'证据ID': 'Q07_受控.md_0', '原文': 'r' * MAX_RAG_QUOTE, '章节': '受控'}]}]}
        retrieval_id = register_retrieval(self.session, rag_result)
        rag_card = self.client.post('/api/agent/context', headers=self.headers, json={
            **base, 'kind': 'rag_excerpt', 'retrieval_id': retrieval_id, 'evidence_id': 'Q07_受控.md_0'})
        self.assertEqual(rag_card.status_code, 200, rag_card.text)
        rag_card = rag_card.json()
        self.assertEqual(len(rag_card['excerpt']), MAX_RAG_QUOTE)
        rejected_side = self.client.post('/api/side/threads', headers=self.headers,
                                         json={'context_id': rag_card['id']})
        self.assertEqual(rejected_side.status_code, 422, rejected_side.text)
        self.session.messages.append({'role': 'user', 'content': '解释资料',
                                      'question_context': rag_card})
        loaded_rag = load_project(dump_project(self.session, '资料片段上下文'))
        self.assertEqual(len(loaded_rag.state['messages'][-1]['question_context']['excerpt']), MAX_RAG_QUOTE)
        too_long = deepcopy(rag_result)
        too_long['检索结果'][0]['证据片段'][0]['原文'] = 'r' * (MAX_RAG_QUOTE + 1)
        with self.assertRaises(HTTPException) as raised:
            register_retrieval(self.session, too_long)
        self.assertEqual(raised.exception.status_code, 503)
        # 旧 schema 1/2 无侧边线程迁移仍可用；旧项目 schema 4 文字引用 3000 可加载。
        raw = dump_project(self.session, '旧格式兼容')
        for version in (1, 2):
            with zipfile.ZipFile(BytesIO(raw)) as archive:
                entries = {name: archive.read(name) for name in archive.namelist()}
            state = json.loads(entries['state.json'])
            state['items'] = [item for item in state['items']
                              if item[0] not in ('side_threads', 'media_assets')
                              and not (version == 1 and item[0] == 'investigations')]
            entries['state.json'] = json.dumps(state, ensure_ascii=False).encode()
            manifest = json.loads(entries['manifest.json'])
            manifest['schema_version'] = version
            manifest['contents']['state.json'] = {
                'bytes': len(entries['state.json']),
                'sha256': sha256(entries['state.json']).hexdigest()}
            entries['manifest.json'] = json.dumps(manifest).encode()
            out = BytesIO()
            with zipfile.ZipFile(out, 'w') as archive:
                for name, value in entries.items():
                    archive.writestr(name, value)
            self.assertEqual(load_project(out.getvalue()).state['side_threads'], [])


if __name__ == '__main__':
    unittest.main()
