"""离线机器学习代理可行性试验：只模拟一维模型，不接入 Web/反演主流程。

用随机河段参数生成合成观测，比较 RandomForest / GBDT / MLP 对 48 个固定
时空观测点的预测误差和速度。随机划分只说明插值能力；按河长留出才是泛化检查。
本脚本不修改 A1 接口、不训练现场模型、不宣称现场准确率。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
from sklearn.ensemble import GradientBoostingRegressor, RandomForestRegressor
from sklearn.metrics import r2_score
from sklearn.model_selection import train_test_split
from sklearn.multioutput import MultiOutputRegressor
from sklearn.neural_network import MLPRegressor
from sklearn.preprocessing import StandardScaler

from river_model.fixtures import uniform_hydro
from river_model.config import RiverConfig
from river_model.observations import sample_water_quality
from river_model.wq_engine import solve_water_quality

BACKGROUND = .2
TIME_FRACTIONS = np.linspace(.12, .45, 12)
SPACE_FRACTIONS = np.array([.40, .48, .56, .64])


def scenario_params(rng):
    length = float(rng.uniform(500., 5500.))
    width = float(rng.uniform(6., 45.))
    depth = float(rng.uniform(.8, 3.5))
    speed = float(rng.uniform(.18, .40))
    source_fraction = float(rng.uniform(.15, .35))
    load = float(rng.uniform(.2, 8.))
    return dict(length_m=length, width_m=width, depth_m=depth, velocity_ms=speed,
                source_fraction=source_fraction, load_kg=load)


def features(params):
    travel_h = params['length_m'] / params['velocity_ms'] / 3600.
    discharge = params['width_m'] * params['depth_m'] * params['velocity_ms']
    return np.array([
        params['length_m'], params['width_m'], params['depth_m'], params['velocity_ms'],
        params['source_fraction'], params['load_kg'], travel_h, discharge,
    ], dtype=float)


def simulate(params):
    """返回 48 个观测点的污染增量（mg/L）；使用与 A1 相同的 50 断面/4× 设置。"""
    length, width, depth = params['length_m'], params['width_m'], params['depth_m']
    speed, load = params['velocity_ms'], params['load_kg']
    cfg = RiverConfig(
        length_m=length, width_avg_m=width, depth_avg_m=depth,
        depth_range_m=(depth, depth), ammonia_nh3_mgL=BACKGROUND, bod_cbod_mgL=0.,
        k_nitrification=0., k_sediment_oxygen_demand=0., k_reaeration_base=0.,
        dissolved_oxygen_mgL=8., water_temp_C=20.,
    )
    hydro = uniform_hydro(length, width, depth, speed, 50)
    travel_h = length / speed / 3600.
    times = np.repeat(.03 + travel_h * TIME_FRACTIONS, len(SPACE_FRACTIONS))
    chainages = np.tile(length * SPACE_FRACTIONS, len(TIME_FRACTIONS))
    result = solve_water_quality(
        cfg, hydro, load_kg=load, chainage_m=params['source_fraction'] * length,
        duration_min=3., source_start_h=.03, simulation_hours=float(times.max()) + .01,
        dt_s=30., output_times_h=times, wq_refinement=4,
    )
    values = sample_water_quality(result, times, chainages)
    return np.asarray(values - BACKGROUND, dtype=float)


def generate(count, seed):
    rng = np.random.default_rng(seed)
    rows, targets, failed = [], [], 0
    started = time.perf_counter()
    for index in range(count):
        params = scenario_params(rng)
        try:
            target = simulate(params)
        except (ValueError, RuntimeError):
            failed += 1
            continue
        if not np.all(np.isfinite(target)):
            failed += 1
            continue
        rows.append(features(params))
        targets.append(target)
        if (index + 1) % 50 == 0:
            elapsed = time.perf_counter() - started
            print(f'generated {index + 1}/{count} in {elapsed:.1f}s', flush=True)
    if len(rows) < 20:
        raise RuntimeError('有效合成场景不足，无法做代理试验')
    return np.vstack(rows), np.vstack(targets), failed, time.perf_counter() - started


def metrics(prediction, target, elapsed, physics_seconds):
    diff = prediction - target
    scale = np.maximum(np.max(np.abs(target), axis=1), 1e-9)
    relative = np.sqrt(np.mean(diff ** 2, axis=1)) / scale
    return {
        'median_relative_rmse': float(np.median(relative)),
        'p95_relative_rmse': float(np.percentile(relative, 95)),
        'r2': float(r2_score(target, prediction, multioutput='uniform_average')),
        'predict_ms_per_call': round(1000 * elapsed / len(target), 3),
        'physics_s_per_call': round(physics_seconds, 4),
        'speedup': round(physics_seconds / max(elapsed / len(target), 1e-12), 2),
    }


def fit_models(x_train, y_train, x_test, seed):
    x_scaler = StandardScaler().fit(x_train)
    y_scaler = StandardScaler().fit(y_train)
    x_train_s, x_test_s = x_scaler.transform(x_train), x_scaler.transform(x_test)
    y_train_s = y_scaler.transform(y_train)
    models = {
        'random_forest': RandomForestRegressor(
            n_estimators=200, min_samples_leaf=2, n_jobs=-1, random_state=seed),
        'gbdt': MultiOutputRegressor(
            GradientBoostingRegressor(n_estimators=80, max_depth=3, learning_rate=.05,
                                      random_state=seed), n_jobs=-1),
        'mlp': MLPRegressor(
            hidden_layer_sizes=(128, 128), activation='relu', solver='adam',
            max_iter=1500, early_stopping=True, validation_fraction=.15,
            n_iter_no_change=30, random_state=seed),
    }
    results = {}
    for name, model in models.items():
        started = time.perf_counter()
        model.fit(x_train_s, y_train_s)
        train_seconds = time.perf_counter() - started
        started = time.perf_counter()
        prediction = y_scaler.inverse_transform(model.predict(x_test_s))
        predict_seconds = time.perf_counter() - started
        results[name] = (prediction, train_seconds, predict_seconds)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenarios', type=int, default=600)
    parser.add_argument('--seed', type=int, default=20261201)
    parser.add_argument('--output', type=Path, default=Path('work/ml_surrogate'))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    x, y, failed, generation_seconds = generate(args.scenarios, args.seed)
    np.savez_compressed(args.output / 'dataset.npz', x=x, y=y)
    print(f'valid={len(x)} failed={failed} generation_s={generation_seconds:.1f}', flush=True)

    # 物理基线耗时：用同一批测试场景里的 5 个样本平均。
    rng = np.random.default_rng(args.seed + 1)
    physics_times = []
    while len(physics_times) < 5:
        params = scenario_params(rng)
        try:
            started = time.perf_counter()
            simulate(params)
        except (ValueError, RuntimeError):
            continue
        physics_times.append(time.perf_counter() - started)
    physics_seconds = float(np.mean(physics_times))

    splits = {}
    train_index, test_index = train_test_split(
        np.arange(len(x)), test_size=.2, random_state=args.seed)
    splits['random'] = (train_index, test_index)
    length_holdout = x[:, 0] > 3000.
    if np.count_nonzero(~length_holdout) >= 20 and np.count_nonzero(length_holdout) >= 10:
        splits['length_holdout'] = (np.where(~length_holdout)[0], np.where(length_holdout)[0])

    report = {
        'version': 'ml-surrogate-pilot-v1',
        'scope': '离线代理试验；目标是模拟器浓度增量，不是现场实测；未接入 Web/反演主流程',
        'seed': args.seed,
        'scenario_count': int(len(x)),
        'failed_scenarios': int(failed),
        'generation_seconds': round(generation_seconds, 1),
        'physics_seconds_per_call': round(physics_seconds, 4),
        'target_points': int(y.shape[1]),
        'features': ['length_m', 'width_m', 'depth_m', 'velocity_ms',
                     'source_fraction', 'load_kg', 'travel_h', 'discharge_m3s'],
        'splits': {},
    }
    for split_name, (train_index, test_index) in splits.items():
        results = fit_models(x[train_index], y[train_index], x[test_index], args.seed)
        report['splits'][split_name] = {
            'train': int(len(train_index)), 'test': int(len(test_index)),
            'models': {},
        }
        for model_name, (prediction, train_seconds, predict_seconds) in results.items():
            row = metrics(prediction, y[test_index], predict_seconds, physics_seconds)
            row['train_seconds'] = round(train_seconds, 2)
            report['splits'][split_name]['models'][model_name] = row
            print(split_name, model_name, json.dumps(row, ensure_ascii=False), flush=True)

    # Go/No-Go 只按“随机划分 + 河长留出 + 速度”三项；任何一项不过就不接入。
    random_rows = report['splits'].get('random', {}).get('models', {})
    holdout_rows = report['splits'].get('length_holdout', {}).get('models', {})
    best_random = min((row['median_relative_rmse'] for row in random_rows.values()), default=1.)
    best_holdout = min((row['median_relative_rmse'] for row in holdout_rows.values()), default=1.)
    best_speedup = max((row['speedup'] for row in random_rows.values()), default=0.)
    report['go_no_go'] = {
        'random_median_relative_rmse_max': .05,
        'length_holdout_median_relative_rmse_max': .10,
        'speedup_min': 5.,
        'best_random': best_random,
        'best_length_holdout': best_holdout,
        'best_speedup': best_speedup,
        'pass': bool(best_random <= .05 and best_holdout <= .10 and best_speedup >= 5.),
    }
    (args.output / 'report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'report': str(args.output / 'report.json'),
                      'go_no_go': report['go_no_go']}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
