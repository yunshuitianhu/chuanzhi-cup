"""河道分析文档导出：真实会话结果、边界说明、无副作用与错误路径。"""
import io
import json
import os
import re
import unittest
import zipfile
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.main import app
from backend.session import STORE


class RiverDocumentExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env = patch.dict(os.environ, {'WQ_DISABLE_FORMAT_AGENT': '1'})
        cls._env.start()
        cls._context = TestClient(app)
        cls.client = cls._context.__enter__()
        cls.sid = cls.client.get('/api/session').json()['session_id']
        cls.headers = {'X-Session-Id': cls.sid}
        init = cls.client.post('/api/river/init', headers=cls.headers, json={
            'n_cross_sections': 3,
            'auto_detect': False,
            'parameters': {
                'river_name': '导出测试河', 'location': '受控测试位置', 'length_m': 300,
                'width_avg_m': 20, 'depth_avg_m': 1.5, 'longitudinal_slope': 0.0002,
                'bed_elevation_avg_m': 0, 'high_water_mean_m': 2.5,
                'ammonia_nh3_mgL': 2.0, 'dissolved_oxygen_mgL': 3.0,
                'mannings_n': 0.03, 'bod_cbod_mgL': 10, 'water_temp_C': 22,
                'k_nitrification': 0.1, 'k_cbod_decay': 0.2,
                'k_sediment_oxygen_demand': 1.0, 'do_saturation_mgL': 8.0,
                'avg_discharge_m3s': 3.0,
            },
        })
        assert init.status_code == 200, init.text
        hydro = cls.client.post('/api/river/hydro', headers=cls.headers, json={
            'upstream_flow_m3s': 3.0, 'downstream_stage_m': 2.5,
            'duration_h': 0.5, 'dt_s': 60,
        })
        assert hydro.status_code == 200, hydro.text
        pollution = cls.client.post('/api/river/pollution', headers=cls.headers, json={
            'chainage_m': 150, 'pollutant_type': 'ammonia', 'load_kg': 2.0,
            'duration_min': 5, 'simulation_hours': 0.5, 'source_start_h': 0,
            'wq_refinement': 2,
        })
        assert pollution.status_code == 200, pollution.text
        cls.session = STORE.get(cls.sid)

    @classmethod
    def tearDownClass(cls):
        STORE.drop(cls.sid)
        cls._context.__exit__(None, None, None)
        cls._env.stop()

    @staticmethod
    def _document_text(content):
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            xml = archive.read('word/document.xml').decode('utf-8')
        return re.sub(r'<[^>]+>', '', xml)

    def test_export_contains_results_and_boundaries_without_side_effects(self):
        before = (
            self.session.results_revision,
            dict(self.session.tool_evidence),
            json.dumps(self.session.river_ui, ensure_ascii=False, sort_keys=True),
            self.session.analysis_revision,
        )
        response = self.client.get('/api/river/export/document', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.content.startswith(b'PK'))
        self.assertTrue(response.headers['content-type'].startswith(
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document'))
        disposition = response.headers['content-disposition']
        self.assertIn('attachment;', disposition)
        self.assertIn("filename*=UTF-8''", disposition)
        after = (
            self.session.results_revision,
            dict(self.session.tool_evidence),
            json.dumps(self.session.river_ui, ensure_ascii=False, sort_keys=True),
            self.session.analysis_revision,
        )
        self.assertEqual(before, after)
        text = self._document_text(response.content)
        self.assertIn('河道水动力—水质模型分析报告', text)
        self.assertIn('导出测试河', text)
        self.assertIn('二、水动力计算结果', text)
        self.assertIn('三、污染事件模拟结果', text)
        self.assertIn('五、适用边界与禁止用途', text)
        self.assertIn('不能直接用于认定污染责任', text)
        self.assertIn('KaguraNanaga', text)
        self.assertIn('Required Notice', text)
        self.assertNotIn('simulate_pollution_event', text)
        self.assertNotIn('输出文件', text)
        self.assertNotRegex(text, r'[A-Za-z]:\\')

    def test_export_requires_an_initialized_river_model(self):
        response = self.client.get('/api/river/export/document', headers={'X-Session-Id': 'no-such-session'})
        # 中间件会新建会话；没有 init 时必须是可读的 400，而不是 500。
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn('河道模型', response.json()['detail'])
        sid = response.headers.get('X-Session-Id')
        if sid:
            STORE.drop(sid)

    def test_export_returns_409_when_session_is_busy(self):
        sid = self.client.get('/api/session').json()['session_id']
        self.addCleanup(STORE.drop, sid)
        session = STORE.get(sid)
        acquired = session.operation_lock.acquire(blocking=False)
        self.assertTrue(acquired)
        try:
            response = self.client.get('/api/river/export/document', headers={'X-Session-Id': sid})
        finally:
            session.operation_lock.release()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertIn('正在处理任务', response.json()['detail'])


if __name__ == '__main__':
    unittest.main()
