"""许可/排口 CSV 导入与候选排序回归；全部使用受控虚构名称。"""
import json
import unittest
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient

from backend.candidate_import import merge_candidates, parse_candidates_csv
from backend.main import app
from backend.session import STORE
from water_quality_mcp.src.water_quality_mcp.source_prediction import predict_sources, prediction_text

CSV = """名称,类型,纬度,经度,主要污染物,数据来源,数据日期
受控排口A,排口,30.0005,120.0005,氨氮,排污许可证,2025-08-01
受控企业B,企业,30.0020,120.0020,COD,环评公开,2025-08-01
"""


class CandidateImportTests(unittest.TestCase):
    def test_parses_outfall_enterprise_and_pollutant_aliases(self):
        rows = parse_candidates_csv(
            '﻿name,type,lat,lon,pollutants,source\n'
            '受控排口A,入河排污口,30.0005,120.0005,氨氮；COD,排污许可证\n'
            '受控企业B,企业,30.0020,120.0020,COD,环评公开\n')
        self.assertEqual([row['类型'] for row in rows], ['排口', '企业'])
        self.assertEqual(rows[0]['主要污染物'], 'COD;氨氮')
        self.assertEqual(rows[0]['数据源'], '排污许可证')
        self.assertEqual(rows[0]['lat'], 30.0005)

    def test_rejects_missing_coordinate_zero_coordinate_and_unknown_type(self):
        for text in (
            '名称,类型,纬度,经度\n受控排口A,排口,,120\n',
            '名称,类型,纬度,经度\n受控排口A,排口,0,0\n',
            '名称,类型,纬度,经度\n受控排口A,未知,30,120\n',
            '名称,类型,纬度,经度\n,排口,30,120\n',
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_candidates_csv(text)

    def test_merge_deduplicates_same_name_and_coordinate(self):
        data = {'综合污染源列表': [{'名称': '受控排口A', 'lat': 30.0005, 'lon': 120.0005}]}
        rows = parse_candidates_csv(CSV)
        merged = merge_candidates(data, rows)
        self.assertEqual(len(merged['综合污染源列表']), 2)
        self.assertEqual(merged['补充候选数'], 1)

    def test_outfall_type_is_ranked_but_untyped_outfall_name_stays_filtered(self):
        ranked = predict_sources(
            [{'名称': '受控排口A', '类型': '排口', 'lat': 30.0005, 'lon': 120.0005,
              '主要污染物': '氨氮', '数据源': '排污许可证'}],
            center=[30., 120.], pollutants=['氨氮'])
        self.assertEqual(ranked['首选企业']['类型'], '排口')
        self.assertIn('氨氮', ranked['首选企业']['匹配指标'])
        self.assertIn('预测首选候选：受控排口A', prediction_text(ranked))
        filtered = predict_sources([{'名称': '受控排污口', 'distance': 10}])
        self.assertIsNone(filtered['首选企业'])


class TraceCandidateApiTests(unittest.TestCase):
    def test_api_merges_supplied_candidates_and_keeps_existing_amap_candidate(self):
        raw = {'综合污染源列表': [
            {'名称': '受控甲公司', '数据源': '高德POI', 'distance': '100'},
        ], '搜索半径_m': 500}
        with TestClient(app) as client:
            sid = client.get('/api/session').json()['session_id']
            self.addCleanup(STORE.drop, sid)
            session = STORE.get(sid)
            session.df = pd.DataFrame({
                'latitude': [30.], 'longitude': [120.],
                'ammonia_nitrogen': [8.], 'cod': [30.],
            })
            with patch('backend.routers.trace.multi_source_trace',
                       return_value=json.dumps(raw, ensure_ascii=False)):
                response = client.post('/api/trace/multi-source', headers={'X-Session-Id': sid}, json={
                    'lat': 30., 'lon': 120., 'radius_m': 500, 'candidates_csv': CSV,
                })
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual(body['补充候选数'], 2)
            prediction = body['污染源预测']
            names = [item['名称'] for item in prediction['候选企业']]
            self.assertIn('受控甲公司', names)
            self.assertIn('受控排口A', names)
            outfall = next(item for item in prediction['候选企业'] if item['名称'] == '受控排口A')
            self.assertEqual(outfall['类型'], '排口')
            self.assertIn('氨氮', outfall['匹配指标'])
            self.assertIn('排口与企业', ' '.join(outfall['缺口']))

    def test_invalid_candidates_csv_is_rejected_before_remembering(self):
        raw = {'综合污染源列表': [], '搜索半径_m': 500}
        with TestClient(app) as client:
            sid = client.get('/api/session').json()['session_id']
            self.addCleanup(STORE.drop, sid)
            with patch('backend.routers.trace.multi_source_trace',
                       return_value=json.dumps(raw, ensure_ascii=False)):
                response = client.post('/api/trace/multi-source', headers={'X-Session-Id': sid}, json={
                    'lat': 30., 'lon': 120., 'radius_m': 500,
                    'candidates_csv': '名称,类型,纬度,经度\n受控排口A,排口,30\n',
                })
            self.assertEqual(response.status_code, 422, response.text)
            self.assertIn('补充候选CSV无效', response.text)


if __name__ == '__main__':
    unittest.main()
