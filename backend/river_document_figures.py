"""河道报告离线内嵌图：锁内提取有界快照数据，锁外绘图（matplotlib Agg，不联网、不外发坐标、不标企业）。

设计边界
--------
- 只在会话锁内由 `extract_figure_data(session)` 复制必要且**有界**的数据（走航时间序列、轨迹点、
  聚类中心、已保存的模型水质网格副本）；任何数组都有上限（点数/网格尺寸），避免大数组进快照。
- 绘图全部在锁外进行（`render_figures(figure_data)` 返回 PNG 字节和说明），不重新运行模型，
  不重新筛查；缺失、模型过期（`has_wq()` 为假或版本不一致）、无坐标或无观测时**不造图**并返回原因。
- 缺测/零值统计基于**全部原始记录**，抽样时优先保留缺测、零值与预警点；被插值/量程剔除的点
  单独标注“插值/无效”，不混称为缺测。
- 图中不写经纬度数值文本、不标企业/排口名称；轨迹带时间方向箭头和等比例米制比例尺，
  热点圆为示意圈（半径按聚类空间跨度估算，有上下限），不是实测边界。
- 不依赖中文字体：找不到可用 CJK 字体（或文字含 CJK 而字体不支持）时自动改用英文标签。
- 不经过 pyplot：直接用 `Figure` + `FigureCanvasAgg` 创建/保存本函数自己的图，
  不启动或切换全局后端、不触及其他线程的图；仅在模块级串行锁内用 `rc_context` 临时设置样式。
  不包含任何第三方排版 Skill 或外部模板；无网络请求。
"""
from __future__ import annotations

import io
import json
import math
import threading
from typing import Any

# matplotlib 的 rc_context/字体缓存不是线程安全的：全部报告绘图在此锁内串行（只在锁外调用，不持会话锁）
_RENDER_LOCK = threading.Lock()

# 有界上限（默认值；测试可通过参数覆盖）
MAX_WALK_ROWS = 20_000
MAX_TRACK_POINTS = 1_200
MAX_GRID_T = 120
MAX_GRID_X = 160
MAX_CLUSTERS = 60
FIG_DPI = 170
# 轨迹相邻点间距超过“中位间距 × 该倍数”或绝对上限时视为断点（GPS 漂移/跳跃），连线断开
TRACK_BREAK_RATIO = 12.0

_CJK_CANDIDATES = (
    "Microsoft YaHei", "SimHei", "SimSun", "Noto Sans CJK SC", "Source Han Sans SC",
    "WenQuanYi Zen Hei", "PingFang SC", "Hiragino Sans GB", "Arial Unicode MS",
)

_CONSTITUENTS = {
    "ammonia": {"attr": "ammonia", "zh": "氨氮", "en": "NH3-N", "label_zh": "氨氮浓度 (mg/L)", "label_en": "NH3-N (mg/L)"},
    "cbod": {"attr": "cbod", "zh": "CBOD", "en": "CBOD", "label_zh": "CBOD 浓度 (mg/L)", "label_en": "CBOD (mg/L)"},
}


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _clip_int(value: Any, default: int, low: int = 1, high: int = 10_000_000) -> int:
    number = _num(value)
    if number is None:
        return default
    try:
        return max(low, min(high, int(number)))
    except (ValueError, OverflowError):
        return default


def _iso_local(value: Any) -> str | None:
    if value is None:
        return None
    try:
        text = value.isoformat() if hasattr(value, "isoformat") else str(value)
    except Exception:
        return None
    if len(text) >= 5 and text[-5] in "+-" and text[-4:].isdigit() and text[-3] == ":":
        text = text[:-6]
    return text.replace("T", " ")[:19]


def _series_points(series, observed_list, positions) -> tuple[list, int, int, int, int]:
    """按全量序列统计（缺测/零值/插值无效），并为指定位置返回绘图值（None 表示断开）。

    返回 (values_for_positions, missing_total, zero_total, interpolated_total, gap_total)。
    缺测 = 原值为空/非有限；插值无效 = 原值非空但 observed_mask 判为无效（例如超出量程）；gap_total = 两者之和。
    """
    if series is None:
        return [None] * len(positions), 0, 0, 0, 0
    raw = series.tolist()
    missing = 0
    zeros = 0
    interpolated = 0
    for i, v in enumerate(raw):
        val = _num(v)
        if val is None:
            missing += 1
            continue
        if observed_list is not None and not observed_list[i]:
            interpolated += 1
        if val == 0:
            zeros += 1
    values = []
    for pos in positions:
        val = _num(raw[pos])
        if val is None:
            values.append(None)
        elif observed_list is not None and not observed_list[pos]:
            values.append(None)
        else:
            values.append(val)
    return values, missing, zeros, interpolated, missing + interpolated


def _sample_positions(n: int, limit: int, priority: set[int]) -> list[int]:
    """抽样到不超过 limit 个位置：优先保留预警点、首尾，其余按时间均匀补齐。"""
    if n <= limit:
        return list(range(n))
    mandatory = sorted({0, n - 1} | {p for p in priority if 0 <= p < n})
    if len(mandatory) >= limit:
        # 优先集合本身超过上限：保留首尾 + 均匀挑选
        head = [0, n - 1]
        rest = [p for p in mandatory if p not in head]
        pick = [rest[int(round(k * (len(rest) - 1) / max(1, limit - 3)))] for k in range(limit - 2)] if rest else []
        return sorted(set(head + pick))[:limit]
    chosen = set(mandatory)
    remaining = limit - len(chosen)
    free = [p for p in range(n) if p not in chosen]
    if remaining > 0 and free:
        step = len(free) / remaining
        picks = {free[int(k * step)] for k in range(remaining)}
        chosen |= picks
        # 不足则顺序补齐
        for p in free:
            if len(chosen) >= limit:
                break
            chosen.add(p)
    return sorted(chosen)


def _model_is_current(state: Any, wq: Any) -> bool:
    """同版判定：has_wq() 为真，且若结果带版本号则与当前水动力/几何一致。"""
    try:
        if not (state is not None and wq is not None and hasattr(state, "has_wq") and state.has_wq()):
            return False
    except Exception:
        return False
    try:
        params = getattr(wq, "params", {}) or {}
        hydro = getattr(state, "hydro_result", None)
        hp = getattr(hydro, "params", {}) or {} if hydro is not None else {}
        if params.get("hydro_run_id") is not None and params.get("hydro_run_id") != hp.get("run_id"):
            return False
        if params.get("geometry_revision") is not None and params.get("geometry_revision") != getattr(state, "geometry_revision", None):
            return False
    except Exception:
        return False
    return True


def extract_figure_data(session: Any, *, max_walk_rows: int = MAX_WALK_ROWS,
                        max_track_points: int = MAX_TRACK_POINTS,
                        max_grid_t: int = MAX_GRID_T, max_grid_x: int = MAX_GRID_X,
                        max_clusters: int = MAX_CLUSTERS) -> dict:
    """在会话锁内调用：只复制有界的点数据和模型网格副本；不修改会话、不运行模型。

    返回的结构化数据会挂在导出快照的 `figures` 键下，锁外由 `render_figures` 绘图。
    若传入的 dict 看起来就是绘图快照本身（含 `walk`/`track`/`model`/`bounded`），原样返回（幂等）。
    """
    if isinstance(session, dict) and {"walk", "track", "model", "bounded", "notes"} <= set(session):
        return session
    out: dict = {"walk": None, "track": None, "model": None, "notes": [], "bounded": {
        "max_walk_rows": _clip_int(max_walk_rows, MAX_WALK_ROWS),
        "max_track_points": _clip_int(max_track_points, MAX_TRACK_POINTS),
        "max_grid_t": _clip_int(max_grid_t, MAX_GRID_T),
        "max_grid_x": _clip_int(max_grid_x, MAX_GRID_X),
        "max_clusters": _clip_int(max_clusters, MAX_CLUSTERS),
    }}
    try:
        import numpy as np
        import pandas as pd
    except Exception as exc:  # pragma: no cover - dependency missing
        out["notes"].append(f"绘图依赖不可用：{exc}")
        return out

    df = getattr(session, "df", None)
    black = getattr(session, "black_spots", pd.DataFrame())
    if not isinstance(black, pd.DataFrame):
        black = None
    warning_map: dict[int, dict] = {}
    n_df = int(len(df)) if df is not None else 0
    if black is not None and len(black):
        for pos, row in black.iterrows():
            try:
                pos_int = int(pos)
            except Exception:
                continue
            if 0 <= pos_int < max(n_df, 1):
                cid = row.get("cluster_id")
                warning_map[pos_int] = {
                    "severity": str(row.get("severity") or ""),
                    "severity_label": str(row.get("severity_label") or ""),
                    "cluster_id": None if pd.isna(cid) else int(cid),
                }
    observed: dict[str, Any] = {"ammonia_nitrogen": None, "dissolved_oxygen": None}
    try:
        from water_quality_mcp.src.water_quality_mcp.data_quality import coordinate_mask, observed_mask
    except Exception:
        coordinate_mask = observed_mask = None
    if observed_mask is not None and df is not None and len(df):
        for col in observed:
            try:
                observed[col] = observed_mask(df, col).to_numpy(dtype=bool).tolist()
            except Exception:
                observed[col] = None

    if df is not None and len(df):
        try:
            n = len(df)
            limit = _clip_int(max_walk_rows, MAX_WALK_ROWS)
            # 优先集合：全部预警点（有上限地纳入抽样）
            priority = set(warning_map.keys())
            idx = _sample_positions(n, limit, priority)
            stride = max(1, int(math.ceil(n / limit)))
            datetime_col = pd.to_datetime(df["datetime"], errors="coerce") if "datetime" in df else None
            t_labels: list[str | None] = []
            t_vals: list[float | None] = []
            if datetime_col is not None:
                all_ts = pd.to_datetime(df["datetime"], errors="coerce")
                for pos in idx:
                    stamp = all_ts.iloc[pos]
                    if pd.isna(stamp):
                        t_labels.append(None)
                        t_vals.append(None)
                    else:
                        t_labels.append(_iso_local(stamp))
                        t_vals.append(_num(stamp.timestamp()))
            else:
                t_labels = [None] * len(idx)
                t_vals = [None] * len(idx)
            ammonia_raw = pd.to_numeric(df["ammonia_nitrogen"], errors="coerce") if "ammonia_nitrogen" in df else None
            do_raw = pd.to_numeric(df["dissolved_oxygen"], errors="coerce") if "dissolved_oxygen" in df else None
            amm_vals, amm_missing, amm_zero, amm_interp, amm_gap = _series_points(ammonia_raw, observed["ammonia_nitrogen"], idx)
            do_vals, do_missing, do_zero, do_interp, do_gap = _series_points(do_raw, observed["dissolved_oxygen"], idx)
            amm_obs_total = (int(sum(observed["ammonia_nitrogen"])) if observed["ammonia_nitrogen"] is not None
                             else (n - amm_missing)) if ammonia_raw is not None else 0
            do_obs_total = (int(sum(observed["dissolved_oxygen"])) if observed["dissolved_oxygen"] is not None
                            else (n - do_missing)) if do_raw is not None else 0
            rows = []
            for k, pos in enumerate(idx):
                warn = warning_map.get(pos, {})
                rows.append({
                    "t": t_vals[k], "time": t_labels[k],
                    "ammonia": amm_vals[k], "do": do_vals[k],
                    "warning": warn.get("severity", ""),
                    "severity_label": warn.get("severity_label", ""),
                    "cluster_id": warn.get("cluster_id"),
                })
            usable = [i for i, r in enumerate(rows) if r["t"] is not None]
            time_start = time_end = None
            if datetime_col is not None:
                good = datetime_col.dropna()
                if len(good):
                    time_start, time_end = _iso_local(good.min()), _iso_local(good.max())
            out["walk"] = {
                "rows": rows, "original_rows": int(n), "sampled_rows": len(rows), "stride": stride,
                "priority_rows": sum(1 for p in idx if p in priority),
                "time_start": time_start, "time_end": time_end,
                "timed_rows": len(usable),
                "ammonia_missing": amm_missing, "do_missing": do_missing,
                "ammonia_zero": amm_zero, "do_zero": do_zero,
                "ammonia_interpolated": amm_interp, "do_interpolated": do_interp,
                "ammonia_gap": amm_gap, "do_gap": do_gap,
                "ammonia_observed": amm_obs_total, "do_observed": do_obs_total,
                "sampled_ammonia_missing": sum(1 for r in rows if r["ammonia"] is None),
                "sampled_do_missing": sum(1 for r in rows if r["do"] is None),
            }
            out["notes"].append(
                f"走航序列共 {n} 条，绘图抽样 {len(rows)} 点（步长上限 {stride}，优先保留预警点 {len(priority)} 个）；"
                f"原表氨氮缺测 {amm_missing}、插值/无效 {amm_interp}；溶解氧缺测 {do_missing}、插值/无效 {do_interp}。"
            )
        except Exception as exc:
            out["walk"] = None
            out["notes"].append(f"走航序列读取失败，不绘制时间序列图：{type(exc).__name__}")
    else:
        out["notes"].append("未载入走航记录，不绘制时间序列图。")

    # 轨迹与热点分布示意（使用原表有效 GPS；局部等比例投影；不写坐标数值文本）
    if df is not None and len(df):
        try:
            try:
                located = coordinate_mask(df).to_numpy(dtype=bool) if coordinate_mask is not None else np.zeros(len(df), dtype=bool)
            except Exception:
                located = np.zeros(len(df), dtype=bool)
            positions = np.flatnonzero(located)
            limit = _clip_int(max_track_points, MAX_TRACK_POINTS)
            if len(positions) > limit:
                # 均匀抽样前先纳入预警点与首尾；中间点用等步长（保留顺序，不重排）
                pri = [int(p) for p in positions if int(p) in warning_map]
                if len(pri) > limit // 3:
                    pri = pri[:: max(1, int(math.ceil(len(pri) / (limit // 3))))]
                keep = {int(positions[0]), int(positions[-1])} | set(pri)
                remain_quota = max(1, limit - len(keep))
                base = np.linspace(0, len(positions) - 1, remain_quota + 2).round().astype(int)
                for i in base:
                    keep.add(int(positions[i]))
                all_pos = sorted(keep)
                if len(all_pos) > limit:
                    # 仍然超限则按序等步长再抽，首尾与预警点优先
                    ratio = len(all_pos) / limit
                    all_pos = sorted({all_pos[min(len(all_pos) - 1, int(k * ratio))] for k in range(limit)} | {all_pos[0], all_pos[-1]})
                positions = np.asarray(all_pos[:limit], dtype=int)
            lat_series = pd.to_numeric(df["latitude"], errors="coerce") if "latitude" in df else None
            lon_series = pd.to_numeric(df["longitude"], errors="coerce") if "longitude" in df else None
            track_points = []
            if lat_series is not None and lon_series is not None:
                for pos in positions:
                    pos = int(pos)
                    lat, lon = _num(lat_series.iloc[pos]), _num(lon_series.iloc[pos])
                    if lat is None or lon is None or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
                        continue
                    info = warning_map.get(pos, {})
                    track_points.append({"lat": lat, "lon": lon, "severity": info.get("severity", ""),
                                         "severity_label": info.get("severity_label", ""), "cluster_id": info.get("cluster_id")})
            # 聚类中心/范围（来自已保存 black_spots_json；只取中心与跨度，不取完整点位）
            clusters = []
            try:
                parsed = getattr(session, "black_spots_json", None)
                if isinstance(parsed, str) and parsed:
                    try:
                        parsed = json.loads(parsed)
                    except Exception:
                        parsed = {}
                cluster_source = parsed.get("聚类详情") if isinstance(parsed, dict) else None
                if isinstance(cluster_source, list):
                    for item in cluster_source[:_clip_int(max_clusters, MAX_CLUSTERS)]:
                        if not isinstance(item, dict):
                            continue
                        clat, clon = _num(item.get("center_lat")), _num(item.get("center_lon"))
                        if clat is None or clon is None:
                            continue
                        clusters.append({
                            "id": item.get("cluster_id"), "count": _num(item.get("count")),
                            "lat": clat, "lon": clon, "grade": str(item.get("黑臭等级") or ""),
                            "span_m": _num(item.get("空间跨度_m")),
                            "span_min": _num(item.get("首末观测跨度_min")),
                        })
            except Exception:
                clusters = []
            if track_points:
                out["track"] = {
                    "points": track_points, "clusters": clusters,
                    "located_rows": int(located.sum()), "original_rows": int(len(df)),
                    "sampled_points": len(track_points),
                    "warn_sampled": sum(1 for p in track_points if p.get("severity") in ("mild", "critical")),
                }
            else:
                out["notes"].append("没有有效 GPS 坐标，不绘制轨迹图。")
        except Exception as exc:
            out["track"] = None
            out["notes"].append(f"轨迹读取失败，不绘制轨迹图：{type(exc).__name__}")

    # 同版模型结果：只在 has_wq() 为真且版本一致时输出有界网格副本；否则不造图，不重算
    state = getattr(session, "river_state", None)
    wq = getattr(state, "wq_result", None) if state is not None else None
    valid = _model_is_current(state, wq)
    if valid and wq is not None:
        try:
            t_arr = np.asarray(wq.t, dtype=float)
            x_arr = np.asarray(wq.chainage, dtype=float)
            params = getattr(wq, "params", {}) or {}
            ptype = str(params.get("pollutant_type") or "ammonia").lower()
            spec = _CONSTITUENTS.get(ptype)
            matrix = getattr(wq, spec["attr"], None) if spec else None
            matrix = np.asarray(matrix, dtype=float) if matrix is not None else None
            if spec is not None and matrix is not None and matrix.ndim >= 2 and matrix.ndim == 3:
                # 多组分情景（explicit_events）：按首行取时间×断面 2D 维度
                matrix = matrix[0]
            if spec is not None and matrix is not None and matrix.ndim == 2 and matrix.shape == (t_arr.size, x_arr.size) and t_arr.size and x_arr.size:
                lt, lx = _clip_int(max_grid_t, MAX_GRID_T), _clip_int(max_grid_x, MAX_GRID_X)
                ti = np.unique(np.linspace(0, t_arr.size - 1, min(t_arr.size, lt)).round().astype(int))
                xi = np.unique(np.linspace(0, x_arr.size - 1, min(x_arr.size, lx)).round().astype(int))
                sub = np.array(matrix[np.ix_(ti, xi)], dtype=float, copy=True)  # 副本：锁外不再引用会话数组
                finite = np.isfinite(matrix)
                src_x = _num(params.get("chainage_m"))
                if src_x is None:
                    src_x = _num(params.get("source_effective_chainage_m"))
                model = {
                    "t": [float(v) for v in t_arr[ti]],
                    "chainage": [float(v) for v in x_arr[xi]],
                    "values": [[None if not math.isfinite(float(v)) else float(v) for v in row] for row in sub.tolist()],
                    "original_shape": [int(t_arr.size), int(x_arr.size)],
                    "sampled_shape": [int(ti.size), int(xi.size)],
                    "source_chainage_m": src_x,
                    "source_start_h": _num(params.get("source_start_h")),
                    "load_kg": _num(params.get("load_kg")),
                    "pollutant_type": ptype,
                    "constituent": ptype,
                    "constituent_zh": spec["zh"], "constituent_en": spec["en"],
                    "label_zh": spec["label_zh"], "label_en": spec["label_en"],
                }
                if finite.any():
                    peak_idx = np.unravel_index(int(np.nanargmax(np.where(finite, matrix, -np.inf))), matrix.shape)
                    model.update({"peak_mgL": float(matrix[peak_idx]), "peak_t_h": float(t_arr[peak_idx[0]]),
                                  "peak_x_m": float(x_arr[peak_idx[1]])})
                out["model"] = model
                out["notes"].append(
                    f"模型网格 {t_arr.size}×{x_arr.size} 下采样为 {ti.size}×{xi.size} 用于绘图（{spec['zh']}）；结果与当前水动力同版（run_id 一致）。"
                )
            else:
                out["notes"].append("模型缺少可用的时空浓度矩阵，不绘制模型浓度图。")
        except Exception as exc:
            out["notes"].append(f"模型数据读取失败，不绘制模型图：{type(exc).__name__}")
    elif state is not None and wq is not None and not valid:
        out["notes"].append("模型水质结果已过期或与当前水动力不一致，不绘制模型图（不重算）。")
    else:
        out["notes"].append("本次未运行污染事件模拟，不绘制模型浓度图。")
    return out


# ------------------------------------------------------------------ 绘图（锁外）

def _cjk_font_available(matplotlib) -> bool:
    try:
        from matplotlib import font_manager
        names = {f.name for f in font_manager.fontManager.ttflist}
    except Exception:
        return False
    return any(name in names for name in _CJK_CANDIDATES)


def _new_figure(**kwargs):
    """直接用 Figure + FigureCanvasAgg（不经过 pyplot：不启动/切换全局后端、无全局图管理器）。"""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    fig = Figure(**kwargs)
    FigureCanvasAgg(fig)
    return fig


def _subplots(nrows: int, ncols: int, *, sharex: bool = False, gridspec_kw: dict | None = None, **figure_kwargs):
    fig = _new_figure(layout=None, **figure_kwargs)
    axes = fig.subplots(nrows, ncols, squeeze=False, sharex=sharex, gridspec_kw=gridspec_kw)
    return fig, axes


def _save(fig, dpi: int = FIG_DPI) -> bytes:
    out = io.BytesIO()
    fig.savefig(out, format="png", dpi=dpi, bbox_inches="tight", facecolor="white")
    return out.getvalue()


def _plot_walk(walk: dict, cjk: bool) -> tuple[bytes, str] | None:
    import matplotlib.dates as mdates
    import numpy as np
    from datetime import datetime

    rows = walk.get("rows") or []
    if not rows:
        return None
    # 时间：优先用加载时保存的本地时间文本（不做时区换算）；文本缺失或全相等时退回采样序号
    time_labels = [r.get("time") for r in rows]
    use_time = all(isinstance(t, str) and t for t in time_labels) and len(set(time_labels)) > 1
    if use_time:
        try:
            xs = [datetime.strptime(t[:19], "%Y-%m-%d %H:%M:%S") if len(t) >= 19 else datetime.fromisoformat(t) for t in time_labels]
        except ValueError:
            use_time = False
            xs = list(range(len(rows)))
    else:
        xs = list(range(len(rows)))
    amm = [r.get("ammonia") for r in rows]
    do = [r.get("do") for r in rows]
    warn = [r.get("warning") or "" for r in rows]
    fig, ((ax1,), (ax2,)) = _subplots(2, 1, figsize=(8.6, 5.6), sharex=True, gridspec_kw={"height_ratios": [1.1, 1]})
    light = [i for i, w in enumerate(warn) if w == "mild"]
    heavy = [i for i, w in enumerate(warn) if w == "critical"]
    walk_ylim: dict = {}
    xarr = np.asarray(xs)
    full_missing = {"ammonia": int(walk.get("ammonia_missing") or 0), "do": int(walk.get("do_missing") or 0)}
    full_interp = {"ammonia": int(walk.get("ammonia_interpolated") or 0), "do": int(walk.get("do_interpolated") or 0)}
    for ax, key, vals, color, name_zh, name_en in (
        (ax1, "ammonia", amm, "#0F6F7B", "氨氮 (mg/L)", "NH3-N (mg/L)"),
        (ax2, "do", do, "#2F6FB0", "溶解氧 (mg/L)", "DO (mg/L)"),
    ):
        yn = np.array([np.nan if v is None else float(v) for v in vals], dtype=float)
        # None→NaN：缺测/插值点在折线上断开，不连线、不插值
        ax.plot(xarr, yn, color=color, linewidth=1.0, label=name_zh if cjk else name_en, zorder=2)
        valid = np.isfinite(yn)
        if valid.any():
            zero = valid & (yn == 0)
            if zero.any():
                ax.scatter(xarr[zero], yn[zero], s=12, color=color, zorder=4, marker="o", label=("零值" if cjk else "zero"))
            peak = int(np.nanargmax(yn))
            if key == "do":
                ax.annotate(("峰值 " if cjk else "peak ") + f"{yn[peak]:.2f}", xy=(xarr[peak], yn[peak]), xytext=(0, 4),
                            textcoords="offset points", fontsize=7.5, color="#1F2E36", ha="right", va="bottom")
            else:
                ax.annotate(("峰值 " if cjk else "peak ") + f"{yn[peak]:.2f}", xy=(xarr[peak], yn[peak]), xytext=(6, -2),
                            textcoords="offset points", fontsize=7.5, color="#1F2E36", va="top")
        if light:
            ax.scatter([xarr[i] for i in light if np.isfinite(yn[i])], [yn[i] for i in light if np.isfinite(yn[i])], s=8, c="#F2A33A",
                       linewidths=0, zorder=3, label=(f"轻度预警({len(light)})" if cjk else f"mild ({len(light)})"))
        if heavy:
            ax.scatter([xarr[i] for i in heavy if np.isfinite(yn[i])], [yn[i] for i in heavy if np.isfinite(yn[i])], s=11, c="#C0392B",
                       linewidths=0, zorder=3, label=(f"重度预警({len(heavy)})" if cjk else f"heavy ({len(heavy)})"))
        gap = int((~valid).sum())
        if gap or full_missing[key] or full_interp[key]:
            text = (f"缺测 {full_missing[key]} 点（全表）· 插值/无效 {full_interp[key]} 点；图中断开不插值" if cjk else
                    f"missing {full_missing[key]} (all rows) / interpolated {full_interp[key]}; gaps not interpolated")
            ax.text(0.995, 0.035, text, transform=ax.transAxes, ha="right", va="bottom", fontsize=7.0, color="#8A5A00",
                    bbox=dict(boxstyle="round,pad=0.2", facecolor="white", edgecolor="#E6D3A8", alpha=0.85))
        if key == "ammonia" and valid.any() and float(np.nanmax(yn)) > 66.0:
            # 量程跨度大（>66 倍）：symlog，10 mg/L 以下按线性显示，避免常值区间淹没在底部；零下不显示负区
            from matplotlib.ticker import FixedLocator, NullLocator
            # 线性区 0–10 mg/L 放大显示，避免常值区间淹没；不显示负区
            linthresh, linscale = 10.0, 2.2
            def _fwd(v):
                v = np.asarray(v, dtype=float)
                a = np.abs(v) / linthresh
                return np.sign(v) * linthresh * np.where(a <= 1, a * linscale, linscale + 1 + np.log10(np.maximum(a, 1e-12)))
            ax.set_yscale("function", functions=(_fwd, _fwd))
            hi_v = float(np.nanmax(yn))
            ticks = [t for t in (0, 2, 5, 10, 30, 100, 300, 1000) if t <= hi_v * 1.05]
            if hi_v > max(ticks):
                ticks.append(hi_v)
            ax.yaxis.set_major_locator(FixedLocator(ticks))
            ax.set_yticklabels([f"{t:g}" for t in ticks])
            ax.yaxis.set_minor_locator(NullLocator())
            walk_ylim["ammonia"] = (0.0, float(_fwd(hi_v)) * 1.06)
            ax.set_ylim(*walk_ylim["ammonia"])
            ax.set_autoscaley_on(False)
        elif key == "do":
            # 溶解氧变化幅度小：按实际范围定纵轴，峰值标签放在左侧空白处
            if valid.any():
                lo_v, hi_v = float(np.nanmin(yn)), float(np.nanmax(yn))
                pad = max((hi_v - lo_v) * 0.12, 0.2)
                walk_ylim["do"] = (max(0.0, lo_v - pad), hi_v + pad)
                ax.set_ylim(*walk_ylim["do"])
                ax.set_autoscaley_on(False)
        ax.set_ylabel(name_zh if cjk else name_en, fontsize=8.5)
        ax.grid(True, which="major", color="#E3ECEE", linewidth=0.6)
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
    if use_time:
        ax2.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
        ax2.set_xlabel("走航时间（原表时间文本，未校时区）" if cjk else "Time (as recorded, timezone not verified)", fontsize=8.5)
    else:
        ax2.set_xlabel("采样序号（缺少可用时间文本）" if cjk else "Sample index (no time text)", fontsize=8.5)
    if cjk:
        title = (f"走航氨氮 / 溶解氧时间变化（绘图抽样 {walk.get('sampled_rows')}/{walk.get('original_rows')} 点"
                 f"{'，优先保留预警点' if walk.get('priority_rows') else ''}；缺测断开不插值，零值为圆点）")
    else:
        title = f"Walk NH3-N / DO over time (sampled {walk.get('sampled_rows')}/{walk.get('original_rows')}; gaps kept, zeros marked)"
    # 共用图例放在绘图区上方外侧，避免与峰值标注/曲线重叠
    handles, labels = ax1.get_legend_handles_labels()
    for h, l in zip(*ax2.get_legend_handles_labels()):
        if l not in labels:
            handles.append(h); labels.append(l)
    fig.subplots_adjust(top=0.86, bottom=0.085)
    if labels:
        # 图例用 axes 坐标放在上方预留带（不调用 figure.legend：它会触发整图自动布局与坐标轴自动缩放）
        ax1.legend(handles, labels, loc="lower center", bbox_to_anchor=(0.5, 1.07), ncol=min(6, len(labels)),
                   fontsize=7.6, frameon=False, columnspacing=1.1, handletextpad=0.5)
    fig.suptitle(title, fontsize=9.2, x=0.01, y=0.995, ha="left", color="#0E4F5A")
    # 自定义纵轴范围在最终保存前再定一次（布局调整可能触发自动缩放），并关闭 y 轴自动缩放
    if walk_ylim.get("ammonia") is not None:
        ax1.set_ylim(*walk_ylim["ammonia"])
        ax1.set_autoscaley_on(False)
    if walk_ylim.get("do") is not None:
        ax2.set_ylim(*walk_ylim["do"])
        ax2.set_autoscaley_on(False)
    png = _save(fig)
    fig.clear()
    caption = ("图 1  走航氨氮、溶解氧时间变化：保留峰谷、零值与缺测（缺测及插值/无效点在折线上断开、不插值；"
               f"橙色/红色点为轻度/重度预警点，为绘图抽样中的点）；绘图抽样 {walk.get('sampled_rows')}/{walk.get('original_rows')} 点"
               f"（原表氨氮缺测 {full_missing['ammonia']} 点、溶解氧缺测 {full_missing['do']} 点，统计以筛查结果为准）。"
               if cjk else
               "Fig.1 Walk NH3-N/DO over time: peaks, troughs, zeros and missing gaps preserved; warning points marked.")
    return png, caption


def _local_xy(lat: float, lon: float, lat0: float, lon0: float) -> tuple[float, float]:
    """等比例局部投影（米）：x 向东、y 向北。"""
    r = 6371000.0
    x = math.radians(lon - lon0) * r * math.cos(math.radians(lat0))
    y = math.radians(lat - lat0) * r
    return x, y


def _spread_labels(ys: list[float], min_gap: float) -> list[float]:
    """一维标签防重叠：按纵坐标排序后向下/向上推开，保持原顺序。"""
    order = sorted(range(len(ys)), key=lambda i: ys[i])
    placed = [ys[i] for i in order]
    for _ in range(200):
        moved = False
        for i in range(1, len(placed)):
            gap = placed[i] - placed[i - 1]
            if gap < min_gap:
                push = (min_gap - gap) / 2.0
                placed[i - 1] -= push
                placed[i] += push
                moved = True
        if not moved:
            break
    out = [0.0] * len(ys)
    for pos, i in enumerate(order):
        out[i] = placed[pos]
    return out


def _nice_bar(max_len: float) -> float:
    """比例尺条长度：取 1/2/5×10^k 且不超过图形跨度的约 1/4（始终 ≤ max_len）。"""
    target = max(1.0, max_len / 4.0)
    exp = math.floor(math.log10(target))
    candidates = [mult * 10 ** exp for mult in (5.0, 2.0, 1.0)] + [5 * 10 ** (exp - 1), 2 * 10 ** (exp - 1), 10 ** (exp - 1)]
    for bar in sorted(candidates, reverse=True):
        if bar <= target and bar <= max_len:
            return bar
    return min(10 ** (exp - 1), max_len)


def _breaks(xs: list[float], ys: list[float]) -> tuple[list[float], set[int]]:
    """识别轨迹断点：相邻点间距超过阈值（GPS 跳跃/漂移）。返回 (各段间距, 断点后首点索引集合)。"""
    gaps = [math.hypot(xs[i + 1] - xs[i], ys[i + 1] - ys[i]) for i in range(len(xs) - 1)]
    positive = sorted(g for g in gaps if g > 0)
    median = positive[len(positive) // 2] if positive else 0.0
    span = math.hypot(max(xs) - min(xs), max(ys) - min(ys)) or 1.0
    threshold = max(median * TRACK_BREAK_RATIO, span * 0.25)
    break_index: set[int] = set()
    for i, gap in enumerate(gaps):
        if median > 0 and gap > threshold:
            break_index.add(i + 1)
    return gaps, break_index


def _plot_track(track: dict, cjk: bool) -> tuple[bytes, str] | None:
    from matplotlib.collections import LineCollection
    from matplotlib.lines import Line2D
    from matplotlib.patches import Circle, Patch

    pts = track.get("points") or []
    if len(pts) < 2:
        return None
    lat0 = sum(p["lat"] for p in pts) / len(pts)
    lon0 = sum(p["lon"] for p in pts) / len(pts)
    xy = [_local_xy(p["lat"], p["lon"], lat0, lon0) for p in pts]
    xs = [p[0] for p in xy]
    ys = [p[1] for p in xy]
    gaps, breaks = _breaks(xs, ys)
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    span = max(span_x, span_y, 1.0)
    ratio = (span_x / span_y) if span_y > 1e-6 else 1.6
    ratio = max(0.4, min(3.4, ratio))
    # 绘图区宽高比 ≈ 数据宽高比（含两侧标签边距 ≈ ±0.30·span），数据区等比例
    data_ratio = (span_x + span * 0.6) / max(span_y + span * 0.24, span * 0.2)
    data_ratio = max(0.35, min(3.6, data_ratio))
    fig_h = 5.6 if data_ratio < 1.2 else 3.9
    fig_w = max(4.9, min(9.2, fig_h * data_ratio * 0.86))
    wide = fig_h < 4.5
    fig = _new_figure(figsize=(fig_w, fig_h + (0.55 if wide else 0.0)))
    ax = fig.add_subplot(1, 1, 1)
    if wide:
        # 横长图：在坐标轴下方预留图例带（坐标轴只占上部）
        fig.subplots_adjust(bottom=0.30, top=0.90)
    # 连续段用实线；断点处断开（虚线淡色连接仅作提示）
    segments = []
    current = [(xs[0], ys[0])]
    for i in range(1, len(xs)):
        if i in breaks:
            if len(current) > 1:
                segments.append(current)
            current = [(xs[i], ys[i])]
        else:
            current.append((xs[i], ys[i]))
    if len(current) > 1:
        segments.append(current)
    ax.add_collection(LineCollection(segments, colors="#8FB3BC", linewidths=1.4, zorder=1))
    if breaks:
        for i in breaks:
            j = max(0, i - 1)
            ax.plot([xs[j], xs[i]], [ys[j], ys[i]], color="#B9C9CD", linewidth=0.8, linestyle=":", zorder=1)
            ax.scatter([xs[i]], [ys[i]], s=16, marker="x", color="#7A7A7A", zorder=4, linewidths=0.9)
    # 方向箭头：在连续段内按顺序均匀选取位置，沿局部行进方向
    n_arrows = min(18, max(4, len(xs) // 40))
    arrow_len = span * 0.05
    cont_indices = [i for i in range(len(xs)) if i not in breaks]
    if len(cont_indices) >= 2:
        picks = sorted({cont_indices[int(k * (len(cont_indices) - 1) / max(1, n_arrows - 1))] for k in range(n_arrows)})
        for i in picks:
            if i in breaks:
                continue
            # 用前后各若干点的净位移作为方向（平滑噪声）；范围内遇断点则只用断点同侧
            lo = max(0, i - 3)
            hi = min(len(xs) - 1, i + 3)
            if any(b in breaks for b in range(lo + 1, hi + 1)):
                before = [b for b in breaks if lo < b <= i]
                after = [b for b in breaks if i < b <= hi]
                lo = max(before) if before else lo
                hi = min(after) - 1 if after else hi
            if hi <= lo:
                continue
            dx, dy = xs[hi] - xs[lo], ys[hi] - ys[lo]
            norm = math.hypot(dx, dy)
            if norm <= 0:
                continue
            ux, uy = dx / norm, dy / norm
            ax.annotate("", xy=(xs[i] + ux * arrow_len, ys[i] + uy * arrow_len), xytext=(xs[i] - ux * arrow_len * 0.4, ys[i] - uy * arrow_len * 0.4),
                        arrowprops=dict(arrowstyle="-|>", color="#11626D", lw=1.4, mutation_scale=11), zorder=5)
    ax.scatter([xs[0]], [ys[0]], s=44, color="#11626D", zorder=6, marker="o")
    ax.scatter([xs[-1]], [ys[-1]], s=44, color="#7A3E9D", zorder=6, marker="s")
    cx0, cy0 = sum(xs) / len(xs), sum(ys) / len(ys)
    for (px, py, text, color) in ((xs[0], ys[0], ("起点" if cjk else "start"), "#11626D"),
                                  (xs[-1], ys[-1], ("终点" if cjk else "end"), "#7A3E9D")):
        dxp = px - cx0
        dyp = py - cy0
        n = math.hypot(dxp, dyp) or 1.0
        ax.annotate(text, xy=(px, py), xytext=(px + dxp / n * span * 0.07, py + dyp / n * span * 0.07 + span * 0.02),
                    fontsize=7.2, color=color, ha="center", va="center",
                    arrowprops=dict(arrowstyle="-", color=color, lw=0.7), zorder=7)
    mild_n = sum(1 for p in pts if p.get("severity") == "mild")
    heavy_n = sum(1 for p in pts if p.get("severity") == "critical")
    for ana in ("mild", "critical"):
        px = [x for x, p in zip(xs, pts) if p.get("severity") == ana]
        py = [y for y, p in zip(ys, pts) if p.get("severity") == ana]
        if px:
            ax.scatter(px, py, s=7 if ana == "mild" else 13, c="#F2A33A" if ana == "mild" else "#C0392B", zorder=3,
                       linewidths=0, alpha=0.85 if ana == "mild" else 1.0)
    clusters = track.get("clusters") or []
    circ_items = []
    center_x = (max(xs) + min(xs)) / 2.0
    for c in clusters:
        cx, cy = _local_xy(c["lat"], c["lon"], lat0, lon0)
        radius = max(span * 0.018, min(span * 0.12, (c.get("span_m") or 40.0) / 2.0))
        circ = Circle((cx, cy), radius, fill=False, edgecolor="#0E4F5A", linewidth=1.0, linestyle="--", zorder=2)
        ax.add_patch(circ)
        circ_items.append((cx, cy, radius, c))
    if circ_items:
        # 标签交替放在两侧（按纵向排序后左右交替），再分别在两侧做纵向防重叠
        min_gap = span * 0.042
        ordered = sorted(range(len(circ_items)), key=lambda k: circ_items[k][1])
        left_side = [circ_items[k] for pos, k in enumerate(ordered) if pos % 2 == 0]
        right_side = [circ_items[k] for pos, k in enumerate(ordered) if pos % 2 == 1]
        for side, items in (("right", right_side), ("left", left_side)):
            if not items:
                continue
            lys = _spread_labels([it[1] for it in items], min_gap)
            if side == "right":
                label_x = max(it[0] + it[2] for it in items) + span * 0.03
                ha = "left"
            else:
                label_x = min(it[0] - it[2] for it in items) - span * 0.03
                ha = "right"
            for (cx, cy, radius, c), ly in zip(items, lys):
                anchor_x = cx + radius if side == "right" else cx - radius
                ax.annotate(f"热点{c.get('id')}" if cjk else f"H{c.get('id')}", xy=(anchor_x, cy), xytext=(label_x, ly), fontsize=7.0, color="#0E4F5A",
                            va="center", ha=ha, arrowprops=dict(arrowstyle="-", color="#0E4F5A", lw=0.7, alpha=0.6,
                                                                 shrinkA=0, shrinkB=0), zorder=6)
    ax.set_xlim(min(xs) - span * 0.30, max(xs) + span * 0.30)
    ax.set_ylim(min(ys) - span * 0.16, max(ys) + span * 0.08)
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlabel(("相对起点位移 东西向 (m)" if cjk else "East offset (m)"), fontsize=8.5)
    ax.set_ylabel(("相对起点位移 南北向 (m)" if cjk else "North offset (m)"), fontsize=8.5)
    ax.grid(True, color="#E3ECEE", linewidth=0.6)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    # 比例尺（米制，不写经纬度数值）：放在图内左下角空白带
    bar = _nice_bar(span * 0.5)
    y0 = min(ys) - span * 0.115
    x0 = max(xs) + span * 0.06
    ax.plot([x0, x0 + bar], [y0, y0], color="#1F2E36", linewidth=2.6, solid_capstyle="butt", zorder=6)
    ax.plot([x0, x0], [y0 - span * 0.014, y0 + span * 0.014], color="#1F2E36", linewidth=1.0, zorder=6)
    ax.plot([x0 + bar, x0 + bar], [y0 - span * 0.014, y0 + span * 0.014], color="#1F2E36", linewidth=1.0, zorder=6)
    ax.text(x0 + bar / 2, y0 + span * 0.02, f"{bar:g} m", ha="center", va="bottom", fontsize=7.2, color="#1F2E36", zorder=7)
    legend_items = [
        Line2D([0], [0], color="#8FB3BC", lw=1.4, label=("走航轨迹（按时间，箭头=行进方向）" if cjk else "track (time order, arrows = heading)")),
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#F2A33A", markersize=5, label=(f"抽样点中的轻度预警 ({mild_n})" if cjk else f"mild in sample ({mild_n})")),
        Line2D([0], [0], marker="o", color="w", markerfacecolor="#C0392B", markersize=5, label=(f"抽样点中的重度预警 ({heavy_n})" if cjk else f"heavy in sample ({heavy_n})")),
    ]
    if clusters:
        legend_items.append(Patch(facecolor="none", edgecolor="#0E4F5A", linestyle="--", label=(f"热点示意圈 ({len(clusters)})" if cjk else f"hotspot sketch ({len(clusters)})")))
    if breaks:
        legend_items.append(Line2D([0], [0], marker="x", color="#7A7A7A", linestyle="none", markersize=5, label=(f"轨迹断点（{len(breaks)}）" if cjk else f"track break ({len(breaks)})")))
    # 图例放在绘图区下方外侧，避免遮挡轨迹/热点标签
    if wide:
        # 图例放到 a x 下方预留带（不压 x 轴标签）
        ax.legend(handles=legend_items, loc="upper center", bbox_to_anchor=(0.5, -0.20), fontsize=7.0, frameon=False,
                  ncol=2, columnspacing=1.0, handletextpad=0.5)
    else:
        ax.legend(handles=legend_items, loc="upper center", bbox_to_anchor=(0.5, -0.12), fontsize=7.0, frameon=False,
                  ncol=2, columnspacing=1.0, handletextpad=0.5)
    title = ("走航轨迹与热点分布示意（等比例米制；不标企业、不显示经纬度文字）" if cjk else
             "Track and hotspot sketch (proportional metres; no enterprise or coordinate text)")
    if not wide:
        fig.subplots_adjust(bottom=0.2, top=0.92)
    fig.suptitle(title, fontsize=9.2, x=0.01, y=0.995, ha="left", color="#0E4F5A")
    png = _save(fig)
    fig.clear()
    caption = ("图 2  走航轨迹与预警/热点分布示意：轨迹按时间先后绘制，箭头为行进方向，圆点为起点、方块为终点；"
               f"橙/红点为抽样点中的轻/重度预警点（绘图抽样 {track.get('sampled_points')}/{track.get('located_rows')} 个有效 GPS 点）；"
               f"虚线圆为热点示意圈（{len(clusters)} 个，圆心为聚类中心、半径按聚类空间跨度估算，有上下限，不是实测边界）；"
               "左下方为等比例米制比例尺（局部投影，近似）；轨迹连线为抽样点连线，断点处断开；不显示经纬度数值，不标企业/排口。"
               if cjk else
               "Fig.2 Track with time-direction arrows, warning points and hotspot sketch circles (local proportional projection with scale bar; no coordinates text or enterprise names).")
    return png, caption


def _plot_model(model: dict, cjk: bool) -> tuple[bytes, str] | None:
    import numpy as np

    t = np.asarray(model.get("t") or [], dtype=float)
    x = np.asarray(model.get("chainage") or [], dtype=float)
    grid = model.get("values")
    if grid is None:
        grid = model.get("ammonia") or []
    if t.size < 2 or x.size < 2 or len(grid) != t.size:
        return None
    try:
        arr = np.array([[np.nan if v is None else float(v) for v in row] for row in grid], dtype=float)
    except (TypeError, ValueError):
        return None
    if arr.shape != (t.size, x.size):
        return None
    if not np.isfinite(arr).any():
        return None
    label_zh = model.get("label_zh") or "氨氮浓度 (mg/L)"
    label_en = model.get("label_en") or "NH3-N (mg/L)"
    name_zh = model.get("constituent_zh") or "氨氮"
    name_en = model.get("constituent_en") or "NH3-N"
    # 峰值按绘图抽样网格计算（与色块一致）；星号 = 网格 argmax 所在断面与时刻的最大值
    col_pk = int(np.nanargmax(np.nanmax(np.where(np.isfinite(arr), arr, np.nan), axis=0))) if np.isfinite(arr).any() else int(x.size // 2)
    peak_row = int(np.nanargmax(np.where(np.isfinite(arr[:, col_pk]), arr[:, col_pk], -np.inf)))
    pk_v = float(arr[peak_row, col_pk])
    pk_t = float(t[peak_row])
    col = col_pk
    profile = arr[:, col]
    finite_profile = np.isfinite(profile)
    base_pt = float(profile[0]) if finite_profile[0] else None
    fig, ((ax1, ax2),) = _subplots(1, 2, figsize=(9.2, 3.8), gridspec_kw={"width_ratios": [1.3, 1], "wspace": 0.42})
    masked = np.ma.masked_invalid(arr)
    pcm = ax1.pcolormesh(x, t, masked, shading="auto", cmap="YlOrRd")
    cb = fig.colorbar(pcm, ax=ax1, pad=0.04, fraction=0.05, aspect=30)
    fig.subplots_adjust(wspace=0.42)
    cb.set_label(label_zh if cjk else label_en, fontsize=7.2)
    cb.ax.tick_params(labelsize=6.8)
    src_x = model.get("source_chainage_m")
    if src_x is not None:
        ax1.axvline(src_x, color="#0E4F5A", linestyle="--", linewidth=1.0)
        ax1.text(src_x, t.max(), (" 排放位置（设定）" if cjk else " source (assumed)"), fontsize=7.0, color="#0E4F5A", va="top")
    ax1.scatter([x[col_pk]], [pk_t], marker="*", s=52, c="#0E4F5A", zorder=4)
    ax1.set_xlabel("距上游起点桩号 (m)" if cjk else "Chainage (m)", fontsize=8.0)
    ax1.set_ylabel("模拟时间 (h)" if cjk else "Model time (h)", fontsize=8.0)
    ax1.set_title(("时空浓度分布（同版模型结果，抽样网格）" if cjk else "Concentration field (same run, sampled grid)"), fontsize=8.0, loc="left")
    ax2.plot(t, profile, color="#C0392B", linewidth=1.5)
    ax2.scatter([pk_t], [pk_v], marker="*", s=50, c="#0E4F5A", zorder=5)
    ax2.annotate((f"峰值 {pk_v:.2f} mg/L @ {pk_t:.2f} h" if cjk else f"peak {pk_v:.2f} @ {pk_t:.2f} h"),
                 xy=(pk_t, pk_v), xytext=(10, 0), textcoords="offset points", fontsize=7.2, color="#1F2E36", va="center", ha="left")
    if base_pt is not None:
        ax2.axhline(base_pt, color="#9DB3B9", linewidth=0.8, linestyle=":")
        # 初始值标注放右侧空白处（与峰值标注同高时会错开：峰值标注在上，初始值在下）
        ax2.text(t.max(), base_pt, (f"初始值 {base_pt:.2f} " if cjk else f"initial {base_pt:.2f} "), fontsize=6.8, color="#5B6F77", va="bottom", ha="right")
    ax2.set_xlim(float(t.min()), float(t.max()) + (float(t.max()) - float(t.min())) * 0.02)
    ax2.set_xlabel("模拟时间 (h)" if cjk else "Model time (h)", fontsize=8.0)
    ax2.set_ylabel(label_zh if cjk else label_en, fontsize=8.0)
    ax2.set_title((f"峰值断面 桩号≈{x[col]:.0f} m 过程线" if cjk else f"Peak section x~{x[col]:.0f} m profile"), fontsize=8.0, loc="left")
    ax2.grid(True, color="#E3ECEE", linewidth=0.5, alpha=0.8)
    for ax in (ax1, ax2):
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
    ax1.grid(False)
    top = float(np.nanmax(profile)) if finite_profile.any() else 1e-6
    low = min(0.0, float(np.nanmin(profile[finite_profile])) if finite_profile.any() else 0.0)
    high = float(np.nanmax(profile[finite_profile])) if finite_profile.any() else 1e-6
    span_y = max(high - (base_pt if base_pt is not None else low), 1e-6)
    ax2.set_ylim(low, max(high, 1e-6) * 1.0 + span_y * 0.10)
    fig.suptitle((f"情景模拟：{name_zh}时空浓度与过程线（模型情景计算，不是实测，也不是实时预报）" if cjk else
                  f"Scenario: {name_en} field and time profile (simulation, not measurement)"), fontsize=9.2, x=0.01, ha="left", color="#0E4F5A")
    png = _save(fig)
    fig.clear()
    shape = model.get("original_shape")
    sampled = model.get("sampled_shape")
    if cjk and base_pt is not None:
        orig_peak = model.get("peak_mgL")
        orig_note = (f"（原始网格全场峰值 {orig_peak:.2f} mg/L）" if orig_peak is not None and abs(float(orig_peak) - pk_v) > 1e-9 else "")
        caption = (f"图 3  情景模拟{name_zh}时空浓度分布与峰值断面过程线：基于当前会话已保存的同版模型结果（原始网格 "
                   f"{shape[0]}×{shape[1]} 抽样为 {sampled[0]}×{sampled[1]} 仅用于绘图，星号与过程线取绘图抽样网格）；"
                   f"星号处峰值 {pk_v:.2f} mg/L（{pk_t:.2f} h，桩号 {x[col]:.0f} m）{orig_note}，"
                   f"右图为该断面过程线（初始值 {base_pt:.2f} mg/L）；"
                   "为模型情景计算，非现场实测或实时预报；排放位置为设定假设。")
    elif cjk:
        caption = (f"图 3  情景模拟{name_zh}时空浓度分布与峰值断面过程线：基于当前会话已保存的同版模型结果；"
                   "为模型情景计算，非现场实测或实时预报；排放位置为设定假设。")
    else:
        caption = f"Fig.3 Scenario {name_en} field and peak-section profile from the saved model run (simulation, not measurement)."
    return png, caption


def _style(cjk: bool) -> dict:
    style = {
        "axes.unicode_minus": False,
        "figure.facecolor": "white",
        "axes.facecolor": "#FBFDFD",
        "axes.edgecolor": "#C9D6DA",
        "axes.labelcolor": "#1F2E36",
        "xtick.color": "#4A5B63",
        "ytick.color": "#4A5B63",
        "font.size": 8.5,
    }
    if cjk:
        style["font.sans-serif"] = list(_CJK_CANDIDATES) + ["DejaVu Sans"]
        style["font.family"] = "sans-serif"
    return style


def render_figures(figure_data: dict | None, *, cjk: bool | None = None) -> dict:
    """在锁外绘制全部可用图。返回 {'figures': [{'key','png','caption','title','meta'}], 'skipped': [说明], 'cjk': bool}。

    任一图失败只影响该图（返回 skipped 原因），不抛出，不阻断文档导出。
    全部绘图在模块级 `_RENDER_LOCK` 内串行（matplotlib rc_context 不是线程安全的），
    样式通过 rc_context 局部生效，不修改全局 rcParams；只关闭本函数创建的图（不 close("all")）。
    """
    result: dict = {"figures": [], "skipped": [], "cjk": False}
    if not isinstance(figure_data, dict):
        result["skipped"].append("没有图形快照数据。")
        return result
    with _RENDER_LOCK:
        return _render_locked(figure_data, cjk, result)


def _render_locked(figure_data: dict, cjk: bool | None, result: dict) -> dict:
    try:
        import matplotlib
        from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: F401  确保 Agg 可用
        from matplotlib.figure import Figure  # noqa: F401
    except Exception as exc:
        result["skipped"].append(f"matplotlib 不可用，跳过全部图：{type(exc).__name__}")
        return result
    use_cjk = _cjk_font_available(matplotlib) if cjk is None else bool(cjk)
    result["cjk"] = use_cjk
    style = _style(use_cjk)
    with matplotlib.rc_context(style):
        def _run(key: str, target: dict | None, plotter, title_zh: str, title_en: str, meta: dict, empty_reason: str):
            if not target:
                result["skipped"].append(empty_reason)
                return
            try:
                rendered = plotter(target, use_cjk)
                if rendered:
                    png, caption = rendered
                    result["figures"].append({"key": key, "png": png, "caption": caption,
                                              "title": title_zh if use_cjk else title_en, "meta": meta})
                else:
                    result["skipped"].append(empty_reason)
            except Exception as exc:  # 单图失败不阻断
                result["skipped"].append(f"{title_zh}绘制失败：{type(exc).__name__}")

        walk = figure_data.get("walk")
        _run("walk", walk, _plot_walk, "走航氨氮/溶解氧时间变化", "Walk NH3-N/DO time series",
             {"sampled": walk.get("sampled_rows") if isinstance(walk, dict) else None,
              "original": walk.get("original_rows") if isinstance(walk, dict) else None,
              "ammonia_missing": walk.get("ammonia_missing") if isinstance(walk, dict) else None,
              "do_missing": walk.get("do_missing") if isinstance(walk, dict) else None,
              "ammonia_zero": walk.get("ammonia_zero") if isinstance(walk, dict) else None,
              "do_zero": walk.get("do_zero") if isinstance(walk, dict) else None},
             "未载入走航记录，未绘制时间序列图。")
        track = figure_data.get("track")
        _run("track", track, _plot_track, "走航轨迹与热点分布示意", "Track and hotspots",
             {"sampled_points": track.get("sampled_points") if isinstance(track, dict) else None,
              "located_rows": track.get("located_rows") if isinstance(track, dict) else None,
              "clusters": len(track.get("clusters") or []) if isinstance(track, dict) else 0},
             "没有有效 GPS 坐标，未绘制轨迹图。")
        model = figure_data.get("model")
        _run("model", model, _plot_model, "情景模拟浓度时空分布图", "Scenario concentration field",
             {"original_shape": model.get("original_shape") if isinstance(model, dict) else None,
              "sampled_shape": model.get("sampled_shape") if isinstance(model, dict) else None,
              "peak_mgL": model.get("peak_mgL") if isinstance(model, dict) else None,
              "peak_t_h": model.get("peak_t_h") if isinstance(model, dict) else None,
              "constituent": model.get("constituent") if isinstance(model, dict) else None},
             "没有同版模型水质结果（未运行、已过期或与当前水动力不一致），未绘制模型浓度图。")
    return result
