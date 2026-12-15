"""独立解析浓度驱动的走航情景对照。固定合成问题，不依赖用户项目或在线服务。"""
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.session import Session
from backend.scenario_comparison import compare, ComparisonRequest
from river_model.fixtures import reference_fixture, analytic_observations
from river_model.wq_engine import solve_water_quality

# 与 docs/国赛评审指南.md 的演示表格一致（完整四位小数，单位 mg/L）。
DOCUMENTED_RMSE = {
    90.: (0.2449, 0.2370, 0.0151, 0.2180),
    150.: (0.3746, 0.3664, 0.2226, 0.0220),
    300.: (0.0048, 0.0037, 0.2287, 0.3525),
}


def validate():
    with tempfile.TemporaryDirectory(prefix='scenario-validation-') as isolated:
        with patch.dict(os.environ, {'WQ_PROJECT_HOME': isolated}):
            config, hydro, *_ = reference_fixture(nodes=50)
            session = Session('analytic-comparison')
            model = session.get_river_state()
            if not Path(model.output_dir).resolve().is_relative_to(Path(isolated).resolve()):
                raise AssertionError('情景验证未使用隔离临时项目目录')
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
                scenarios = result['scenarios']
                labels = [s['label'] for s in scenarios]
                if labels != ['零负荷', '当前源', '备选1', '备选2']:
                    raise AssertionError(f'情景标签顺序变化：{labels}')
                for s, documented in zip(scenarios, DOCUMENTED_RMSE[source]):
                    if abs(s['rmse_mgL'] - documented) > 5e-5 + 1e-12:
                        raise AssertionError(
                            f'源位置 {source:g} m 的 {s["label"]} RMSE {s["rmse_mgL"]:.6f} '
                            f'与文档 {documented:.4f} 不一致，请同步核对文档容限与数值')


def main():
    validate()


if __name__ == "__main__":
    main()
