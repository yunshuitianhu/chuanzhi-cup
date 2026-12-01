"""受控单源反演的共享算例：均匀水动力、解析真值与固定 Web 场景。

本模块只生成情景数据，不改变反演门槛。Web 演示和离线验证共用同一套
`uniform_hydro` / `analytic_observations` / `reference_fixture`，避免两份实现漂移。
所有结果都是合成/受控条件，不是现场实测，也不是现场准确率。
"""
import numpy as np

from .config import RiverConfig
from .state import HydroResult

# 固定场景的几何、真值与预期状态。新增场景必须同时给出真值和预期拒绝状态，
# 不能让前端自己猜“这次应该成功还是失败”。
SCENARIO_SPECS = {
    'controlled_uniform_600m_pass': {
        'title': '600 m 受控通过案例',
        'description': '600 m 均匀恒定流，合成真值源位于 150 m、负荷 0.5 kg；用于演示识别、近优候选和下游情景预览。',
        'length_m': 600., 'width_m': 8., 'depth_m': 1., 'velocity_ms': .25, 'load_kg': .5,
        'preview_hours': 2., 'expected_status': 'identified_in_scenario',
    },
    'controlled_uniform_1800m_pass': {
        'title': '1800 m 受控通过案例',
        'description': '1800 m 均匀恒定流，合成真值源位于 450 m、负荷 2 kg；用于演示不同河长下的识别稳定性。',
        'length_m': 1800., 'width_m': 20., 'depth_m': 2., 'velocity_ms': .25, 'load_kg': 2.,
        'preview_hours': 4., 'expected_status': 'identified_in_scenario',
    },
    'controlled_uniform_600m_wrong_velocity': {
        'title': '600 m 错误流速负例',
        'description': '观测按 0.25 m/s 生成，拟合时故意使用 0.325 m/s；预期模型失配，系统不应给出估计。',
        'length_m': 600., 'width_m': 8., 'depth_m': 1., 'velocity_ms': .25, 'load_kg': .5,
        'fit_velocity_factor': 1.3, 'preview_hours': 2., 'expected_status': 'model_mismatch',
    },
    'controlled_uniform_600m_before_emission': {
        'title': '600 m 排放前负例',
        'description': '全部观测早于排放开始时刻；预期信号不足，系统不应给出估计。',
        'length_m': 600., 'width_m': 8., 'depth_m': 1., 'velocity_ms': .25, 'load_kg': .5,
        'early': True, 'preview_hours': 2., 'expected_status': 'unidentifiable',
    },
}

SCENARIO_ORDER = (
    'controlled_uniform_600m_pass',
    'controlled_uniform_1800m_pass',
    'controlled_uniform_600m_wrong_velocity',
    'controlled_uniform_600m_before_emission',
)


def uniform_hydro(length, width, depth, speed, nodes):
    """均匀矩形断面的单帧恒定流水动力。"""
    x = np.linspace(0, length, nodes)
    area = np.full((1, nodes), width * depth)
    return HydroResult(
        t=np.array([0.]), chainage=x, water_level=np.full_like(area, depth),
        discharge=area * speed, velocity=np.full_like(area, speed), area=area,
        params={'engine': 'analytic_uniform_steady_fixture', 'tidal_amplitude_m': 0.},
    )


def analytic_observations(t, x, *, width, depth, speed, source, mass, start, duration, order=64):
    """常系数无限域点浓度 Green 函数的排放时间积分，单位 mg/L。

    与被测输移器/源项/采样器独立实现；本参照仅适用于关闭氨氮反应的受控算例。
    """
    shear = (9.81 * depth * (.028 * speed / depth ** (2 / 3)) ** 2) ** .5
    diffusion = float(np.clip(.011 * speed ** 2 * width ** 2 / (depth * shear), .5, 5000.))
    nodes, weights = np.polynomial.legendre.leggauss(order)
    answer = np.zeros(len(t))
    for i, (time, position) in enumerate(zip(t, x)):
        stop = min(start * 3600 + duration * 60, time * 3600)
        interval = stop - start * 3600
        if interval <= 0:
            continue
        release = start * 3600 + interval * (nodes + 1) / 2
        age = time * 3600 - release
        kernel = np.exp(-(position - source - speed * age) ** 2 / (4 * diffusion * age)) / np.sqrt(4 * np.pi * diffusion * age)
        answer[i] = mass * 1000 / (width * depth * duration * 60) * interval / 2 * (kernel @ weights)
    return .2 + answer


def reference_fixture(length=600., width=8., depth=1., speed=.25, load=.5, nodes=100):
    """解析真值算例；返回 config、hydro、观测时空、精确浓度、峰值和积分误差。

    默认 100 个水动力断面，供离线验证使用；Web 演示可传 nodes=50。
    """
    cfg = RiverConfig(
        length_m=length, width_avg_m=width, depth_avg_m=depth,
        depth_range_m=(depth, depth), ammonia_nh3_mgL=.2, bod_cbod_mgL=0.,
        k_nitrification=0., k_sediment_oxygen_demand=0., k_reaeration_base=0.,
        dissolved_oxygen_mgL=8., water_temp_C=20.,
    )
    start, duration = .03, 3.
    t = np.repeat(start + length / speed / 3600 * np.linspace(.12, .45, 12), 4)
    x = np.tile(length * np.array([.40, .48, .56, .64]), 12)
    args = dict(width=width, depth=depth, speed=speed, source=length * .25, mass=load,
                start=start, duration=duration)
    exact = analytic_observations(t, x, **args)
    independent = analytic_observations(t, x, order=128, **args)
    peak = float(max(exact - .2))
    quadrature_error = float(max(abs(exact - independent)) / peak)
    if quadrature_error > 1e-6:
        raise AssertionError('独立解析积分未收敛')
    return cfg, uniform_hydro(length, width, depth, speed, nodes), t, x, exact, peak, quadrature_error


def _scenario_metadata(scenario_id, spec):
    return {
        'id': scenario_id,
        'title': spec['title'],
        'description': spec['description'],
        'length_m': float(spec['length_m']),
        'width_m': float(spec['width_m']),
        'depth_m': float(spec['depth_m']),
        'velocity_ms': float(spec['velocity_ms']),
        'fit_velocity_ms': float(spec['velocity_ms'] * spec.get('fit_velocity_factor', 1.)),
        'n_cross_sections': 50,
        'wq_refinement': 4,
        'dt_s': 30.,
        'source_start_h': .03,
        'duration_min': 3.,
        'candidates_m': [float(spec['length_m'] * f) for f in (.15, .20, .25, .30, .35)],
        'load_bounds_kg': [0., float(2 * spec['load_kg'])],
        'expected_status': spec['expected_status'],
        'preview_hours': float(spec['preview_hours']),
        'preview_chainages_m': [float(spec['length_m'] * f) for f in (.5, .75, 1.)],
    }


def scenario_catalog():
    """返回前端可见的场景元数据；不返回观测和真值。"""
    return [_scenario_metadata(scenario_id, SCENARIO_SPECS[scenario_id]) for scenario_id in SCENARIO_ORDER]


def build_scenario(scenario_id):
    """生成一次固定场景；每次返回新数组，调用方不能修改共享状态。"""
    if scenario_id not in SCENARIO_SPECS:
        raise KeyError(scenario_id)
    spec = SCENARIO_SPECS[scenario_id]
    length, width, depth, speed = (float(spec[key]) for key in ('length_m', 'width_m', 'depth_m', 'velocity_ms'))
    load = float(spec['load_kg'])
    cfg, hydro, t, x, exact, peak, quadrature_error = reference_fixture(
        length, width, depth, speed, load, nodes=50)
    metadata = _scenario_metadata(scenario_id, spec)
    truth = {'source_m': float(length * .25), 'load_kg': load, 'response_gain': 1.,
             'note': '合成真值，仅用于运行后对照，不参与拟合或候选选择'}
    if spec.get('early'):
        t = np.repeat(np.linspace(0., .02, 12), 4)
        x = np.tile(length * np.array([.40, .48, .56, .64]), 12)
        observed = np.full(len(t), .2)
    else:
        observed = np.maximum(0., .2 + (exact - .2) + np.random.default_rng(20261201).normal(0., peak * .025, len(t)))
    train = np.arange(len(t)) % 4 != 3
    fit_hydro = hydro
    if spec.get('fit_velocity_factor'):
        fit_hydro = uniform_hydro(length, width, depth, speed * float(spec['fit_velocity_factor']), 50)
    return {
        'metadata': metadata,
        'config': cfg,
        'hydro': fit_hydro,
        'observations': {
            'times_h': t[train].copy(), 'chainages_m': x[train].copy(),
            'concentrations_mgL': observed[train].copy(), 'sigma_mgL': float(peak * .025),
        },
        'holdout': {
            'times_h': t[~train].copy(), 'chainages_m': x[~train].copy(),
            'concentrations_mgL': observed[~train].copy(), 'sigma_mgL': float(peak * .025),
        },
        'source_candidates_m': metadata['candidates_m'],
        'load_bounds_kg': tuple(metadata['load_bounds_kg']),
        'source_start_h': .03,
        'duration_min': 3.,
        'dt_s': 30.,
        'wq_refinement': 4,
        'response_gain_bounds': (.98, 1.02),
        'calibration_reference': '受控仿真增量响应假设；不是现场仪器校准记录',
        'max_forward_evaluations': 240,
        'truth': truth,
        'expected_status': spec['expected_status'],
        'preview_hours': float(spec['preview_hours']),
        'preview_times_h': np.linspace(0., float(spec['preview_hours']), 121),
        'preview_chainages_m': [float(length * f) for f in (.5, .75, 1.)],
        'quadrature_relative_error': quadrature_error,
    }
