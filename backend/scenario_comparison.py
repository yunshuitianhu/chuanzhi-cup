"""已配准的走航记录上比较固定负荷单源假设，不写入当前模型或推断责任。"""
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat

from river_model.observations import sample_water_quality
from river_model.wq_engine import solve_water_quality
from .cruise_alignment import alignment_result


class ComparisonRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    alternatives_m: list[FiniteFloat] = Field(min_length=1, max_length=3)
    tolerance_mgL: FiniteFloat = Field(gt=0)
    revision: int = Field(ge=0)


def compare(session, request, *, aligned=None, load_kg=None, source_start_h=None, duration_min=None):
    aligned = aligned if aligned is not None else alignment_result(session)
    if not aligned.get('config'):
        raise ValueError('请先保存时空配准配置')
    rows = [row for row in aligned['rows'] if row['status'] == 'matched']
    if len(rows) < 3:
        raise ValueError('至少需要三条有效配准记录才能对照，请核对时段、参考线及缺测情况')
    times = np.array([r['time_h'] for r in rows])
    xs = np.array([r['chainage_m'] for r in rows])
    measured = np.array([r['measured_mgL'] for r in rows])
    metric = aligned['config']['constituent']
    state = session.river_state
    current = state.wq_result
    p = current.params
    keys = ('pollutant_type', 'duration_min', 'simulation_hours', 'source_start_h',
            'output_interval_s', 'wq_refinement')
    if (p.get('source_mode') != 'single' or
            any(p.get(k) is None for k in (*keys, 'chainage_m', 'load_kg')) or
            p['load_kg'] <= 0 or p['source_start_h'] >= p['simulation_hours']):
        raise ValueError('请重新运行模拟时段内有正负荷的单源污染事件')
    if metric == 'ammonia' and p['pollutant_type'] == 'cbod':
        raise ValueError('当前模型中 CBOD 排放不能直接作为氨氮源，请改用氨氮排放或核对溶解氧')
    effective_load = float(p['load_kg'] if load_kg is None else load_kg)
    effective_start = float(p['source_start_h'] if source_start_h is None else source_start_h)
    effective_duration = float(p['duration_min'] if duration_min is None else duration_min)
    if (not all(np.isfinite([effective_load, effective_start, effective_duration]))
            or effective_load <= 0 or effective_start < 0 or effective_duration <= 0):
        raise ValueError('负荷须为正数，排放开始时刻须为非负，持续时间须为正数')
    if effective_start >= p['simulation_hours']:
        raise ValueError('排放开始时刻须早于当前模拟时长')
    overridden = bool(
        (load_kg is not None and abs(effective_load - float(p['load_kg'])) > 1e-12) or
        (source_start_h is not None and abs(effective_start - float(p['source_start_h'])) > 1e-12) or
        (duration_min is not None and abs(effective_duration - float(p['duration_min'])) > 1e-12))
    positions = [p['chainage_m'], *request.alternatives_m]
    grid = np.asarray(current.chainage)
    if any(not grid[0] <= x <= grid[-1] for x in positions):
        raise ValueError(f'排放桩号须在 {grid[0]:g} 至 {grid[-1]:g} m 内')
    nodes = [int(np.argmin(abs(grid - x))) for x in positions]
    if len(set(nodes)) < len(nodes):
        raise ValueError('候选与当前源或其他候选落在同一水质节点，无法区分，请调整桩号')
    diag = p.get('numerical_diagnostics') or {}
    steps = diag.get('transport_steps_upper_bound')
    if not steps or not diag.get('requested_dt_s'):
        raise ValueError('缺少计算量记录，请重新运行污染事件')
    # 当前场直接读取（未改假设时保持兼容）。新增求解包括零负荷和每个备选；
    # 修改负荷/时段假设时所有有源情景按同一假设重算，当前源不再沿用旧缓存值。
    total = steps * (1 + len(request.alternatives_m))
    if total > 200_000 or total * len(grid) > 50_000_000:
        raise ValueError('联合计算量过大，请减少候选或缩短模拟时长后重跑')
    fixed = {key: p[key] for key in keys}
    fixed['duration_min'] = effective_duration
    fixed['source_start_h'] = effective_start

    def predict(x, load):
        field = solve_water_quality(state.config, state.hydro_result, **fixed,
                                    chainage_m=x, load_kg=load, dt_s=diag['requested_dt_s'])
        if not np.array_equal(field.chainage, grid):
            raise ValueError('新旧水质网格不一致，请重新运行污染事件')
        if overridden:
            if field.t[0] > float(np.min(times)) + 1e-9 or field.t[-1] < float(np.max(times)) - 1e-9:
                raise ValueError('修改后的模拟时段未覆盖配准观测时段，请核对排放时间或重跑水动力/污染事件')
        elif not np.array_equal(field.t, current.t):
            raise ValueError('新旧时空网格不一致，请重新运行污染事件')
        return sample_water_quality(field, times, xs, metric)

    baseline = predict(positions[0], 0.)
    scenarios = []
    predictions = []

    def record(label, predicted, position=None, node=None):
        residual = predicted - measured
        rmse = float(np.sqrt(np.mean(residual ** 2)))
        if not np.isfinite(rmse):
            raise ValueError('对照误差非有限数，请核对输入')
        worst = int(np.argmax(abs(residual)))
        predictions.append(predicted)
        scenarios.append(dict(label=label, requested_m=position,
            effective_m=None if node is None else float(grid[node]),
            rmse_mgL=rmse, within=rmse <= request.tolerance_mgL,
            gain_mgL=scenarios[0]['rmse_mgL'] - rmse if scenarios else 0.,
            worst={**rows[worst], 'simulated_mgL': float(predicted[worst])}))

    record('零负荷', baseline)
    current_predicted = (predict(positions[0], effective_load) if overridden
                         else np.array([r['simulated_mgL'] for r in rows]))
    record('当前源', current_predicted, positions[0], nodes[0])
    current_residual = current_predicted - measured
    current_fit_metrics = {
        'rmse_mgL': float(np.sqrt(np.mean(current_residual ** 2))),
        'mae_mgL': float(np.mean(abs(current_residual))),
        'bias_mgL': float(np.mean(current_residual)),
        'matched': len(rows),
    }
    for i, x in enumerate(request.alternatives_m, 1):
        record(f'备选{i}', predict(x, effective_load), x, nodes[i])
    compatible = [s['label'] for s in scenarios if s['within']]
    if not compatible:
        verdict = '所有情景均超出容限。请复核背景浓度、负荷、时钟和流量。'
    elif len(compatible) > 1:
        verdict = '、'.join(compatible) + '均在容限内，现有观测无法按此条件区分。'
    elif compatible == ['零负荷']:
        verdict = '仅零负荷在容限内。现有设定未获支持，不能据此排除其他排放。'
    else:
        verdict = '仅' + compatible[0] + '在容限内。建议用独立时段或上下游同步采样复核。'
    # 只在有观测的时空位置比较。多组符合时，仅检查这些仍待区分的情景。
    selected = [i for i, s in enumerate(scenarios) if len(compatible) < 2 or s['within']]
    spread = np.ptp([predictions[i] for i in selected], axis=0)
    index = int(np.argmax(spread))
    contrast = None
    if spread[index] > 0:
        contrast = {k: rows[index][k] for k in ('record_id', 'time_h', 'chainage_m', 'measured_mgL')}
        contrast.update(spread_mgL=float(spread[index]), values=[
            dict(label=scenarios[i]['label'], mgL=float(predictions[i][index])) for i in selected])
    return dict(scenarios=scenarios, verdict=verdict, contrast=contrast, matched=len(rows), constituent=metric,
                tolerance_mgL=request.tolerance_mgL, load_kg=effective_load,
                current_fit_metrics=current_fit_metrics, **fixed)
