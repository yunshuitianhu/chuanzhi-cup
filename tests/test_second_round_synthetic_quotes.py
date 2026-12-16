"""第二轮专项加固④：仿真旧入口禁外查与未核验历史引用展示/发送边界。"""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import pandas as pd
from fastapi.testclient import TestClient

from backend import side_chat as side_core
from backend.main import app
from backend.project_codec import dump_project, load_project
from backend.session import STORE


class SecondRoundSyntheticQuoteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='round2-synthetic-')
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

    def _synthetic(self, kind='synthetic', filename='S01_仿真.csv'):
        self.session.df = pd.DataFrame({
            'datetime': pd.date_range('2026-10-19', periods=3, freq='1min'),
            'latitude': [30., 30., 30.], 'longitude': [120., 120.001, 120.002],
            'ammonia_nitrogen': [.5, .6, .5], 'dissolved_oxygen': [6., 6., 6.]})
        self.session.data_filename = filename
        self.session.df.attrs['data_identity'] = {'kind': kind, 'label': '受控测试'}

    def test_synthetic_trace_and_stations_skip_external_and_keep_state(self):
        self._synthetic()
        self.session.analysis_done = True
        self.session.results_revision = 3
        revision = self.session.results_revision
        evidence_before = deepcopy(self.session.tool_evidence)
        csv = ('名称,类型,纬度,经度,主要污染物,数据来源,数据日期,来源链接\n'
               '某某化工有限公司,企业,32.028,118.786,氨氮,排污许可证,2026-01-01,\n')
        with patch('backend.routers.trace.multi_source_trace', side_effect=AssertionError('must not query')), \
             patch('requests.Session.request', side_effect=AssertionError('no external')):
            response = self.client.post('/api/trace/multi-source', headers=self.headers, json={
                'lat': 32.027, 'lon': 118.785, 'radius_m': 500, 'candidates_csv': csv})
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertTrue(body['仿真跳过外查'])
        self.assertEqual(body['数据身份']['kind'], 'synthetic')
        self.assertEqual(body['综合污染源列表'], [])
        self.assertEqual(body['各数据源贡献'], {})
        self.assertEqual(body['补充候选数'], 0)
        self.assertIn('不查询真实企业', body['仿真使用限制'])
        self.assertNotIn('某某化工有限公司', response.text)
        self.assertNotIn('118.786', response.text)
        self.assertEqual(self.session.results_revision, revision)
        self.assertEqual(self.session.tool_evidence, evidence_before)
        self.assertTrue(self.session.analysis_done)
        with patch('backend.routers.stations.get_national_station_data',
                   side_effect=AssertionError('must not query')) as station:
            response = self.client.get('/api/stations?province=广东省&live=true', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        station.assert_not_called()
        body = response.json()
        self.assertTrue(body['仿真跳过外查'])
        self.assertEqual(body['站点列表'], [])
        self.assertEqual(body['返回条数'], 0)
        self.assertEqual(body['站点数量'], 0)
        self.assertIn('不查询真实国控站点', body['仿真使用限制'])
        self.assertNotIn('站点名称', response.text)
        self.assertEqual(self.session.national_station_result, None)
        self.assertEqual(self.session.tool_evidence, evidence_before)
        self.assertEqual(self.session.results_revision, revision)

    def test_non_synthetic_trace_and_stations_still_call_controls(self):
        self._synthetic(kind='declared_observation', filename='observations.csv')
        with patch('backend.routers.trace.multi_source_trace',
                   return_value=json.dumps({'综合污染源列表': [], '搜索半径_m': 500})) as query:
            response = self.client.post('/api/trace/multi-source', headers=self.headers, json={
                'lat': 30., 'lon': 120., 'radius_m': 500,
                'candidates_csv': '名称,类型,纬度,经度,主要污染物,数据来源\n受控排口A,排口,30.0005,120.0005,氨氮,排污许可证\n'})
        self.assertEqual(response.status_code, 200, response.text)
        query.assert_called_once()
        self.assertEqual(response.json()['补充候选数'], 1)
        self.assertFalse(response.json().get('仿真跳过外查'))
        with patch('backend.routers.stations.get_national_station_data',
                   return_value=json.dumps({'站点列表': [{'站名': '受控站'}], '站点数量': 1})) as station:
            response = self.client.get('/api/stations?province=广东省&live=true', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        station.assert_called_once()
        self.assertEqual(response.json()['返回条数'], 1)
        self.assertIsNotNone(self.session.national_station_result)
        self.assertIn('get_national_station_data', self.session.tool_evidence)

    # 阶段D夹具简版：直接使用真实 route/构建逻辑过重，这里复用既有 source_review 测试辅助。
    def test_unverified_historical_quote_is_redacted_and_blocked(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_source_review_stage_d import SourceReviewStageDTests
        fixture = SourceReviewStageDTests('test_d5_no_key_failure_cancel_preserve_offline_state_and_no_fabricated_answer')
        fixture.setUp()
        try:
            b = fixture.prepare_b(tolerance=100.)
            card = fixture.create_review('comparison', comparison_id=b['comparison_id']).json()
            thread = fixture.side_thread(card['id'])
            # 篡改持久化正文而保持 selection/scope 不变（模拟导入/旧项目被改）。
            persisted = fixture.session.side_threads[0]['quote']
            tampered = '篡改正文：某某企业为主要污染源'
            persisted['excerpt'] = tampered
            persisted['summary'] = tampered
            persisted['title'] = tampered
            persisted['notice'] = tampered
            listed = fixture.client.get('/api/side/threads', headers=fixture.headers).json()['threads']
            shown = next(item for item in listed if item['id'] == thread['id'])
            self.assertTrue(shown['quote_unverified'])
            self.assertEqual(shown['quote_text_source'], 'unverified_historical')
            self.assertNotIn('篡改正文', json.dumps(shown, ensure_ascii=False))
            self.assertEqual(shown['quote']['excerpt'], '')
            self.assertEqual(shown['quote']['title'], '未核验历史引用')
            self.assertIn('不能作为当前证据', shown['quote']['summary'])
            # 同 selection 重新带入（POST 复用已有线程）也走同一核验/脱敏路径，且不覆盖持久化原线程。
            reopened = fixture.client.post('/api/side/threads', headers=fixture.headers,
                                           json={'context_id': card['id']})
            self.assertEqual(reopened.status_code, 200, reopened.text)
            reopened_body = reopened.json()
            self.assertTrue(reopened_body.get('quote_unverified'))
            self.assertEqual(reopened_body['quote_text_source'], 'unverified_historical')
            self.assertEqual(reopened_body['quote']['excerpt'], '')
            self.assertEqual(reopened_body['quote']['title'], '未核验历史引用')
            self.assertNotIn('篡改正文', reopened.text)
            self.assertEqual(fixture.session.side_threads[0]['quote']['excerpt'], tampered)
            # 发送仍被服务端 409 拒绝；不调用 LLM、不追加 requests/messages。
            before = deepcopy(fixture.session.side_threads[0])
            with patch('backend.side_chat.OpenAI', side_effect=AssertionError('LLM must not run')):
                rejected = fixture.client.post('/api/side/threads/' + thread['id'] + '/chat',
                                               headers=fixture.headers,
                                               json={'message': '继续问', 'request_id': str(uuid4())})
            self.assertEqual(rejected.status_code, 409, rejected.text)
            self.assertNotIn('event:', rejected.text)
            self.assertEqual(fixture.session.side_threads[0]['requests'], before['requests'])
            self.assertEqual(fixture.session.side_threads[0]['messages'], before['messages'])
            self.assertEqual(fixture.session.side_threads[0]['quote'], before['quote'])
            # 未篡改且当前有效的 source_review 线程仍正常重验展示，不误标 unverified。
            fixture._new_session()
            b2 = fixture.prepare_b(tolerance=100.)
            card2 = fixture.create_review('comparison', comparison_id=b2['comparison_id']).json()
            thread2 = fixture.side_thread(card2['id'])
            listed2 = fixture.client.get('/api/side/threads', headers=fixture.headers).json()['threads']
            shown2 = next(item for item in listed2 if item['id'] == thread2['id'])
            self.assertEqual(shown2['quote_text_source'], 'server_revalidated')
            self.assertFalse(shown2.get('quote_unverified'))
            self.assertNotEqual(shown2['quote']['excerpt'], '')
        finally:
            fixture.tearDown()

    def test_validation_cache_invalidates_on_board_revision_expiry_and_comparison_token(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_source_review_stage_d import SourceReviewStageDTests
        fixture = SourceReviewStageDTests('test_d5_no_key_failure_cancel_preserve_offline_state_and_no_fabricated_answer')
        fixture.setUp()
        try:
            # Stage B：旧对照令牌覆盖 _last_comparison 后，GET 线程必须变为未核验脱敏。
            b = fixture.prepare_b(tolerance=100.)
            card = fixture.create_review('comparison', comparison_id=b['comparison_id']).json()
            thread = fixture.side_thread(card['id'])
            shown = fixture.client.get('/api/side/threads', headers=fixture.headers).json()['threads'][0]
            self.assertEqual(shown['id'], thread['id'])
            self.assertEqual(shown['quote_text_source'], 'server_revalidated')
            fixture.session._last_comparison = ('f' * 32, {'project_id': None}, {}, None, {})
            stale = fixture.client.get('/api/side/threads', headers=fixture.headers).json()['threads'][0]
            self.assertTrue(stale['quote_unverified'])
            self.assertEqual(stale['quote_text_source'], 'unverified_historical')
            self.assertEqual(stale['quote']['excerpt'], '')
            # Stage C 预览：排查板 revision 变化后必须变为未核验脱敏（命中缓存失效）。
            fixture._new_session()
            b2 = fixture.prepare_b(tolerance=100.)
            preview2 = fixture.retest_preview(b2['comparison_id'])
            card2 = fixture.create_review('retest', preview_id=preview2['preview_id']).json()
            fixture.side_thread(card2['id'])
            ok2 = fixture.client.get('/api/side/threads', headers=fixture.headers).json()['threads'][0]
            self.assertEqual(ok2['quote_text_source'], 'server_revalidated')
            fixture.session.investigations['revision'] += 1
            board_changed = fixture.client.get('/api/side/threads', headers=fixture.headers).json()['threads'][0]
            self.assertTrue(board_changed['quote_unverified'])
            self.assertEqual(board_changed['quote_text_source'], 'unverified_historical')
            self.assertEqual(board_changed['quote']['excerpt'], '')
            # Stage C 预览过期后也必须变为未核验脱敏（缓存不得绕过 expiry）。
            fixture._new_session()
            b3 = fixture.prepare_b(tolerance=100.)
            preview3 = fixture.retest_preview(b3['comparison_id'])
            card3 = fixture.create_review('retest', preview_id=preview3['preview_id']).json()
            fixture.side_thread(card3['id'])
            ok3 = fixture.client.get('/api/side/threads', headers=fixture.headers).json()['threads'][0]
            self.assertEqual(ok3['quote_text_source'], 'server_revalidated')
            fixture.session._source_retest_previews[preview3['preview_id']]['expires_at'] = 0
            expired = fixture.client.get('/api/side/threads', headers=fixture.headers).json()['threads'][0]
            self.assertTrue(expired['quote_unverified'])
            self.assertEqual(expired['quote_text_source'], 'unverified_historical')
            self.assertEqual(expired['quote']['excerpt'], '')
        finally:
            fixture.tearDown()


if __name__ == '__main__':
    unittest.main()
