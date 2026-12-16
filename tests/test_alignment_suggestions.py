"""配准参考线推荐片段的回归：按航段检查数据驱动切分，不写死编号、不推断流向、不自动确认。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd
from fastapi.testclient import TestClient
from backend.main import app
from backend.playback_reference import suggest_alignment_segments
from backend.session import STORE

SAMPLES = Path(__file__).resolve().parents[1] / 'data' / 'samples'


def out_and_back(n=120):
    times = pd.date_range('2026-01-01', periods=n, freq='1min')
    half = n // 2
    lat = np.concatenate([np.linspace(30.0, 30.02, half), np.linspace(30.02, 30.0, n - half)])
    lon = np.full(n, 120.0)
    return pd.DataFrame({'datetime': times, 'latitude': lat, 'longitude': lon})


class SuggestionMathTests(unittest.TestCase):
    def test_return_trip_is_split_at_farthest_point_without_fixed_indices(self):
        df = out_and_back()
        result = suggest_alignment_segments(df)
        self.assertFalse(result['direction_confirmed'])
        spans = {(c['start'], c['end']) for c in result['candidates']}
        self.assertIn((0, 59), spans)
        self.assertIn((60, 119), spans)
        self.assertNotIn((0, 119), spans)  # 不得把返航累计成一条参考线
        for c in result['candidates']:
            self.assertEqual(c['records'], c['end'] - c['start'] + 1)
            self.assertGreater(c['length_m'], 2000)
            self.assertTrue(c['reason'])
        # 截短到不同长度，候选编号随数据变化而不是写死
        shorter = suggest_alignment_segments(df.iloc[:90].reset_index(drop=True))
        self.assertTrue(all(c['end'] < 90 for c in shorter['candidates']))
        end = suggest_alignment_segments(df.iloc[10:100].reset_index(drop=True))
        self.assertTrue(all(0 <= c['start'] < c['end'] < 90 for c in end['candidates']))

    def test_clean_single_direction_is_one_segment(self):
        df = pd.DataFrame({'datetime': pd.date_range('2026-01-01', periods=50, freq='1min'),
                           'latitude': np.linspace(30.0, 30.01, 50), 'longitude': np.linspace(120.0, 120.005, 50)})
        result = suggest_alignment_segments(df)
        self.assertEqual([(c['start'], c['end']) for c in result['candidates']], [(0, 49)])

    def test_gps_gap_splits_and_reports_without_filling(self):
        df = out_and_back()
        df.loc[20:22, 'latitude'] = np.nan
        result = suggest_alignment_segments(df)
        for c in result['candidates']:
            self.assertFalse(c['start'] <= 20 <= c['end'] and c['start'] <= 22 <= c['end'])
            segment = df.iloc[c['start']:c['end'] + 1]
            self.assertTrue(segment['latitude'].notna().all())
        self.assertIn('未推断水流方向', result['notice'])

    def test_missing_date_time_is_not_filled(self):
        df = pd.DataFrame({'datetime': [f'{i // 12:02d}:{(i * 5) % 60:02d}' for i in range(30)],
                           'latitude': np.linspace(30.0, 30.01, 30), 'longitude': np.full(30, 120.0)})
        result = suggest_alignment_segments(df)
        self.assertEqual(result['candidates'], [])
        self.assertIn('无法建议连续片段', result['notice'])

    def test_short_table_and_bad_timezone(self):
        self.assertEqual(suggest_alignment_segments(pd.DataFrame({'latitude': [30.0], 'longitude': [120.0]}))['candidates'], [])
        result = suggest_alignment_segments(out_and_back(), 'No/SuchZone')
        self.assertEqual(result['candidates'], [])
        self.assertIn('时区无效', result['notice'])

    def test_all_bundled_samples_are_data_driven_and_valid(self):
        from backend.data_service import parse_monitoring
        csvs = sorted(SAMPLES.glob('S0*_*.csv'))
        self.assertEqual(len(csvs), 6)
        for path in csvs:
            with self.subTest(sample=path.name[:3]):
                df, message = parse_monitoring(path.read_bytes(), path.name)
                self.assertIsNotNone(df, message)
                result = suggest_alignment_segments(df)
                self.assertEqual(result['records'], len(df))
                for c in result['candidates']:
                    self.assertTrue(0 <= c['start'] < c['end'] < len(df))
                    self.assertTrue(0 < c['records'] <= len(df))
                    self.assertGreater(c['length_m'], 0)
                # 推荐片段若存在，对应起止处应有可用坐标
                for c in result['candidates']:
                    seg = df.iloc[c['start']:c['end'] + 1]
                    self.assertTrue(pd.to_numeric(seg['latitude'], errors='coerce').notna().all())


class SuggestionApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.s = STORE.create()
        self.headers = {'X-Session-Id': self.s.id}

    def tearDown(self):
        STORE.drop(self.s.id)
        self.client.close()

    def test_endpoint_is_read_only_and_queryable(self):
        self.s.df = out_and_back()
        before = (self.s.results_revision, dict(self.s.river_ui))
        response = self.client.get('/api/river/alignment/recommend', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertGreaterEqual(len(body['candidates']), 2)
        self.assertFalse(body['direction_confirmed'])
        self.assertEqual((self.s.results_revision, dict(self.s.river_ui)), before)

    def test_endpoint_requires_loaded_data(self):
        response = self.client.get('/api/river/alignment/recommend', headers=self.headers)
        self.assertEqual(response.status_code, 400)


if __name__ == '__main__':
    unittest.main()
