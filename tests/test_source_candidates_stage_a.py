"""阶段A：离线候选清单与缺参引导的行为回归（无网络、无模型计算、无写入）。"""
from copy import deepcopy
import hashlib
import json
import math
import os
import threading
import time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from backend import sample_catalog
from backend.data_service import apply_monitoring, parse_monitoring
from backend.main import app
from backend.session import STORE, Session
from backend.source_candidates import _is_synthetic
from river_model.config import RiverConfig
from river_model.fixtures import uniform_hydro
from river_model.state import RiverModelState
from water_quality_mcp.src.water_quality_mcp.analysis import find_black_spots
from water_quality_mcp.src.water_quality_mcp.data_quality import coordinate_mask
from water_quality_mcp.src.water_quality_mcp.geo_tools import wgs84_to_gcj02

ROOT = Path(__file__).resolve().parents[1]
ROUTE_BY_SAMPLE = {'S01': 'nanjing', 'S02': 'nanjing', 'S03': 'chengdu',
                   'S04': 'chengdu', 'S05': 'hangzhou', 'S06': 'hangzhou'}


def load_sample_into(session, sample_id):
    item, raw = sample_catalog.get_sample(sample_id)
    df, report = parse_monitoring(raw, item['file'])
    if df is None:
        raise AssertionError(f'无法解析样例 {sample_id}: {report}')
    apply_monitoring(session, df, item['file'])
    session.df.attrs['sample_meta'] = {
        'id': item['id'], 'version': item['version'], 'title': item['title'],
        'data_kind': item['data_kind'], 'source_reference': item['source_reference'],
    }
    raw_detection, black = find_black_spots(session.df, session.analysis_config)
    session.set_detection(raw_detection, black)
    return session


def confirmed_alignment(sample_id):
    from scripts.generate_synthetic_monitoring import ROUTES, route_coordinates
    points, _ = route_coordinates(ROUTES[ROUTE_BY_SAMPLE[sample_id]])
    path = points[:, [1, 0]].tolist()  # generator returns (lon, lat), AlignmentRequest uses [lat, lon]
    return {
        'reference_path': path,
        'model_origin': '2026-10-24T09:00:00+08:00',
        'monitoring_timezone': 'Asia/Shanghai',
        'time_offset_s': 0.,
        'max_distance_m': 50.,
        'ambiguity_m': 5.,
        'max_speed_mps': 10.,
        'confirmed': True,
        'reference_note': '受控测试参考线（非现场测绘）',
        'constituent': 'ammonia',
    }


def build_linear_session(session):
    """非仿真受控数据：直线参考线，一个上游预警点。"""
    df = pd.DataFrame({
        'datetime': pd.date_range('2026-01-01 09:00:00', periods=2, freq='5min'),
        'latitude': [0.0, 0.0],
        'longitude': [0.006, 0.001],
        'ammonia_nitrogen': [8.0, 0.5],
        'dissolved_oxygen': [1.0, 7.0],
        'cod': [20.0, 20.0], 'turbidity': [12.0, 12.0], 'ph': [7.2, 7.2],
    })
    apply_monitoring(session, df, 'controlled_observation.csv')
    session.df.attrs['sample_meta'] = {'id': 'controlled', 'data_kind': 'declared_observation',
                                      'title': '受控测试', 'version': 'test'}
    raw, black = find_black_spots(session.df, session.analysis_config)
    session.set_detection(raw, black)
    if black is None or 0 not in black.index:
        raise AssertionError('受控样本未形成预警点')
    session.river_ui['alignment'] = {
        'reference_path': [[0., 0.], [0., 0.01]],
        'model_origin': '2026-01-01T09:00:00+08:00',
        'monitoring_timezone': 'Asia/Shanghai',
        'time_offset_s': 0., 'max_distance_m': 50., 'ambiguity_m': 5., 'max_speed_mps': 10.,
        'confirmed': True, 'reference_note': '受控直线参考线（非现场测绘）',
        'constituent': 'ammonia',
    }
    state = RiverModelState(
        config=RiverConfig(river_name='受控直线河段', length_m=1112.),
        hydro_result=uniform_hydro(1112., 10., 1., .25, 5),
        model_initialized=True,
    )
    session.river_state = state
    return df


class SourceCandidatesStageATests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='stage-a-candidates-')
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

    def preview(self, sample_id, **extra):
        body = {
            'sample_id': sample_id,
            'project_id': self.session.project_id or None,
            'analysis_revision': self.session.analysis_revision,
            'results_revision': self.session.results_revision,
            **extra,
        }
        return self.client.post('/api/trace/source-candidates', headers=self.headers, json=body)

    def warning_ids(self):
        located = coordinate_mask(self.session.df).to_numpy(dtype=bool)
        positions = self.session.black_spots.index if self.session.black_spots is not None else []
        # use map_samples ids matching warning rows through endpoint-visible sample ids
        out = []
        from backend.source_candidates import warning_rows_by_position
        for pos in warning_rows_by_position(self.session.df, self.session.black_spots):
            if pos < len(self.session.df) and located[pos]:
                out.append(pos)
        return sorted(out)

    def test_s04_offline_candidate_preview_is_read_only_and_no_external_or_chat(self):
        load_sample_into(self.session, 'S04')
        self.session.river_ui['alignment'] = confirmed_alignment('S04')
        self.session.river_state = RiverModelState(
            config=RiverConfig(river_name='成都南河测试段', length_m=2412.),
            hydro_result=uniform_hydro(2412., 28., 1.6, .18, 5),
            model_initialized=True,
        )
        warning_id = self.warning_ids()[0]
        before_df = self.session.df.copy(deep=True)
        before_ui = deepcopy(self.session.river_ui)
        before_messages = deepcopy(self.session.messages)
        before_tool = deepcopy(self.session.tool_evidence)
        before_revisions = (self.session.analysis_revision, self.session.results_revision)
        with patch('requests.get', side_effect=AssertionError('external HTTP forbidden')), \
             patch('requests.Session.request', side_effect=AssertionError('external HTTP forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.trace_engine.multi_source_trace',
                   side_effect=AssertionError('external trace forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.source_prediction.predict_sources',
                   side_effect=AssertionError('enterprise prediction forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.config.resolve_api_key',
                   return_value='configured-key-for-controlled-test'):
            response = self.preview(warning_id)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertTrue(data['synthetic'])
        self.assertIn('仿真', data['synthetic_notice'])
        self.assertEqual(data['scope']['warning']['sample_id'], warning_id)
        self.assertEqual(len(data['scope']['data_version']), 64)
        self.assertEqual(data['scope']['candidate_input_digest'], hashlib.sha256(b'').hexdigest())
        self.assertEqual(data['warning']['sample_id'], warning_id)
        self.assertIs(data['warning']['is_warning'], True)
        self.assertIsNotNone(data['warning']['time'])
        self.assertIsNotNone(data['warning']['coord'])
        self.assertEqual(set(data['warning']['values']), {'ammonia_nitrogen', 'dissolved_oxygen', 'cod', 'turbidity', 'ph'})
        self.assertTrue(data['reference']['direction_confirmed'])
        self.assertEqual(data['reference']['source'], 'river_ui.alignment')
        self.assertIn('sample_timezone', [m['code'] for m in data['missing']])
        self.assertFalse(data['reference']['sample_time_declared'])
        self.assertIn('未声明时区', data['reference']['sample_time_notice'])
        self.assertTrue(data['model']['has_hydro'])
        self.assertGreater(data['model']['mean_velocity_mps'], 0)
        self.assertGreaterEqual(len(data['candidates']), 2)
        for candidate in data['candidates']:
            self.assertEqual(candidate['source_kind'], 'synthetic_test_position')
            self.assertEqual(candidate['coordinate_system'], 'WGS84')
            self.assertEqual(candidate['manual_confirmation']['status'], 'synthetic_test_position')
            self.assertTrue(candidate['basis'])
            self.assertTrue(candidate['unknowns'])
            self.assertIn(candidate['screen_status'], ('pending_verification',))
            self.assertNotIn(candidate['screen_status'], ('matched', 'confirmed', 'verified'))
            self.assertIn('chainage_conversion', candidate)
            self.assertIs(candidate['chainage_conversion']['confirmed'], False)
            self.assertTrue(candidate['reference_line']['chainage_m'] >= 0)
            self.assertTrue(candidate['same_reach']['status'] == 'pending_verification')
            self.assertTrue(candidate['same_reach']['reasons'])
        # No external/enterprise/chat/save call and no session mutation.
        pd.testing.assert_frame_equal(self.session.df, before_df)
        self.assertEqual(self.session.river_ui, before_ui)
        self.assertEqual(self.session.messages, before_messages)
        self.assertEqual(self.session.tool_evidence, before_tool)
        self.assertEqual((self.session.analysis_revision, self.session.results_revision), before_revisions)

    def test_missing_reference_line_and_playback_reference_are_not_flow_direction(self):
        load_sample_into(self.session, 'S04')
        warning_id = self.warning_ids()[0]
        self.session.river_ui['playback_reference'] = {
            'start': 0, 'end': 100, 'reverse': False,
            'reference_path': [[30.65, 104.07], [30.65, 104.08]],
            'confirmed': True, 'reference_note': '仅地图播放候选航段',
        }
        response = self.preview(warning_id)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        codes = [item['code'] for item in data['missing']]
        self.assertIn('reference_line', codes)
        self.assertIn('flow_direction', codes)
        self.assertIn('time_origin', codes)
        self.assertIn('no_candidates', codes)
        self.assertEqual(data['candidates'], [])
        self.assertTrue(data['reference']['ignored_playback_reference'])
        self.assertFalse(data['reference']['direction_confirmed'])
        detail = ' '.join(item['detail'] for item in data['missing'] if item['code'] == 'flow_direction')
        self.assertIn('船', detail)
        self.assertIn('自动预览', detail)
        for item in data['missing']:
            if item['code'] in ('reference_line', 'flow_direction', 'time_origin'):
                self.assertEqual(item['action']['route'], '/river#river-alignment')

    def test_unconfirmed_alignment_points_to_missing_flow_and_origin(self):
        load_sample_into(self.session, 'S04')
        warning_id = self.warning_ids()[0]
        alignment = confirmed_alignment('S04')
        alignment['confirmed'] = False
        alignment['model_origin'] = '2026-10-24T09:00:00'
        self.session.river_ui['alignment'] = alignment
        response = self.preview(warning_id)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        codes = [item['code'] for item in data['missing']]
        self.assertIn('flow_direction', codes)
        self.assertIn('time_origin', codes)
        self.assertNotIn('reference_line', codes)
        self.assertFalse(data['reference']['direction_confirmed'])
        self.assertIn('尚未', data['reference']['direction_basis'])
        whole = json.dumps(data, ensure_ascii=False)
        for phrase in ('参考线桩号换算仅基于用户确认参考线', '参考线桩号换算仅为用户确认参考线换算',
                       '方向依据用户确认', '按用户确认参考线投影', '用户确认的参考线上游→下游'):
            self.assertNotIn(phrase, whole)
        self.assertEqual(data['warning_position']['status'], 'geometry_only')
        self.assertIsNone(data['warning_position']['chainage_m'])
        for candidate in data['candidates']:
            self.assertEqual(candidate['direction']['status'], 'unknown')
            self.assertIn('船行方向', candidate['direction']['basis'])
            self.assertEqual(candidate['reference_line']['status'], 'geometry_only')
            self.assertIsNone(candidate['reference_line']['chainage_m'])
            self.assertIsNone(candidate['chainage_conversion']['value_m'])
            self.assertIn('尚未由用户确认', candidate['chainage_conversion']['basis'])
            serialized = json.dumps(candidate, ensure_ascii=False)
            self.assertNotIn('方向依据用户确认', serialized)
            self.assertNotIn('按用户确认参考线投影', serialized)
            self.assertIn('未声明时区', ' '.join(candidate['time_reachability']['reasons']))
            self.assertIn('流向待用户确认', candidate['unknowns'])
            self.assertIn('参考线方向未确认', ' '.join(candidate['unknowns']))

    def test_near_branch_points_pending_far_point_excluded_and_source_fields_preserved(self):
        build_linear_session(self.session)
        self.assertFalse(_is_synthetic(self.session)[0])
        upstream_lat, upstream_lon = 0.0, 0.003
        near_lat, near_lon = 25. / 111195., 0.003
        far_lat, far_lon = 60. / 111195., 0.004
        gcj_lat, gcj_lon = wgs84_to_gcj02(0.0, 0.002)
        csv_text = (
            '名称,类型,纬度,经度,坐标系,主要污染物,数据来源,数据日期,来源链接,人工确认\n'
            f'上游主槽点,用户标记,{upstream_lat},{upstream_lon},WGS84,氨氮,现场标记,2026-01-03,https://example.invalid/up,是\n'
            f'近距支流点,排口,{near_lat},{near_lon},WGS84,氨氮,用户提供,2026-01-04,,否\n'
            f'外点,排口,{far_lat},{far_lon},WGS84,氨氮,用户提供,2026-01-04,,否\n'
            f'GCJ候选,排口,{gcj_lat:.8f},{gcj_lon:.8f},GCJ-02,氨氮,商业地图抄录,2026-01-05,https://example.invalid/poi,是\n'
            f'某企业,企业,0.0,0.002,WGS84,氨氮,名录线索,2026-01-06,https://example.invalid/ent,否\n'
            '某许可,许可证,,,,许可线索,2026-01-07,,否\n'
        )
        response = self.preview(0, candidates_csv=csv_text)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        names = [item['name'] for item in data['candidates']]
        self.assertEqual(names, ['上游主槽点', '近距支流点', '外点', 'GCJ候选'])
        self.assertNotIn('某企业', names)
        self.assertNotIn('某许可', names)
        by_name = {item['name']: item for item in data['candidates']}
        near = by_name['近距支流点']
        self.assertEqual(near['screen_status'], 'pending_verification')
        self.assertEqual(near['same_reach']['status'], 'pending_verification')
        self.assertTrue(20 <= near['reference_line']['distance_to_reference_m'] <= 30)
        text = ' '.join(near['same_reach']['reasons'])
        self.assertIn('支流', text)
        self.assertIn('不能仅凭', text)
        self.assertIn('待核实', text)
        self.assertNotIn('matched', json.dumps(near, ensure_ascii=False))
        far = by_name['外点']
        self.assertEqual(far['screen_status'], 'excluded')
        self.assertEqual(far['same_reach']['status'], 'excluded')
        self.assertTrue(55 <= far['reference_line']['distance_to_reference_m'] <= 65)
        self.assertIn('超出', ' '.join(far['failed_reasons']))
        main = by_name['上游主槽点']
        self.assertEqual(main['direction']['status'], 'upstream')
        self.assertEqual(main['same_reach']['status'], 'pending_verification')
        self.assertEqual(main['source'], '现场标记')
        self.assertEqual(main['data_date'], '2026-01-03')
        self.assertEqual(main['source_link'], 'https://example.invalid/up')
        self.assertEqual(main['coordinate_system'], 'WGS84')
        self.assertTrue(main['manual_confirmation']['confirmed'])
        self.assertIn('未独立核验', main['manual_confirmation']['label'])
        self.assertIs(main['chainage_conversion']['confirmed'], False)
        self.assertIn('不', main['chainage_conversion']['notice'])
        self.assertEqual(main['time_reachability']['status'], 'pending_verification')
        self.assertGreater(main['time_reachability']['minimum_travel_min'], 0)
        self.assertIn('2026-01-03', main['original_fields']['数据日期'])
        gcj = by_name['GCJ候选']
        self.assertEqual(gcj['coordinate_system'], 'GCJ-02')
        self.assertTrue(gcj['coordinate_conversion']['converted'])
        self.assertIn('GCJ-02', gcj['coordinate_conversion']['note'])
        self.assertLess(abs(gcj['coordinates_wgs84'][0]), 1e-6)
        self.assertLess(abs(gcj['coordinates_wgs84'][1] - 0.002), 2e-4)
        lead_names = [item['name'] for item in data['leads']]
        self.assertIn('某企业', lead_names)
        self.assertIn('某许可', lead_names)
        for lead in data['leads']:
            self.assertIs(lead['used_as_candidate'], False)
            self.assertIs(lead['coordinates_projected_to_chainage'], False)
            self.assertIsNone(lead['chainage'])
        permit = next(item for item in data['leads'] if item['name'] == '某许可')
        self.assertIsNone(permit['original_coordinates'])
        self.assertIsNone(permit['coordinates_wgs84'])
        self.assertIn('缺少坐标', permit['reason'])
        enterprise = next(item for item in data['leads'] if item['name'] == '某企业')
        self.assertEqual(enterprise['coordinate_system'], 'WGS84')
        self.assertIn('不把企业', enterprise['reason'])

    def test_synthetic_redacts_user_real_looking_candidates_even_with_configured_keys(self):
        load_sample_into(self.session, 'S04')
        self.session.river_ui['alignment'] = confirmed_alignment('S04')
        warning_id = self.warning_ids()[0]
        unique_lat, unique_lon = 30.123456, 104.123456
        csv_text = (
            '名称,类型,纬度,经度,坐标系,数据来源,数据日期,来源链接,人工确认\n'
            f'真实感企业A,企业,{unique_lat},{unique_lon},WGS84,用户提供,2026-01-01,https://example.invalid/a,是\n'
            f'真实感排口B,排口,30.123457,104.123457,WGS84,用户提供,2026-01-01,https://example.invalid/b,是\n'
            '受控测试位置C,仿真测试位置,30.648,104.070,GCJ-02,用户提供,,,是\n'
        )
        with patch('requests.get', side_effect=AssertionError('external HTTP forbidden')), \
             patch('requests.Session.request', side_effect=AssertionError('external HTTP forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.trace_engine.multi_source_trace',
                   side_effect=AssertionError('external trace forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.source_prediction.predict_sources',
                   side_effect=AssertionError('enterprise prediction forbidden')), \
             patch('water_quality_mcp.src.water_quality_mcp.config.resolve_api_key',
                   return_value='configured-key-for-controlled-test'):
            response = self.preview(warning_id, candidates_csv=csv_text)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        raw_text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn('真实感企业A', raw_text)
        self.assertNotIn('真实感排口B', raw_text)
        self.assertNotIn('30.123456', raw_text)
        self.assertNotIn('104.123456', raw_text)
        self.assertNotIn('30.123457', raw_text)
        self.assertNotIn('https://example.invalid/a', raw_text)
        self.assertNotIn('https://example.invalid/b', raw_text)
        self.assertNotIn('受控测试位置C', raw_text)
        self.assertTrue(all(c['source_kind'] == 'synthetic_test_position' for c in data['candidates']))
        self.assertTrue(any(c['name'].startswith('用户提供的仿真测试位置 #') for c in data['candidates']))
        self.assertEqual(len(data['leads']), 2)
        for lead in data['leads']:
            self.assertEqual(lead['status'], 'excluded_synthetic')
            self.assertEqual(lead['source_kind'], 'excluded_user_lead')
            self.assertIsNone(lead['coordinates'])
            self.assertIs(lead['used_as_candidate'], False)
            self.assertIs(lead['fields_redacted'], True)
            self.assertEqual(lead['excluded_input_count'], 1)
            self.assertNotIn('input_type', lead)
            self.assertNotIn('source', lead)
            self.assertIn('用户', lead['reason'])

    def test_selected_warning_identity_and_request_scope_are_verified(self):
        load_sample_into(self.session, 'S04')
        self.session.river_ui['alignment'] = confirmed_alignment('S04')
        warning_ids = self.warning_ids()
        warning_id = warning_ids[0]
        non_warning = next(i for i in range(min(200, len(self.session.df)))
                           if i not in set(warning_ids))
        self.assertEqual(self.preview(non_warning).status_code, 409)
        self.assertEqual(self.preview(len(self.session.df)).status_code, 404)
        valid = self.preview(warning_id).json()
        self.assertEqual(valid['warning']['sample_id'], warning_id)
        self.assertEqual(valid['scope']['warning']['record_id'], valid['warning']['record_id'])
        other = self.preview(warning_ids[1]).json()
        self.assertNotEqual(other['scope']['warning']['record_id'], valid['scope']['warning']['record_id'])
        self.assertEqual(self.preview(warning_id, project_id='another-project').status_code, 409)
        self.assertEqual(self.preview(warning_id, analysis_revision=self.session.analysis_revision + 1).status_code, 409)
        self.assertEqual(self.preview(warning_id, results_revision=self.session.results_revision + 1).status_code, 409)
        before = valid['scope']['data_version']
        self.session.df.iloc[warning_id, self.session.df.columns.get_loc('ammonia_nitrogen')] += 0.1
        after = self.preview(warning_id).json()
        self.assertNotEqual(after['scope']['data_version'], before)
        if self.session.river_ui.get('alignment'):
            fp_before = after['scope']['alignment_fingerprint']
            self.session.river_ui['alignment']['reference_note'] = '参考线已修改'
            changed_fp = self.preview(warning_id).json()['scope']['alignment_fingerprint']
            self.assertNotEqual(changed_fp, fp_before)

    def test_all_synthetic_samples_follow_same_isolation_and_no_external_calls(self):
        for sample_id in ('S01', 'S02', 'S03', 'S04', 'S05', 'S06'):
            with self.subTest(sample_id=sample_id):
                STORE.drop(self.sid)
                self.sid = self.client.get('/api/session').headers['X-Session-Id']
                self.headers = {'X-Session-Id': self.sid}
                self.session = STORE.get(self.sid)
                load_sample_into(self.session, sample_id)
                self.assertTrue(_is_synthetic(self.session)[0])
                self.assertTrue(self.session.df.attrs['sample_meta']['data_kind'] == 'synthetic')
                self.session.river_ui['alignment'] = confirmed_alignment(sample_id)
                ids = self.warning_ids()
                csv_text = ('名称,类型,纬度,经度,坐标系,数据来源,数据日期\n'
                            '真实感企业A,企业,30.123456,104.123456,WGS84,用户提供,2026-01-01\n')
                with patch('requests.get', side_effect=AssertionError('external HTTP forbidden')), \
                     patch('requests.Session.request', side_effect=AssertionError('external HTTP forbidden')), \
                             patch('water_quality_mcp.src.water_quality_mcp.trace_engine.multi_source_trace',
                           side_effect=AssertionError('external trace forbidden')), \
                     patch('water_quality_mcp.src.water_quality_mcp.source_prediction.predict_sources',
                           side_effect=AssertionError('enterprise prediction forbidden')), \
                     patch('water_quality_mcp.src.water_quality_mcp.config.resolve_api_key',
                           return_value='configured-key-for-controlled-test'):
                    if not ids:
                        response = self.preview(0, candidates_csv=csv_text)
                        self.assertEqual(response.status_code, 409, response.text)
                        continue
                    response = self.preview(ids[0], candidates_csv=csv_text)
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                self.assertTrue(data['synthetic'])
                text = json.dumps(data, ensure_ascii=False)
                self.assertNotIn('真实感企业A', text)
                self.assertNotIn('30.123456', text)
                self.assertTrue(all(c['source_kind'] == 'synthetic_test_position' for c in data['candidates']))
                self.assertFalse(data['reference']['sample_time_declared'])

    def test_synthetic_free_text_markers_are_not_echoed_from_any_column(self):
        load_sample_into(self.session, 'S04')
        self.session.river_ui['alignment'] = confirmed_alignment('S04')
        warning_id = self.warning_ids()[0]
        markers = {
            '名称': 'MARK_NAME_7f1a', '类型': 'MARK_TYPE_7f1a企业',
            '坐标系': 'MARK_CRS_7f1a', '主要污染物': 'MARK_POLLUTANT_7f1a',
            '数据来源': 'MARK_SOURCE_7f1a', '数据日期': 'MARK_DATE_7f1a',
            '来源链接': 'https://example.invalid/MARK_LINK_7f1a',
            '人工确认': 'MARK_CONFIRM_7f1a', '说明': 'MARK_NOTE_7f1a',
        }
        markers2 = {key: value.replace('7f1a', '8b2c') for key, value in markers.items()}
        markers3 = {key: value.replace('7f1a', '9c3d') for key, value in markers.items()}
        header = '名称,类型,纬度,经度,坐标系,主要污染物,数据来源,数据日期,来源链接,人工确认,说明'
        def row_text(data, lat, lon):
            return ','.join([data['名称'], data['类型'], f'{lat}', f'{lon}', data['坐标系'],
                             data['主要污染物'], data['数据来源'], data['数据日期'],
                             data['来源链接'], data['人工确认'], data['说明']])
        csv_text = '\n'.join([
            header,
            row_text(markers, 30.111111, 104.111111),
            row_text(markers2, 30.222222, 104.222222),
            row_text({**markers3, '类型': 'MARK_TYPE3_9c3d仿真测试位置'}, 30.333333, 104.333333),
        ])
        response = self.preview(warning_id, candidates_csv=csv_text)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        raw_text = json.dumps(data, ensure_ascii=False)
        all_markers = [value for mapping in (markers, markers2, markers3) for value in mapping.values()]
        for marker in all_markers:
            self.assertNotIn(marker, raw_text)
        for token in ('30.111111', '104.111111', '30.222222', '104.222222'):
            self.assertNotIn(token, raw_text)
        self.assertEqual(len(data['leads']), 2)
        for lead in data['leads']:
            self.assertEqual(lead['name'], '用户提供的非仿真线索（仿真模式不采用）')
            self.assertIs(lead['fields_redacted'], True)
            self.assertIsNone(lead['coordinates'])
            self.assertEqual(set(lead), {
                'candidate_id', 'source_kind', 'name', 'status', 'reason',
                'used_as_candidate', 'coordinates', 'fields_redacted', 'excluded_input_count'})
        user_test = next(c for c in data['candidates']
                         if c['candidate_id'].startswith('user-test-'))
        self.assertEqual(user_test['name'], '用户提供的仿真测试位置 #3（自由文本字段已省略）')
        self.assertEqual(user_test['original_fields'], {})
        self.assertIsNone(user_test['source_link'])
        self.assertIsNone(user_test['data_date'])
        self.assertEqual(user_test['pollutants'], '')
        self.assertEqual(user_test['coordinate_system'], '未声明')
        self.assertIn('自由文本字段已脱敏省略', user_test['source'])

    def test_candidate_input_digest_binds_csv_snapshot(self):
        load_sample_into(self.session, 'S04')
        self.session.river_ui['alignment'] = confirmed_alignment('S04')
        warning_id = self.warning_ids()[0]
        csv_a = '名称,类型,纬度,经度\n测试位置甲,仿真测试位置,30.648,104.07'
        csv_b = '名称,类型,纬度,经度\n测试位置乙,仿真测试位置,30.648,104.071'
        first = self.preview(warning_id, candidates_csv=csv_a).json()
        second = self.preview(warning_id, candidates_csv=csv_b).json()
        self.assertEqual(first['scope']['candidate_input_digest'],
                         hashlib.sha256(csv_a.encode('utf-8')).hexdigest())
        self.assertEqual(second['scope']['candidate_input_digest'],
                         hashlib.sha256(csv_b.encode('utf-8')).hexdigest())
        self.assertNotEqual(first['scope']['candidate_input_digest'],
                            second['scope']['candidate_input_digest'])
        self.assertEqual(self.preview(warning_id).json()['scope']['candidate_input_digest'],
                         hashlib.sha256(b'').hexdigest())
        good = self.preview(warning_id, candidates_csv=csv_a,
            candidate_input_digest=hashlib.sha256(csv_a.encode('utf-8')).hexdigest())
        self.assertEqual(good.status_code, 200, good.text)
        bad = self.preview(warning_id, candidates_csv=csv_a,
            candidate_input_digest=hashlib.sha256(csv_b.encode('utf-8')).hexdigest())
        self.assertEqual(bad.status_code, 422)
        self.assertIn('摘要与内容不一致', bad.json()['detail'])

    def test_preview_uses_session_lock_and_rejects_concurrent_mutation_without_mixed_state(self):
        load_sample_into(self.session, 'S04')
        self.session.river_ui['alignment'] = confirmed_alignment('S04')
        warning_id = self.warning_ids()[0]
        # Hold the same operation_lock used by project/data/river write routes.
        acquired = self.session.operation_lock.acquire(blocking=False)
        self.assertTrue(acquired)
        try:
            busy = self.preview(warning_id)
            self.assertEqual(busy.status_code, 409, busy.text)
            self.assertEqual(busy.json()['detail'], '当前会话正在处理任务，请完成后再重试')
            self.assertEqual(busy.headers.get('X-Session-Conflict'), 'busy')
        finally:
            self.session.operation_lock.release()
        ok = self.preview(warning_id)
        self.assertEqual(ok.status_code, 200, ok.text)
        # Simulate a project switch/update under exclusive lock while previews are attempted.
        before = (self.session.project_id or None, self.session.analysis_revision,
                  self.session.results_revision)
        started = threading.Event()
        switched = {'done': False}
        def writer():
            with self.session.operation_lock:
                started.set()
                time.sleep(0.2)
                self.session.project_id = 'project-switched'
                self.session.analysis_revision += 1
                self.session.results_revision += 1
                self.session.df = self.session.df.copy(deep=True)
            switched['done'] = True
        thread = threading.Thread(target=writer)
        thread.start()
        self.assertTrue(started.wait(2))
        statuses, details = [], []
        while thread.is_alive():
            response = self.preview(warning_id)
            statuses.append(response.status_code)
            self.assertNotEqual(response.status_code, 500, response.text)
            if response.status_code == 409:
                detail = response.json().get('detail')
                details.append(detail)
                self.assertIn(detail, ('当前会话正在处理任务，请完成后再重试',
                                       '项目或数据版本已变化，请重新选择预警点。'))
        thread.join(5)
        self.assertTrue(switched['done'])
        self.assertIn(409, statuses)
        self.assertNotIn(500, statuses)
        # Old scope is rejected after switch; new scope reads a consistent snapshot.
        old_body = {'sample_id': warning_id, 'project_id': before[0],
                    'analysis_revision': before[1], 'results_revision': before[2]}
        old_scope = self.client.post('/api/trace/source-candidates', headers=self.headers, json=old_body)
        self.assertEqual(old_scope.status_code, 409)
        new_scope = self.preview(warning_id)
        self.assertEqual(new_scope.status_code, 200, new_scope.text)
        data = new_scope.json()
        self.assertEqual(data['scope']['project_id'], 'project-switched')
        self.assertEqual(data['scope']['analysis_revision'], before[1] + 1)
        self.assertEqual(data['scope']['results_revision'], before[2] + 1)
        self.assertEqual(data['scope']['warning']['sample_id'], warning_id)

    def test_tidal_hydro_result_is_not_used_for_time_reachability_estimate(self):
        build_linear_session(self.session)
        self.session.river_state.hydro_result.params['tidal_amplitude_m'] = 0.3
        csv_text = ('名称,类型,纬度,经度,坐标系,数据来源\n'
                    '上游主槽点,用户标记,0.0,0.003,WGS84,现场标记\n')
        response = self.preview(0, candidates_csv=csv_text)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertFalse(data['model']['steady_hydro'])
        self.assertFalse(data['model']['time_reachability_supported'])
        candidate = data['candidates'][0]
        self.assertEqual(candidate['direction']['status'], 'upstream')
        self.assertEqual(candidate['time_reachability']['status'], 'unknown')
        self.assertIsNone(candidate['time_reachability']['minimum_travel_min'])
        self.assertIn('潮汐', candidate['time_reachability']['basis'])
        self.assertIn('非恒定/潮汐水动力不用于时间可达性估算', candidate['unknowns'])

    def test_trace_map_marks_warning_samples_for_selection_snapshot(self):
        load_sample_into(self.session, 'S04')
        response = self.client.get('/api/charts/trace-map', headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        payload = response.json()
        warnings = [s for s in payload['samples'] if s.get('warning')]
        self.assertTrue(warnings)
        warning_ids = set(self.warning_ids())
        self.assertEqual({s['id'] for s in warnings}, warning_ids & {s['id'] for s in payload['samples']})
        self.assertEqual({item['id'] for item in payload['warnings']}, warning_ids)
        self.assertTrue(all(item['located'] for item in payload['warnings']))
        for sample in payload['samples']:
            self.assertIsInstance(sample.get('warning'), bool)
            if sample['warning']:
                detail = sample['warning_detail']
                self.assertIn('severity_label', detail)
                self.assertIn('black_score', detail)
                self.assertIn('nemerow_raw', detail)
                self.assertIn('cluster_id', detail)
        chosen = warnings[0]
        preview = self.preview(chosen['id']).json()
        self.assertEqual(preview['warning']['sample_id'], chosen['id'])
        self.assertEqual(preview['warning']['time'], chosen['time'])
        self.assertEqual(preview['warning']['coord'], chosen['coord'])
        self.assertEqual(preview['warning']['values']['ammonia_nitrogen'], chosen['values']['ammonia_nitrogen'])
        self.assertEqual(preview['warning']['values']['dissolved_oxygen'], chosen['values']['dissolved_oxygen'])
        self.assertTrue(preview['warning']['is_warning'])
    def test_warning_summaries_include_unlocated_warning_without_fake_coordinates(self):
        from backend.source_candidates import warning_summaries
        df = pd.DataFrame({
            'datetime': [pd.Timestamp('2026-01-01 09:00'), pd.Timestamp('2026-01-01 09:05')],
            'latitude': [0.0, None], 'longitude': [0.0, None],
        })
        black = pd.DataFrame([
            {'severity_label': '重度预警', 'severity': 'severe', 'black_score': 4.0,
             'nemerow_raw': 4.0, 'cluster_id': -1},
        ], index=[1])
        summaries = warning_summaries(df, black)
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0]['id'], 1)
        self.assertIsNone(summaries[0]['coord'])
        self.assertIs(summaries[0]['located'], False)
        self.assertEqual(summaries[0]['grade'], '重度预警')

if __name__ == '__main__':
    unittest.main()
