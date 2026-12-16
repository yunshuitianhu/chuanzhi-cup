"""第二轮专项加固⑤：会话资源有界、单飞恢复、容量反馈、读锁与侧线程一致性。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient

from backend import main as main_module
from backend import deps as deps_module
from backend.main import app
from backend.session import STORE, Session, SessionCapacityError, SessionStore
from backend.project_codec import ProjectError


class SecondRoundSessionResourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='round2-session-')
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

    def test_session_store_capacity_evicts_only_empty_and_explicitly_reports_full(self):
        store = SessionStore(max_sessions=2, ttl_seconds=60)
        active = store.create()
        active.operation_lock.acquire()
        unsaved = store.create()
        unsaved.messages.append({'role': 'user', 'content': '未保存工作'})
        try:
            with self.assertRaises(SessionCapacityError) as caught:
                store.create()
            self.assertIn('上限', str(caught.exception))
            self.assertIn('未保存', str(caught.exception))
            self.assertIs(store.get(active.id), active)
            self.assertIs(store.get(unsaved.id), unsaved)
        finally:
            active.operation_lock.release()
        # 活跃/未保存会话都不被淘汰；释放锁后空会话可被回收，未保存会话保留。
        created = store.create()
        self.assertIs(store.get(unsaved.id), unsaved)
        self.assertIs(store.get(created.id), created)
        self.assertEqual(store.count, 2)
        # TTL 仅清理空闲空会话，不清理有工作的会话。
        short = SessionStore(max_sessions=4, ttl_seconds=0.01)
        old_empty = short.create()
        saved_like = short.create()
        saved_like.df = pd.DataFrame({'value': [1]})
        time.sleep(0.02)
        fresh = short.create()
        self.assertIsNot(short.get(fresh.id), old_empty)
        self.assertEqual(short.count, 2)
        self.assertIsNotNone(short.get(saved_like.id).df)

    def test_concurrent_restore_single_flight_and_restore_error_is_cached(self):
        store = SessionStore(max_sessions=8, ttl_seconds=60)
        calls = {'n': 0}
        def slow_restore(sid):
            calls['n'] += 1
            time.sleep(0.1)
            return Session(id=sid, messages=[{'role': 'assistant', 'content': '恢复'}])
        with patch('backend.projects.restore_saved_session', side_effect=slow_restore):
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: store.get('a' * 32), range(4)))
        self.assertEqual(calls['n'], 1)
        self.assertTrue(all(item is results[0] for item in results))
        self.assertEqual(results[0].messages[0]['content'], '恢复')
        # 恢复失败保留错误且不反复重建。
        failed = SessionStore(max_sessions=4, ttl_seconds=60)
        with patch('backend.projects.restore_saved_session', side_effect=ProjectError('快照损坏')) as restore:
            first = failed.get('b' * 32)
            second = failed.get('b' * 32)
        self.assertIs(first, second)
        self.assertIn('已保存项目恢复失败', first.restore_error)
        self.assertEqual(restore.call_count, 1)
        # restore_error 会话也不在可回收空会话集合里。
        self.assertEqual(failed.count, 1)
        third_failed = SessionStore(max_sessions=1, ttl_seconds=60)
        with patch('backend.projects.restore_saved_session', side_effect=ProjectError('损坏')):
            stuck = third_failed.get('c' * 32)
        self.assertIn('恢复失败', stuck.restore_error)
        with self.assertRaises(SessionCapacityError):
            third_failed.create()

    def test_drop_and_publish_failure_cleanup_runtime_directories(self):
        store = SessionStore(max_sessions=4, ttl_seconds=60)
        session = store.create()
        runtime_root = Path(self.tmp.name) / 'home' / 'runtime'
        target = runtime_root / 'isolated-runtime'
        target.mkdir(parents=True)
        (target / 'artifact.bin').write_bytes(b'x')
        session.river_state = SimpleNamespace(output_dir=str(target))
        store.drop(session.id)
        self.assertFalse(target.exists())
        # 发布失败时清理本次新物化目录。
        from backend.projects import _cleanup_runtime_directory
        other = runtime_root / 'failed-publish'
        other.mkdir()
        _cleanup_runtime_directory(other)
        self.assertFalse(other.exists())

    def test_stateless_routes_do_not_create_sessions_and_capacity_returns_503(self):
        before = STORE.count
        for path in ('/', '/api/health', '/api/data/samples', '/api/stations/provinces', '/api/river/inverse/scenarios'):
            response = self.client.get(path)
            self.assertIn(response.status_code, (200, 503), (path, response.text))
        self.assertEqual(STORE.count, before)
        self.assertIn(self.client.options('/api/config').status_code, (200, 405))
        self.assertEqual(STORE.count, before)
        # /api/session 与需要会话的 /api/config 仍返回会话头并可被前端获取。
        response = self.client.get('/api/session')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers.get('X-Session-Id'))
        new_sid = response.headers['X-Session-Id']
        STORE.drop(new_sid)
        config = self.client.get('/api/config')
        self.assertEqual(config.status_code, 200, config.text)
        self.assertTrue(config.headers.get('X-Session-Id'))
        STORE.drop(config.headers['X-Session-Id'])
        # 容量满返回明确 503 JSON，且不驱逐活跃/未保存会话。
        tiny = SessionStore(max_sessions=1, ttl_seconds=60)
        held = tiny.create()
        held.operation_lock.acquire()
        self.addCleanup(held.operation_lock.release)
        with patch.object(main_module, 'STORE', tiny), patch.object(deps_module, 'STORE', tiny):
            blocked = self.client.get('/api/config')
        self.assertEqual(blocked.status_code, 503, blocked.text)
        self.assertIn('上限', blocked.json()['detail'])
        self.assertIn('未保存', blocked.json()['detail'])
        self.assertEqual(tiny.count, 1)
        self.assertIs(tiny.get(held.id), held)

    def test_read_routes_return_409_under_exclusive_lock_and_release_after_exception(self):
        self.session.df = pd.DataFrame({
            'datetime': pd.date_range('2026-10-19', periods=3, freq='1min'),
            'latitude': [30., 30., 30.], 'longitude': [120., 120.001, 120.002],
            'ammonia_nitrogen': [.5, .6, .5], 'dissolved_oxygen': [6., 6., 6.]})
        self.session.data_filename = 'controlled.csv'
        self.session.analysis_done = True
        paths = [
            '/api/charts/time-series', '/api/charts/trace-map', '/api/charts/cross-validation',
            '/api/data/status', '/api/data/preview', '/api/analysis/results',
            '/api/analysis/summary', '/api/analysis/quality', '/api/analysis/captions',
            '/api/river/params', '/api/river/alignment/audit', '/api/projects',
            '/api/agent/history',
        ]
        acquired = self.session.operation_lock.acquire(blocking=False)
        self.assertTrue(acquired)
        try:
            for path in paths:
                response = self.client.get(path, headers=self.headers)
                self.assertEqual(response.status_code, 409, (path, response.text))
                self.assertEqual(response.headers.get('X-Session-Conflict'), 'busy', path)
            vision = self.client.post('/api/vision/observe', headers=self.headers, json={
                'kind': 'image_asset', 'asset_id': 'a' * 32, 'asset_revision': 'b' * 64})
            self.assertEqual(vision.status_code, 409, vision.text)
        finally:
            self.session.operation_lock.release()
        self.assertFalse(self.session.operation_lock.locked())
        self.assertEqual(self.client.get('/api/data/status', headers=self.headers).status_code, 200)
        # 读路由内部异常也必须释放锁。
        from backend.deps import locked_read_route
        def boom(session): raise RuntimeError('受控异常')
        wrapped = locked_read_route(lambda session: boom(session))
        with self.assertRaises(RuntimeError):
            wrapped(session=self.session)
        self.assertFalse(self.session.operation_lock.locked())

    def test_side_threads_snapshot_validation_cache_and_polling_during_lock(self):
        from backend import source_review
        self.session.side_threads = [{'id': 'a' * 32, 'quote': {
            'id': 'b' * 32, 'kind': 'source_review', 'title': '复核', 'summary': '摘要', 'notice': '说明',
            'excerpt': '边界摘要', 'scope': {'project_id': None, 'analysis_revision': 0,
                                           'results_revision': 0, 'data_version': 'd' * 64},
            'selection': {'stage': 'comparison', 'comparison_id': 'c' * 32, 'snapshot_digest': 'e' * 64}},
            'messages': [], 'requests': [], 'updated_at': '2026-12-16'}]
        review = {'title': '复核', 'summary': '摘要', 'notice': '说明', 'excerpt': '边界摘要',
                  'selection': dict(self.session.side_threads[0]['quote']['selection']),
                  'excerpt_truncated': False, 'snapshot_digest': 'e' * 64}
        calls = {'n': 0}
        def controlled(session, selection):
            calls['n'] += 1
            return deepcopy(review)
        snapshot_holder = {}
        # 持排他锁时轮询侧线程列表仍返回 200（仅用 side_lock 快照，不抢占 operation_lock）。
        self.session.operation_lock.acquire()
        try:
            with patch('backend.source_review.validate_source_review', side_effect=controlled):
                response = self.client.get('/api/side/threads', headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertEqual(body['threads'][0]['quote_text_source'], 'server_revalidated')
                self.assertEqual(calls['n'], 1)
                again = self.client.get('/api/side/threads', headers=self.headers)
                self.assertEqual(again.status_code, 200)
                self.assertEqual(calls['n'], 1)  # 同 snapshot_digest + scope 命中缓存
                # 篡改持久化正文：即便验证结果来自缓存，仍须标未核验并隐藏正文。
                self.session.side_threads[0]['quote']['excerpt'] = '篡改正文'
                tampered = self.client.get('/api/side/threads', headers=self.headers)
                self.assertEqual(tampered.status_code, 200)
                self.assertEqual(calls['n'], 1)
                shown = tampered.json()['threads'][0]
                self.assertTrue(shown['quote_unverified'])
                self.assertEqual(shown['quote']['excerpt'], '')
                self.assertNotIn('篡改正文', tampered.text)
                self.session.side_threads[0]['quote']['excerpt'] = '边界摘要'
                # 业务版本变化后缓存失效并重算。
                self.session.analysis_revision += 1
                changed = self.client.get('/api/side/threads', headers=self.headers)
                self.assertEqual(changed.status_code, 200)
                self.assertEqual(calls['n'], 2)
        finally:
            self.session.operation_lock.release()
        self.assertFalse(self.session.operation_lock.locked())


if __name__ == '__main__':
    unittest.main()
