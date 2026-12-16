"""阶段B：确认后的候选自动情景对照（服务端校验快照、复用既有同批对照）。

不修改当前模型、不保存项目、不调用聊天/外部网络；所有数值由服务端在固定
matched 观测集合上重算，不接收客户端误差表或候选真名。
"""
from __future__ import annotations

from copy import deepcopy
import math

import numpy as np
from fastapi import HTTPException
from pydantic import (
    BaseModel, ConfigDict, Field, FiniteFloat, ValidationError, field_validator,
)

from river_model.cruise_alignment import reference_geometry
from .cruise_alignment import AlignmentRequest, alignment_result
from .question_context import _latest_comparison, remember_comparison, scope as question_scope
from .report_evidence import _digest
from .scenario_comparison import ComparisonRequest, compare
from water_quality_mcp.src.water_quality_mcp.analysis import quality_report
from .source_candidates import (
    CandidateRequest, MAX_CSV_TEXT, STRICT_CORRIDOR_M,
    _alignment_state, _model_state, _num, _project_one, _safe, _warning_snapshot,
    build_candidate_preview,
)

STATUS_LABELS = {
    'invalid_time': '时间无效',
    'invalid_gps': 'GPS无效或非原始',
    'gps_jump': '航速异常线索',
    'off_reference': '距参考线过远',
    'ambiguous_position': '位置有歧义',
    'outside_time': '超出模拟时段',
    'outside_chainage': '超出模型桩号',
    'unobserved_measurement': '缺少原始有效测值',
    'duplicate_observation': '重复时空观测',
    'matched': '已匹配',
}
ALLOWED_SOURCE_KINDS = ('synthetic_test_position', 'user_marker', 'user_provided_outfall')


class CandidateChoice(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    candidate_id: str = Field(min_length=1, max_length=100)
    chainage_m: FiniteFloat | None = Field(None, ge=0, le=100000)
    position_edited: bool = False


class SourceComparisonRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    sample_id: int = Field(ge=0)
    project_id: str | None = Field(None, max_length=100)
    analysis_revision: int = Field(ge=0)
    results_revision: int = Field(ge=0)
    data_version: str = Field(pattern=r'^[0-9a-f]{64}$')
    preview_alignment_fingerprint: str | None = Field(None, pattern=r'^[0-9a-f]{64}$')
    candidate_input_digest: str | None = Field(None, pattern=r'^[0-9a-f]{64}$')
    candidates_csv: str | None = Field(None, max_length=MAX_CSV_TEXT)
    candidates: list[CandidateChoice] = Field(min_length=1, max_length=3)
    alignment: AlignmentRequest | None = None
    load_kg: FiniteFloat | None = Field(None, gt=0, le=1_000_000_000)
    source_start_h: FiniteFloat | None = Field(None, ge=0, le=10000)
    duration_min: FiniteFloat | None = Field(None, gt=0, le=1_000_000)
    tolerance_mgL: FiniteFloat = Field(gt=0, le=1_000_000)
    delta_tolerance_mgL: FiniteFloat | None = Field(None, gt=0, le=1_000_000)
    tolerance_basis: str = Field(min_length=2, max_length=500)
    absolute_fit_basis: str | None = Field(None, max_length=500)
    confirmed: bool

    @field_validator('confirmed')
    @classmethod
    def must_confirm(cls, value):
        if value is not True:
            raise ValueError('须明确确认候选、参考线/流向、时间时区、负荷假设与容限后再运行对照')
        return value

    @field_validator('tolerance_basis')
    @classmethod
    def tolerance_basis_not_blank(cls, value):
        text = value.strip()
        if len(text) < 2:
            raise ValueError('容限依据不能为空，须说明容限如何预先确定')
        return text

    @field_validator('absolute_fit_basis')
    @classmethod
    def optional_absolute_basis(cls, value):
        if value is None:
            return None
        text = value.strip()
        return text or None


def _model_state_snapshot(session):
    state = session.river_state
    if state is None:
        return {'present': False, 'digest': None, 'grid_digest': None, 'grid_nodes': 0,
                'time_grid_digest': None, 'config_digest': None, 'hydro_digest': None,
                'wq_digest': None, 'hydro': None, 'wq_params': None}
    config = getattr(state, 'config', None)
    hydro = getattr(state, 'hydro_result', None)
    wq = getattr(state, 'wq_result', None)
    hydro_info = None
    if hydro is not None:
        hp = getattr(hydro, 'params', {}) or {}
        hydro_info = {
            'engine': hp.get('engine'),
            'tidal_amplitude_m': _num(hp.get('tidal_amplitude_m')),
            't': np.asarray(hydro.t),
            'chainage': np.asarray(hydro.chainage),
            'velocity': np.asarray(hydro.velocity),
            'discharge': np.asarray(hydro.discharge),
            'water_level': np.asarray(hydro.water_level),
            'area': np.asarray(hydro.area) if getattr(hydro, 'area', None) is not None else None,
        }
    wq_params = None
    wq_info = None
    if wq is not None:
        wp = getattr(wq, 'params', {}) or {}
        diag = wp.get('numerical_diagnostics') or {}
        wq_params = {
            'source_mode': wp.get('source_mode'),
            'pollutant_type': wp.get('pollutant_type'),
            'load_kg': _num(wp.get('load_kg')),
            'chainage_m': _num(wp.get('chainage_m')),
            'source_start_h': _num(wp.get('source_start_h')),
            'duration_min': _num(wp.get('duration_min')),
            'simulation_hours': _num(wp.get('simulation_hours')),
            'output_interval_s': _num(wp.get('output_interval_s')),
            'wq_refinement': wp.get('wq_refinement'),
            'hydro_engine': wp.get('hydro_engine'),
            'hydro_tidal_amplitude_m': _num(wp.get('hydro_tidal_amplitude_m')),
            'requested_dt_s': _num(diag.get('requested_dt_s')),
            'transport_steps_upper_bound': diag.get('transport_steps_upper_bound'),
            'grid_nodes': diag.get('grid_nodes'),
            'max_transport_stability': _num(diag.get('max_transport_stability')),
        }
        wq_info = {
            't': np.asarray(wq.t),
            'chainage': np.asarray(wq.chainage),
            'ammonia': np.asarray(wq.ammonia) if getattr(wq, 'ammonia', None) is not None else None,
            'cbod': np.asarray(wq.cbod) if getattr(wq, 'cbod', None) is not None else None,
            'dissolved_oxygen': (np.asarray(wq.dissolved_oxygen)
                                 if getattr(wq, 'dissolved_oxygen', None) is not None else None),
            'nitrate': np.asarray(wq.nitrate) if getattr(wq, 'nitrate', None) is not None else None,
            'params': wq_params,
        }
    snapshot = {
        'initialized': bool(getattr(state, 'model_initialized', False)),
        'config': config,
        'hydro': hydro_info,
        'wq': wq_info,
    }
    grid = np.asarray(wq.chainage) if wq is not None else np.array([])
    time_grid = np.asarray(wq.t) if wq is not None else np.array([])
    return {
        'present': True,
        'digest': _digest(snapshot),
        'config_digest': _digest(config) if config is not None else None,
        'hydro_digest': _digest(hydro_info) if hydro_info is not None else None,
        'wq_digest': _digest(wq_info) if wq_info is not None else None,
        'grid_digest': _digest(grid) if grid.size else None,
        'grid_nodes': int(grid.size),
        'time_grid_digest': _digest(time_grid) if time_grid.size else None,
        'hydro': {
            'engine': hydro_info['engine'] if hydro_info else None,
            'tidal_amplitude_m': hydro_info['tidal_amplitude_m'] if hydro_info else None,
            # 以下均来自真实模型配置/水动力参数；缺失保留 None，不填猜测值，也不把 0 当缺失。
            'discharge_m3s': (_num((getattr(hydro, 'params', {}) or {}).get('upstream_flow_m3s'))
                              if hydro is not None else None),
            'depth_m': _num(getattr(config, 'depth_avg_m', None)) if config is not None else None,
            'width_m': _num(getattr(config, 'width_avg_m', None)) if config is not None else None,
            'length_m': _num(getattr(config, 'length_m', None)) if config is not None else None,
        },
        'wq_params': wq_params,
    }


def _alignment_context(config):
    try:
        points, chainage = reference_geometry(config['reference_path'])
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(422, f'参考线格式无效：{exc}') from exc
    return {
        'path_ok': True, 'points': points, 'chainage': chainage,
        'ambiguity_m': float(config['ambiguity_m']),
        'max_distance_m': float(config['max_distance_m']),
    }


def _excluded_reasons(statuses):
    out = []
    for key in STATUS_LABELS:
        if key == 'matched':
            continue
        count = int(statuses.get(key, 0) or 0)
        if count:
            out.append({'status': key, 'label': STATUS_LABELS[key], 'count': count})
    for key, count in statuses.items():
        if key != 'matched' and key not in STATUS_LABELS and int(count or 0) > 0:
            out.append({'status': key, 'label': key, 'count': int(count)})
    return out


def _evidence_block(aligned, config, model_meta):
    summary = aligned.get('summary') or {}
    rows = aligned.get('rows') or []
    matched_rows = [row for row in rows if row.get('status') == 'matched']
    matched_rows.sort(key=lambda row: int(row.get('record_id', 0)))
    matched_ids = [int(row['record_id']) for row in matched_rows]
    matched_set_digest = _digest([
        {'record_id': int(row['record_id']),
         'time_h': float(row['time_h']),
         'chainage_m': float(row['chainage_m']),
         'measured_mgL': float(row['measured_mgL'])}
        for row in matched_rows
    ])
    statuses = {str(key): int(value) for key, value in (summary.get('statuses') or {}).items()}
    records = int(summary.get('records', len(rows)))
    matched_count = len(matched_rows)
    return {
        'matched': matched_count,
        'records': records,
        'excluded': int(summary.get('excluded', len(rows) - matched_count)),
        'coverage': {
            'matched_records': matched_count,
            'total_records': records,
            'matched_fraction': (float(matched_count) / records) if records else None,
            'notice': '覆盖率仅表示当前数据中进入同批误差比较的原始有效配准记录比例；未匹配记录不混入 RMSE。',
        },
        'matched_record_ids': matched_ids,
        'matched_set_digest': matched_set_digest,
        'statuses': statuses,
        'excluded_reasons': _excluded_reasons(statuses),
        'fixed_observation_set': True,
        'metric': config['constituent'],
        'reference_length_m': summary.get('reference_length_m'),
        'reference_note': summary.get('reference_note'),
        'alignment_status': aligned.get('status'),
        'grid_digest': model_meta.get('grid_digest'),
        'grid_nodes': model_meta.get('grid_nodes'),
        'time_grid_digest': model_meta.get('time_grid_digest'),
        'comparison_metrics': None,
        'comparison_metrics_status': 'to_be_recomputed_from_effective_assumptions',
    }


def _tolerance_block(request):
    absolute_basis = request.absolute_fit_basis
    if absolute_basis:
        abs_status = 'basis_recorded_not_independently_verified'
        abs_notice = ('已记录用户声明的绝对拟合质量依据；系统没有统一数值阈值，'
                      '不自动判定绝对拟合相容性，须结合观测误差估计、质控与覆盖由用户/项目验证；'
                      '不凭最小 RMSE 认定来源；观测值并非无误差真值，质控限值不能直接充当模型 RMSE 容限。')
    else:
        abs_status = 'not_assessed_no_basis'
        abs_notice = ('未提供观测误差估计或绝对拟合依据：无法判定绝对拟合相容性；'
                      '仅做同批观测/同一模型条件下的相对比较并报告绝对 RMSE（mg/L）、匹配数、'
                      '剔除原因、质控与覆盖。观测值并非无误差真值；不凭最小 RMSE 认定来源。')
    return {
        'mgL': float(request.tolerance_mgL),
        'basis': request.tolerance_basis,
        'within_rule': 'RMSE_mgL <= tolerance_mgL',
        'baseline_definition': ('零负荷情景：同一配准 matched 观测子集、同一水质网格/指标/模型条件，'
                                '有源情景共用本次时段边界与负荷假设而排放负荷为 0'),
        'relative_error_difference': {
            'criterion': ('ΔRMSE = 各情景 RMSE − 零负荷 RMSE；结合用户设定容限/判别阈值报告'
                          '同批观测与同一模型条件下的相对改善和区分能力'),
            'tolerance_mgL': float(request.tolerance_mgL),
            'delta_tolerance_mgL': (float(request.delta_tolerance_mgL)
                                    if request.delta_tolerance_mgL is not None else None),
            'delta_tolerance_status': ('user_specified_delta_tolerance_applied_to_relative_tie_grouping'
                                       if request.delta_tolerance_mgL is not None
                                       else 'not_separately_specified_report_delta_rmse_only'),
            'basis': request.tolerance_basis,
            'notice': ('用户 RMSE 容限用于同批观测、同一模型条件下的情景相对比较；'
                       '若提供 ΔRMSE 判别容限，则对容限内情景按组内最大 RMSE 差（全对差）<= ΔRMSE 容限分组判定并列/可区分，'
                       '并同时报告绝对 RMSE；不是统计显著性、概率、置信度或责任阈值，也不等同于绝对拟合质量结论。'),
        },
        'absolute_fit_quality': {
            'basis_provided': bool(absolute_basis),
            'basis': absolute_basis,
            'threshold_mgL': None,
            'assessed': False,
            'status': abs_status,
            'notice': abs_notice,
        },
        'absolute_fit_basis_recorded': bool(absolute_basis),
        'absolute_fit_assessed': False,
        'assessment_scope': ('relative_with_user_declared_absolute_basis'
                             if absolute_basis else 'relative_only'),
    }

def _build_validator(sample_id, data_version, stored_fp, warning_digest, model_digest):
    def validate(current):
        try:
            if _digest({'df': current.df, 'filename': current.data_filename}) != data_version:
                return False
            alignment = _alignment_state(current)
            if alignment['fingerprint'] != stored_fp:
                return False
            if _model_state_snapshot(current)['digest'] != model_digest:
                return False
            if _digest(_warning_snapshot(current, sample_id)) != warning_digest:
                return False
            return True
        except Exception:
            return False
    return validate


def _coverage_blocks(aligned, config, candidate_snapshots, p, effective_start,
                     effective_duration, simulation_hours):
    rows = [row for row in (aligned.get('rows') or []) if row.get('status') == 'matched']
    times = np.asarray([float(row['time_h']) for row in rows], dtype=float)
    xs = np.asarray([float(row['chainage_m']) for row in rows], dtype=float)
    measured = np.asarray([float(row['measured_mgL']) for row in rows], dtype=float)
    end_h = float(effective_start) + float(effective_duration) / 60.0
    def counts(values, center):
        if center is None or not np.isfinite(values).any():
            return {'upstream': 0, 'at_position': 0, 'downstream': 0}
        return {
            'upstream': int(np.sum(values < center - 1e-9)),
            'at_position': int(np.sum(np.abs(values - center) <= 1e-9)),
            'downstream': int(np.sum(values > center + 1e-9)),
        }
    if times.size:
        time_coverage = {
            'emission_window_h': [float(effective_start), end_h],
            'simulation_hours': float(simulation_hours),
            'matched_min_time_h': float(times.min()),
            'matched_max_time_h': float(times.max()),
            'pre_emission_records': int(np.sum(times < effective_start)),
            'during_emission_records': int(np.sum((times >= effective_start) & (times <= end_h))),
            'post_emission_records': int(np.sum(times > end_h)),
            'notice': '按相对模拟原点时间与本次排放时段统计；未匹配记录不混入 RMSE；是否足以判别须结合绝对拟合依据与观测误差判断。',
        }
    else:
        time_coverage = {
            'emission_window_h': [float(effective_start), end_h],
            'simulation_hours': float(simulation_hours),
            'matched_min_time_h': None, 'matched_max_time_h': None,
            'pre_emission_records': 0, 'during_emission_records': 0, 'post_emission_records': 0,
            'notice': '没有 matched 记录，无法报告时间覆盖。',
        }
    current_chainage = _num(p.get('chainage_m'))
    if xs.size:
        space_coverage = {
            'chainage_min_m': float(xs.min()),
            'chainage_max_m': float(xs.max()),
            'chainage_span_m': float(xs.max() - xs.min()),
            'relative_to_current_source_chainage_m': current_chainage,
            **counts(xs, current_chainage),
            'relative_to_candidates': [
                {'candidate_id': c['candidate_id'], 'name': c['name'],
                 'chainage_m': c['requested_chainage_m'],
                 **counts(xs, c['requested_chainage_m'])}
                for c in candidate_snapshots
            ],
            'notice': '上下游按一维模型桩号与当前源/候选位置比较；支流与二维回流不在本模型能力范围。',
        }
    else:
        space_coverage = {
            'chainage_min_m': None, 'chainage_max_m': None, 'chainage_span_m': None,
            'relative_to_current_source_chainage_m': current_chainage,
            'upstream': 0, 'at_position': 0, 'downstream': 0,
            'relative_to_candidates': [], 'notice': '没有 matched 记录，无法报告空间覆盖。',
        }
    if measured.size:
        metric_coverage = {
            'constituent': config['constituent'], 'unit': 'mg/L',
            'matched_n': int(measured.size),
            'min_measured_mgL': float(measured.min()),
            'max_measured_mgL': float(measured.max()),
            'mean_measured_mgL': float(measured.mean()),
            'notice': '观测水平不代表无误差真值；绝对拟合是否相容须由用户/项目结合观测误差估计判断。',
        }
    else:
        metric_coverage = {
            'constituent': config['constituent'], 'unit': 'mg/L', 'matched_n': 0,
            'min_measured_mgL': None, 'max_measured_mgL': None, 'mean_measured_mgL': None,
            'notice': '没有 matched 记录，无法报告指标覆盖。',
        }
    return {'time': time_coverage, 'space': space_coverage, 'metric': metric_coverage}


def _quality_block(session, aligned):
    try:
        qc = quality_report(session.df, session.analysis_config)
        by_id = {int(row['id']): row for row in qc.rows}
        matched_ids = sorted(int(row['record_id']) for row in (aligned.get('rows') or [])
                             if row.get('status') == 'matched')
        flag_labels = {1: '未触发规则', 2: '上下文不足', 3: '需质控复核',
                       4: '输入无效', 9: '关键指标缺测'}
        counts = {label: 0 for label in flag_labels.values()}
        review_ids, invalid_ids = [], []
        for ident in matched_ids:
            row = by_id.get(ident)
            if row is None:
                continue
            flag = int(row.get('flag', 2))
            counts[flag_labels.get(flag, str(flag))] = counts.get(flag_labels.get(flag, str(flag)), 0) + 1
            if flag == 3:
                review_ids.append(ident)
            elif flag == 4:
                invalid_ids.append(ident)
        return {
            'available': True,
            'version': qc.summary.get('版本'),
            'summary': deepcopy(qc.summary),
            'matched_flag_counts': counts,
            'matched_review_record_ids': review_ids,
            'matched_invalid_record_ids': invalid_ids,
            'notice': ('质控与有效性标记保留并随结果展示；不为了改善 RMSE 在结果后删点或静默改选指标；'
                       '质控标记不撤销阈值预警，也不等于已确认仪器故障或污染责任。'),
        }
    except Exception as exc:
        return {'available': False, 'notice': f'质控摘要生成失败：{exc}；不删除任何观测，仍保留原匹配与剔除记录。'}


def _annotate_scenarios(comparison_scenarios, candidate_snapshots):
    scenarios = []
    for index, item in enumerate(comparison_scenarios):
        row = deepcopy(item)
        if index == 0:
            role, candidate = 'baseline', None
        elif index == 1:
            role, candidate = 'current_source', None
        else:
            role = 'candidate'
            candidate = candidate_snapshots[index - 2] if index - 2 < len(candidate_snapshots) else None
        row.update({
            'role': role,
            'candidate_id': candidate['candidate_id'] if candidate else None,
            'candidate_name': candidate['name'] if candidate else None,
            'source_kind': candidate['source_kind'] if candidate else None,
        })
        scenarios.append(row)
    return scenarios


def _compatible_summaries(items):
    return [
        {'label': s['label'], 'role': s['role'], 'candidate_id': s['candidate_id'],
         'candidate_name': s['candidate_name'], 'rmse_mgL': s['rmse_mgL'], 'within': True}
        for s in items
    ]


def _assess_outcome(scenarios, tolerance):
    compatible = [s for s in scenarios if s['within']]
    compatible_labels = [s['label'] for s in compatible]
    baseline_retained = any(s['role'] == 'baseline' and s['within'] for s in scenarios)
    delta = tolerance['relative_error_difference'].get('delta_tolerance_mgL')
    absolute = tolerance['absolute_fit_basis_recorded']
    groups = []
    if compatible:
        if delta is not None:
            # Complete-linkage: each group's full RMSE span must fit within delta tolerance,
            # avoiding transitive chaining (e.g. 0 / 0.6 / 1.2 with delta 0.7 must not all tie).
            ordered = sorted(enumerate(compatible), key=lambda pair: (float(pair[1]['rmse_mgL']), pair[0]))
            raw_groups = []
            for index, item in ordered:
                if raw_groups:
                    anchor = float(raw_groups[-1][0][1]['rmse_mgL'])
                    if float(item['rmse_mgL']) - anchor <= float(delta) + 1e-12:
                        raw_groups[-1].append((index, item))
                        continue
                raw_groups.append([(index, item)])
            raw_groups.sort(key=lambda group: min(index for index, _ in group))
            grouping_rule = 'delta_rmse_tolerance_min_anchor_max_span'
            for group in raw_groups:
                items = [item for _, item in sorted(group, key=lambda pair: pair[0])]
                groups.append(_group_record(items, True))
        else:
            grouping_rule = 'delta_tolerance_not_specified_all_within_grouped'
            groups = [_group_record(compatible, False)]
    else:
        grouping_rule = ('delta_rmse_tolerance_min_anchor_max_span' if delta is not None
                         else 'delta_tolerance_not_specified')
    for index, group in enumerate(groups, 1):
        group['group_id'] = index
    grouping_rule_label = (
        '以剩余情景最小RMSE为锚顺序分组：每组从锚点起，组内最大RMSE差（全对差）不超过ΔRMSE判别容限；'
        '新组由超出前一组锚点容限的剩余最小RMSE开始，不表示跨组任意两项均可区分。'
        if delta is not None else
        '未指定ΔRMSE判别容限：所有在用户RMSE容限内的情景按同一相对并列组处理。')
    tied_in_groups = any(group['tied'] for group in groups)
    if not compatible:
        return {
            'status': 'incompatible',
            'outcome': 'all_exceed_tolerance',
            'evidence_status': 'insufficient',
            'evidence_insufficient': True,
            'baseline_retained': False,
            'tied': False,
            'compatible_labels': [],
            'compatible_scenarios': [],
            'relative_groups': [],
            'grouping_rule': grouping_rule,
            'grouping_rule_label': grouping_rule_label,
            'assessment_scope': tolerance['assessment_scope'],
            'conclusion': ('所有情景均超出用户设定容限，证据不足；请复核背景浓度、负荷、时钟、流量与模型条件；'
                           '不按最小 RMSE 选择来源，也不给出责任或概率。'),
        }
    if len(compatible) == 1:
        only = compatible[0]
        if only['role'] == 'baseline':
            return {
                'status': 'baseline_only',
                'outcome': 'baseline_retained',
                'evidence_status': 'baseline_within_tolerance',
                'evidence_insufficient': False,
                'baseline_retained': True,
                'tied': False,
                'compatible_labels': compatible_labels,
                'compatible_scenarios': _compatible_summaries(compatible),
                'relative_groups': groups,
                'grouping_rule': grouping_rule,
                'grouping_rule_label': grouping_rule_label,
                'assessment_scope': tolerance['assessment_scope'],
                'conclusion': ('仅零负荷在用户设定容限内：保留无新增源假设；'
                               '不能据此排除其他排放或时段，也不给出责任或概率。'),
            }
        scope_note = ('；已记录用户声明的绝对拟合依据，但系统不自动判定绝对拟合相容性'
                      if absolute else '；未提供观测误差估计或绝对拟合依据，仅报告相对误差结果')
        return {
            'status': 'single_compatible',
            'outcome': 'single_within_tolerance',
            'evidence_status': 'relative_within_tolerance',
            'evidence_insufficient': False,
            'baseline_retained': False,
            'tied': False,
            'compatible_labels': compatible_labels,
            'compatible_scenarios': _compatible_summaries(compatible),
            'relative_groups': groups,
            'grouping_rule': grouping_rule,
            'grouping_rule_label': grouping_rule_label,
            'assessment_scope': tolerance['assessment_scope'],
            'conclusion': (f'仅{only["label"]}在用户设定容限内（相对比较{scope_note}）；'
                           '需独立时段或上下游同步采样复核，不构成来源认定、责任或概率。'),
        }
    if delta is not None and len(groups) > 1:
        conclusion = (f'用户设定RMSE容限内有 {len(compatible)} 个情景；按最小RMSE锚点与ΔRMSE判别容限分为 {len(groups)} 组，'
                      '每组组内最大RMSE差不超过判别容限；分组不表示跨组任意两项均可区分。'
                      '不按最低 RMSE 选择来源，仍需独立时段或上下游同步采样复核，不给出责任或概率。')
        if baseline_retained:
            conclusion += '零负荷在用户设定RMSE容限内，保留无新增源假设。'
        if not absolute:
            conclusion += '未提供观测误差估计或绝对拟合依据，仅报告相对比较结果。'
        group_text = '；'.join(
            f"组{group['group_id']}：" + '、'.join(group['labels'])
            for group in groups)
        verdict = (f"用户设定RMSE容限内情景按最小RMSE锚点与ΔRMSE判别容限分为 {len(groups)} 组（{group_text}）；"
                   '组内最大RMSE差不超过判别容限；不表示跨组任意两项均可区分。'
                   '不按最低 RMSE 选择来源。')
        if baseline_retained:
            verdict += '零负荷在容限内，保留无新增源假设。'
        return {
            'status': 'distinguishable_groups',
            'outcome': 'relative_groups_distinguishable',
            'evidence_status': 'relative_distinguishable_groups',
            'evidence_insufficient': False,
            'baseline_retained': baseline_retained,
            'tied': tied_in_groups,
            'compatible_labels': compatible_labels,
            'compatible_scenarios': _compatible_summaries(compatible),
            'relative_groups': groups,
            'grouping_rule': grouping_rule,
            'grouping_rule_label': grouping_rule_label,
            'assessment_scope': tolerance['assessment_scope'],
            'verdict': verdict,
            'conclusion': conclusion,
        }
    suffix = '；零负荷同样可解释，保留无新增源假设。' if baseline_retained else '。'
    return {
        'status': 'ambiguous',
        'outcome': 'multiple_compatible',
        'evidence_status': 'indistinguishable',
        'evidence_insufficient': False,
        'baseline_retained': baseline_retained,
        'tied': True,
        'compatible_labels': compatible_labels,
        'compatible_scenarios': _compatible_summaries(compatible),
        'relative_groups': groups,
        'grouping_rule': grouping_rule,
        'grouping_rule_label': grouping_rule_label,
        'assessment_scope': tolerance['assessment_scope'],
        'conclusion': ('多个情景在用户设定容限内且处于同一相对并列组，现有观测无法区分，并列显示；'
                       '不排序选出首选，不给出来源概率或责任。' + suffix),
    }


def _group_record(items, delta_applied):
    rmse = [float(item['rmse_mgL']) for item in items]
    return {
        'labels': [item['label'] for item in items],
        'roles': [item['role'] for item in items],
        'candidate_ids': [item['candidate_id'] for item in items if item.get('candidate_id')],
        'tied': len(items) > 1,
        'contains_baseline': any(item['role'] == 'baseline' for item in items),
        'rmse_min_mgL': min(rmse),
        'rmse_max_mgL': max(rmse),
        'rmse_spread_mgL': max(rmse) - min(rmse),
        'rule': ('all_pairwise_abs_rmse_differences_within_delta_tolerance' if delta_applied
                 else 'delta_tolerance_not_specified_all_within_grouped'),
    }

def _common_result(preview, config, stored_fp, effective_fp, alignment_source,
                   candidate_snapshots, model_meta, evidence, tolerance, request,
                   effective_load, effective_start, effective_duration, p,
                   input_fp, warning_digest):
    sample_time_declared = preview['reference'].get('sample_time_declared')
    sample_time_notice = preview['reference'].get('sample_time_notice')
    assumptions = {
        'confirmed_by_user': True,
        'confirmation_note': ('用户明确确认本次候选、参考线/流向、时间时区、负荷假设与容限；'
                              '由服务端重新校验并计算，不接收客户端误差表或候选真名。'),
        'load_kg': float(effective_load),
        'original_load_kg': _num(p.get('load_kg')),
        'load_edited': abs(float(effective_load) - float(p.get('load_kg'))) > 1e-12,
        'source_start_h': float(effective_start),
        'original_source_start_h': _num(p.get('source_start_h')),
        'source_start_edited': abs(float(effective_start) - float(p.get('source_start_h'))) > 1e-12,
        'duration_min': float(effective_duration),
        'original_duration_min': _num(p.get('duration_min')),
        'duration_edited': abs(float(effective_duration) - float(p.get('duration_min'))) > 1e-12,
        'simulation_hours': _num(p.get('simulation_hours')),
        'pollutant_type': p.get('pollutant_type'),
        'output_interval_s': _num(p.get('output_interval_s')),
        'wq_refinement': p.get('wq_refinement'),
        'current_source_chainage_m': _num(p.get('chainage_m')),
        'alignment': deepcopy(config),
        'alignment_source': alignment_source,
        'alignment_fingerprint': effective_fp,
        'flow_direction': {
            'basis': 'user_confirmed_reference_path_order_upstream_to_downstream',
            'reference_note': config['reference_note'],
            'confirmed': True,
            'notice': '参考线方向为用户确认的上游→下游假设，船行方向与自动预览不作为水流方向。',
        },
        'time': {
            'model_origin': config['model_origin'],
            'monitoring_timezone': config['monitoring_timezone'],
            'time_offset_s': config['time_offset_s'],
            'sample_time_declared': sample_time_declared,
            'sample_time_notice': sample_time_notice,
            'timezone_confirmed_by_user': True,
            'notice': ('样例/文件时间为无时区本地时间；本次按用户明确确认的时区假设计算。'
                       if sample_time_declared is False else '监测记录含明确时区；时间原点按用户确认配置。'),
        },
        'candidates': deepcopy(candidate_snapshots),
        'tolerance_mgL': float(request.tolerance_mgL),
        'delta_tolerance_mgL': (float(request.delta_tolerance_mgL)
                                if request.delta_tolerance_mgL is not None else None),
        'tolerance_basis': request.tolerance_basis,
        'absolute_fit_basis': request.absolute_fit_basis,
        'baseline_definition': tolerance['baseline_definition'],
        'model_conditions_digest': model_meta['digest'],
    }
    return {
        'stage': 'source-comparison',
        'version': 'source-comparison-v1',
        'synthetic': preview.get('synthetic') is True,
        'synthetic_notice': preview.get('synthetic_notice'),
        'data_identity': preview.get('data_identity'),
        'sample_meta': preview.get('sample_meta'),
        'warning': preview.get('warning'),
        'warning_position': preview.get('warning_position'),
        'reference': {
            'config': deepcopy(config),
            'alignment_source': alignment_source,
            'alignment_fingerprint': effective_fp,
            'preview_alignment_fingerprint': stored_fp,
            'direction_confirmed': True,
            'direction_basis': ('用户确认的参考线上游→下游方向及来源说明（假设，未独立核验）；'
                                '船行方向与自动预览航段不作为水流方向'),
            'reference_note': config['reference_note'],
            'model_origin': config['model_origin'],
            'monitoring_timezone': config['monitoring_timezone'],
            'time_offset_s': config['time_offset_s'],
            'sample_time_declared': sample_time_declared,
            'sample_time_notice': sample_time_notice,
        },
        'assumptions': assumptions,
        'evidence': deepcopy(evidence),
        'tolerance': deepcopy(tolerance),
        'absolute_fit_assessed': tolerance['absolute_fit_assessed'],
        'absolute_fit_basis_recorded': tolerance['absolute_fit_basis_recorded'],
        'model_conditions': {
            'digest': model_meta['digest'],
            'config_digest': model_meta['config_digest'],
            'hydro_digest': model_meta['hydro_digest'],
            'wq_digest': model_meta['wq_digest'],
            'grid_digest': model_meta['grid_digest'],
            'grid_nodes': model_meta['grid_nodes'],
            'time_grid_digest': model_meta['time_grid_digest'],
            'hydro': model_meta['hydro'],
            'wq_params': model_meta['wq_params'],
            'fixed_conditions': ('所有情景使用同一配准 matched 观测集合、同一水质网格、'
                                 '同一指标与同一模型条件；有源情景共用本次负荷/时段假设。'),
        },
        'scope': {
            'project_id': preview['scope']['project_id'],
            'analysis_revision': preview['scope']['analysis_revision'],
            'results_revision': preview['scope']['results_revision'],
            'data_version': preview['scope']['data_version'],
            'preview_alignment_fingerprint': stored_fp,
            'alignment_fingerprint': effective_fp,
            'candidate_input_digest': preview['scope']['candidate_input_digest'],
            'warning': preview['scope']['warning'],
            'candidates': [{'candidate_id': c['candidate_id'],
                            'requested_chainage_m': c['requested_chainage_m'],
                            'projected_chainage_m': c['projected_chainage_m'],
                            'position_edited': c['position_edited']}
                           for c in candidate_snapshots],
            'alignment_source': alignment_source,
            'load_kg': float(effective_load),
            'source_start_h': float(effective_start),
            'duration_min': float(effective_duration),
            'tolerance_mgL': float(request.tolerance_mgL),
            'delta_tolerance_mgL': (float(request.delta_tolerance_mgL)
                                    if request.delta_tolerance_mgL is not None else None),
            'tolerance_basis': request.tolerance_basis,
            'absolute_fit_basis': request.absolute_fit_basis,
            'model_conditions_digest': model_meta['digest'],
            'warning_digest': warning_digest,
            'input_fingerprint': input_fp,
            'confirmed': True,
        },
        'notices': [
            '本对照仅在同一批已配准观测上比较零负荷、当前源与所选候选；所有有源情景使用同一负荷/时段假设、网格、指标与模型条件。',
            tolerance['absolute_fit_quality']['notice'],
            '多个情景在用户设定容限内时并列展示，不按最小 RMSE 排序选出首选；全部超出时判为证据不足。',
            '零负荷在用户设定容限内时保留无新增源假设；不能据此排除其他排放或时段。',
            '候选、参考线、流向、时间时区与负荷均为用户确认假设；不认定排放主体、责任或概率；仿真测试位置不关联真实企业或排口。',
            '容限、基线定义与（如有）绝对拟合质量依据由用户运行前设定并记录；未经独立验证。观测值并非无误差真值；无统一可用数值阈值，质控限值不能直接充当模型 RMSE 容限。',
        ],
        'side_effects': {'model_modified': False, 'project_saved': False, 'chat_called': False},
    }


def run_source_comparison(session, request):
    """在会话锁内校验输入快照并运行同批对照；不改写模型或项目。"""
    expected = (request.project_id, request.analysis_revision, request.results_revision)
    actual = (session.project_id or None, session.analysis_revision, session.results_revision)
    if expected != actual:
        raise HTTPException(409, '项目或数据版本已变化，请重新选择预警并确认对照。')
    current_data_version = _digest({'df': session.df, 'filename': session.data_filename})
    if request.data_version != current_data_version:
        raise HTTPException(409, '监测数据已变化，请重新查看候选清单并确认对照。')
    stored_alignment = (session.river_ui.get('alignment')
                        if isinstance(session.river_ui, dict) else None)
    stored_fp = (_digest({'alignment': stored_alignment})
                 if isinstance(stored_alignment, dict) else None)
    if request.preview_alignment_fingerprint != stored_fp:
        raise HTTPException(409, '候选清单对应的参考线已变化，请重新查看候选清单并确认。')
    try:
        preview = build_candidate_preview(session, CandidateRequest(
            sample_id=request.sample_id, project_id=request.project_id,
            analysis_revision=request.analysis_revision,
            results_revision=request.results_revision,
            candidates_csv=request.candidates_csv,
            candidate_input_digest=request.candidate_input_digest))
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if preview['scope']['data_version'] != request.data_version:
        raise HTTPException(409, '监测数据已变化，请重新查看候选清单并确认对照。')
    if request.candidate_input_digest is not None and (
            preview['scope']['candidate_input_digest'] != request.candidate_input_digest):
        raise HTTPException(409, '补充候选CSV输入已变化，请重新查看候选清单。')

    stored_norm = None
    if isinstance(stored_alignment, dict) and stored_alignment:
        try:
            stored_norm = AlignmentRequest.model_validate(stored_alignment).model_dump(mode='json')
        except (ValidationError, TypeError, ValueError):
            stored_norm = None
    if request.alignment is not None:
        config = request.alignment.model_dump(mode='json')
        alignment_source = ('stored_alignment' if stored_norm is not None and stored_norm == config
                            else 'request_override')
    else:
        if not isinstance(stored_alignment, dict) or not stored_alignment:
            raise HTTPException(409, '缺少已确认的参考线/流向与时间原点，请先在河道页配置并确认参考线。')
        if stored_norm is None:
            raise HTTPException(409, '已保存的参考线未确认流向/时间原点或格式无效，请先在河道页重新核对并保存。')
        config = stored_norm
        alignment_source = 'stored_alignment'
    alignment_ctx = _alignment_context(config)
    effective_fp = _digest({'alignment': config})

    state = session.river_state
    current = getattr(state, 'wq_result', None) if state is not None else None
    if (state is None or current is None or not state.has_wq()
            or not state.has_hydro() or state.hydro_result.params.get('tidal_amplitude_m', 0)):
        raise HTTPException(
            409, '缺少可用于同批对照的恒定流水动力与单源污染情景模拟结果；'
                 '请先在河道页完成初始化、水动力与污染情景模拟，并核对参考线与时间原点。')
    p = current.params
    keys = ('pollutant_type', 'duration_min', 'simulation_hours', 'source_start_h',
            'output_interval_s', 'wq_refinement')
    if (p.get('source_mode') != 'single'
            or any(p.get(key) is None for key in (*keys, 'chainage_m', 'load_kg'))
            or p['load_kg'] <= 0 or p['source_start_h'] >= p['simulation_hours']):
        raise HTTPException(409, '当前模型缺少可用于同批对照的单源污染情景参数，请先在河道页运行有效污染情景模拟。')
    if config['constituent'] == 'ammonia' and p.get('pollutant_type') == 'cbod':
        raise HTTPException(422, '当前模型排放组分为 CBOD，不能直接作为氨氮对照指标；请改用氨氮排放或切换对照指标。')
    grid = np.asarray(current.chainage, dtype=float)
    simulation_hours = float(p['simulation_hours'])
    effective_load = float(p['load_kg'] if request.load_kg is None else request.load_kg)
    effective_start = float(p['source_start_h'] if request.source_start_h is None else request.source_start_h)
    effective_duration = float(p['duration_min'] if request.duration_min is None else request.duration_min)
    if (not math.isfinite(effective_load) or effective_load <= 0
            or not math.isfinite(effective_start) or effective_start < 0
            or not math.isfinite(effective_duration) or effective_duration <= 0):
        raise HTTPException(422, '负荷须为正数，排放开始时刻须为非负，持续时间须为正数，请核对负荷与时间假设。')
    if effective_start >= simulation_hours:
        raise HTTPException(422, f'排放开始时刻须早于当前模拟时长（{simulation_hours:g} h），请修改时间假设或重跑模型。')

    candidate_map = {c.get('candidate_id'): c for c in preview.get('candidates', [])
                     if isinstance(c, dict)}
    if len({choice.candidate_id for choice in request.candidates}) != len(request.candidates):
        raise HTTPException(422, '同一候选不能重复纳入对照，请重新选择候选。')
    synthetic = preview.get('synthetic') is True
    candidate_snapshots = []
    for choice in request.candidates:
        cand = candidate_map.get(choice.candidate_id)
        if cand is None:
            raise HTTPException(422, f'候选「{choice.candidate_id}」不在当前候选清单中，可能已排除或过期；请重新查看候选清单。')
        name = cand.get('name') or choice.candidate_id
        kind = cand.get('source_kind')
        if kind not in ALLOWED_SOURCE_KINDS:
            raise HTTPException(422, f'候选「{name}」的来源类型不能自动纳入对照。')
        if cand.get('screen_status') == 'excluded':
            raise HTTPException(422, f'候选「{name}」已排除，不可纳入同批对照。')
        manual = cand.get('manual_confirmation') if isinstance(cand.get('manual_confirmation'), dict) else {}
        if (not synthetic and kind != 'synthetic_test_position'
                and manual.get('confirmed') is not True):
            raise HTTPException(422, f'候选「{name}」尚未人工确认，不可自动纳入对照；请先完成人工确认。')
        coords = cand.get('coordinates_wgs84')
        if not (isinstance(coords, list) and len(coords) == 2
                and all(_num(value) is not None for value in coords)):
            raise HTTPException(422, f'候选「{name}」缺少有效WGS84坐标，请补充坐标后重新查看候选清单。')
        projected = _project_one([float(coords[0]), float(coords[1])], alignment_ctx)
        if projected['status'] != 'projected':
            raise HTTPException(422, f'候选「{name}」无法投影到当前参考线，请核对参考线与候选坐标。')
        if projected['ambiguous']:
            raise HTTPException(422, f'候选「{name}」的参考线投影存在位置歧义，同河段待核实，不能自动纳入对照。')
        distance = float(projected['distance_m'])
        if distance > alignment_ctx['max_distance_m']:
            raise HTTPException(422, f'候选「{name}」距参考线 {distance:.1f} m，超出配准容限 {alignment_ctx["max_distance_m"]:g} m，已排除。')
        if distance > STRICT_CORRIDOR_M:
            raise HTTPException(
                422, f'候选「{name}」距参考线 {distance:.1f} m（可能为支流、对岸或定位偏差），'
                     '尚未核实同河段，不能仅凭投影自动纳入同批对照；请先核实同河段或调整参考线后重新确认。')
        projected_chainage = float(projected['chainage_m'])
        if choice.chainage_m is not None:
            requested_chainage = float(choice.chainage_m)
            differs = abs(requested_chainage - projected_chainage) > 1e-6
            if differs and choice.position_edited is not True:
                raise HTTPException(
                    422, f'候选「{name}」的桩号与当前参考线投影不一致，但未显式标记为人工编辑；'
                         '参考线/流向变化后请重新投影或明确确认编辑桩号。')
            position_edited = bool(differs or choice.position_edited)
        else:
            requested_chainage = projected_chainage
            position_edited = False
        if not grid.size or not (float(grid[0]) <= requested_chainage <= float(grid[-1])):
            bounds = (f'{float(grid[0]):g}–{float(grid[-1]):g} m' if grid.size else '空')
            raise HTTPException(
                422, f'候选「{name}」的对照桩号 {requested_chainage:.4g} m 超出当前模型水质网格 {bounds}，'
                     '请修改候选桩号或重新运行模型。')
        candidate_snapshots.append({
            'candidate_id': cand['candidate_id'],
            'name': name,
            'source_kind': kind,
            'source_kind_label': cand.get('source_kind_label'),
            'source': cand.get('source'),
            'manual_confirmation': deepcopy(manual),
            'original_coordinates': deepcopy(cand.get('original_coordinates')),
            'coordinates_wgs84': [float(coords[0]), float(coords[1])],
            'projected_chainage_m': projected_chainage,
            'reference_line_distance_m': distance,
            'requested_chainage_m': requested_chainage,
            'position_edited': position_edited,
            'screen_status': cand.get('screen_status'),
            'same_reach_status': (cand.get('same_reach') or {}).get('status'),
            'unknowns': deepcopy(cand.get('unknowns') or []),
        })

    model_meta = _model_state_snapshot(session)
    model_conditions_digest = model_meta['digest']
    warning_digest = _digest(preview['warning'])
    tolerance = _tolerance_block(request)
    input_snapshot = {
        'scope': {
            'project_id': preview['scope']['project_id'],
            'analysis_revision': preview['scope']['analysis_revision'],
            'results_revision': preview['scope']['results_revision'],
            'data_version': preview['scope']['data_version'],
            'preview_alignment_fingerprint': stored_fp,
            'candidate_input_digest': preview['scope']['candidate_input_digest'],
            'warning_sample_id': request.sample_id,
            'warning_digest': warning_digest,
        },
        'alignment': config,
        'alignment_source': alignment_source,
        'alignment_fingerprint': effective_fp,
        'candidates': candidate_snapshots,
        'assumptions': {
            'load_kg': effective_load,
            'source_start_h': effective_start,
            'duration_min': effective_duration,
            'simulation_hours': simulation_hours,
            'pollutant_type': p.get('pollutant_type'),
            'wq_refinement': p.get('wq_refinement'),
            'output_interval_s': p.get('output_interval_s'),
            'current_source_chainage_m': _num(p.get('chainage_m')),
        },
        'tolerance': tolerance,
        'model_conditions_digest': model_conditions_digest,
        'confirmed': True,
    }
    input_fp = _digest(input_snapshot)

    cached = getattr(session, '_last_source_comparison', None)
    if isinstance(cached, dict) and cached.get('input_fingerprint') == input_fp:
        remembered = getattr(session, '_last_comparison', None)
        if (isinstance(remembered, tuple) and remembered
                and remembered[0] == cached.get('comparison_id')):
            try:
                _latest_comparison(session, cached.get('comparison_id'))
                return deepcopy(cached['result'])
            except HTTPException:
                pass

    try:
        aligned = alignment_result(session, config)
    except ValueError as exc:
        raise HTTPException(
            409, f'无法运行同批对照：{exc}。请先在河道页完成恒定流水动力与单源污染情景模拟，'
                 '并核对参考线、流向、时间原点与监测时区。') from exc
    config = aligned.get('config') or config
    evidence = _evidence_block(aligned, config, model_meta)
    validator = _build_validator(request.sample_id, preview['scope']['data_version'],
                                 stored_fp, warning_digest, model_conditions_digest)

    # 不新增阶段B自造最小样本阈值；由现有同批对照计算前置条件在下方统一判定。
    coverage = _coverage_blocks(aligned, config, candidate_snapshots, p,
                                effective_start, effective_duration, simulation_hours)
    evidence.update({'time_coverage': coverage['time'],
                     'space_coverage': coverage['space'],
                     'metric_coverage': coverage['metric']})
    quality = _quality_block(session, aligned)
    evidence['quality_control'] = deepcopy(quality)
    common_args = (preview, config, stored_fp, effective_fp, alignment_source,
                   candidate_snapshots, model_meta, evidence, tolerance, request,
                   effective_load, effective_start, effective_duration, p,
                   input_fp, warning_digest)
    matched_short = False
    comparison = None
    try:
        comparison = compare(
            session,
            ComparisonRequest(
                alternatives_m=[c['requested_chainage_m'] for c in candidate_snapshots],
                tolerance_mgL=float(request.tolerance_mgL),
                revision=session.results_revision),
            aligned=aligned, load_kg=request.load_kg,
            source_start_h=request.source_start_h,
            duration_min=request.duration_min)
    except ValueError as exc:
        message = str(exc)
        if '至少需要三条有效配准记录' in message:
            evidence['comparison_metrics'] = None
            evidence['comparison_metrics_status'] = 'not_computed_insufficient_matched'
            base = _common_result(*common_args)
            base['quality_control'] = deepcopy(quality)
            result = {
                **base,
                'status': 'insufficient_evidence',
                'outcome': 'insufficient_matched_records',
                'evidence_status': 'insufficient',
                'evidence_insufficient': True,
                'baseline_retained': False,
                'tied': False,
                'compatible_labels': [],
                'compatible_scenarios': [],
                'assessment_scope': tolerance['assessment_scope'],
                'verdict': ('证据不足：现有同批对照计算前置条件要求至少 3 条有效配准记录，'
                            '当前匹配不足，不能进行情景 RMSE 比较；请核对参考线、时间原点、监测时段、时钟与缺测情况。'),
                'conclusion': ('证据不足：有效配准记录不足，不运行情景 RMSE 比较，'
                               '不推荐来源、责任或概率；请先补齐有效配准观测或资料。'),
                'precondition': {
                    'rule': 'existing_scenario_comparison_gate',
                    'required_matched': 3,
                    'message': message,
                    'notice': '这是复用既有同批对照实现的计算前置条件，不是阶段B自造的拟合质量、显著性、概率或最少样本阈值。',
                },
                'scenarios': [],
                'contrast': None,
                'matched': evidence['matched'],
                'constituent': config['constituent'],
                'tolerance_mgL': float(request.tolerance_mgL),
                'delta_tolerance_mgL': (float(request.delta_tolerance_mgL)
                                        if request.delta_tolerance_mgL is not None else None),
                'load_kg': float(effective_load),
                'pollutant_type': p.get('pollutant_type'),
                'source_start_h': float(effective_start),
                'duration_min': float(effective_duration),
                'simulation_hours': simulation_hours,
                'output_interval_s': _num(p.get('output_interval_s')),
                'wq_refinement': p.get('wq_refinement'),
            }
            matched_short = True
        else:
            raise HTTPException(422, f'无法完成同批对照：{exc}') from exc
    if not matched_short:
        scenarios = _annotate_scenarios(comparison['scenarios'], candidate_snapshots)
        baseline_rmse = float(scenarios[0]['rmse_mgL'])
        for scenario in scenarios:
            scenario['rmse_unit'] = 'mg/L'
            scenario['matched_n'] = evidence['matched']
            scenario['within_user_rmse_threshold'] = bool(scenario['within'])
            scenario['delta_rmse_vs_baseline_mgL'] = float(scenario['rmse_mgL']) - baseline_rmse
            scenario['relative_improvement_mgL'] = baseline_rmse - float(scenario['rmse_mgL'])
            if request.delta_tolerance_mgL is not None:
                scenario['delta_within_tolerance'] = (
                    abs(scenario['delta_rmse_vs_baseline_mgL']) <= float(request.delta_tolerance_mgL))
        current_fit = comparison.get('current_fit_metrics') or {}
        evidence['comparison_metrics'] = {
            'source': 'effective_scenario_current_source',
            'rmse_mgL': float(scenarios[1]['rmse_mgL']),
            'mae_mgL': current_fit.get('mae_mgL'),
            'bias_mgL': current_fit.get('bias_mgL'),
            'matched_n': evidence['matched'],
            'assumptions': {
                'load_kg': float(effective_load), 'source_start_h': float(effective_start),
                'duration_min': float(effective_duration), 'simulation_hours': float(simulation_hours),
            },
            'notice': '按本次确认的负荷/时段假设与同一固定观测集合重算当前源指标；不复用旧模型缓存指标。',
        }
        evidence['comparison_metrics_status'] = 'effective_assumptions_recomputed'
        outcome = _assess_outcome(scenarios, tolerance)
        base = _common_result(*common_args)
        base['quality_control'] = deepcopy(quality)
        result = {
            **base,
            **outcome,
            'verdict': outcome.get('verdict', comparison['verdict']),
            'base_verdict': comparison['verdict'],
            'matched': comparison['matched'],
            'constituent': comparison['constituent'],
            'tolerance_mgL': comparison['tolerance_mgL'],
            'delta_tolerance_mgL': (float(request.delta_tolerance_mgL)
                                    if request.delta_tolerance_mgL is not None else None),
            'load_kg': comparison['load_kg'],
            'pollutant_type': comparison['pollutant_type'],
            'source_start_h': comparison['source_start_h'],
            'duration_min': comparison['duration_min'],
            'simulation_hours': comparison['simulation_hours'],
            'output_interval_s': comparison['output_interval_s'],
            'wq_refinement': comparison['wq_refinement'],
            'scenarios': scenarios,
            'contrast': deepcopy(comparison['contrast']),
        }
    stored_result = _safe(result)
    comparison_id = remember_comparison(
        session, stored_result, validator=validator,
        scope_extra={'stage': 'source-comparison', 'input_fingerprint': input_fp})
    response = {**stored_result, 'comparison_id': comparison_id}
    session._last_source_comparison = {
        'input_fingerprint': input_fp,
        'comparison_id': comparison_id,
        'result': deepcopy(response),
    }
    return _safe(response)
