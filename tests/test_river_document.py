"""河道分析文档导出：真实会话结果、边界说明、无副作用与错误路径。"""
import copy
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
        self.assertIn('二、异常筛查与污染溯源', text)
        self.assertIn('三、污染扩散预测（情景模拟）', text)
        self.assertIn('（三）污染事件情景设置', text)
        self.assertIn('四、治理建议', text)
        self.assertIn('（二）通用治理方向与本次核查重点', text)
        self.assertIn('（三）复测与效果验证建议', text)
        self.assertIn('五、参数来源与不确定性', text)
        self.assertIn('六、适用边界与禁止用途', text)
        self.assertIn('不能直接用于认定污染责任', text)
        self.assertIn('KaguraNanaga', text)
        self.assertIn('Required Notice', text)
        self.assertNotIn('simulate_pollution_event', text)
        self.assertNotIn('输出文件', text)
        self.assertNotRegex(text, r'[A-Za-z]:\\')

    def test_export_includes_screening_trace_prediction_and_governance(self):
        session = self.session
        original = copy.deepcopy((session.black_spots_json, session.tool_evidence, session.investigations))

        def restore():
            session.black_spots_json = original[0]
            session.tool_evidence.clear()
            session.tool_evidence.update(original[1])
            session.investigations.clear()
            session.investigations.update(original[2])

        self.addCleanup(restore)
        black = {
            '黑点总数': 12, '聚类热点数': 2,
            '黑臭等级分布': {'重度黑臭': 3, '轻度黑臭': 9},
            '增强评分最高': 88.5, '内梅罗指数最高': 4.2,
            '氨氮峰值(mg/L)': 9.8, '溶解氧最低(mg/L)': 0.4,
            '非黑臭指数异常点数': 5, '有效判定点数': 100, '未判定点数': 20,
            '聚类详情': [{
                'cluster_id': 0, 'count': 6, '黑臭等级': '重度黑臭',
                '空间跨度_m': 120, '首末观测跨度_min': 30,
                '主要触发指标': ['氨氮', '溶解氧'], '需质控复核点数': 1,
            }],
            '判定标准': {'污染指数': '工程综合指数', '黑臭判定': '2015指南'},
            '筛查口径': '点级筛查', '提示': '本次为受控测试数据。',
            '数据质量': {'需质控复核预警点数': 1},
            '算法版本': 'test-v1', '证据版本': 'test-v1',
        }
        scope = [session.project_id or '', session.analysis_revision, session.results_revision]
        top = {
            '名称': '候选企业甲', '类型': '企业', '距离_m': 120.5, '排序分': 88.5,
            '数据来源': ['高德POI', '排污许可证'], '匹配指标': ['氨氮'],
            '支持依据': ['距本次搜索中心约120.5米', '资料披露污染物包含本次监测指标：氨氮'],
            '缺口': ['排口入河连接、同期排放和水流输移尚未核实'],
        }
        prediction = {
            '版本': 'enterprise-prediction-v1', '状态': 'predicted',
            '首选企业': top, '候选企业': [top], '同分候选': [],
            '预测方向': '优先核查首选候选与当前河段的排口连接和同期排放。',
            '搜索半径_m': 500, '依据等级': '初步预测，尚未校准',
            '排序说明': '排序分=65×距离接近度+25×污染物匹配+10×多来源同名支持；不是概率。',
            '限制': ['未核验入河连接、水流方向和排放时段。'],
            '未纳入企业数': 2, '作用域': scope,
            '生成时间': '2026-12-09T04:00:00+00:00',
            '直接回答': '预测首选候选：候选企业甲。',
            '假设核验': {'摘要': '距离项影响名单', '反证与复测': '同步采集对照样本'},
        }
        trace = {
            '搜索中心': '23.100000, 113.200000', '搜索半径_m': 500, '补充候选数': 0,
            '各数据源贡献': {'高德POI': 3, '排污许可证': 1, '国控站点': 2},
            '证据边界': '结果是周边待核实资料；权重不是来源概率。',
            '污染源预测': prediction,
        }
        treatment = {
            '查询': '氨氮 黑臭 治理', '共检索到': 1,
            '检索结果': [{
                '标题': '受控治理案例甲', '地点': '测试市', '污染程度': '重度黑臭',
                '治理方法': '控源截污、底泥清淤、曝气复氧', '相似度': 0.82,
                '来源文件': 'knowledge_base/test.md', '来源说明': '本地整理',
                '出处状态': '本地整理资料，原始发布内容未独立核验',
                '证据片段': [{
                    '证据ID': 'test.md_0', '章节': '# 治理方法',
                    '原文': '先控源截污，再评估清淤和曝气复氧。', '截断': False,
                }],
            }],
            '引用要求': '引用具体方法或数值须标注证据ID。',
        }
        session.black_spots_json = json.dumps(black, ensure_ascii=False)
        session.tool_evidence['search_nearby_pollution_sources'] = json.dumps(trace, ensure_ascii=False)
        session.tool_evidence['search_treatment_cases'] = json.dumps(treatment, ensure_ascii=False)
        session.investigations['items'] = [{
            'id': 'task-1',
            'draft': {
                'title': '热点复测', 'hypothesis': '热点可能受局部排放影响',
                'status': 'planned',
                'retest': {
                    'location': '热点0下游100m', 'indicators': ['ammonia', 'do'],
                    'plan': '同点位复测并记录流量',
                },
            },
            'origin': {}, 'reference': None, 'review_context': None,
            'created_at': '2026-12-09T04:00:00+00:00',
            'updated_at': '2026-12-09T04:00:00+00:00', 'history': [],
        }]
        response = self.client.get('/api/river/export/document', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        text = self._document_text(response.content)
        self.assertIn('重度黑臭', text)
        self.assertIn('候选企业甲', text)
        self.assertIn('距离项影响名单', text)
        self.assertIn('同步采集对照样本', text)
        self.assertIn('88.5', text)
        self.assertIn('排序分=65×距离接近度', text)
        self.assertIn('受控治理案例甲', text)
        self.assertIn('控源截污', text)
        self.assertIn('test.md_0', text)
        self.assertIn('热点复测', text)
        self.assertIn('已建立的排查任务', text)
        self.assertIn('不是概率', text)

    def test_export_marks_stale_trace_as_snapshot_not_current(self):
        session = self.session
        original = copy.deepcopy(session.tool_evidence)

        def restore():
            session.tool_evidence.clear()
            session.tool_evidence.update(original)

        self.addCleanup(restore)
        stale_scope = [session.project_id or '', session.analysis_revision, session.results_revision - 1]
        stale_prediction = {
            '状态': 'predicted',
            '首选企业': {
                '名称': '旧快照候选企业', '类型': '企业', '距离_m': 300,
                '排序分': 70, '数据来源': ['高德POI'], '匹配指标': [],
            },
            '候选企业': [],
            '预测方向': '优先核查上次快照候选。',
            '排序说明': '排序分不是概率。',
            '作用域': stale_scope,
            '生成时间': '2026-12-08T04:00:00+00:00',
        }
        session.tool_evidence['search_nearby_pollution_sources'] = json.dumps({
            '各数据源贡献': {'高德POI': 1},
            '污染源预测': stale_prediction,
            '证据边界': '上次查询快照。',
        }, ensure_ascii=False)
        response = self.client.get('/api/river/export/document', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        text = self._document_text(response.content)
        self.assertIn('结果版本已变化', text)
        self.assertIn('上次查询快照', text)
        self.assertIn('已过期', text)
        self.assertIn('旧快照候选企业', text)
        self.assertIn('不得作为本次排查或责任认定依据', text)
        self.assertIn('请重新运行多源溯源', text)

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
