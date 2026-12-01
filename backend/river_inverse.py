"""受控单源反演的 Web 服务：固定场景、识别/拒绝、下游情景预览。

不读取当前项目数据，不写会话/项目/报告；所有输出都是合成/受控条件，
不是现场准确率，也不对应污染责任认定。
"""
from __future__ import annotations

import time

import numpy as np

from river_model.fixtures import build_scenario, scenario_catalog
from river_model.inverse import fit_single_source
from river_model.observations import sample_water_quality
from river_model.wq_engine import solve_water_quality

SCOPE_NOTICE = (
    '受控恒定流单源实验；不是现场准确率；不认定责任；'
    '下游为情景推演，不是实时预报。'
)


def catalog() -> dict:
    """场景元数据；不返回观测、真值或任何当前项目数据。"""
    return {'scenarios': scenario_catalog(), 'scope_notice': SCOPE_NOTICE}


def _checked_chainages(scenario: dict, requested) -> list[float]:
    """校验下游桩号；默认值来自 fixture。"""
    length = float(scenario['metadata']['length_m'])
    values = scenario['preview_chainages_m'] if requested is None else requested
    chainages = [float(v) for v in values]
    if not 1 <= len(chainages) <= 20:
        raise ValueError('下游桩号须为 1—20 个')
    if (not np.all(np.isfinite(chainages)) or min(chainages) < 0
            or max(chainages) > length or any(
                b <= a for a, b in zip(chainages, chainages[1:]))):
        raise ValueError('下游桩号须为河段内严格递增的有限数')
    return chainages


def _preview(scenario: dict, estimate: dict | None, chainages: list[float]):
    if not estimate:
        return None
    source = float(estimate['source_m'])
    if any(value <= source + 1e-9 for value in chainages):
        raise ValueError('下游桩号须大于估计源位置；未计算下游预览')
    downstream = list(chainages)
    hours = float(scenario['preview_hours'])
    times = np.asarray(scenario['preview_times_h'], dtype=float)
    result = solve_water_quality(
        scenario['config'], scenario['hydro'], load_kg=float(estimate['load_kg']),
        chainage_m=source, duration_min=float(scenario['duration_min']),
        simulation_hours=hours, dt_s=float(scenario['dt_s']),
        source_start_h=float(scenario['source_start_h']), output_times_h=times,
        wq_refinement=int(scenario['wq_refinement']),
    )
    series, peaks = [], []
    for chainage in downstream:
        values = np.asarray(
            sample_water_quality(result, times, np.full(len(times), chainage)), dtype=float)
        peak_index = int(np.argmax(values))
        series.append({
            'chainage_m': chainage,
            'times_h': [float(value) for value in times],
            'concentrations_mgL': [float(value) for value in values],
        })
        peaks.append({
            'chainage_m': chainage,
            'peak_mgL': float(values[peak_index]),
            'peak_time_h': float(times[peak_index]),
        })
    return {
        'source_m': source,
        'load_kg': float(estimate['load_kg']),
        'simulation_hours': hours,
        'series': series,
        'peaks': peaks,
    }


def run(scenario_id: str, downstream_chainages_m=None) -> dict:
    """运行一个固定受控场景；未知场景抛 KeyError，参数/预算问题抛 ValueError。"""
    scenario = build_scenario(scenario_id)
    chainages = _checked_chainages(scenario, downstream_chainages_m)
    started = time.perf_counter()
    observations = scenario['observations']
    result = fit_single_source(
        scenario['config'], scenario['hydro'],
        observations['times_h'], observations['chainages_m'],
        observations['concentrations_mgL'], observations['sigma_mgL'],
        scenario['source_candidates_m'], scenario['load_bounds_kg'],
        source_start_h=scenario['source_start_h'], duration_min=scenario['duration_min'],
        dt_s=scenario['dt_s'], wq_refinement=scenario['wq_refinement'],
        holdout=scenario['holdout'], response_gain_bounds=scenario['response_gain_bounds'],
        calibration_reference=scenario['calibration_reference'],
        max_forward_evaluations=scenario['max_forward_evaluations'],
    )
    preview_error = None
    try:
        preview = _preview(scenario, result['estimate'], chainages)
    except ValueError as exc:
        preview, preview_error = None, str(exc)
    response = {
        **result,
        'scenario': scenario['metadata'],
        'truth': scenario['truth'],
        'preview': preview,
        'runtime_seconds': round(time.perf_counter() - started, 3),
        'scope_notice': SCOPE_NOTICE,
    }
    if preview_error:
        response['preview_error'] = preview_error
    return response
