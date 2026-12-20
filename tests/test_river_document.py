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
        # 第三轮解冻：原生 Word 报告新层级（首屏河名标题、先筛查再情景后行动、参数后置）
        self.assertIn('导出测试河 河道分析报告', text)
        self.assertIn('一、预警、质控与热点', text)
        self.assertIn('二、情景模拟：峰值与比较基准', text)
        self.assertIn('三、复测优先事项', text)
        self.assertIn('四、治理方向与案例参考', text)
        self.assertIn('五、溯源候选', text)
        self.assertIn('六、参数来源与不确定性', text)
        self.assertIn('七、适用边界与禁止用途', text)
        self.assertIn('附录  审计依据与生成信息', text)
        self.assertIn('不能直接用于认定污染责任', text)
        # 彻底移除 format-agent-skill 及虚假/第三方来源声明
        self.assertNotIn('format-agent-skill', text)
        self.assertNotIn('KaguraNanaga', text)
        self.assertNotIn('Required Notice', text)
        self.assertNotIn('gbt9704', text)
        self.assertNotIn('simulate_pollution_event', text)
        self.assertNotIn('输出文件', text)
        self.assertNotRegex(text, r'[A-Za-z]:\\')
        # 内容顺序：筛查先于情景，情景先于行动
        self.assertLess(text.index('一、预警、质控与热点'), text.index('二、情景模拟'))
        self.assertLess(text.index('二、情景模拟'), text.index('三、复测优先事项'))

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



class RiverDocumentLayoutQA(unittest.TestCase):
    """第三轮：原生 Word 版式与内容要点（不依赖第三方 Skill）。"""

    @staticmethod
    def _build(snapshot):
        from backend.river_document import build_river_document
        from datetime import datetime
        content, name = build_river_document(snapshot, now=datetime(2026, 12, 20, 13, 23))
        return content, name

    def test_native_docx_has_deep_teal_hierarchy_bar_compare_and_no_skill(self):
        from docx import Document
        from docx.oxml.ns import qn
        import io
        black = {
            '黑点总数': 1230, '黑臭等级分布': {'轻度黑臭': 1179, '重度黑臭': 51}, '聚类热点数': 10,
            '有效判定点数': 1805, '未判定点数': 0, '非黑臭指数异常点数': 393,
            '增强评分最高': 1817.96, '内梅罗指数最高': 202.05, '氨氮峰值(mg/L)': 560.15, '溶解氧最低(mg/L)': 0,
            '数据质量': {'版本': 'walk-qc-v1', '记录数': 1805, '需复核记录数': 47, '输入无效记录数': 0,
                     '关键指标缺测记录数': 0, '需质控复核预警点数': 47, '其余阈值预警点数': 1183},
            '缺失指标': ['透明度 (SD)', '氧化还原电位 (ORP)'],
            '聚类详情': [{'cluster_id': 0, 'count': 52, '黑臭等级': '轻度黑臭', '空间跨度_m': 203.7,
                      '首末观测跨度_min': 4.2, '主要触发指标': ['DO(52次)'], '需质控复核点数': 0}],
        }
        pollution = {
            '污染物': 'ammonia', '排放位置_m': 2229.85, '排放量_kg': 50, '排放开始_h': 0, '排放时长_min': 30,
            '模拟时长_h': 6, '峰值浓度_mgL': 5.11, '峰值时刻_h': 0.5, '下游到达时间_h': None,
            '下游到达判定': {'已达到阈值': False, '判定口径': '下游末断面浓度首次超过该断面初始浓度的 1.3 倍；不代表污染峰到达', '说明': '本模拟时段内未达到浓度阈值'},
            '相对标准限值': {'目标水质': 'V', '基准_mgL': 2.0, '说明': '浓度超过所选等级标准限值的水质计算节点', '断面数': 197},
            '相对监测基线': {'基准_mgL': 4.6, '说明': '浓度超过监测基线 1.5 倍的水质计算节点（衡量本次排放带来的增量影响）', '断面数': 0},
        }
        snapshot = {
            'river_ui': {'init': {'河道名称': '雅瑶水道'}, 'form': {'river_name': '雅瑶水道'}, 'hydro': {'工况': '恒定流'}, 'pollution': pollution},
            'rows': 1805, 'black_spots': black, 'data_filename': '河道巡航走航样本数据.xlsx',
            'project_name': '仿真示例 S02 仿真单源持续排放',
            'time_range': ['2025-08-01 10:33:00', '2025-08-01 13:05:00'],
            'data_identity': {'kind': 'unknown', 'label': '来源未核验的数据'},
        }
        content, name = self._build(snapshot)
        self.assertTrue(name.endswith('.docx'))
        d = Document(io.BytesIO(content))
        # 首屏河名标题 + 一句自然语言概括
        paras = [p.text for p in d.paragraphs]
        self.assertTrue(any('雅瑶水道' in t for t in paras[:3]))
        summary = next(t for t in paras if '本期走航记录 1805 条' in t)
        for token in ('预警 1230 点', '47 点需质控复核', '10 个热点聚类', '峰值', '建议'):
            self.assertIn(token, summary)
        # 轻重预警对比：实心块与数量成比例（1179→20块，51→1块），没有合计条
        bar_table = next(t for t in d.tables if t.rows[0].cells[0].text == '类别')
        labels = [r.cells[0].text for r in bar_table.rows[1:]]
        self.assertEqual(labels, ['轻度黑臭', '重度黑臭'])
        counts = [r.cells[2].text.count('█') for r in bar_table.rows[1:]]
        self.assertGreater(counts[0], counts[1] * 3)
        self.assertTrue(all('▁' not in r.cells[2].text for r in bar_table.rows[1:]))
        # 监测基线实际判线 6.9 与说明；下游未达到保留原文判断；无“— h”缺值
        crit = next(t for t in d.tables if t.rows[0].cells[0].text == '口径')
        base_row = [r for r in crit.rows if r.cells[0].text == '相对监测基线'][0]
        self.assertIn('6.9', base_row.cells[1].text)
        self.assertIn('1.5', base_row.cells[1].text)
        # 桩号范围列保留
        self.assertEqual(crit.rows[0].cells[3].text, '桩号范围')
        all_text = '\n'.join(paras) + '\n' + '\n'.join(c.text for t in d.tables for r in t.rows for c in r.cells)
        self.assertIn('本模拟时段内未达到浓度阈值', all_text)
        self.assertIn('1.3 倍', all_text)
        self.assertNotIn('— h', all_text)
        self.assertNotIn('format-agent-skill', all_text)
        self.assertNotIn('KaguraNanaga', all_text)
        # 热点等级列 noWrap；表头重复、行不拆
        cluster = next(t for t in d.tables if t.rows[0].cells[0].text == '热点')
        for row in cluster.rows:
            self.assertIsNotNone(row.cells[2]._tc.tcPr.find(qn('w:noWrap')))
        for t in d.tables:
            if len(t.rows) > 1:
                self.assertIsNotNone(t.rows[0]._tr.trPr.find(qn('w:tblHeader')))
                self.assertIsNotNone(t.rows[1]._tr.trPr.find(qn('w:cantSplit')))
        # 项目名仿真与未核验文件并存提示核对
        self.assertIn('先核对数据来源与身份', all_text)

    def test_missing_args_docx_is_graceful_without_pseudo_units(self):
        from docx import Document
        import io
        snapshot = {'river_ui': {'init': {'河道名称': '缺参测试河'}, 'form': {}}, 'rows': 0,
                    'black_spots': {}, 'pollution': {}, 'data_identity': {'kind': 'unknown', 'label': '来源未核验的数据'}}
        content, _ = self._build(snapshot)
        d = Document(io.BytesIO(content))
        all_text = '\n'.join(p.text for p in d.paragraphs) + '\n' + '\n'.join(c.text for p in d.tables for r in p.rows for c in r.cells)
        self.assertIn('缺参测试河', all_text)
        self.assertIn('本次尚未保存筛查结果', all_text)
        self.assertIn('本次未运行污染事件模拟', all_text)
        self.assertNotIn('— h', all_text)
        self.assertNotIn('— kg', all_text)
        self.assertNotIn('— mg/L', all_text)
        self.assertIsNone(next((t for t in d.tables if t.rows[0].cells[0].text == '类别'), None))
        self.assertNotIn('format-agent-skill', all_text)


class RiverDocumentReviewFixes(unittest.TestCase):
    """复审预检修复回归：质量核算 inflow 列、QC 两口径不混名、表头 cantSplit、tblGrid 固定列宽、缺值摘要。"""

    def _build(self, snapshot):
        from backend.river_document import build_river_document
        from datetime import datetime
        return build_river_document(snapshot, now=datetime(2026, 12, 20, 13, 23))[0]

    def test_quality_balance_includes_inflow_and_header_no_split_and_grid(self):
        from docx import Document
        from docx.oxml.ns import qn
        import io
        pollution = {
            '污染物': 'ammonia', '峰值浓度_mgL': 5.11,
            '质量核算': {'ammonia': {
                'initial_kg': 1999.21, 'injected_kg': 50, 'inflow_kg': 12.5, 'outflow_kg': 4589.35,
                'reaction_change_kg': -79.58, 'final_kg': 1980.64, 'residual_kg': -1e-9}},
            '相对监测基线': {'基准_mgL': 4.6, '说明': '超基线1.5倍', '断面数': 0, '桩号范围_m': [0, 0]},
        }
        black = {'黑点总数': 5, '数据质量': {'版本': 'walk-qc-v1', '记录数': 10, '需复核记录数': 3,
                                       '输入无效记录数': 0, '关键指标缺测记录数': 0,
                                       '需质控复核预警点数': 5, '其余阈值预警点数': 0}}
        snapshot = {'river_ui': {'init': {'河道名称': '修复回归河'}, 'form': {}, 'hydro': {'工况': '恒定流'}, 'pollution': pollution},
                    'rows': 10, 'black_spots': black, 'data_identity': {'kind': 'unknown', 'label': '来源未核验的数据'}}
        d = Document(io.BytesIO(self._build(snapshot)))
        bal = next(t for t in d.tables if t.rows[0].cells[0].text == '组分')
        headers = [c.text for c in bal.rows[0].cells]
        self.assertIn('流入 kg', headers)
        self.assertEqual(len(headers), 8)
        self.assertIn('12.5', bal.rows[1].cells[headers.index('流入 kg')].text)
        # 表头不拆行 + 数据行不拆行；tblGrid 列宽与单元格一致（固定布局）
        for t in d.tables:
            if len(t.rows) > 1:
                self.assertIsNotNone(t.rows[0]._tr.trPr.find(qn('w:cantSplit')))
                grid = list(t._tbl.tblGrid)
                if grid:
                    self.assertTrue(all(g.get(qn('w:w')) for g in grid))
        # QC 两口径不混名
        all_text = '\n'.join(c.text for t in d.tables for r in t.rows for c in r.cells)
        self.assertIn('需复核记录数（质控标记口径）', all_text)
        self.assertIn('需质控复核预警点数', all_text)
        # 摘要缺峰值时不出“未提供 mg/L”
        self.assertFalse(any('未提供 mg/L' in p.text for p in d.paragraphs))

    def test_summary_sentence_missing_peak_never_renders_pseudo_unit(self):
        from backend.river_document import _summary_sentence
        text = _summary_sentence({}, {'黑点总数': 5}, {'污染物': 'ammonia'}, 10, 'file.xlsx')
        self.assertNotIn('未提供 mg/L', text)
        self.assertIn('模拟峰值未提供', text)
        text2 = _summary_sentence({}, {}, {}, 0, '')
        self.assertNotIn('未提供', text2)

if __name__ == '__main__':
    unittest.main()
