"""阶段A：离线候选清单与缺参引导（只读、无外部查询、无模型计算、无保存）。

候选只来自明确输入：用户提供且有坐标的候选/标记、明确标为仿真的测试位置；
企业/POI/许可证/名录等只作资料线索，不投影为排口、不换算桩号。
参考线方向只来自用户已确认的 alignment（船行方向与 playback_reference 不作流向）。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import csv
import hashlib
import io
import json
import math
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from river_model.cruise_alignment import project_points, reference_geometry
from water_quality_mcp.src.water_quality_mcp.data_quality import coordinate_mask, observed_mask
from water_quality_mcp.src.water_quality_mcp.detection_support import DETECTION_VERSION
from water_quality_mcp.src.water_quality_mcp.evidence import EVIDENCE_VERSION
from water_quality_mcp.src.water_quality_mcp.geo_tools import gcj02_to_wgs84
from .question_context import _safe
from .report_evidence import _digest

MODULE_VERSION = 'source-candidates-v1'
MAX_CSV_TEXT = 30000
MAX_CSV_ROWS = 100
STRICT_CORRIDOR_M = 10.0
SYNTHETIC_FRACTIONS = (('A', 0.25), ('B', 0.65))
METRICS = ('ammonia_nitrogen', 'dissolved_oxygen', 'cod', 'turbidity', 'ph')


class CandidateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    sample_id: int = Field(ge=0)
    project_id: str | None = Field(None, max_length=100)
    analysis_revision: int = Field(ge=0)
    results_revision: int = Field(ge=0)
    candidates_csv: str | None = Field(None, max_length=MAX_CSV_TEXT)
    candidate_input_digest: str | None = Field(None, pattern=r'^[0-9a-f]{64}$')


def _sha256_text(value):
    return hashlib.sha256((value or '').encode('utf-8')).hexdigest()


def _num(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _text(value, limit):
    text = str('' if value is None else value).strip()
    return text[:limit]


def _positive(value, default):
    number = _num(value)
    return number if number is not None and number > 0 else default


def _nonnegative(value, default):
    number = _num(value)
    return number if number is not None and number >= 0 else default


def _is_synthetic(session):
    df = session.df
    meta = df.attrs.get('sample_meta') if df is not None and isinstance(df.attrs, dict) else None
    identity = session.data_identity
    synthetic = bool(identity.get('kind') == 'synthetic'
                     or (isinstance(meta, dict) and meta.get('data_kind') == 'synthetic'))
    return synthetic, identity, meta if isinstance(meta, dict) else None


def _sample_time_state(session):
    df = session.df
    if df is None or 'datetime' not in df.columns:
        return {'status': 'unavailable', 'declared': False,
                'notice': '监测数据缺少可解析的采样时间，时间信息待核实。'}
    try:
        stamps = pd.to_datetime(df['datetime'], errors='coerce')
    except (TypeError, ValueError, OverflowError):
        return {'status': 'unparseable', 'declared': False,
                'notice': '监测数据时间无法解析，不能当作已确认时间。'}
    if isinstance(stamps.dtype, pd.DatetimeTZDtype):
        return {'status': 'declared_aware', 'declared': True,
                'notice': '监测表时间包含明确时区/偏移。'}
    if bool(stamps.notna().any()):
        return {'status': 'undeclared_naive', 'declared': False,
                'notice': ('监测表时间为无时区本地时间字符串，样例/文件未声明时区；'
                           '不能自动当作已确认时间，需人工核对监测时区与模拟时间原点。')}
    return {'status': 'unparseable', 'declared': False,
            'notice': '监测数据时间无法解析，不能当作已确认时间。'}


def _detection_outdated(session):
    try:
        evidence = json.loads(session.black_spots_json or '{}')
    except (TypeError, ValueError):
        return True
    return (not isinstance(evidence, dict)
            or evidence.get('算法版本') != DETECTION_VERSION
            or evidence.get('证据版本') != EVIDENCE_VERSION)


def warning_rows_by_position(df, black):
    """把黑臭筛查预警行映射回当前 df 的位置下标（采样点 id）。

    优先使用加载器保留的 __input_record_id；旧数据回退到索引标签匹配。
    只做只读映射，不修改 DataFrame。
    """
    out = {}
    if df is None or black is None or not isinstance(black, pd.DataFrame) or black.empty:
        return out
    if '__input_record_id' in df.columns and '__input_record_id' in black.columns:
        lookup = {}
        for _, row in black.iterrows():
            key = row.get('__input_record_id')
            if pd.isna(key):
                continue
            lookup.setdefault(int(key), row.to_dict())
        for pos in range(len(df)):
            key = df.iloc[pos].get('__input_record_id')
            if pd.notna(key) and int(key) in lookup:
                out[pos] = lookup[int(key)]
        return out
    positions = {}
    for pos, label in enumerate(df.index):
        positions.setdefault(label, []).append(pos)
    for label, row in black.iterrows():
        for pos in positions.get(label, []):
            out.setdefault(pos, row.to_dict())
    return out


def warning_summaries(df, black):
    """全部预警点的轻量列表（含无有效GPS点），供简单版预警选择入口使用。"""
    rows = warning_rows_by_position(df, black)
    if not rows:
        return []
    try:
        located = coordinate_mask(df).to_numpy(dtype=bool)
    except (TypeError, ValueError):
        located = np.zeros(len(df), dtype=bool)
    out = []
    for pos in sorted(rows):
        if pos < 0 or pos >= len(df):
            continue
        row = df.iloc[pos]
        info = rows[pos]
        lat = lon = None
        if pos < len(located) and located[pos]:
            lat, lon = _num(row.get('latitude')), _num(row.get('longitude'))
            if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                lat = lon = None
        when = row.get('datetime')
        try:
            when_text = None if when is None or pd.isna(when) else str(when)
        except (TypeError, ValueError):
            when_text = None
        detail = {
            'severity_label': _text(info.get('severity_label'), 40),
            'black_score': _num(info.get('black_score')),
            'nemerow_raw': _num(info.get('nemerow_raw')),
            'cluster_id': int(info['cluster_id']) if pd.notna(info.get('cluster_id')) else None,
        }
        out.append({
            'id': int(pos), 'time': when_text,
            'coord': [lat, lon] if lat is not None else None,
            'grade': detail['severity_label'], 'severity': _text(info.get('severity'), 40),
            'located': lat is not None,
            'warning_detail': detail,
        })
    return out


def _warning_snapshot(session, sample_id):
    df = session.df
    black = session.black_spots
    if df is None or len(df) == 0:
        raise HTTPException(409, '请先载入监测数据并运行基础筛查。')
    if black is None:
        raise HTTPException(409, '请先运行基础筛查并选择预警记录。')
    if _detection_outdated(session):
        raise HTTPException(409, '当前检测使用旧版证据口径或已过期，请重新运行基础筛查后再查看候选。')
    if sample_id >= len(df):
        raise HTTPException(404, '当前数据没有该采样点。')
    rows = warning_rows_by_position(df, black)
    warning_row = rows.get(sample_id)
    if warning_row is None:
        raise HTTPException(409, '所选采样点不是当前黑臭筛查预警记录，请重新选择预警点。')
    row = df.iloc[sample_id]
    located = bool(coordinate_mask(df).iloc[sample_id])
    lat = _num(row.get('latitude')) if located else None
    lon = _num(row.get('longitude')) if located else None
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        lat = lon = None
    values = {}
    for key in METRICS:
        if key not in df.columns:
            values[key] = None
            continue
        single = df.iloc[[sample_id]]
        value = _num(row.get(key))
        if key in ('ammonia_nitrogen', 'dissolved_oxygen'):
            observed = bool(observed_mask(single, key).iloc[0])
        else:
            flag = row.get('__observed_' + key)
            observed = value is not None if flag is None or pd.isna(flag) else bool(flag)
        values[key] = value if observed and value is not None else None
    when = row.get('datetime')
    try:
        when_text = None if when is None or pd.isna(when) else str(when)
    except (TypeError, ValueError):
        when_text = None
    input_id = row.get('__input_record_id')
    record_id = int(input_id) if pd.notna(input_id) else int(sample_id) + 1
    return {
        'sample_id': int(sample_id),
        'record_id': record_id,
        'label': f'采样点 #{int(sample_id) + 1}',
        'time': when_text,
        'coord': [lat, lon] if lat is not None and lon is not None else None,
        'coordinate_system': 'WGS84',
        'values': values,
        'grade': _text(warning_row.get('severity_label'), 40),
        'severity': _text(warning_row.get('severity'), 40),
        'black_score': _num(warning_row.get('black_score')),
        'nemerow_raw': _num(warning_row.get('nemerow_raw')),
        'cluster_id': int(warning_row['cluster_id']) if pd.notna(warning_row.get('cluster_id')) else None,
        'is_warning': True,
        'source': '当前黑臭筛查点级预警记录（原始有效观测）',
    }


def _model_state(session):
    state = session.river_state
    present = state is not None
    initialized = bool(present and getattr(state, 'model_initialized', False))
    has_hydro = bool(present and state.has_hydro())
    has_wq = bool(present and state.has_wq())
    length_m = None
    velocity = None
    velocity_source = None
    tidal = None
    steady_hydro = False
    if present and getattr(state, 'config', None) is not None:
        length_m = _num(getattr(state.config, 'length_m', None))
    if present and has_hydro:
        params = getattr(state.hydro_result, 'params', {}) or {}
        tidal = _num(params.get('tidal_amplitude_m'))
        steady_hydro = tidal is not None and abs(tidal) <= 1e-12
        if steady_hydro:
            try:
                arr = np.asarray(state.hydro_result.velocity, dtype=float)
                finite = arr[np.isfinite(arr) & (arr > 0)]
                if finite.size:
                    velocity = float(finite.mean())
                    velocity_source = '已有恒定流水动力结果平均流速'
            except (TypeError, ValueError):
                velocity = None
        else:
            velocity_source = '非恒定/潮汐水动力结果不用于阶段A时间可达性估算'
    wq_source = {'available': False, 'ready': False}
    if present and has_wq and getattr(state, 'wq_result', None) is not None:
        params = getattr(state.wq_result, 'params', {}) or {}
        try:
            grid = np.asarray(state.wq_result.chainage, dtype=float)
            times = np.asarray(state.wq_result.t, dtype=float)
        except (TypeError, ValueError):
            grid = np.array([], dtype=float)
            times = np.array([], dtype=float)
        source_chainage = _num(params.get('chainage_m'))
        source_load = _num(params.get('load_kg'))
        source_start = _num(params.get('source_start_h'))
        source_duration = _num(params.get('duration_min'))
        simulation_hours = _num(params.get('simulation_hours'))
        refinement = params.get('wq_refinement')
        ready = bool(
            params.get('source_mode') == 'single'
            and params.get('pollutant_type') in ('ammonia', 'cbod')
            and source_load is not None and source_load > 0
            and source_chainage is not None
            and source_start is not None and source_start >= 0
            and source_duration is not None and source_duration > 0
            and simulation_hours is not None and source_start < simulation_hours
            and grid.size > 0 and float(grid[0]) <= source_chainage <= float(grid[-1])
            and refinement in (1, 2, 4, 8)
        )
        wq_source = {
            'available': True,
            'ready': ready,
            'source_mode': params.get('source_mode'),
            'pollutant_type': params.get('pollutant_type'),
            'load_kg': source_load,
            'chainage_m': source_chainage,
            'source_start_h': source_start,
            'duration_min': source_duration,
            'simulation_hours': simulation_hours,
            'output_interval_s': _num(params.get('output_interval_s')),
            'wq_refinement': refinement if refinement in (1, 2, 4, 8) else None,
            'chainage_range': [float(grid[0]), float(grid[-1])] if grid.size else None,
            'time_range_h': [float(times[0]), float(times[-1])] if times.size else None,
        }
    return {
        'present': present,
        'initialized': initialized,
        'has_hydro': has_hydro,
        'has_wq': has_wq,
        'length_m': length_m,
        'tidal_amplitude_m': tidal,
        'steady_hydro': steady_hydro,
        'time_reachability_supported': bool(initialized and has_hydro and steady_hydro and velocity),
        'mean_velocity_mps': velocity,
        'velocity_source': velocity_source,
        'wq_source': wq_source,
    }


def _parse_origin(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = pd.Timestamp(value)
        if pd.isna(stamp) or stamp.tzinfo is None:
            return None
        return stamp
    except (TypeError, ValueError, OverflowError):
        return None


def _timezone_ok(value):
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        ZoneInfo(value)
        return True
    except (ValueError, ZoneInfoNotFoundError):
        return False


def _alignment_state(session):
    raw_ui = session.river_ui if isinstance(session.river_ui, dict) else {}
    raw = raw_ui.get('alignment')
    playback = raw_ui.get('playback_reference')
    configured = isinstance(raw, dict)
    raw = raw if configured else {}
    points = chainage = None
    length_m = None
    path_ok = False
    issues = []
    if configured:
        try:
            points, chainage = reference_geometry(raw.get('reference_path'))
            path_ok = True
            length_m = float(chainage[-1])
        except (ValueError, TypeError, KeyError):
            issues.append('已保存的参考线格式无效，请重新核对2~500个WGS84[纬度,经度]点。')
    confirmed = raw.get('confirmed') is True
    note = _text(raw.get('reference_note'), 500)
    origin = _parse_origin(raw.get('model_origin'))
    timezone = _text(raw.get('monitoring_timezone') or 'Asia/Shanghai', 80)
    timezone_ok = _timezone_ok(timezone)
    direction_confirmed = bool(path_ok and confirmed and note)
    max_distance_m = _positive(raw.get('max_distance_m'), 50.)
    ambiguity_m = _nonnegative(raw.get('ambiguity_m'), 5.)
    return {
        'raw': raw,
        'configured': configured,
        'path_ok': path_ok,
        'points': points,
        'chainage': chainage,
        'length_m': length_m,
        'confirmed': confirmed,
        'direction_confirmed': direction_confirmed,
        'reference_note': note or None,
        'model_origin': raw.get('model_origin') if origin is not None else None,
        'origin_ok': origin is not None,
        'monitoring_timezone': timezone,
        'timezone_ok': timezone_ok,
        'max_distance_m': max_distance_m,
        'ambiguity_m': ambiguity_m,
        'issues': issues,
        'has_playback_reference': isinstance(playback, dict),
        'fingerprint': _digest({'alignment': raw}) if configured else None,
    }


def _point_on_reference(points, chainage, fraction):
    target = float(chainage[-1]) * fraction
    lat = float(np.interp(target, chainage, points[:, 0]))
    unwrapped = np.unwrap(np.radians(points[:, 1]))
    lon = float((np.degrees(np.interp(target, chainage, unwrapped)) + 180.) % 360. - 180.)
    return [lat, lon]


def _project_one(coord, alignment):
    if not alignment['path_ok'] or coord is None:
        return {'status': 'unavailable', 'chainage_m': None, 'distance_m': None, 'ambiguous': None}
    try:
        x, error, ambiguous = project_points(
            np.asarray([coord], dtype=float), alignment['points'], alignment['ambiguity_m'])
        return {'status': 'projected', 'chainage_m': float(x[0]), 'distance_m': float(error[0]),
                'ambiguous': bool(ambiguous[0])}
    except (ValueError, TypeError, IndexError):
        return {'status': 'error', 'chainage_m': None, 'distance_m': None, 'ambiguous': None}


def _coord_system(value):
    text = _text(value, 40)
    folded = text.casefold().replace('_', '-')
    if not folded:
        return '未声明'
    if 'wgs' in folded:
        return 'WGS84'
    if 'gcj' in folded or '高德' in text:
        return 'GCJ-02'
    if 'bd' in folded or '百度' in text:
        return 'BD-09'
    return text


def _to_wgs84(lat, lon, coordinate_system):
    if lat is None or lon is None:
        return None, None, None
    if coordinate_system == 'WGS84':
        return lat, lon, '原始声明为WGS84，直接使用。'
    if coordinate_system == 'GCJ-02':
        wlat, wlon = gcj02_to_wgs84(lat, lon)
        return float(wlat), float(wlon), '原始坐标为GCJ-02（如商业地图POI），已用既有离线公式转换为WGS84；保留原始坐标。'
    if coordinate_system == 'BD-09':
        return None, None, 'BD-09暂不支持自动换算；不用于参考线桩号换算。'
    return None, None, '坐标系未声明或无法识别，不能与WGS84参考线换算，也不猜测转换。'


CANDIDATE_ALIASES = {
    '名称': ('名称', '企业名称', '排口名称', 'name', '名称/编号'),
    '类型': ('类型', '对象类型', '候选类型', 'type'),
    '纬度': ('纬度', 'lat', 'latitude'),
    '经度': ('经度', 'lon', 'lng', 'longitude'),
    '坐标系': ('坐标系', '坐标系统', 'coordinate_system', 'coord_system', 'crs'),
    '主要污染物': ('主要污染物', '污染物', '特征污染物', 'pollutants'),
    '数据来源': ('数据来源', '来源', 'source', '许可来源'),
    '数据日期': ('数据日期', '日期', 'date'),
    '来源链接': ('来源链接', '链接', 'url', 'link'),
    '人工确认': ('人工确认', '确认状态', 'confirmed', 'manual_confirmed'),
    '说明': ('说明', '备注', 'note', 'notes'),
}


def _map_header(fieldnames):
    by_name = {}
    for raw in fieldnames or ():
        name = str(raw).strip().lstrip('﻿')
        if name:
            by_name.setdefault(name.casefold(), raw)
    mapping = {}
    for target, aliases in CANDIDATE_ALIASES.items():
        for alias in aliases:
            actual = by_name.get(alias.casefold())
            if actual is not None:
                mapping[target] = actual
                break
    return mapping


def _truthy_confirmation(value):
    text = _text(value, 40).casefold()
    if text in ('是', 'true', '1', 'yes', 'y', '已确认', 'confirmed', '人工确认'):
        return True, '用户声明已人工确认（未独立核验）'
    if text in ('', '否', 'false', '0', 'no', 'n', '未确认', 'unconfirmed', '待核实'):
        return False, '未人工确认'
    return False, f'人工确认字段无法识别（{_text(value, 20)}），按未确认处理'


def _classify_input(raw_type):
    folded = (raw_type or '').casefold()
    if any(word in folded for word in ('测试位置', '仿真', 'synthetic', 'test position', 'test_position')):
        return 'synthetic_test_position'
    if any(word in folded for word in ('用户标记', '人工标记', 'marker')):
        return 'user_marker'
    if any(word in folded for word in ('排口', 'outfall')):
        return 'user_provided_outfall'
    return 'lead'


def parse_candidate_csv(text):
    """独立解析用户补充候选/线索，保留原始字段；不访问网络、不写会话。"""
    if not isinstance(text, str) or not text.strip():
        return []
    if len(text) > MAX_CSV_TEXT:
        raise ValueError(f'补充候选资料文本超过{MAX_CSV_TEXT}字符')
    reader = csv.DictReader(io.StringIO(text.lstrip('﻿')))
    mapping = _map_header(reader.fieldnames)
    if '名称' not in mapping:
        raise ValueError('补充候选资料CSV缺少“名称”列')
    rows = []
    for line, raw in enumerate(reader, start=2):
        if not any(str(value or '').strip() for value in raw.values()):
            continue
        if len(rows) >= MAX_CSV_ROWS:
            raise ValueError(f'补充候选资料最多{MAX_CSV_ROWS}条')
        name = _text(raw.get(mapping['名称']), 120)
        if not name:
            raise ValueError(f'第{line}行名称为空')
        raw_type = _text(raw.get(mapping.get('类型')) if '类型' in mapping else '', 40) or '未声明'
        lat_raw = str(raw.get(mapping.get('纬度')) or '').strip() if '纬度' in mapping else ''
        lon_raw = str(raw.get(mapping.get('经度')) or '').strip() if '经度' in mapping else ''
        lat = lon = None
        if lat_raw or lon_raw:
            lat, lon = _num(lat_raw), _num(lon_raw)
            if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError(f'第{line}行经纬度无效或越界')
            if abs(lat) < 1e-12 and abs(lon) < 1e-12:
                raise ValueError(f'第{line}行坐标(0,0)不是有效候选位置')
        coordinate_system = _coord_system(raw.get(mapping.get('坐标系')) if '坐标系' in mapping else '')
        confirmed, confirmation_label = _truthy_confirmation(
            raw.get(mapping.get('人工确认')) if '人工确认' in mapping else '')
        original_fields = {
            _text(header, 80) or f'列{index + 1}': _text(value, 400)
            for index, (header, value) in enumerate(raw.items())
            if str(header).strip()
        }
        rows.append({
            'name': name,
            'raw_type': raw_type,
            'candidate_kind': _classify_input(raw_type),
            'lat': lat,
            'lon': lon,
            'coordinate_system': coordinate_system,
            'manual_confirmed': confirmed,
            'confirmation_label': confirmation_label,
            'pollutants': _text(raw.get(mapping.get('主要污染物')) if '主要污染物' in mapping else '', 120),
            'source': _text(raw.get(mapping.get('数据来源')) if '数据来源' in mapping else '', 120) or '用户提供',
            'data_date': _text(raw.get(mapping.get('数据日期')) if '数据日期' in mapping else '', 40) or None,
            'source_link': _text(raw.get(mapping.get('来源链接')) if '来源链接' in mapping else '', 300) or None,
            'note': _text(raw.get(mapping.get('说明')) if '说明' in mapping else '', 300) or None,
            'original_fields': original_fields,
        })
    return rows


def _missing_actions(alignment, model, synthetic, time_state):
    missing = []
    if not alignment['path_ok']:
        detail = ('尚未保存用户核对的WGS84参考线，无法把候选换算为参考线桩号或判断上下游。'
                  + (' 当前仅有用于地图播放的候选航段/自动预览，它不是已确认流向或参考线。'
                     if alignment['has_playback_reference'] else ''))
        missing.append({
            'code': 'reference_line', 'field': 'river_ui.alignment.reference_path',
            'title': '缺少已确认的参考线', 'detail': detail, 'blocking': True,
            'action': {'label': '去配置参考线', 'route': '/river#river-alignment'},
        })
    if not alignment['direction_confirmed']:
        detail = ('参考线方向须由用户明确确认上游→下游并记录来源说明；'
                  '船的航行方向与自动预览航段不能代表水流方向，系统不会据此推断流向或桩号。')
        missing.append({
            'code': 'flow_direction', 'field': 'river_ui.alignment.confirmed',
            'title': '流向尚未确认', 'detail': detail, 'blocking': True,
            'action': {'label': '去核对流向与参考线', 'route': '/river#river-alignment'},
        })
    if not alignment['origin_ok'] or not alignment['timezone_ok']:
        missing.append({
            'code': 'time_origin', 'field': 'river_ui.alignment.model_origin',
            'title': '模拟时间原点或监测时区未确认',
            'detail': '需要带时区的模拟T=0绝对时间和有效IANA时区，用于时间可达性核对；未确认时只列出候选，不判断时间可达性。',
            'blocking': True,
            'action': {'label': '去核对模拟时间原点', 'route': '/river#river-alignment'},
        })
    if not time_state['declared']:
        missing.append({
            'code': 'sample_timezone', 'field': 'sample_meta.time_zone / river_ui.alignment.monitoring_timezone',
            'title': '样例/文件时间未声明时区',
            'detail': (time_state['notice']
                       + ' 配置中的监测时区仅作显示值，不视为样例时间已确认。'),
            'blocking': False,
            'action': {'label': '核对监测时区与时间原点', 'route': '/river#river-alignment'},
        })
    if not (model['initialized'] and model['has_hydro'] and model['mean_velocity_mps']):
        missing.append({
            'code': 'model_state', 'field': 'river_state.hydro_result',
            'title': '缺少已运行的河道水动力状态',
            'detail': '时间可达性需要已有模型流速；当前仍展示候选与待核实项，不运行新计算也不估算输移时间。',
            'blocking': False,
            'action': {'label': '去配置与水动力', 'route': '/river#river-hydrodynamics'},
        })
    return missing


def _branch_reason(distance, alignment, source_kind):
    if distance > STRICT_CORRIDOR_M:
        reason = (
            f'距参考线 {distance:.1f} m（在主容差 {alignment["max_distance_m"]:g} m 内，'
            f'但偏离主槽严格阈值 {STRICT_CORRIDOR_M:g} m）；可能位于支流口、对岸或为定位偏差。'
            '缺少河网/支流拓扑与入河连接核实，不能仅凭最近点投影认定同河段，同河段状态待核实。')
    else:
        reason = (
            f'距参考线 {distance:.1f} m；虽位于主槽附近，仍缺少河网拓扑、支流口与入河连接核实，'
            '不能仅凭投影确认同河段，同河段状态待核实。')
    if source_kind == 'synthetic_test_position':
        reason = ('仿真测试位置按参考线生成（非真实排口，不读取隐藏真值）；' + reason)
    return reason


def _screen_candidate(row, alignment, warning_position, model, synthetic, time_state):
    source_kind = row['source_kind']
    coordinate_system = row['coordinate_system']
    lat, lon = row['original_coordinates'] if row['original_coordinates'] else (None, None)
    wlat, wlon, conversion_note = _to_wgs84(lat, lon, coordinate_system)
    coordinates_wgs84 = [wlat, wlon] if wlat is not None and wlon is not None else None
    if source_kind == 'synthetic_test_position':
        confirmation = {
            'confirmed': False, 'status': 'synthetic_test_position',
            'label': '仿真测试位置（非真实排口，不表示人工核实排口）',
        }
    elif row['manual_confirmed']:
        confirmation = {'confirmed': True, 'status': 'user_declared_confirmed',
                        'label': row['confirmation_label']}
    else:
        confirmation = {'confirmed': False, 'status': 'unconfirmed', 'label': row['confirmation_label']}

    basis = []
    unknowns = []
    failures = []
    actions = []
    basis.append(f"来源：{row['source']}；类型：{row['type_label']}；数据日期：{row['data_date'] or '未提供'}")
    if row['source_link']:
        basis.append('来源链接已保存于原始字段。')
    if lat is not None:
        basis.append(f'坐标系：{coordinate_system}；原始坐标 [{lat:.6f}, {lon:.6f}]')
    else:
        basis.append('未提供坐标；不补造位置，不换算桩号。')
    if conversion_note:
        basis.append(conversion_note)

    geometry = {
        'status': 'unavailable', 'chainage_m': None, 'distance_to_reference_m': None,
        'ambiguous': None, 'basis': '缺少已确认参考线或有效WGS84坐标，无法换算桩号。',
    }
    same_reach = {'status': 'pending_verification', 'basis': '', 'reasons': []}
    direction = {'status': 'unknown', 'basis': '', 'reasons': []}
    time_reach = {'status': 'unknown', 'minimum_travel_min': None, 'basis': '', 'reasons': []}
    chainage_conversion = {
        'value_m': None, 'basis': '',
        'confirmed': False,
        'notice': '参考线换算值仅为候选核对参考，不是真实排口桩号，不会写入模型或项目参数。',
    }

    if coordinates_wgs84 is None:
        reason = conversion_note or '缺少有效WGS84坐标，不能投影到参考线。'
        geometry['basis'] = reason
        same_reach['reasons'] = [reason]
        direction['reasons'] = [reason]
        time_reach['reasons'] = [reason]
        unknowns.append('有效坐标/坐标系待核实')
        screen_status = 'pending_verification'
    elif not alignment['path_ok']:
        reason = '缺少用户确认的参考线与流向，不能换算桩号、判断同河段或上下游。'
        geometry['basis'] = reason
        same_reach['reasons'] = [reason]
        direction['reasons'] = [reason]
        time_reach['reasons'] = [reason]
        unknowns.extend(['参考线与流向待补', '同河段/支流拓扑待核实', '时间可达性待核实'])
        actions.append({'label': '去配置参考线与流向', 'route': '/river#river-alignment'})
        screen_status = 'pending_verification'
    else:
        projected = _project_one(coordinates_wgs84, alignment)
        if projected['status'] != 'projected':
            reason = '参考线投影失败，无法换算桩号或判断方向。'
            geometry['basis'] = reason
            same_reach['reasons'] = [reason]
            direction['reasons'] = [reason]
            time_reach['reasons'] = [reason]
            unknowns.append('参考线投影待核实')
            screen_status = 'pending_verification'
        else:
            distance = projected['distance_m']
            ambiguous = projected['ambiguous']
            chainage = projected['chainage_m']
            direction_ok = alignment['direction_confirmed']
            if not direction_ok:
                geometry.update({
                    'status': 'geometry_only', 'chainage_m': None,
                    'distance_to_reference_m': distance, 'ambiguous': ambiguous,
                    'basis': (f'仅按已保存参考线计算几何距离 {distance:.1f} m'
                              f'（配准容限 {alignment["max_distance_m"]:g} m，'
                              f'主槽严格阈值 {STRICT_CORRIDOR_M:g} m）；'
                              '参考线方向/来源尚未由用户确认，不生成可用于上下游比较的桩号。'),
                })
                chainage_conversion.update({
                    'value_m': None,
                    'basis': '参考线方向/来源尚未由用户确认，不输出方向桩号；仅保留到参考线的几何距离。',
                })
                basis.append(geometry['basis'])
                if ambiguous:
                    unknown = '参考线近邻存在多个可能几何投影位置（歧义），同河段与方向待核实。'
                    same_reach['status'] = 'pending_verification'
                    same_reach['reasons'] = [unknown]
                    unknowns.append(unknown)
                    screen_status = 'pending_verification'
                elif distance > alignment['max_distance_m']:
                    reason = (f'距参考线 {distance:.1f} m，超出已配置容限 {alignment["max_distance_m"]:g} m；'
                              '不能仅凭最近点投影视为同一河段，已排除出候选对照范围。')
                    same_reach['status'] = 'excluded'
                    same_reach['reasons'] = [reason]
                    failures.append(reason)
                    unknowns.append('疑似支流、对岸或其他河段，需现场核实')
                    screen_status = 'excluded'
                    actions.append({'label': '核实位置或重新提供主槽内候选', 'route': None})
                else:
                    branch_reason = _branch_reason(distance, alignment, source_kind)
                    same_reach['status'] = 'pending_verification'
                    same_reach['reasons'] = [branch_reason]
                    unknowns.append('同河段/支流口与入河连接待人工核实')
                    screen_status = 'pending_verification'
                    actions.append({'label': '现场核实是否为同一主槽及入河连接', 'route': None})
                why = '参考线方向/来源尚未由用户确认，不根据已保存参考线、船行方向或自动预览推断上下游。'
                direction.update({'status': 'unknown', 'basis': why, 'reasons': [why]})
                time_reach.update({'status': 'unknown', 'basis': '流向未确认，不估算时间可达性。',
                                   'reasons': ['流向未确认，不估算时间可达性。']})
                unknowns.extend(['流向待用户确认', '时间可达性待核实'])
                actions.append({'label': '去核对流向与参考线', 'route': '/river#river-alignment'})
                unknowns.append('参考线方向未确认，未生成可用于上下游比较的桩号')
            else:
                geometry.update({
                    'status': 'projected', 'chainage_m': chainage,
                    'distance_to_reference_m': distance, 'ambiguous': ambiguous,
                    'basis': (f'按用户确认参考线投影：累计桩号约 {chainage:.1f} m，'
                              f'距参考线 {distance:.1f} m（配准容限 {alignment["max_distance_m"]:g} m，'
                              f'主槽严格阈值 {STRICT_CORRIDOR_M:g} m），位置歧义={ambiguous}。'),
                })
                chainage_conversion.update({
                    'value_m': chainage,
                    'basis': ('沿用户确认参考线累计距离换算；方向依据用户确认的上游→下游，'
                              '未核实支流/入河连接，不作为真实排口桩号。'),
                })
                basis.append(geometry['basis'])
                if ambiguous:
                    unknown = '参考线近邻存在多个可能桩号（歧义），同河段与方向待核实。'
                    same_reach['status'] = 'pending_verification'
                    same_reach['reasons'] = [unknown]
                    direction['reasons'] = [unknown]
                    time_reach['reasons'] = [unknown]
                    unknowns.append(unknown)
                    screen_status = 'pending_verification'
                elif distance > alignment['max_distance_m']:
                    reason = (f'距参考线 {distance:.1f} m，超出已配置容限 {alignment["max_distance_m"]:g} m；'
                              '不能仅凭最近点投影视为同一河段，已排除出候选对照范围。')
                    same_reach['status'] = 'excluded'
                    same_reach['reasons'] = [reason]
                    direction['reasons'] = ['离参考线过远，不判断上下游。']
                    time_reach['reasons'] = ['离参考线过远，不估算时间可达性。']
                    failures.append(reason)
                    unknowns.append('疑似支流、对岸或其他河段，需现场核实')
                    screen_status = 'excluded'
                    actions.append({'label': '核实位置或重新提供主槽内候选', 'route': None})
                else:
                    branch_reason = _branch_reason(distance, alignment, source_kind)
                    same_reach['status'] = 'pending_verification'
                    same_reach['reasons'] = [branch_reason]
                    unknowns.append('同河段/支流口与入河连接待人工核实')
                    # Direction relative to selected warning along the user-confirmed reference.
                    if (alignment['direction_confirmed']
                            and warning_position.get('status') == 'projected'):
                        delta = float(warning_position['chainage_m']) - chainage
                        if delta > 1.0:
                            direction.update({
                                'status': 'upstream',
                                'basis': (f'参考线桩号 {chainage:.1f} m 小于预警点约 '
                                          f'{warning_position["chainage_m"]:.1f} m，位于上游（按用户确认的'
                                          '上游→下游假设；船行方向不代表水流方向）。'),
                            })
                        elif delta < -1.0:
                            direction.update({
                                'status': 'downstream',
                                'basis': (f'参考线桩号 {chainage:.1f} m 大于预警点约 '
                                          f'{warning_position["chainage_m"]:.1f} m，位于下游（按用户确认的'
                                          '上游→下游假设）。'),
                                'reasons': ['位于预警点下游，通常不能直接解释上游预警；需结合时间与输移假设核实。'],
                            })
                            failures.append('位于预警点下游，需核实时间与输移假设')
                        else:
                            direction.update({
                                'status': 'same_location',
                                'basis': '与预警点参考线桩号相近（差≤1 m），不推断上下游。',
                            })
                        unknowns.append('流向为用户确认假设，未独立现场核实')
                    else:
                        why = ('缺少已确认的上游→下游方向或时间原点，不根据船行方向/自动预览推断流向。'
                               if not alignment['direction_confirmed']
                               else '预警点无法可靠投影到已确认参考线，不能判断候选与预警点的上下游关系。')
                        direction.update({'status': 'unknown', 'basis': why,
                                          'reasons': [why]})
                        unknowns.append('流向或预警点投影待核实')
                        if not alignment['direction_confirmed']:
                            actions.append({'label': '去核对流向与参考线', 'route': '/river#river-alignment'})
                    # Time reachability from existing steady model state only (no new calculation).
                    velocity = model['mean_velocity_mps']
                    supported = bool(model.get('time_reachability_supported', velocity))
                    if direction['status'] == 'upstream' and supported:
                        delta = float(warning_position['chainage_m']) - chainage
                        minutes = delta / velocity / 60.
                        time_reach.update({
                            'status': 'pending_verification', 'minimum_travel_min': minutes,
                            'basis': (f'按已有模型平均流速 {velocity:.3g} m/s 与参考线距离差 '
                                      f'{delta:.1f} m，最短输移约 {minutes:.1f} min；'
                                      '候选排放开始/持续时间未提供，时间可达性待核实。'),
                        })
                        unknowns.append('候选排放时段未提供，时间可达性待核实')
                    elif direction['status'] == 'upstream':
                        if model.get('has_hydro') and model.get('tidal_amplitude_m'):
                            why = ('已有水动力为非恒定/潮汐结果（存在已知质量守恒缺陷），'
                                   '不用于估算合理输移时间；时间可达性待核实。')
                            unknowns.append('非恒定/潮汐水动力不用于时间可达性估算')
                        else:
                            why = '缺少已运行的恒定流水动力/流速状态，不能估算合理输移时间。'
                            unknowns.append('模型流速/时间可达性待补')
                        time_reach.update({'status': 'unknown', 'basis': why, 'reasons': [why]})
                    else:
                        time_reach.update({
                            'status': 'unknown',
                            'basis': '方向未确认或非上游，时间可达性不适用/待核实。',
                        })
                        unknowns.append('时间可达性待核实')
                    screen_status = 'pending_verification'
                    actions.append({'label': '现场核实是否为同一主槽及入河连接', 'route': None})
                unknowns.append('参考线桩号换算仅为用户确认参考线换算，非真实排口桩号')
    if not time_state['declared']:
        unknowns.append('样例/文件时间未声明时区，不能自动当作已确认时间；时间可达性待核实')
        time_reach['reasons'] = list(dict.fromkeys(
            [*time_reach.get('reasons', []), time_state['notice']]))
    # No item is accepted as verified source in stage A; never label as matched.
    if screen_status != 'excluded':
        unknowns.append('候选排序与是否因排放导致预警须待后续对照与人工核实')
    return {
        'candidate_id': row['candidate_id'],
        'name': row['name'],
        'source_kind': source_kind,
        'source_kind_label': row['type_label'],
        'source': row['source'],
        'data_date': row['data_date'],
        'source_link': row['source_link'],
        'pollutants': row.get('pollutants', ''),
        'coordinate_system': coordinate_system,
        'original_coordinates': [lat, lon] if lat is not None else None,
        'coordinates_wgs84': coordinates_wgs84,
        'coordinate_conversion': {
            'from': coordinate_system, 'to': 'WGS84',
            'converted': bool(coordinate_system == 'GCJ-02' and coordinates_wgs84),
            'note': conversion_note or '',
        },
        'manual_confirmation': confirmation,
        'original_fields': row['original_fields'],
        'reference_line': geometry,
        'chainage_conversion': chainage_conversion,
        'same_reach': same_reach,
        'direction': direction,
        'time_reachability': time_reach,
        'screen_status': screen_status,
        'basis': basis,
        'unknowns': list(dict.fromkeys(unknowns)),
        'failed_reasons': failures,
        'actions': actions,
    }


def _auto_synthetic_candidates(alignment):
    rows = []
    if not alignment['path_ok']:
        return rows
    for label, fraction in SYNTHETIC_FRACTIONS:
        coord = _point_on_reference(alignment['points'], alignment['chainage'], fraction)
        rows.append({
            'name': f'仿真测试位置 {label}（参考线约 {int(round(fraction * 100))}%）',
            'source_kind': 'synthetic_test_position',
            'type_label': '仿真测试位置（非真实排口）',
            'source': ('当前项目已确认参考线按累计长度比例生成的受控仿真测试位置；'
                       '不读取隐藏真值，不代表真实企业、排口或入河连接'),
            'data_date': None,
            'source_link': None,
            'pollutants': '',
            'coordinate_system': 'WGS84',
            'original_coordinates': [coord[0], coord[1]],
            'manual_confirmed': False,
            'confirmation_label': '仿真测试位置，非人工核实排口',
            'original_fields': {},
            'candidate_id': f'synthetic-{label.lower()}-test-position',
        })
    return rows


def _user_candidate_rows(parsed, synthetic):
    candidates, leads = [], []
    for index, item in enumerate(parsed, start=1):
        kind = item['candidate_kind']
        has_coords = item['lat'] is not None and item['lon'] is not None
        if synthetic:
            if kind == 'synthetic_test_position' and has_coords:
                # 仿真模式只保留明确标注测试位置的数值坐标，绝不回显任何用户自由文本。
                safe_system = (item['coordinate_system']
                               if item['coordinate_system'] in ('WGS84', 'GCJ-02', 'BD-09') else '未声明')
                candidates.append({
                    'candidate_id': f'user-test-{index}',
                    'name': f'用户提供的仿真测试位置 #{index}（自由文本字段已省略）',
                    'source_kind': 'synthetic_test_position',
                    'type_label': '仿真测试位置（用户提供，非真实排口）',
                    'source': '用户补充的仿真测试位置（仅保留数值坐标；名称、来源、污染物、日期、链接与说明等自由文本字段已脱敏省略）',
                    'data_date': None, 'source_link': None,
                    'pollutants': '',
                    'coordinate_system': safe_system,
                    'original_coordinates': [item['lat'], item['lon']],
                    'manual_confirmed': False,
                    'confirmation_label': '用户标注为仿真测试位置，非真实排口核验',
                    'original_fields': {},
                })
            else:
                # Synthetic sessions must not return any user-provided free text or real-looking
                # coordinates. Only fixed labels and exclusion count are returned.
                leads.append({
                    'candidate_id': f'lead-{index}',
                    'source_kind': 'excluded_user_lead',
                    'name': '用户提供的非仿真线索（仿真模式不采用）',
                    'status': 'excluded_synthetic',
                    'reason': ('当前数据为仿真示例：不查询真实企业/排口；用户提供的名称、坐标、'
                               '类型、来源、污染物、日期、链接及说明等自由文本字段均不回显，'
                               '仅保留脱敏排除计数。'),
                    'used_as_candidate': False,
                    'coordinates': None,
                    'fields_redacted': True,
                    'excluded_input_count': 1,
                })
            continue
        if kind in ('synthetic_test_position', 'user_marker', 'user_provided_outfall') and has_coords:
            labels = {
                'synthetic_test_position': '仿真测试位置（明确标注为测试，非真实排口）',
                'user_marker': '用户标记位置（未独立核实）',
                'user_provided_outfall': '用户提供排口/候选坐标（未独立核实）',
            }
            candidates.append({
                'candidate_id': f'user-candidate-{index}',
                'name': item['name'],
                'source_kind': kind,
                'type_label': labels[kind],
                'source': item['source'],
                'data_date': item['data_date'], 'source_link': item['source_link'],
                'pollutants': item['pollutants'],
                'coordinate_system': item['coordinate_system'],
                'original_coordinates': [item['lat'], item['lon']],
                'manual_confirmed': item['manual_confirmed'],
                'confirmation_label': item['confirmation_label'],
                'original_fields': item['original_fields'],
            })
        else:
            # Leads only: enterprise, POI, permit/directory, or candidate-like rows without coordinates.
            if not has_coords:
                reason = '缺少坐标，不能作为候选位置；不补造坐标或桩号。'
            elif kind == 'user_provided_outfall' or kind == 'user_marker':
                reason = '缺少有效坐标或坐标不可用，不补造位置。'
            else:
                reason = ('资料线索，不是已核实排口；不把企业、POI、许可证或名录记录投影为排口或换算桩号。')
            coord_system = item['coordinate_system']
            orig = [item['lat'], item['lon']] if has_coords else None
            wlat, wlon, conv_note = _to_wgs84(item['lat'], item['lon'], coord_system)
            leads.append({
                'candidate_id': f'lead-{index}',
                'source_kind': 'lead_only' if kind == 'lead' else 'candidate_missing_coordinates',
                'name': item['name'],
                'input_type': item['raw_type'],
                'source': item['source'],
                'data_date': item['data_date'],
                'source_link': item['source_link'],
                'pollutants': item['pollutants'],
                'coordinate_system': coord_system,
                'original_coordinates': orig,
                'coordinates_wgs84': [wlat, wlon] if wlat is not None else None,
                'coordinate_conversion': conv_note or '',
                'manual_confirmation': {
                    'confirmed': False, 'status': 'user_supplied_unverified', 'label': item['confirmation_label'],
                },
                'original_fields': item['original_fields'],
                'coordinates_projected_to_chainage': False,
                'chainage': None,
                'status': 'lead_only',
                'reason': reason,
                'used_as_candidate': False,
            })
    return candidates, leads


def build_candidate_preview(session, request):
    """只读构建候选清单与缺参引导；不写会话/项目、不联网、不调用模型或AI。"""
    expected = (request.project_id, request.analysis_revision, request.results_revision)
    actual = (session.project_id or None, session.analysis_revision, session.results_revision)
    if expected != actual:
        raise HTTPException(409, '项目或数据版本已变化，请重新选择预警点。')
    input_digest = _sha256_text(request.candidates_csv or '')
    if (request.candidate_input_digest is not None
            and request.candidate_input_digest != input_digest):
        raise HTTPException(422, '补充候选CSV摘要与内容不一致，请刷新页面后重试。')
    warning = _warning_snapshot(session, request.sample_id)
    synthetic, identity, sample_meta = _is_synthetic(session)
    time_state = _sample_time_state(session)
    alignment = _alignment_state(session)
    model = _model_state(session)
    parsed = parse_candidate_csv(request.candidates_csv or '')

    raw_candidates, leads = _user_candidate_rows(parsed, synthetic)
    if synthetic:
        auto_rows = _auto_synthetic_candidates(alignment)
        existing_names = {(r['name'], tuple(r['original_coordinates'])) for r in raw_candidates}
        for row in auto_rows:
            key = (row['name'], tuple(row['original_coordinates']))
            if key not in existing_names:
                raw_candidates.append(row)
                existing_names.add(key)

    warning_coord = warning['coord']
    warning_pos = _project_one(warning_coord, alignment)
    if warning_pos['status'] == 'projected':
        distance = warning_pos['distance_m']
        if not alignment['direction_confirmed']:
            warning_pos = {'status': 'geometry_only', 'chainage_m': None, 'distance_m': distance,
                           'ambiguous': warning_pos['ambiguous'],
                           'reason': '参考线方向/来源尚未由用户确认，预警点不生成方向桩号；仅保留几何距离。'}
        elif warning_pos['ambiguous']:
            warning_pos = {'status': 'unavailable', 'chainage_m': None, 'distance_m': distance,
                           'ambiguous': True,
                           'reason': '预警点在参考线附近存在多个可能桩号（歧义），不能判断上下游。'}
        elif distance > alignment['max_distance_m']:
            warning_pos = {'status': 'unavailable', 'chainage_m': None, 'distance_m': distance,
                           'ambiguous': False,
                           'reason': f'预警点距参考线 {distance:.1f} m，超出配准容限，不能判断上下游。'}
        else:
            warning_pos['basis'] = (f'预警点投影至用户确认参考线约 {warning_pos["chainage_m"]:.1f} m，'
                                    f'距参考线 {distance:.1f} m（仅为参考线换算，未独立核验）。')
    elif warning_pos['status'] == 'unavailable':
        warning_pos['reason'] = ('缺少已确认参考线或预警点无有效GPS，无法判断候选上下游。'
                                 if not alignment['path_ok'] or warning_coord is None
                                 else warning_pos.get('reason') or '预警点无法投影到参考线。')

    candidates = [_screen_candidate(row, alignment, warning_pos, model, synthetic, time_state)
                  for row in raw_candidates]
    missing = _missing_actions(alignment, model, synthetic, time_state)
    if not candidates:
        missing.append({
            'code': 'no_candidates', 'field': 'candidates',
            'title': '暂无可筛查候选',
            'detail': ('没有已核实排口坐标、用户标记或明确标为仿真的测试位置；'
                       '系统不会按附近企业距离生成真实排口，也不会自动补造桩号或候选。'),
            'blocking': True,
            'action': {'label': '补充候选/线索 CSV（仅预览，不保存）', 'route': None},
        })
    # Do not expose any raw real-looking names/coordinates under synthetic sessions:
    # leads were sanitized above; keep an explicit invariant check.
    data_version = _digest({'df': session.df, 'filename': session.data_filename})
    response = {
        'version': MODULE_VERSION,
        'scope': {
            'project_id': session.project_id or None,
            'analysis_revision': session.analysis_revision,
            'results_revision': session.results_revision,
            'data_version': data_version,
            'alignment_fingerprint': alignment['fingerprint'],
            'candidate_input_digest': input_digest,
            'warning': {
                'sample_id': warning['sample_id'],
                'record_id': warning['record_id'],
                'time': warning['time'],
                'coord': warning['coord'],
            },
        },
        'data_identity': identity,
        'sample_meta': sample_meta,
        'synthetic': synthetic,
        'synthetic_notice': ('当前为仿真/合成示例数据：候选仅限明确标注的仿真测试位置，'
                             '不代表真实企业、排口、污染或责任；未调用外部查询。'
                             if synthetic else None),
        'warning': warning,
        'warning_position': warning_pos,
        'reference': {
            'configured': alignment['configured'],
            'confirmed': alignment['confirmed'],
            'direction_confirmed': alignment['direction_confirmed'],
            'confirmed': alignment['confirmed'],
            'reference_path': (alignment['raw'].get('reference_path')
                               if alignment['path_ok'] else None),
            'time_offset_s': _num(alignment['raw'].get('time_offset_s')) if alignment['path_ok'] and alignment['raw'].get('time_offset_s') is not None else 0.,
            'max_speed_mps': _positive(alignment['raw'].get('max_speed_mps'), 10.),
            'constituent': (alignment['raw'].get('constituent')
                            if alignment['raw'].get('constituent') in ('ammonia', 'do') else 'ammonia'),
            'alignment_fingerprint': alignment['fingerprint'],
            'direction_basis': (
                '用户确认的参考线上游→下游方向及来源说明（假设，未独立核验）；'
                '船行方向与自动预览航段不作为水流方向'
                if alignment['direction_confirmed'] else
                '参考线方向/来源尚未由用户确认；船行方向与自动预览航段不作为水流方向，不推断流向或桩号'),
            'source': 'river_ui.alignment' if alignment['configured'] else None,
            'reference_note': alignment['reference_note'],
            'model_origin': alignment['model_origin'],
            'monitoring_timezone': alignment['monitoring_timezone'],
            'timezone_valid': alignment['timezone_ok'],
            'path_points': len(alignment['points']) if alignment['path_ok'] else 0,
            'reference_length_m': alignment['length_m'],
            'max_distance_m': alignment['max_distance_m'],
            'ambiguity_m': alignment['ambiguity_m'],
            'ignored_playback_reference': alignment['has_playback_reference'] and not alignment['path_ok'],
            'issues': alignment['issues'],
            'sample_time_status': time_state['status'],
            'sample_time_declared': time_state['declared'],
            'sample_time_notice': time_state['notice'],
            'monitoring_timezone_confirmation': ('配置值；样例时间未声明时区，不视为已确认时间'
                                                 if not time_state['declared'] else '监测记录含明确时区'),
        },
        'model': model,
        'missing': missing,
        'candidates': candidates,
        'leads': leads,
        'notices': [
            '本清单仅用于候选核对与补资料引导：未运行情景对照、未调用模型或外部查询、未保存项目。',
            ('参考线桩号换算仅基于用户确认参考线；不代表真实排口位置，不自动填入模型或真实桩号。'
             if alignment['direction_confirmed'] else
             '参考线方向/来源尚未由用户确认：不输出方向桩号，不根据船行方向或自动预览推断上下游；仅保留几何距离与待核实原因。'),
            ('候选“待核实”不等于污染源；参考线方向为用户确认假设，支流/入河连接仍需现场核实。'
             if alignment['direction_confirmed'] else
             '候选“待核实”不等于污染源；参考线与流向仍待补参，支流/入河连接仍需现场核实。'),
            '候选清单不给出责任认定或概率，最低误差也不能作为唯一来源依据。',
        ],
    }
    result = _safe(response)
    # Stage D read-only review may only cite server-generated Stage A snapshots (never client prose).
    session._last_source_candidates = {
        'sample_id': warning['sample_id'],
        'candidate_input_digest': input_digest,
        'alignment_fingerprint': alignment['fingerprint'],
        'scope': {
            'project_id': session.project_id or None,
            'analysis_revision': session.analysis_revision,
            'results_revision': session.results_revision,
            'data_version': data_version,
            'warning_sample_id': warning['sample_id'],
            'candidate_input_digest': input_digest,
            'alignment_fingerprint': alignment['fingerprint'],
        },
        'result': deepcopy(result),
    }
    return result
