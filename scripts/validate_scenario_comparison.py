"""独立解析浓度驱动的走航情景对照。固定合成问题，不依赖用户项目或在线服务。"""
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.session import Session
from backend.scenario_comparison import compare, ComparisonRequest
from river_model.fixtures import reference_fixture, analytic_observations
from river_model.wq_engine import solve_water_quality


def main():
    config, hydro, *_ = reference_fixture(nodes=50)
    session = Session('analytic-comparison')
    model = session.get_river_state()
    model.config = config
    model.hydro_result = hydro
    model.wq_result = solve_water_quality(
        config, hydro, chainage_m=300., load_kg=.5, duration_min=3., simulation_hours=.5,
        source_start_h=.03, wq_refinement=4, output_interval_s=10.)
    session.river_ui['alignment'] = dict(
        reference_path=[[0., 0.], [0., .00539]], model_origin='2025-01-01T00:00:00+08:00',
        confirmed=True, reference_note='受控解析算例，赤道直线')
    request = ComparisonRequest(alternatives_m=[90., 150.], tolerance_mgL=.05, revision=0)
    times = np.arange(180, 1441, 30) / 3600
    xs = np.linspace(210, 400, len(times))
    # 同一采样路线在靠下游的源情景中错过主要响应，保留这个不可区分的回归案例。
    expected = {90.: [90.], 150.: [150.], 300.: [None, 300.]}
    for source, accepted in expected.items():
        values = analytic_observations(times, xs, width=8., depth=1., speed=.25,
            source=source, mass=.5, start=.03, duration=3., order=128)
        session.df = pd.DataFrame(dict(
            datetime=pd.date_range('2025-01-01 00:03:00', periods=len(times), freq='30s'),
            latitude=0., longitude=np.degrees(xs / 6371000), ammonia_nitrogen=values))
        result = compare(session, request)
        actual = [s['requested_m'] for s in result['scenarios'] if s['within']]
        print(json.dumps({'synthetic_source_m': source, 'matched': result['matched'],
            'rmse_mgL': {s['label']: s['rmse_mgL'] for s in result['scenarios']},
            'compatible_m': actual, 'verdict': result['verdict']}, ensure_ascii=False))
        if result['matched'] != len(times) or actual != accepted:
            raise AssertionError('固定情景的配对数量或容限内名单发生变化，请核对数值和配准')


if __name__ == '__main__':
    main()
