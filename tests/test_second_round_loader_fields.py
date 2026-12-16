"""第二轮专项加固③：坏时间行可核算可见、0 ℃ 水温有效、原始身份与缺测语义。"""
from __future__ import annotations

import base64
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.main import app
from backend.session import STORE
from water_quality_mcp.src.water_quality_mcp.data_quality import assessment_mask, observation_values
from water_quality_mcp.src.water_quality_mcp.loaders import load_data
from water_quality_mcp.src.water_quality_mcp.quality_control import assess_quality

CSV = (
    '时间,氨氮(mg/L),溶解氧(mg/L),水温(℃),pH,经度,纬度\n'
    '2026-10-24 09:00:00,0.5,0,0,7,114.0,30.6\n'
    'bad-time,0.6,5,20,7,114.0,30.6\n'
    '2026-10-24 09:00:10,0.5,,,7,114.0,30.6\n'
    '2026-10-24 09:00:20,0.5,4,25,0,114.0,30.6\n'
    '2026-10-24 09:00:30,0.5,4,25,7,114.0,30.6\n'
)


class SecondRoundLoaderFieldTests(unittest.TestCase):
    def test_partial_bad_time_rows_are_counted_visible_and_preserve_identity_zero_and_missing(self):
        df, report = load_data(base64.b64encode(CSV.encode('utf-8')).decode(), 'bad_time.csv')
        self.assertIsNotNone(df, report)
        self.assertEqual(len(df), 4)
        self.assertEqual(df.attrs['input_rows'], 5)
        self.assertEqual(df.attrs['valid_time_rows'], 4)
        self.assertEqual(df.attrs['dropped_invalid_time_rows'], 1)
        for marker in ('5', '4', '1', '时间无法解析'):
            self.assertIn(marker, report)
        self.assertEqual(df['__input_record_id'].tolist(), [1, 3, 4, 5])
        row1 = df[df['__input_record_id'] == 1].iloc[0]
        self.assertEqual(float(row1['water_temperature']), 0.0)
        self.assertIs(bool(row1['__observed_water_temperature']), True)
        self.assertEqual(float(row1['__raw_water_temperature']), 0.0)
        self.assertEqual(float(row1['dissolved_oxygen']), 0.0)
        self.assertIs(bool(row1['__observed_dissolved_oxygen']), True)
        self.assertEqual(float(row1['__raw_dissolved_oxygen']), 0.0)
        self.assertIs(bool(row1['__observed_ammonia_nitrogen']), True)
        row3 = df[df['__input_record_id'] == 3].iloc[0]
        self.assertIs(bool(row3['__observed_dissolved_oxygen']), False)
        self.assertIs(bool(row3['__observed_water_temperature']), False)
        self.assertTrue(math.isnan(float(row3['__raw_dissolved_oxygen'])))
        self.assertTrue(math.isnan(float(row3['__raw_water_temperature'])))
        row4 = df[df['__input_record_id'] == 4].iloc[0]
        self.assertIs(bool(row4['__observed_ph']), False)
        self.assertEqual(float(row4['__raw_ph']), 0.0)
        self.assertEqual(float(row4['water_temperature']), 25.0)
        self.assertIs(bool(row4['__observed_water_temperature']), True)
        temp_values = observation_values(df, 'water_temperature')
        do_values = observation_values(df, 'dissolved_oxygen')
        self.assertEqual(len(temp_values), 3)
        self.assertIn(0.0, [float(v) for v in temp_values])
        self.assertEqual(len(do_values), 3)
        self.assertIn(0.0, [float(v) for v in do_values])
        mask = assessment_mask(df).tolist()
        self.assertEqual(mask, [True, False, True, True])
        qc = assess_quality(df)
        by_input = {int(df.iloc[index]['__input_record_id']): row for index, row in enumerate(qc.rows)}
        self.assertEqual(by_input[3]['flag'], 9)
        self.assertNotEqual(by_input[3]['flag'], 0)
        self.assertEqual(by_input[1]['raw_values']['dissolved_oxygen'], 0.0)
        self.assertIs(by_input[1]['raw_preserved']['dissolved_oxygen'], True)
        self.assertIsNone(by_input[3]['raw_values']['dissolved_oxygen'])
        self.assertEqual(by_input[1]['raw_values']['ammonia_nitrogen'], 0.5)

    def test_upload_and_status_expose_time_parse_counts(self):
        with tempfile.TemporaryDirectory(prefix='loader-fields-') as tmp, \
             patch.dict(os.environ, {'WQ_PROJECT_HOME': str(Path(tmp) / 'home')}):
            client = TestClient(app)
            try:
                sid = client.get('/api/session').headers['X-Session-Id']
                headers = {'X-Session-Id': sid}
                response = client.post('/api/data/upload', headers=headers,
                                       files={'file': ('bad_time.csv', CSV.encode('utf-8'), 'text/csv')})
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertEqual(body['rows'], 4)
                self.assertEqual(body['input_rows'], 5)
                self.assertEqual(body['dropped_invalid_time_rows'], 1)
                self.assertEqual(body['time_parse'], {
                    'input_rows': 5, 'valid_time_rows': 4, 'dropped_invalid_time_rows': 1})
                for marker in ('5', '4', '1', '时间无法解析'):
                    self.assertIn(marker, body['report'])
                status = client.get('/api/data/status', headers=headers).json()
                self.assertEqual(status['rows'], 4)
                self.assertEqual(status['input_rows'], 5)
                self.assertEqual(status['dropped_invalid_time_rows'], 1)
                session = STORE.get(sid)
                self.assertEqual(session.df['__input_record_id'].tolist(), [1, 3, 4, 5])
                self.assertEqual(float(session.df.iloc[0]['water_temperature']), 0.0)
                self.assertIs(bool(session.df.iloc[0]['__observed_water_temperature']), True)
            finally:
                client.close()
                try:
                    STORE.drop(sid)
                except Exception:
                    pass


if __name__ == '__main__':
    unittest.main()
