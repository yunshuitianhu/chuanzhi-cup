"""阶段C：反证分析与复测草稿预览/确认（只读预览 + 显式确认写入新排查任务）。

模型建议边界：
- 仅接续阶段B有效对照令牌；不调用 AI、不联网、不自动保存项目/排查任务。
- 仅使用本地模型与 B 对照确认快照；无统一阈值；不以历史观测时刻充当未来计划。
- 预览只写进程内短时缓存，确认才通过既有排查任务结构新建 status=open 的任务并附服务端证据快照。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import math
import time
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from river_model.cruise_alignment import reference_geometry
from river_model.observations import sample_water_quality
from river_model.wq_engine import solve_water_quality
from .investigations import (
    BoardError, Create, Draft, context as board_context,
    create as create_task,
)
from .question_context import _latest_comparison
from .report_evidence import _digest, utc_now
from .retest_evidence import (
    PROVENANCE_VERSION, SNAPSHOT_VERSION,
    snapshot_evidence_digest,
    snapshot_hash, validate_provenance,
    value_hash,
)
from .source_candidates import _num, _safe

MODULE_VERSION = 'source-retest-v1'
PREVIEW_TTL = 300
PREVIEW_MAX = 20
MAX_SOLVE_STEPS = 200_000
MAX_SOLVE_WORK = 50_000_000
ADVICE_BOUNDARY = ('基于当前模型与对照结果的复测建议，不是监测规范要求、不是法定或执法依据。')
NO_THRESHOLD_NOTICE = ('未设统一数值阈值；容限、差异判读与采样安排均由用户在运行/采样前结合现场与测量误差确定并记录，'
                       '不得把监测规范频次、间隔或质控限值直接当作模型判别阈值。')


class SourceRetestRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    comparison_id: str = Field(pattern=r'^[0-9a-f]{32}$', max_length=32)


class SourceRetestConfirmRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    preview_id: str = Field(min_length=1, max_length=64)
    request_id: UUID
    hypothesis_id: str = Field(min_length=1, max_length=120)
    draft: Draft

    @field_validator('request_id', mode='before')
    @classmethod
    def _uuid(cls, value):
        if isinstance(value, UUID):
            return value
        if isinstance(value, str):
            try:
                return UUID(value)
            except (ValueError, AttributeError) as exc:
                raise ValueError('request_id 须为有效 UUID') from exc
        raise ValueError('request_id 须为有效 UUID')

    @model_validator(mode='after')
    def _new_open_task_only(self):
        draft = self.draft
        if draft.status != 'open':
            raise ValueError('新确认任务须保持“待排查”状态；复测与复核请在排查板中另行记录')
        if draft.review.outcome or draft.review.reviewer or draft.review.notes:
            raise ValueError('新确认任务不能包含已检查结论')
        if draft.retest.observed_at or draft.retest.result:
            raise ValueError('新确认任务不能包含实际复测时间或结果')
        return self


class RetestConfirmError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def _clip(value, limit):
    text = str(value or '').strip()
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _clip_with_tail(text, limit, tail):
    text = str(text or '').strip()
    tail = _clip(tail, max(1, limit // 2)).strip()
    if not tail:
        return _clip(text, limit)
    if len(text) + len(tail) + 2 <= limit:
        return text + '\n' + tail
    keep = limit - len(tail) - 2
    if keep <= 0:
        return tail[-limit:]
    return text[:keep].rstrip() + '…\n' + tail


def _preview_cache(session):
    cache = getattr(session, '_source_retest_previews', None)
    if not isinstance(cache, dict):
        cache = {}
        setattr(session, '_source_retest_previews', cache)
    now = time.time()
    for key in list(cache):
        entry = cache.get(key)
        if (not isinstance(entry, dict)
                or not isinstance(entry.get('expires_at'), (int, float))
                or entry['expires_at'] <= now):
            cache.pop(key, None)
    while len(cache) >= PREVIEW_MAX:
        cache.pop(next(iter(cache)))
    return cache


def _get_preview(session, preview_id):
    cache = getattr(session, '_source_retest_previews', None)
    entry = cache.get(preview_id) if isinstance(cache, dict) else None
    if not isinstance(entry, dict):
        raise RetestConfirmError('预览不存在或已用于确认，请重新生成复测建议。', 404)
    if not isinstance(entry.get('expires_at'), (int, float)) or entry['expires_at'] <= time.time():
        cache.pop(preview_id, None)
        raise RetestConfirmError('复测预览已过期，请重新生成复测建议。', 409)
    return entry


def _remove_preview(session, preview_id):
    cache = getattr(session, '_source_retest_previews', None)
    if isinstance(cache, dict):
        cache.pop(preview_id, None)


def _current_comparison(session, comparison_id):
    try:
        stored = _latest_comparison(session, comparison_id)
    except HTTPException as exc:
        raise RetestConfirmError(str(exc.detail), 409) from exc
    if (not isinstance(stored, dict) or stored.get('stage') != 'source-comparison'
            or stored.get('version') != 'source-comparison-v1'):
        raise RetestConfirmError('该令牌不对应当前有效的来源对照结果，请重新运行同批对照。', 409)
    cached = getattr(session, '_last_source_comparison', None)
    if not isinstance(cached, dict) or cached.get('comparison_id') != comparison_id:
        raise RetestConfirmError('来源对照已更新，请重新运行同批对照后再生成复测建议。', 409)
    cached_result = cached.get('result')
    if not isinstance(cached_result, dict):
        raise RetestConfirmError('来源对照快照不可用，请重新运行同批对照。', 409)
    if ((cached_result.get('scope') or {}).get('input_fingerprint')
            != (stored.get('scope') or {}).get('input_fingerprint')):
        raise RetestConfirmError('来源对照快照不一致，请重新运行同批对照。', 409)
    return {**stored, 'comparison_id': comparison_id}


def _status_display(comparison):
    return comparison.get('status') or 'unknown', comparison.get('outcome') or ''


def _metric_info(comparison):
    constituent = ((comparison.get('reference') or {}).get('constituent')
                   or comparison.get('constituent') or 'ammonia')
    if constituent == 'do':
        return 'do', '溶解氧', 'mg/L'
    return 'ammonia', '氨氮', 'mg/L'


def _evidence_refs(comparison, scenario, group):
    evidence = comparison.get('evidence') or {}
    tolerance = comparison.get('tolerance') or {}
    assumptions = comparison.get('assumptions') or {}
    warning = comparison.get('warning') or {}
    worst = scenario.get('worst') if isinstance(scenario.get('worst'), dict) else None
    contrast = comparison.get('contrast') if isinstance(comparison.get('contrast'), dict) else None
    contrast_record = contrast.get('record_id') if contrast else None
    contrast_values = contrast.get('values') if contrast else None
    in_contrast = False
    if isinstance(contrast_values, list):
        in_contrast = any(
            isinstance(item, dict) and item.get('label') == scenario.get('label')
            for item in contrast_values)
    return {
        'comparison_id': comparison.get('comparison_id'),
        'input_fingerprint': (comparison.get('scope') or {}).get('input_fingerprint'),
        'matched_set_digest': evidence.get('matched_set_digest'),
        'matched': evidence.get('matched'),
        'tolerance_mgL': tolerance.get('mgL'),
        'tolerance_basis': tolerance.get('basis'),
        'absolute_fit_basis': assumptions.get('absolute_fit_basis'),
        'scenario_label': scenario.get('label'),
        'role': scenario.get('role'),
        'rmse_mgL': _num(scenario.get('rmse_mgL')),
        'within': scenario.get('within') is True,
        'delta_rmse_vs_baseline_mgL': _num(scenario.get('delta_rmse_vs_baseline_mgL')),
        'relative_group_id': group.get('group_id') if isinstance(group, dict) else None,
        'relative_group_tied': group.get('tied') if isinstance(group, dict) else None,
        'worst_record_id': worst.get('record_id') if worst else None,
        'contrast_record_id': contrast_record if in_contrast else None,
        'contrast_spread_mgL': _num(contrast.get('spread_mgL')) if in_contrast and contrast else None,
        'model_conditions_digest': (comparison.get('model_conditions') or {}).get('digest'),
        'warning_sample_id': warning.get('sample_id'),
        'data_version': (comparison.get('scope') or {}).get('data_version'),
        'analysis_revision': (comparison.get('scope') or {}).get('analysis_revision'),
        'results_revision': (comparison.get('scope') or {}).get('results_revision'),
    }


def _hypotheses(comparison):
    """仅保留与阶段B outcome 严格对应的保留假设，不生成额外候选来源假设。"""
    scenarios = comparison.get('scenarios') or []
    status, _ = _status_display(comparison)
    if status in ('incompatible', 'insufficient_evidence') or not scenarios:
        return []
    compatible = set(comparison.get('compatible_labels') or [])
    retained_scenarios = []
    for scenario in scenarios:
        if not isinstance(scenario, dict):
            continue
        if scenario.get('within') is True or scenario.get('label') in compatible:
            retained_scenarios.append(scenario)
    if not retained_scenarios:
        return []
    if status == 'baseline_only':
        retained_scenarios = [s for s in retained_scenarios if s.get('role') == 'baseline']
    elif status == 'single_compatible':
        retained_scenarios = retained_scenarios[:1]
    assumptions = comparison.get('assumptions') or {}
    tolerance = comparison.get('tolerance') or {}
    evidence = comparison.get('evidence') or {}
    quality = comparison.get('quality_control') or {}
    reference = comparison.get('reference') or {}
    candidate_map = {
        item.get('candidate_id'): item for item in (assumptions.get('candidates') or [])
        if isinstance(item, dict) and item.get('candidate_id')
    }
    groups = comparison.get('relative_groups') or []
    group_by_label = {}
    for group in groups:
        if isinstance(group, dict):
            for label in group.get('labels') or []:
                group_by_label[label] = group
    baseline_retained = comparison.get('baseline_retained') is True
    synthetic = comparison.get('synthetic') is True
    tolerance_mgL = _num(tolerance.get('mgL'))
    tolerance_basis = tolerance.get('basis') or ''
    matched = evidence.get('matched')
    digest = evidence.get('matched_set_digest')
    excluded = evidence.get('excluded')
    excluded_reasons = evidence.get('excluded_reasons') or []
    excluded_text = '、'.join(
        f"{item.get('label') or item.get('status')}:{item.get('count')}"
        for item in excluded_reasons if isinstance(item, dict))
    review_ids = quality.get('matched_review_record_ids') or []
    absolute_basis = assumptions.get('absolute_fit_basis')
    sample_time_declared = reference.get('sample_time_declared')
    load_edited = assumptions.get('load_edited') is True
    start_edited = assumptions.get('source_start_edited') is True
    duration_edited = assumptions.get('duration_edited') is True
    hypotheses = []
    for scenario in retained_scenarios:
        role = scenario.get('role') or 'candidate'
        candidate = candidate_map.get(scenario.get('candidate_id')) if scenario.get('candidate_id') else None
        if role == 'baseline':
            hid = 'zero_load'
            label = scenario.get('label') or '零负荷'
            display_label = '零负荷（无新增源基线）'
            name = None
            source_kind = None
        elif role == 'current_source':
            hid = 'current_source'
            label = scenario.get('label') or '当前源'
            display_label = '当前源'
            name = None
            source_kind = None
        else:
            hid = (candidate or {}).get('candidate_id') or scenario.get('candidate_id') or f'candidate-{scenario.get("role")}'
            label = scenario.get('label') or hid
            name = (candidate or {}).get('name') or scenario.get('candidate_name')
            source_kind = (candidate or {}).get('source_kind') or scenario.get('source_kind')
            display_label = f"{label} · {name}" if name else label
        within = scenario.get('within') is True
        rmse = _num(scenario.get('rmse_mgL'))
        delta_baseline = _num(scenario.get('delta_rmse_vs_baseline_mgL'))
        group = group_by_label.get(label)
        support, counter, unknowns = [], [], []
        if within:
            support.append(
                f"本批固定观测（n={matched}，集合摘要 {digest}）中本假设 RMSE {rmse:.5g} mg/L <= "
                f"用户设定RMSE容限 {tolerance_mgL:.5g} mg/L（仅相对比较；容限依据：{tolerance_basis}）。"
                if rmse is not None and tolerance_mgL is not None else
                f"本假设在用户设定RMSE容限内（固定观测 n={matched}，集合摘要 {digest}）。")
        if role == 'baseline':
            if baseline_retained:
                support.append('零负荷在用户设定RMSE容限内：保留无新增源基线假设。')
        else:
            if role == 'current_source':
                support.append('当前源与候选使用同一固定观测集合、同一负荷/时段假设、网格与模型条件。')
            if candidate:
                support.append(_clip(
                    f"候选来源标记：{candidate.get('source_kind_label') or source_kind or '候选'}；"
                    f"{candidate.get('source') or ''}", 360))
        if group:
            spread = _num(group.get('rmse_spread_mgL'))
            if group.get('tied'):
                support.append(
                    f"位于相对并列组{group.get('group_id')}（组内最大RMSE差 {spread:.5g} mg/L <= ΔRMSE判别容限；组内并列保留）。"
                    if spread is not None else
                    f"位于相对并列组{group.get('group_id')}（组内并列保留）。")
            else:
                support.append(f"位于相对组{group.get('group_id')}（单情景组）。")
        worst = scenario.get('worst') if isinstance(scenario.get('worst'), dict) else None
        if worst and worst.get('record_id') is not None:
            support.append(f"本假设最大偏差记录 #{worst.get('record_id')}（仅作历史同批证据引用，不作复测时间）。")
        contrast = comparison.get('contrast') if isinstance(comparison.get('contrast'), dict) else None
        if contrast and isinstance(contrast.get('values'), list):
            if any(isinstance(v, dict) and v.get('label') == label for v in contrast['values']):
                support.append(f"历史同批观测中最大预测差异记录 #{contrast.get('record_id')}（仅历史差异证据，不拼成固定点未来时序）。")

        if not within:
            counter.append(
                f"本假设 RMSE {rmse:.5g} mg/L 超过用户设定RMSE容限 {tolerance_mgL:.5g} mg/L（相对比较），未通过本次容限保留。"
                if rmse is not None and tolerance_mgL is not None else '本假设未通过本次用户设定容限。')
        if role != 'baseline' and baseline_retained:
            counter.append('零负荷同样在用户设定RMSE容限内；不能仅因本假设RMSE较低就排除无新增源解释。')
        if status == 'distinguishable_groups' and group:
            counter.append('ΔRMSE分组显示相对差异；分组不表示跨组任意两项均可区分，也不能按最低RMSE选择来源。')
        if not absolute_basis:
            counter.append('未提供观测误差估计或绝对拟合质量依据：无法判断绝对拟合是否相容，本次仅报告相对比较。')
        else:
            counter.append('已记录用户声明的绝对拟合质量依据，但未经独立验证。')
        counter.append(NO_THRESHOLD_NOTICE)
        if excluded:
            counter.append(f"本批剔除 {excluded} 条观测（{excluded_text or '原因见对照证据'}）；观测并非无误差真值，未匹配记录未混入RMSE。")
        if review_ids:
            counter.append(f"匹配观测中有 {len(review_ids)} 条需质控复核；未为改善RMSE事后删点。")
        if synthetic:
            counter.append('仿真/合成测试数据：不代表现实河道污染、真实排口、真实企业或责任。')
        if role == 'baseline':
            counter.append('零负荷基线仍需核对背景浓度、上游来水与本底反应条件。')

        unknowns.append('参考线方向/流向、时间原点与监测时区均为用户确认假设，未独立现场核验。')
        if sample_time_declared is False:
            unknowns.append('样例/文件时间为无时区本地时间，未自动当作已确认时间；相对时段仅待核实参考。')
        if candidate:
            if candidate.get('position_edited'):
                unknowns.append('候选桩号为本次人工编辑的假设值。')
            unknowns.append('候选同河段、支流口与入河连接关系待现场核实。')
            if synthetic:
                unknowns.append('候选为明确标注的仿真测试位置（非真实排口），不代表真实来源。')
            else:
                unknowns.append('候选坐标、来源与人工确认状态仍需现场核实。')
        if load_edited or start_edited or duration_edited:
            unknowns.append('负荷或排放时段/持续时间为用户本次编辑假设，需现场核实。')
        if not absolute_basis:
            unknowns.append('观测误差估计与绝对拟合相容性待核实。')
        unknowns.append('模型仅支持一维恒定流主槽情景，不支持支流与二维回流，参数未经现场率定。')
        unknowns.append('复测建议不是监测规范要求、不是法定/执法依据；相对时段不是历史观测时刻或未来确定日期。')
        hypotheses.append({
            'hypothesis_id': hid,
            'label': label,
            'display_label': display_label,
            'role': role,
            'name': name,
            'source_kind': source_kind,
            'scenario_index': scenario.get('scenario_index', 0),
            'retained': True,
            'baseline': role == 'baseline',
            'baseline_retained': bool(role == 'baseline' and baseline_retained),
            'disposition': ('retained_baseline' if role == 'baseline' else
                            'retained_tied' if group and group.get('tied') else 'retained_single'),
            'relative_group': deepcopy(group) if group else None,
            'rmse_mgL': rmse,
            'delta_rmse_vs_baseline_mgL': delta_baseline,
            'within_user_rmse_threshold': within,
            'support': support,
            'counterevidence': counter,
            'unknowns': list(dict.fromkeys(unknowns)),
            'evidence_refs': _evidence_refs(comparison, scenario, group),
            'boundary': ADVICE_BOUNDARY,
        })
    # attach scenario_index correctly by matching original scenario order
    index_by_label = {s.get('label'): i for i, s in enumerate(scenarios)}
    for hypothesis in hypotheses:
        hypothesis['scenario_index'] = index_by_label.get(hypothesis['label'], 0)
    return hypotheses


def _unavailable(code, title, detail, action_step=1):
    return False, None, [{
        'code': code, 'title': title, 'detail': detail,
        'action': {'label': '返回第2步核对对照与资料', 'step': action_step, 'route': None},
    }], {'reason': code, 'detail': detail}


def _reference_point(path, chainage_m):
    try:
        points, chainage = reference_geometry(path)
        total = float(chainage[-1])
        if total <= 0:
            return None
        target = float(min(max(chainage_m, 0.0), total))
        lat = float(np.interp(target, chainage, points[:, 0]))
        unwrapped = np.unwrap(np.radians(points[:, 1]))
        lon = float((np.degrees(np.interp(target, chainage, unwrapped)) + 180.0) % 360.0 - 180.0)
        return [round(lat, 6), round(lon, 6)]
    except (ValueError, TypeError, KeyError):
        return None


def _aware_origin(value):
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return False
    return parsed.utcoffset() is not None


def _valid_timezone(value):
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        ZoneInfo(value)
        return True
    except (ValueError, ZoneInfoNotFoundError):
        return False


def _compute_prediction(session, comparison, hypotheses):
    scenarios = comparison.get('scenarios') or []
    assumptions = comparison.get('assumptions') or {}
    reference = comparison.get('reference') or {}
    alignment = assumptions.get('alignment') if isinstance(assumptions.get('alignment'), dict) else {}
    meta = comparison.get('model_conditions') or {}
    status, _ = _status_display(comparison)
    if status in ('incompatible', 'insufficient_evidence') or not scenarios:
        return _unavailable(
            'comparison_evidence_insufficient', '当前对照证据不足，仅建议补充资料',
            '本次同批对照证据不足（全部情景未达容限或有效配准记录不足），不生成候选来源复测假设或精确点位/时段；'
            '请补充同期上下游记录、参考线/时间原点/监测时区或复核背景、负荷、时钟与流量。')
    if not hypotheses:
        return _unavailable('no_retained_hypothesis', '没有保留假设',
                            '当前对照没有可保留的假设，暂不生成复测建议；请补充资料或重新确认对照。')
    direction_ok = (reference.get('direction_confirmed') is True and alignment.get('confirmed') is True)
    path = alignment.get('reference_path')
    try:
        reference_geometry(path)
        path_ok = True
    except (ValueError, TypeError, KeyError):
        path_ok = False
    if not direction_ok or not path_ok:
        return _unavailable(
            'flow_direction_unconfirmed', '流向或参考线未核实，暂不指定固定上游点',
            '参考线/流向未由用户明确确认或几何不可用（可能是 geometry_only/未确认方向）；'
            '不指定固定上游点或固定距离，不给精确复测时段；请先确认流向、参考线与支流/回流关系并补充资料。')
    if not _aware_origin(alignment.get('model_origin')) or not _valid_timezone(alignment.get('monitoring_timezone')):
        return _unavailable(
            'time_origin_or_timezone_unconfirmed', '时间原点或监测时区未确认，暂不给出精确复测时段',
            '模拟时间原点或监测时区未确认；不提供精确钟点、日期或到达承诺；'
            '请先确认参考线时间原点、监测时区与配时语义并补充资料。')
    if len(hypotheses) < 2:
        if status == 'baseline_only':
            detail = ('本次仅保留零负荷/无新增源基线假设，未保留其他来源假设；'
                      '不生成候选来源复测假设、固定点位或精确时间；请核实背景、上游来水与可能未纳入的来源，'
                      '补充同期上下游记录或扩大资料范围后再确认对照。')
        else:
            detail = ('本次仅保留单个假设，缺少可区分的其他保留假设；不编造其他来源假设或精确时段；'
                      '请补充独立观测误差估计、同期上下游记录或复核对照假设后重试。')
        return _unavailable('insufficient_retained_hypotheses', '缺少可比保留假设，仅建议补充资料', detail)
    state = session.river_state
    current = getattr(state, 'wq_result', None) if state is not None else None
    hydro_tidal = ((meta.get('hydro') or {}).get('tidal_amplitude_m'))
    if hydro_tidal is None and state is not None and getattr(state, 'hydro_result', None) is not None:
        hydro_tidal = state.hydro_result.params.get('tidal_amplitude_m')
    hydro_tidal = _num(hydro_tidal)
    if hydro_tidal is not None and abs(hydro_tidal) > 1e-12:
        return _unavailable(
            'tidal_or_nonsteady_flow', '潮汐/非恒定回流条件下不给出固定上游点',
            '本次模型或水动力为非恒定/潮汐回流条件（已知质量不守恒/回流不确定），不能沿用恒定流主槽时序，'
            '不指定固定上游点或距离；请先确认流向与回流影响并补充资料，必要时把上下游双向采样作为补充核查思路'
            '（模型建议，非监测规范要求）。')
    if (state is None or current is None or not state.has_wq() or not state.has_hydro()
            or state.hydro_result.params.get('tidal_amplitude_m', 0)):
        return _unavailable('model_unavailable', '缺少可比时空预测',
                            '缺少当前恒定流水动力/单源污染情景结果，无法输出同一时间基准/index的可比时空预测；'
                            '请先在河道页补齐模型条件或补充资料，不虚构点位时段。')
    wq_params = meta.get('wq_params') or {}
    pollutant_type = assumptions.get('pollutant_type') or wq_params.get('pollutant_type')
    duration_min = _num(assumptions.get('duration_min'))
    source_start_h = _num(assumptions.get('source_start_h'))
    simulation_hours = _num(assumptions.get('simulation_hours'))
    output_interval_s = _num(assumptions.get('output_interval_s'))
    refinement = assumptions.get('wq_refinement')
    effective_load = _num(assumptions.get('load_kg'))
    current_chainage = _num(assumptions.get('current_source_chainage_m'))
    dt_s = _num(wq_params.get('requested_dt_s'))
    steps = wq_params.get('transport_steps_upper_bound')
    grid_nodes = int(meta.get('grid_nodes') or len(getattr(current, 'chainage', [])))
    if (pollutant_type not in ('ammonia', 'cbod') or any(v is None for v in (
            duration_min, source_start_h, simulation_hours, output_interval_s, effective_load,
            current_chainage, dt_s)) or refinement not in (1, 2, 4, 8) or not steps or not grid_nodes):
        return _unavailable('model_conditions_missing', '缺少可比模型条件',
                            '缺少本次对照的负荷/时段/网格/求解参数快照，无法输出可比时空预测；请重新确认同批对照或补充资料。')
    expected_budget = int(steps) * len(hypotheses)
    if expected_budget > MAX_SOLVE_STEPS or expected_budget * grid_nodes > MAX_SOLVE_WORK:
        return _unavailable('model_work_budget', '缺少可比时空预测（计算量受限）',
                            '沿用现有同批对照计算预算时，本次复测规划计算量过大；未运行新求解，不虚构点位时段；请补充资料或简化模型条件。')
    overridden = (assumptions.get('load_edited') is True
                  or assumptions.get('source_start_edited') is True
                  or assumptions.get('duration_edited') is True)
    fields = []
    try:
        for hypothesis in hypotheses:
            role = hypothesis['role']
            if role == 'baseline':
                x = current_chainage
                load = 0.0
                reuse = False
            elif role == 'current_source':
                x = current_chainage
                load = effective_load
                reuse = not overridden
            else:
                candidate = next((item for item in (assumptions.get('candidates') or [])
                                  if item.get('candidate_id') == hypothesis['hypothesis_id']), None)
                x = _num((candidate or {}).get('requested_chainage_m'))
                if x is None:
                    scenario = next((item for item in scenarios
                                     if item.get('role') == 'candidate'
                                     and (item.get('candidate_id') == hypothesis['hypothesis_id']
                                          or item.get('candidate_name') == hypothesis.get('name'))), None)
                    x = _num((scenario or {}).get('requested_m'))
                if x is None:
                    raise ValueError('候选缺少可对照桩号')
                load = effective_load
                reuse = False
            if reuse:
                fields.append(current)
            else:
                fields.append(solve_water_quality(
                    state.config, state.hydro_result,
                    pollutant_type=pollutant_type,
                    duration_min=float(duration_min),
                    simulation_hours=float(simulation_hours),
                    source_start_h=float(source_start_h),
                    output_interval_s=float(output_interval_s),
                    wq_refinement=refinement,
                    chainage_m=float(x),
                    load_kg=float(load),
                    dt_s=float(dt_s),
                ))
    except Exception as exc:
        return _unavailable(
            'prediction_solve_failed', '缺少可比时空预测',
            f'模型无法输出本次对照下的可比时序：{_clip(str(exc), 180)}；不生成精确点钟/点位，请核对模型条件或补充资料。')
    metric_key, metric_label, metric_unit = _metric_info(comparison)
    ref_x = np.asarray(fields[0].chainage, dtype=float)
    ref_t = np.asarray(fields[0].t, dtype=float)
    if ref_x.size < 2 or ref_t.size < 1:
        return _unavailable('prediction_grid_invalid', '缺少可比时空预测',
                            '模型输出网格不足，无法定位可核实复测点；请补充模型条件。')
    arrays = []
    for field in fields:
        if (not np.array_equal(np.asarray(field.chainage, dtype=float), ref_x)
                or not np.array_equal(np.asarray(field.t, dtype=float), ref_t)):
            return _unavailable('prediction_grid_mismatch', '缺少可比时空预测',
                                '各假设模型时空网格不一致，无法在同一时间基准/指标/观测集合下比较预测；请重新运行同批对照。')
        values = field.ammonia if metric_key == 'ammonia' else field.dissolved_oxygen
        if values is None:
            return _unavailable('prediction_metric_missing', '缺少可比时空预测',
                                f'模型结果缺少{metric_label}组分，无法生成复测建议。')
        arr = np.asarray(values, dtype=float)
        if arr.shape != (ref_t.size, ref_x.size) or not np.isfinite(arr).all():
            return _unavailable('prediction_metric_invalid', '缺少可比时空预测',
                                f'模型{metric_label}预测含非有限值或网格不一致，无法生成复测建议。')
        arrays.append(arr)
    t_indices = np.unique(np.linspace(0, ref_t.size - 1, min(ref_t.size, 400), dtype=int))
    x_indices = np.unique(np.linspace(0, ref_x.size - 1, min(ref_x.size, 240), dtype=int))
    stack = np.stack(arrays, axis=0)
    spread = np.ptp(stack, axis=0)
    sub = spread[np.ix_(t_indices, x_indices)].copy()
    if x_indices.size > 1:
        sub[:, 0] = -np.inf
    if not np.isfinite(sub).any():
        return _unavailable('no_prediction_contrast', '模型预测无可区分位置',
                            '保留假设在当前模型相对时段/位置无正预测差异；现有条件下无法用一次采样区分，'
                            '请扩大相对时段、补充资料或核对模型条件，不编造精确时间。')
    flat_index = int(np.nanargmax(sub))
    ti, xi = np.unravel_index(flat_index, sub.shape)
    max_spread = float(sub[ti, xi])
    if not math.isfinite(max_spread) or max_spread <= 1e-12:
        return _unavailable('no_prediction_contrast', '模型预测无区分度',
                            '保留假设在当前条件下预测相同或无响应，现有条件下无法用一次采样区分；'
                            '请扩大相对时段或补充资料，不编造精确时间。')
    t_index = int(t_indices[ti])
    x_index = int(x_indices[xi])
    t_peak = float(ref_t[t_index])
    target_x = float(ref_x[x_index])
    t_low = float(ref_t[max(0, t_index - 1)])
    t_high = float(ref_t[min(ref_t.size - 1, t_index + 1)])
    emission_relative_min = (t_peak - float(source_start_h)) * 60.0
    sample_time_declared = reference.get('sample_time_declared')
    time_assumption_status = ('pending_verification_sample_timezone_undeclared'
                              if sample_time_declared is False
                              else 'user_confirmed_alignment_assumption_not_independently_verified')
    coverage = (comparison.get('evidence') or {}).get('time_coverage') or {}
    matched_min = _num(coverage.get('matched_min_time_h'))
    matched_max = _num(coverage.get('matched_max_time_h'))
    outside_observed = bool(matched_min is not None and matched_max is not None
                            and (t_peak < matched_min - 1e-9 or t_peak > matched_max + 1e-9))
    time_basis = {
        'status': time_assumption_status,
        'sample_time_declared': sample_time_declared,
        'alignment_timezone_confirmed_by_user': True,
        'requires_field_verification': True,
        'outside_observed_time_window': outside_observed,
        'relative_time_is_not_absolute_clock_time': True,
        'notice': ('样例/文件时间未声明时区：相对时段仅按用户确认的参考线时间/时区假设计算，必须现场核实，'
                   '不显示确定绝对钟点或到达/峰值承诺。'
                   if sample_time_declared is False else
                   '时间原点与监测时区为用户确认假设，未独立核验；不显示确定绝对钟点或到达/峰值承诺。'),
    }
    if outside_observed:
        time_basis['coverage_notice'] = ('该相对时段超出本批历史观测覆盖的相对时段，属于模型外推窗口；'
                                         '仅作相对规划参考，需现场核实，不保证到达/峰值。')
    path = alignment.get('reference_path')

    def sample_field(field, x):
        value = float(sample_water_quality(field, np.array([t_peak]), np.array([x]), metric_key)[0])
        return value if math.isfinite(value) else None

    predicted_map = {
        hypothesis['hypothesis_id']: sample_field(field, target_x)
        for hypothesis, field in zip(hypotheses, fields)
    }
    numeric_groups = []
    for hypothesis in hypotheses:
        value = predicted_map.get(hypothesis['hypothesis_id'])
        if value is None:
            continue
        placed = False
        for group in numeric_groups:
            ref_value = group['value']
            if abs(value - ref_value) <= 1e-9 * max(1.0, abs(value), abs(ref_value)):
                group['hypotheses'].append(hypothesis)
                placed = True
                break
        if not placed:
            numeric_groups.append({'value': value, 'hypotheses': [hypothesis]})
    indistinguishable_groups = []
    indistinguishable_pairs = []
    for index, group in enumerate(numeric_groups, 1):
        if len(group['hypotheses']) < 2:
            continue
        group_ids = [item['hypothesis_id'] for item in group['hypotheses']]
        group_labels = [item['display_label'] for item in group['hypotheses']]
        group_value = group['value']
        indistinguishable_groups.append({
            'group_id': f'same-prediction-{index}',
            'hypothesis_ids': group_ids,
            'labels': group_labels,
            'predicted_mgL': group_value,
            'reason': (f"在本次模型建议的相对时段/选点，{'、'.join(group_labels)} 的预测值在该模型数值比较精度内相同"
                       f"（约 {group_value:.5g} {metric_unit}），现有条件下无法用一次采样区分这些保留假设；"
                       '需扩大相对时段、补充资料或等待条件变化，不能据此排序、排除组内任一假设或作责任认定。'),
        })
        for i in range(len(group_ids)):
            for j in range(i + 1, len(group_ids)):
                indistinguishable_pairs.append({
                    'hypothesis_ids': [group_ids[i], group_ids[j]],
                    'labels': [group_labels[i], group_labels[j]],
                    'group_id': f'same-prediction-{index}',
                    'reason': '模型预测相同，现有条件下一次采样无法区分；不可将二者之一视为更优、概率或责任。',
                })
    same_group_by_hid = {
        hid: group for group in indistinguishable_groups for hid in group['hypothesis_ids']
    }
    location_label = (
        f"模型建议差异选点：沿用户确认参考线桩号约 {target_x:.1f} m（模型桩号换算参考位置，非现场实测坐标；"
        '采样可达性、水体混匀与现场安全条件均待现场核实）')
    relative_label = (
        f"模型相对时段 T+{t_peak:.4g} h 附近（相对模拟起点/排放窗口；约排放开始 "
        f"{emission_relative_min:+.4g} min；时间假设待核实；不是历史观测时刻或未来预约时间）")
    relative_notice = (
        '相对时段来自当前模型时间轴与本次假设，只作规划参考；不是历史观测时刻，也不是未来预约时间；'
        '不得将历史观测时刻当作未来计划，实际采样日期与时刻须由用户未来结合现场条件确认并记录带时区时间；'
        '不承诺到达或峰值时刻。')
    control = {
        'role': 'background_or_candidate_upstream_reference',
        'chainage_m': None,
        'fixed_upstream_point': False,
        'fixed_distance': False,
        'status': 'pending_field_verification',
        'label': (ADVICE_BOUNDARY + ' 上游/背景对照角色（模型建议，非固定上游点或固定距离）：现场先确认流向、支流汇入/回流、'
                  '死水/回水与排污口位置，并区分“背景/区域对照”（反映本底、避开区域污染源）与'
                  '“候选上游对照”（候选/差异点上游主槽）；支流汇入口下游不能当作必然干净背景。'
                  '若流向/支流/回流无法确认，可考虑上下游双向采样作为补充核查思路（模型建议，非监测规范或法定要求）'
                  '并先补充资料。采样可达性、混匀与安全条件待现场核实。'),
        'verification_required': ['确认实际流向与回流/潮汐影响', '确认支流汇入位置',
                                  '避开死水/回水/排污口/支流汇入口下游',
                                  '区分背景/区域对照与候选上游对照', '核实采样可达性、混匀与现场安全'],
    }
    weakening = []
    same_groups_note = ''
    if indistinguishable_groups:
        same_groups_note = (
            ' 预测相同不可区分提示：若实测接近预测相同的保留假设组（'
            + '；'.join('、'.join(group['labels']) for group in indistinguishable_groups)
            + '），仅能支持该整组解释并削弱明显偏离该组预测的其他假设，不能区分组内假设。')
    for hypothesis in hypotheses:
        hid = hypothesis['hypothesis_id']
        value = predicted_map.get(hid)
        same_group = same_group_by_hid.get(hid)
        other_values = [
            {'label': other['display_label'], 'hypothesis_id': other['hypothesis_id'],
             'predicted_mgL': predicted_map.get(other['hypothesis_id'])}
            for other in hypotheses if other['hypothesis_id'] != hid
        ]
        if same_group:
            other_same = [other['display_label'] for other in hypotheses
                          if other['hypothesis_id'] in same_group['hypothesis_ids']
                          and other['hypothesis_id'] != hid]
            condition = (
                f"测什么：目标点与上游/背景对照同一相对时段测量{metric_label}（{metric_unit}）。"
                f"当前选点/相对时段下，本假设与「{'、'.join(other_same)}」模型预测相同"
                f"（约 {value:.4g} {metric_unit}），现有条件下无法用一次采样区分这些保留假设；"
                '若实测接近该值不能单独支持或削弱组内任一假设，也不能在组内选优或归责；'
                '若实测明显接近其他预测值（判读阈值与测量误差须在采样前确定），则削弱本预测组解释并支持其他保留解释；'
                '需扩大相对时段或补充资料以区分组内假设。'
                if value is not None else
                '模型预测相同/接近且缺失有效值：现有条件下无法用一次采样区分，需扩大相对时段或补充资料。')
        elif hypothesis['role'] == 'baseline':
            base_condition = (
                f"测什么：目标点与上游/背景对照同一相对时段测量{metric_label}（{metric_unit}）。"
                f"若目标点实测接近零负荷预测值 {value:.4g} {metric_unit} 且不高于背景对照，支持保留零负荷/无新增源解释；"
                '若目标点明显高于零负荷预测并接近其他保留假设预测值（判读阈值与测量误差须采样前确定），'
                '则削弱零负荷解释；若多数实测与所有保留假设预测均不符，不强化任一假设并需补充资料/复测。'
                if value is not None else
                '若目标点实测接近零负荷预测并接近背景对照，支持保留零负荷假设；明显升高的条件式判读阈值须采样前确定。')
            condition = base_condition + same_groups_note
        else:
            base_condition = (
                f"测什么：目标点与上游/背景对照同一相对时段测量{metric_label}（{metric_unit}）。"
                f"若目标点实测更接近其他保留假设预测值而明显偏离本假设预测值 {value:.4g} {metric_unit}"
                '（判读阈值与测量误差须在采样前确定），则削弱本假设；若实测接近本假设预测值，仅提供有限支持，不能单独证明来源；'
                '若与所有保留假设预测均不符，不强化本假设并需核对模型或补充资料。'
                if value is not None else
                '若目标点实测明显偏离本假设预测，条件式判读须采样前确定；与所有假设均不符时需补充资料。')
            condition = base_condition + same_groups_note
        weakening.append({
            'hypothesis_id': hid, 'label': hypothesis['display_label'],
            'predicted_mgL': value, 'other_predictions': other_values,
            'condition': condition,
        })
    interpretation = [
        {'pattern': '目标点与上游/背景对照同时段同指标同样异常或升高',
         'effect': '削弱“仅本候选新增排放”的解释，提示核查背景、上游来水、支流或其他未纳入来源；对照点不等于必然干净本底。'},
        {'pattern': '上游/背景对照明显更低且特征不同、目标点接近某保留假设预测',
         'effect': '仅支持下游河段/候选相对贡献的解释，不能单独证明候选、企业或排除所有上游源。'},
        {'pattern': '目标点实测接近某一保留假设预测值而偏离其他保留假设',
         'effect': '支持该假设作为待验证解释并削弱明显偏离的保留假设；一次采样不能确证来源、责任或概率。'},
        {'pattern': '目标点实测与所有保留假设预测均不符',
         'effect': '不强化任一保留假设，提示模型条件、负荷/时段、样品类型或未纳入来源需补充资料/复测。'},
    ]
    if any(h['role'] == 'baseline' for h in hypotheses):
        interpretation.append({
            'pattern': '目标点实测接近零负荷预测且不高于背景对照',
            'effect': '支持保留零负荷/无新增源解释；若零负荷与候选预测接近，现有条件下无法用一次采样区分，建议扩大相对时段或补充资料。'})
    for group in indistinguishable_groups:
        interpretation.append({
            'pattern': f"实测接近预测相同的保留假设组（{'、'.join(group['labels'])}）",
            'effect': ('仅支持该预测值对应的整组解释，组内现有条件下无法用一次采样区分；'
                       '削弱明显偏离该预测值的其他假设，不能把组内任一假设视为更优、概率或责任；'
                       '需扩大相对时段或补充资料以区分组内假设。')})
    sample_type = {
        'model_output': '模型在相对时刻的瞬时浓度预测（非时段平均）',
        'field_guidance': ('现场若采集瞬时样或混合样/时段平均样，须记录样品类型、采样时长与依据；'
                           '混合样或时段平均不能直接当作模型瞬时预测值；采样频次/间隔不是区分候选的保证，'
                           '不得把监测规范频次或质控限值当作模型判别阈值。'),
    }
    model_applicability = {
        'conditions': ['一维恒定流主槽情景', '无潮汐/降雨/闸坝变化假设', '参考线、时间原点、负荷/时段与监测时区为用户确认假设'],
        'not_applicable_if': ['潮汐/非恒定回流影响无法确认', '闸坝调度或降雨改变流场', '支流汇合/入河关系不明'],
        'notice': ('模型时窗与可比预测仅适用于上述恒流主槽条件；条件变化不能直接沿用，'
                   '潮汐/回流不确定时建议考虑上下游双向采样作为补充核查思路（模型建议，非规范要求）。'),
    }
    field_verification_required = [
        '差异选点采样可达性、水体混匀与现场安全条件',
        '实际流向、潮汐/回流影响与支流汇入关系',
        '避开死水/回水/排污口/支流汇入口下游',
        '背景/区域对照与候选上游对照的现场区分',
        '实际样品类型、采样时长与带时区时间',
    ]
    measurement_plan = (
        f"{ADVICE_BOUNDARY} 模型建议差异选点：{location_label}。{relative_label}。"
        f"在同一相对时段测量{metric_label}（{metric_unit}），并在现场确认后的上游/背景对照点同方法同步测量；"
        f"{control['label']} {sample_type['field_guidance']} "
        '条件式解释：上游/背景对照同时段同指标同样异常 → 削弱“仅本候选新增排放”，指向背景/上游源/支流；'
        '上游/背景明显更低且特征不同 → 仅支持下游河段/候选贡献，不能单独证明候选/企业或排除所有上游源；'
        '实测接近零负荷 → 支持保留零负荷；实测接近某候选预测而偏离其他 → 支持该假设并削弱偏离假设；'
        '实测与全部保留假设预测均不符 → 不强化任一假设，需补充资料/复测。'
        + (' 预测相同不可区分提示：' + ' '.join(group['reason'] for group in indistinguishable_groups)
           if indistinguishable_groups else '')
        + f" {relative_notice} 采样可达性、混匀、安全与样品类型均待现场核实。{NO_THRESHOLD_NOTICE}")
    suggestion = {
        'suggestion_id': 'retest-1',
        'boundary': ADVICE_BOUNDARY,
        'not_monitoring_standard': True,
        'model_suggestion_only': True,
        'target_hypothesis_ids': [h['hypothesis_id'] for h in hypotheses],
        'location': {
            'chainage_m': target_x,
            'role': 'differential_sampling_point_model_suggestion',
            'label': location_label,
            'reference_wgs84': _reference_point(path, target_x) if path else None,
            'reference_wgs84_note': '按用户确认参考线插值的参考位置，不是现场实测坐标；采样可达性、混匀与安全待现场核实。',
            'field_verification_required': ['采样可达性', '水体混匀', '现场安全', '避开死水/回水/排污口/支流汇入口下游'],
        },
        'relative_time': {
            'model_relative_time_h': t_peak,
            'window_h': [t_low, t_high],
            'emission_relative_min': emission_relative_min,
            'label': relative_label,
            'notice': relative_notice,
            'time_basis': time_basis,
        },
        'indicator': {'key': metric_key, 'label': metric_label, 'unit': metric_unit},
        'sample_type': sample_type,
        'measurement_plan': _clip(measurement_plan, 3000),
        'control': control,
        'predicted_mgL': predicted_map,
        'predicted_spread_mgL': max_spread,
        'indistinguishable_groups': indistinguishable_groups,
        'indistinguishable_pairs': indistinguishable_pairs,
        'expected_differences': [
            {'hypothesis_id': hypothesis['hypothesis_id'],
             'label': hypothesis['display_label'],
             'predicted_mgL': predicted_map.get(hypothesis['hypothesis_id']),
             'other_predictions': [
                 {'label': other['display_label'], 'predicted_mgL': predicted_map.get(other['hypothesis_id'])}
                 for other in hypotheses if other['hypothesis_id'] != hypothesis['hypothesis_id']]}
            for hypothesis in hypotheses
        ],
        'weakening': weakening,
        'interpretation': interpretation,
        'model_applicability': model_applicability,
        'field_verification_required': field_verification_required,
        'limitations': [ADVICE_BOUNDARY, NO_THRESHOLD_NOTICE,
                        ('本选点下存在预测相同的保留假设组：' + '；'.join(
                            '、'.join(group['labels']) for group in indistinguishable_groups)
                         + '；现有条件下一次采样无法区分这些假设，不能据此选优或排除组内任一假设，需扩大相对时段/补充资料。')
                        if indistinguishable_groups else
                        '已检查本选点各保留假设预测；未发现模型数值相同的保留假设对。',
                        '模型预测基于用户确认参考线、时间原点、负荷/时段与固定观测，不是现场准确率或监测规范要求。',
                        '不输出概率、统计显著性、置信度、责任或“一定会检出”承诺。',
                        '时区/时间原点/配样未确认时相对时段仅作待核实参考；不得把历史观测时刻当未来计划。',
                        '一维恒流主槽模型不支持支流/二维回流；无法确认流向/支流/回流时不指定固定上游点或距离，'
                        '可考虑上下游双向采样作为补充核查思路（模型建议，非规范要求）。'],
        'time_basis': time_basis,
    }
    time_grid_digest = _digest({'t': ref_t})
    space_grid_digest = _digest({'x': ref_x})
    basis = {
        'comparison_id': comparison.get('comparison_id'),
        'input_fingerprint': (comparison.get('scope') or {}).get('input_fingerprint'),
        'matched_set_digest': (comparison.get('evidence') or {}).get('matched_set_digest'),
        'matched': (comparison.get('evidence') or {}).get('matched'),
        'target_hypothesis_ids': suggestion['target_hypothesis_ids'],
        'model_conditions_digest': (comparison.get('model_conditions') or {}).get('digest'),
        'time_grid_digest': time_grid_digest,
        'space_grid_digest': space_grid_digest,
        'time_grid_points': int(ref_t.size),
        'space_grid_points': int(ref_x.size),
        'solver': 'local_solve_water_quality_same_conditions',
        'selection_method': '同批固定观测/同一模型网格与相对时间基线下，对保留假设预测差最大的可核实候选差异点（非规范要求，无统一阈值）',
        'historical_predictions_note': ('阶段B内置逐记录预测对应不同采样桩号/相对时刻，不能拼成固定点时序；'
                                        '本阶段在相同固定模型条件/网格/负荷时段/参考线/排放时段/容限快照下'
                                        '本地只读重算有界可比预测，并记录网格摘要与输入指纹。'),
        'prediction_output_semantics': 'instantaneous_model_concentration_at_relative_time',
        'outside_observed_time_window': outside_observed,
        'indistinguishable_groups': [
            {'group_id': group['group_id'], 'hypothesis_ids': group['hypothesis_ids'],
             'labels': group['labels'], 'predicted_mgL': group['predicted_mgL']}
            for group in indistinguishable_groups
        ],
        'indistinguishable_pairs': indistinguishable_pairs,
        'note': '仅使用本次B对照快照有效假设与模型条件；不保存、不联网、不调用AI。',
    }
    return True, suggestion, [], basis, {
        'predicted_map': predicted_map,
        'metric_key': metric_key,
        'metric_label': metric_label,
        'metric_unit': metric_unit,
        'target_x': target_x,
        't_peak': t_peak,
        'time_grid_digest': time_grid_digest,
        'space_grid_digest': space_grid_digest,
    }


def _draft_seed(hypothesis, suggestion, prediction_info, comparison):
    synthetic = comparison.get('synthetic') is True
    metric_key, metric_label, metric_unit = _metric_info(comparison)
    label = hypothesis['display_label']
    role = hypothesis['role']
    lead = '零负荷（无新增源基线）' if role == 'baseline' else ('当前源' if role == 'current_source' else label)
    title = _clip(('[仿真] ' if synthetic else '') + f"模型建议复测草稿（非规范要求）：{lead}", 120)
    hypothesis_text = _clip(
        f"{ADVICE_BOUNDARY} {lead} 假说在本次用户容限内保留。"
        + ('零负荷假说：本次未新增排放源，观测可由背景、上游来水与既有反应解释。'
           if role == 'baseline' else
           '当前模型源假说：将当前污染情景源作为待验证解释，不表示已确认真实排口或责任。'
           if role == 'current_source' else
           '候选假说：按所选候选位置与本次确认负荷/时段假设验证，不表示真实排口或责任。')
        + (' 仿真/合成数据，仅用于受控演示，不关联真实企业或排口。' if synthetic else ''),
        2000)
    supporting = _clip('\n'.join(f"· {item}" for item in hypothesis.get('support') or []), 4000)
    opposing_lines = [f"· 反证/限制：{item}" for item in hypothesis.get('counterevidence') or []]
    opposing_lines += [f"· 未知/待核实：{item}" for item in hypothesis.get('unknowns') or []]
    opposing = _clip('\n'.join(opposing_lines), 4000)
    if suggestion and prediction_info:
        location = _clip(
            suggestion['location']['label'] + '；上游/背景对照：' + suggestion['control']['label']
            + ('（仿真测试位置，非现场真实位置）' if synthetic else ''),
            300)
        indicators = [metric_key]
        predicted = prediction_info['predicted_map'].get(hypothesis['hypothesis_id'])
        predicted_text = f"{predicted:.4g} {metric_unit}" if predicted is not None else '—'
        plan_lines = [
            ADVICE_BOUNDARY,
            suggestion['measurement_plan'],
            f"相对时段：{suggestion['relative_time']['label']}",
            suggestion['relative_time']['notice'],
            f"时间依据：{suggestion['relative_time']['time_basis']['notice']}",
            f"样品类型：{suggestion['sample_type']['model_output']}；{suggestion['sample_type']['field_guidance']}",
            f"本假设在目标点相对时段预测值约 {predicted_text}（模型预测，需复核，不是实测，也不是规范要求）。",
        ]
        base_plan = '\n'.join(plan_lines)
        if suggestion.get('indistinguishable_groups'):
            group_note = '不可区分保留假设组：' + '；'.join(
                f"{'、'.join(group['labels'])}（预测约 {group['predicted_mgL']:.4g} {metric_unit}）"
                '现有条件下一次采样无法区分，不能选优/排除组内任一假设，需扩大相对时段或补充资料'
                for group in suggestion['indistinguishable_groups'])
            plan = _clip_with_tail(base_plan, 3000, group_note)
        else:
            plan = _clip(base_plan, 3000)
    else:
        location = ''
        indicators = [metric_key]
        plan = _clip(
            f"{ADVICE_BOUNDARY} 当前缺少可比时空预测或对照证据不足：请先补充资料、核对参考线/时间原点/监测时区/模型条件；"
            '不虚构精确时间、点位或预测浓度，不把历史观测时刻当作未来计划；'
            '模型建议不是监测规范要求或法定/执法依据。', 3000)
    draft = {
        'title': title,
        'hypothesis': hypothesis_text,
        'supporting_notes': supporting,
        'opposing_notes': opposing,
        'status': 'open',
        'retest': {
            'location': location,
            'latitude': None,
            'longitude': None,
            'indicators': indicators,
            'plan': plan,
            'observed_at': '',
            'result': '',
        },
        'review': {'outcome': '', 'reviewer': '', 'notes': ''},
    }
    return Draft.model_validate(draft).model_dump()


def _snapshot_for(comparison, hypothesis, suggestion, prediction_available, prediction_basis, notices, limits):
    summary = {
        'status': comparison.get('status') or '',
        'outcome': comparison.get('outcome') or '',
        'verdict': _clip(comparison.get('verdict') or '', 3000),
        'conclusion': _clip(comparison.get('conclusion') or '', 3000),
        'matched': comparison.get('matched') if isinstance(comparison.get('matched'), int) else 0,
        'tolerance_mgL': _num(comparison.get('tolerance_mgL')),
        'tolerance_basis': _clip((comparison.get('tolerance') or {}).get('basis') or '', 500),
        'baseline_retained': comparison.get('baseline_retained') is True,
        'tied': comparison.get('tied') is True,
        'compatible_labels': [_clip(label, 120) for label in (comparison.get('compatible_labels') or [])][:10],
        'relative_groups': _safe(comparison.get('relative_groups') or [])[:10],
        'matched_set_digest': (comparison.get('evidence') or {}).get('matched_set_digest'),
    }
    warning = comparison.get('warning') or {}
    warning_ref = {key: warning.get(key) for key in ('sample_id', 'record_id', 'label', 'time', 'coord', 'grade') if key in warning}
    hyp_snapshot = {key: deepcopy(hypothesis.get(key)) for key in (
        'hypothesis_id', 'label', 'display_label', 'role', 'retained', 'baseline_retained',
        'disposition', 'relative_group', 'rmse_mgL', 'delta_rmse_vs_baseline_mgL',
        'within_user_rmse_threshold', 'support', 'counterevidence', 'unknowns', 'evidence_refs', 'boundary')}
    suggestion_snapshot = _safe(suggestion) if suggestion else None
    snapshot = {
        'version': SNAPSHOT_VERSION,
        'comparison_id': comparison.get('comparison_id'),
        'input_fingerprint': (comparison.get('scope') or {}).get('input_fingerprint'),
        'model_conditions_digest': (comparison.get('model_conditions') or {}).get('digest'),
        'warning': _safe(warning_ref),
        'comparison_summary': _safe(summary),
        'hypothesis': _safe(hyp_snapshot),
        'retest_suggestion': suggestion_snapshot,
        'prediction_available': bool(prediction_available),
        'prediction_basis': _safe(prediction_basis or {}),
        'synthetic': comparison.get('synthetic') is True,
        'notices': [_clip(item, 2000) for item in notices][:30],
        'limits': [_clip(item, 2000) for item in limits][:30],
    }
    return _safe(snapshot)


def _build_preview_payload(session, comparison):
    status, outcome = _status_display(comparison)
    hypotheses = _hypotheses(comparison)
    prediction = _compute_prediction(session, comparison, hypotheses)
    if len(prediction) == 4:
        prediction_available, suggestion, missing, prediction_basis = prediction
    else:
        prediction_available, suggestion, missing, prediction_basis, prediction_info = prediction
    suggestion_list = [suggestion] if suggestion else []
    prediction_info = locals().get('prediction_info') if prediction_available else None
    if prediction_info:
        for hypothesis in hypotheses:
            predicted = prediction_info['predicted_map'].get(hypothesis['hypothesis_id'])
            hypothesis['predicted_mgL'] = predicted
            hypothesis['retest_reference'] = {
                'relative_time_h': prediction_info['t_peak'],
                'target_chainage_m': prediction_info['target_x'],
                'indicator': prediction_info['metric_key'],
                'unit': prediction_info['metric_unit'],
                'time_basis': suggestion['relative_time']['time_basis'],
                'notice': '模型相对时段与参考线换算位置，不是历史观测时刻、未来预约时间或现场实测坐标。',
            }
    missing_all = list(missing or [])
    if not prediction_available and not missing_all:
        missing_all.append({
            'code': 'comparable_prediction_unavailable',
            'title': '缺少可比时空预测，仅建议补充资料',
            'detail': '当前无法在同一时间基准/模型条件/固定观测下输出可比预测或区分性时段；请补充资料，不虚构点位时段。',
            'action': {'label': '返回第2步核对对照与资料', 'step': 1, 'route': None},
        })
    notices = [
        ADVICE_BOUNDARY,
        NO_THRESHOLD_NOTICE,
        '保留与阶段B outcome 对应的零负荷及并列假设；不按最低RMSE排序选出单一来源，不输出概率、置信度或责任结论。',
        '仅在具有同一固定模型条件/网格/负荷时段/参考线/排放时段/容限快照的可比时空预测时给差异选点与相对时段；'
        '否则只列补资料动作，不虚构点位时段/预测浓度。',
        '复测相对时段不是历史观测时刻，也不是未来预约时间；不得将历史采样时刻当作未来计划；'
        '时间原点/时区/配样未确认时仅作待核实参考，不给精确钟点、日期或到达承诺。',
        '模型预测对应瞬时模型相对时刻浓度；混合样/时段平均不能直接当作瞬时值；监测规范频次/间隔不是区分保证。',
        '上游/背景对照为模型建议角色，非固定上游点或固定距离，非统一监测规范要求；须现场确认流向、支流/回流、'
        '死水/回水/排污口、采样可达性/混匀/安全并区分背景/区域对照与候选上游对照。',
        '模型仅支持一维恒定流主槽情景，不支持支流/二维回流；条件变化（潮汐/降雨/闸坝等）不能直接沿用。',
        '本预览只读：不调用AI、不联网、不保存项目或排查任务；确认后才通过既有排查任务结构新建 open 任务。',
        '观测并非无误差真值；绝对拟合质量未被独立评估，未提供统一可用数值阈值，观测值/质控限值不能当作模型RMSE容限。',
    ]
    if comparison.get('synthetic'):
        notices.insert(0, '当前为仿真/合成示例数据：假设、预测与复测草稿仅用于受控演示，不代表现实污染、真实企业或排口。')
    limits = [
        ADVICE_BOUNDARY,
        '建议基于当前模型与B对照快照，不是监测规范要求、不是法定或执法依据。',
        '无统一阈值；频次/间隔/质控限值不得当作模型判别阈值。',
        '观测非无误差真值；绝对拟合相容性未独立评估。',
        '相对时段不是历史观测时刻或未来确定日期；不承诺到达/峰值时刻。',
        '采样可达性、混匀、安全、流向/支流/回流与样品类型待现场核实；不保证一定会检出。',
        '不支持支流与二维回流；潮汐/降雨/闸坝变化不能直接沿用。',
    ]
    snapshot_bundle = {}
    for hypothesis in hypotheses:
        hypothesis['draft_seed'] = _draft_seed(hypothesis, suggestion, prediction_info, comparison)
        snapshot = _snapshot_for(comparison, hypothesis, suggestion, prediction_available,
                                 prediction_basis, notices, limits)
        snapshot_bundle[hypothesis['hypothesis_id']] = {
            'snapshot': snapshot,
            'seed_hash': value_hash(hypothesis['draft_seed']),
            'draft_seed': hypothesis['draft_seed'],
        }
    fp, scope_id = board_context(session)
    preview_id = str(uuid4())
    result = {
        'stage': 'source-retest',
        'version': MODULE_VERSION,
        'preview_id': preview_id,
        'scope_id': scope_id,
        'expected_revision': session.investigations['revision'],
        'comparison_id': comparison.get('comparison_id'),
        'scope': deepcopy(comparison.get('scope') or {}),
        'synthetic': comparison.get('synthetic') is True,
        'synthetic_notice': comparison.get('synthetic_notice'),
        'data_identity': comparison.get('data_identity'),
        'sample_meta': comparison.get('sample_meta'),
        'warning': comparison.get('warning'),
        'comparison_summary': {
            'status': status, 'outcome': outcome,
            'verdict': comparison.get('verdict'),
            'conclusion': comparison.get('conclusion'),
            'matched': comparison.get('matched'),
            'tolerance_mgL': comparison.get('tolerance_mgL'),
            'tolerance_basis': (comparison.get('tolerance') or {}).get('basis'),
            'baseline_retained': comparison.get('baseline_retained') is True,
            'tied': comparison.get('tied') is True,
            'compatible_labels': deepcopy(comparison.get('compatible_labels') or []),
            'relative_groups': deepcopy(comparison.get('relative_groups') or []),
            'matched_set_digest': (comparison.get('evidence') or {}).get('matched_set_digest'),
        },
        'hypotheses': hypotheses,
        'prediction_available': bool(prediction_available),
        'comparable_prediction_available': bool(prediction_available),
        'prediction_basis': _safe(prediction_basis or {}),
        'retest_suggestions': _safe(suggestion_list),
        'missing': _safe(missing_all),
        'notices': notices,
        'limits': limits,
        'advice_boundary': ADVICE_BOUNDARY,
        'not_monitoring_standard': True,
        'model_suggestion_only': True,
    }
    cache = _preview_cache(session)
    cache[preview_id] = {
        'preview_id': preview_id,
        'created_at': utc_now(),
        'expires_at': time.time() + PREVIEW_TTL,
        'comparison_id': comparison.get('comparison_id'),
        'input_fingerprint': (comparison.get('scope') or {}).get('input_fingerprint'),
        'project_id': session.project_id or None,
        'analysis_revision': session.analysis_revision,
        'results_revision': session.results_revision,
        'data_version': (comparison.get('scope') or {}).get('data_version'),
        'board_scope_id': scope_id,
        'board_revision': session.investigations['revision'],
        'board_fingerprints': fp,
        'model_conditions_digest': (comparison.get('model_conditions') or {}).get('digest'),
        'synthetic': comparison.get('synthetic') is True,
        'hypothesis_records': {
            hid: {'snapshot': record['snapshot'], 'seed_hash': record['seed_hash']}
            for hid, record in snapshot_bundle.items()
        },
        'confirmed_hypotheses': [],
        'result': _safe(result),
    }
    return _safe(result)


def build_source_retest_preview(session, request):
    comparison = _current_comparison(session, request.comparison_id)
    return _build_preview_payload(session, comparison)


def _provenance_items(session):
    board = session.investigations if isinstance(getattr(session, 'investigations', None), dict) else {}
    items = board.get('items') if isinstance(board.get('items'), list) else []
    for item in items:
        if not isinstance(item, dict):
            continue
        origin = item.get('origin')
        if not isinstance(origin, dict) or 'retest_evidence' not in origin:
            continue
        try:
            provenance = validate_provenance(origin.get('retest_evidence'))
        except (ValueError, TypeError) as exc:
            raise RetestConfirmError('已有复测证据来源标记无效；请刷新排查板或核对项目后重试。', 409) from exc
        if provenance is None:
            raise RetestConfirmError('已有复测证据来源标记无效；请刷新排查板或核对项目后重试。', 409)
        yield item, provenance


def _provenance_context_current(session, provenance):
    try:
        comparison = _current_comparison(session, provenance['comparison_id'])
    except RetestConfirmError:
        return False
    scope = comparison.get('scope') or {}
    if provenance['input_fingerprint'] != scope.get('input_fingerprint'):
        return False
    if provenance['project_id'] != (session.project_id or None):
        return False
    if provenance['analysis_revision'] != session.analysis_revision:
        return False
    if provenance['results_revision'] != session.results_revision:
        return False
    return True


def _confirm_response(session, task_id, preview_id, hypothesis_id, request_id, idempotent):
    from .investigations import public_board
    return {
        'board': public_board(session),
        'task_id': task_id,
        'preview_id': preview_id,
        'hypothesis_id': hypothesis_id,
        'request_id': request_id,
        'idempotent': idempotent,
        'persisted_project': bool(session.project_id),
        'notice': (
            '该确认请求已处理，未重复创建排查任务；模型建议不是监测规范要求。' if idempotent else
            ('已确认并保存为新的排查任务（status=open）；已保留原有草稿/任务；'
             '该任务来源为模型与对照结果的复测建议，不是监测规范要求、不是法定或执法依据。')
        ),
    }


def confirm_source_retest(session, payload):
    """显式确认保存为新的排查任务；只新建、不覆盖原草稿/任务，幂等。"""
    preview_id = str(payload.preview_id)
    request_id = str(payload.request_id)
    hypothesis_id = payload.hypothesis_id
    submitted_draft = payload.draft.model_dump()
    submitted_hash = value_hash(submitted_draft)

    existing_by_request = []
    existing_by_preview = []
    for item, provenance in _provenance_items(session):
        if provenance['request_id'] == request_id:
            existing_by_request.append((item, provenance))
        if (provenance['preview_id'] == preview_id
                and provenance['hypothesis_id'] == hypothesis_id):
            existing_by_preview.append((item, provenance))
    if existing_by_request:
        item, provenance = existing_by_request[0]
        if (provenance['preview_id'] != preview_id
                or provenance['hypothesis_id'] != hypothesis_id):
            raise RetestConfirmError('该确认请求ID已用于其他任务，不能重复使用。', 409)
        if provenance['draft_hash'] != submitted_hash:
            raise RetestConfirmError('同一确认请求对应的草稿内容不一致，已拒绝重复提交；请保留草稿并核对。', 409)
        if not _provenance_context_current(session, provenance):
            raise RetestConfirmError('原对照或数据已变化，旧确认请求已失效；请重新生成复测建议。', 409)
        return _confirm_response(session, item.get('id'), preview_id, hypothesis_id, request_id, True)
    if existing_by_preview:
        item, provenance = existing_by_preview[0]
        if provenance['draft_hash'] != submitted_hash:
            raise RetestConfirmError(
                '该预览假设已保存为排查任务；如需修改请在排查板编辑已有任务，避免重复创建或覆盖原草稿。', 409)
        if not _provenance_context_current(session, provenance):
            raise RetestConfirmError('原对照或数据已变化，旧确认请求已失效；请重新生成复测建议。', 409)
        return _confirm_response(session, item.get('id'), preview_id, hypothesis_id, request_id, True)

    entry = _get_preview(session, preview_id)
    if entry.get('comparison_id') is None or entry.get('input_fingerprint') is None:
        raise RetestConfirmError('预览快照无效，请重新生成复测建议。', 409)
    try:
        comparison = _current_comparison(session, entry['comparison_id'])
    except RetestConfirmError:
        raise RetestConfirmError('原对照已变化或已失效，请重新运行同批对照后生成复测建议。', 409) from None
    if (comparison.get('scope') or {}).get('input_fingerprint') != entry['input_fingerprint']:
        raise RetestConfirmError('对照输入已变化，请重新生成复测建议。', 409)
    if (entry.get('project_id') != (session.project_id or None)
            or entry.get('analysis_revision') != session.analysis_revision
            or entry.get('results_revision') != session.results_revision
            or entry.get('data_version') != (comparison.get('scope') or {}).get('data_version')):
        raise RetestConfirmError('项目或数据版本已变化，旧复测预览已失效；请保留草稿并重新生成复测建议。', 409)
    fp, scope_id = board_context(session)
    if (entry.get('board_scope_id') != scope_id
            or entry.get('board_revision') != session.investigations['revision']):
        raise RetestConfirmError('排查记录或项目上下文已变化；已保留草稿，请重新载入/生成复测建议后再确认。', 409)
    record = (entry.get('hypothesis_records') or {}).get(hypothesis_id)
    if not isinstance(record, dict) or not isinstance(record.get('snapshot'), dict):
        raise RetestConfirmError('所选假设不在当前复测预览中，请重新生成复测建议。', 409)
    if payload.draft.status != 'open':
        raise ValueError('新确认任务须保持“待排查”状态；复测与复核请在排查板中另行记录')
    snapshot = deepcopy(record['snapshot'])
    provenance = {
        'version': PROVENANCE_VERSION,
        'preview_id': preview_id,
        'request_id': request_id,
        'hypothesis_id': hypothesis_id,
        'confirmed_at': utc_now(),
        'draft_hash': submitted_hash,
        'seed_draft_hash': record['seed_hash'],
        'comparison_id': entry['comparison_id'],
        'input_fingerprint': entry['input_fingerprint'],
        'project_id': session.project_id or None,
        'analysis_revision': session.analysis_revision,
        'results_revision': session.results_revision,
        'data_version': entry['data_version'],
        'evidence_digest': snapshot_evidence_digest(snapshot),
        'snapshot': snapshot,
        'snapshot_digest': snapshot_hash(snapshot),
        'model_conditions_digest': entry.get('model_conditions_digest'),
        'synthetic': entry.get('synthetic') is True,
    }
    try:
        provenance = validate_provenance(provenance)
    except (ValueError, TypeError) as exc:
        raise RetestConfirmError('复测证据快照校验失败，请重新生成复测建议。', 409) from exc
    board, task_id = create_task(session, Create(
        scope_id=scope_id,
        expected_revision=session.investigations['revision'],
        draft=payload.draft,
        reference=None,
    ))
    item = next((candidate for candidate in board['items'] if candidate.get('id') == task_id), None)
    if item is None:
        raise RuntimeError('新排查任务未在提交板中找到')
    item.setdefault('origin', {})['retest_evidence'] = provenance
    from .investigations import validate_board
    try:
        validate_board(board)
    except (ValueError, TypeError) as exc:
        raise RetestConfirmError('排查任务证据快照校验失败，请重新生成复测建议。', 409) from exc
    from .routers.investigations import commit as commit_board
    result = commit_board(session, board, task_id)
    issued = getattr(session, '_retest_issued_snapshots', None)
    if not isinstance(issued, dict):
        issued = {}
        setattr(session, '_retest_issued_snapshots', issued)
    issued[(provenance['snapshot_digest'], provenance['request_id'])] = {
        'comparison_id': provenance['comparison_id'],
        'input_fingerprint': provenance['input_fingerprint'],
        'model_conditions_digest': provenance['model_conditions_digest'],
        'request_id': provenance['request_id'],
        'hypothesis_id': provenance['hypothesis_id'],
        'draft_hash': provenance['draft_hash'],
    }
    entry['board_revision'] = session.investigations['revision']
    entry['confirmed_hypotheses'] = list(dict.fromkeys(
        [*(entry.get('confirmed_hypotheses') or []), hypothesis_id]))
    if set(entry.get('hypothesis_records') or {}).issubset(set(entry['confirmed_hypotheses'])):
        _remove_preview(session, preview_id)
    return {**result, **_confirm_response(session, task_id, preview_id, hypothesis_id,
                                          request_id, False)}
