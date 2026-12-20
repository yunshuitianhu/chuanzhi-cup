"""河道报告图文结合：有界锁内提取、锁外绘图、缺失/过期不造图、无中文字体兼容、图注与审计。"""
import io
import json
import re
import unittest
import zipfile
from types import SimpleNamespace

import numpy as np
import pandas as pd

from backend.river_document import build_river_document
from backend.river_document_figures import (
    extract_figure_data, render_figures, _nice_bar, _sample_positions,
)


def _session(n=120, *, with_coords=True, with_model=True, expired=False, pollutant="ammonia", missing=()):
    t = pd.date_range("2025-08-01 10:00:00", periods=n, freq="1min")
    lat = np.linspace(23.10, 23.12, n) + np.sin(np.linspace(0, 3, n)) * 0.0005
    lon = np.linspace(113.10, 113.11, n)
    amm = np.full(n, 4.0)
    do = np.full(n, 2.0)
    amm[10] = 560.0
    amm[20] = 0.0
    do[30] = 0.0
    amm_flag = np.ones(n, dtype=bool)
    do_flag = np.ones(n, dtype=bool)
    for idx in missing:
        amm[idx] = np.nan  # 真实缺测：原表值为空（加载器会插值并置 observed=False）
        amm_flag[idx] = False
    df = pd.DataFrame({
        "datetime": t, "ammonia_nitrogen": amm, "dissolved_oxygen": do,
        "latitude": lat, "longitude": lon,
        "__observed_ammonia_nitrogen": amm_flag, "__observed_dissolved_oxygen": do_flag,
        "__observed_coordinates": np.ones(n, dtype=bool) if with_coords else np.zeros(n, dtype=bool),
    })
    black = pd.DataFrame({
        "severity": ["critical"] * 5 + ["mild"] * 10,
        "severity_label": ["重度黑臭"] * 5 + ["轻度黑臭"] * 10,
        "cluster_id": [0] * 5 + [1] * 10,
    }, index=list(range(5, 20)))
    clusters = [
        {"cluster_id": 0, "count": 5, "center_lat": float(lat[10]), "center_lon": float(lon[10]), "黑臭等级": "重度黑臭", "空间跨度_m": 120.0},
        {"cluster_id": 1, "count": 10, "center_lat": float(lat[25]), "center_lon": float(lon[25]), "黑臭等级": "轻度黑臭", "空间跨度_m": 300.0},
    ]
    wq = None
    hydro = SimpleNamespace(params={"run_id": "r1"})
    if with_model:
        tt = np.linspace(0, 1, 12)
        xx = np.linspace(0, 1000, 15)
        grid = 4.0 + 50.0 * np.exp(-((xx[None, :] - 300) / 80.0) ** 2) * np.exp(-tt[:, None] * 1.5)
        attr = pollutant
        wq = SimpleNamespace(
            t=tt, chainage=xx, ammonia=grid if attr == "ammonia" else None,
            cbod=grid if attr == "cbod" else None, dissolved_oxygen=None,
            params={"pollutant_type": pollutant, "chainage_m": 300.0, "source_start_h": 0.0, "load_kg": 50.0,
                    "hydro_run_id": "OLD" if expired else "r1", "geometry_revision": 1},
        )
    state = SimpleNamespace(
        wq_result=wq, hydro_result=None if expired else hydro, geometry_revision=1,
        has_wq=lambda: wq is not None and not expired,
    )
    return SimpleNamespace(df=df, black_spots=black, black_spots_json={"聚类详情": clusters}, river_state=state)


def _doc_text(content):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    return re.sub(r"<[^>]+>", "", xml)


def _media(content):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return [n for n in archive.namelist() if n.startswith("word/media/")]


class FigureExtractionTests(unittest.TestCase):
    def test_extraction_is_bounded_and_counts_full_data(self):
        session = _session(n=500, missing={3, 4, 5})
        data = extract_figure_data(session, max_walk_rows=60, max_track_points=50, max_grid_t=6, max_grid_x=7, max_clusters=1)
        walk = data["walk"]
        self.assertLessEqual(len(walk["rows"]), 60)
        self.assertLessEqual(len(data["track"]["points"]), 50)
        self.assertEqual(data["track"]["clusters"][0]["id"], 0)
        self.assertEqual(len(data["track"]["clusters"]), 1)
        model = data["model"]
        self.assertEqual(model["sampled_shape"], [6, 7])
        self.assertEqual(len(model["t"]), 6)
        self.assertEqual(len(model["chainage"]), 7)
        # 缺测统计基于全表（而不是抽样后），零值/预警点优先保留
        self.assertEqual(walk["ammonia_missing"], 3)
        self.assertEqual(walk["ammonia_zero"], 1)
        self.assertEqual(walk["do_zero"], 1)
        self.assertEqual(walk["original_rows"], 500)
        # 预警点（索引 5..19 中落在抽样内的）被优先保留：抽样首尾与全部 15 个预警点
        kept_warn = sum(1 for r in walk["rows"] if r["warning"])
        self.assertGreaterEqual(kept_warn, 10)
        # 零值点（原始 20）可能未保留在 60 点抽样中；但全表统计仍为 1
        self.assertEqual(walk["ammonia_zero"], 1)

    def test_sample_positions_prioritises_priority_and_ends(self):
        picked = _sample_positions(100, 10, {5, 50, 95})
        self.assertLessEqual(len(picked), 10)
        self.assertIn(0, picked)
        self.assertIn(99, picked)
        self.assertIn(5, picked)
        self.assertIn(50, picked)
        self.assertEqual(picked, sorted(picked))

    def test_model_requires_same_run_and_handles_cbod(self):
        expired = extract_figure_data(_session(expired=True))
        self.assertIsNone(expired["model"])
        self.assertTrue(any("过期" in n for n in expired["notes"]))
        cbod = extract_figure_data(_session(pollutant="cbod"))
        self.assertEqual(cbod["model"]["constituent"], "cbod")
        self.assertIn("CBOD", cbod["model"]["label_zh"])
        # 过期的 has_wq() 为假即使 params 相同也不造图
        session = _session()
        session.river_state.has_wq = lambda: False
        self.assertIsNone(extract_figure_data(session)["model"])

    def test_missing_data_skips_without_inventing(self):
        empty = extract_figure_data(SimpleNamespace(df=None, black_spots=None, black_spots_json=None, river_state=None))
        self.assertIsNone(empty["walk"])
        self.assertIsNone(empty["track"])
        self.assertIsNone(empty["model"])
        result = render_figures(empty)
        self.assertEqual(result["figures"], [])
        self.assertEqual(len(result["skipped"]), 3)
        no_coords = extract_figure_data(_session(with_coords=False))
        self.assertIsNone(no_coords["track"])
        self.assertIsNotNone(no_coords["walk"])


class FigureRenderTests(unittest.TestCase):
    def test_render_returns_png_and_captions_and_respects_cjk_flag(self):
        data = extract_figure_data(_session())
        zh = render_figures(data, cjk=True)
        keys = [item["key"] for item in zh["figures"]]
        self.assertEqual(keys, ["walk", "track", "model"])
        for item in zh["figures"]:
            self.assertTrue(item["png"].startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertIn("图 ", item["caption"])
        self.assertTrue(zh["cjk"])
        # 图 2 图注写明抽样、示意圈、不显示经纬度；图 3 写明非实测
        track_cap = next(i["caption"] for i in zh["figures"] if i["key"] == "track")
        self.assertIn("示意圈", track_cap)
        self.assertIn("抽样", track_cap)
        self.assertIn("不显示经纬度", track_cap)
        model_cap = next(i["caption"] for i in zh["figures"] if i["key"] == "model")
        self.assertIn("非现场实测", model_cap)
        # 无中文字体：英文标签，不报错
        en = render_figures(data, cjk=False)
        self.assertEqual([i["key"] for i in en["figures"]], ["walk", "track", "model"])
        self.assertFalse(en["cjk"])
        for item in en["figures"]:
            self.assertTrue(item["caption"].startswith("Fig."))
        # 不改变全局 rcParams
        import matplotlib
        before = matplotlib.rcParams["font.sans-serif"]
        render_figures(data, cjk=True)
        self.assertEqual(list(matplotlib.rcParams["font.sans-serif"]), list(before))

    def test_scale_bar_never_exceeds_span(self):
        for span in (1.0, 7.0, 25.0, 300.0, 5000.0):
            bar = _nice_bar(span)
            self.assertLessEqual(bar, span)
            self.assertGreater(bar, 0)

    def test_render_never_raises_on_broken_rows(self):
        # 1 行 walk 仍可绘图（不会抛异常）；track/model 数据不足则进 skipped，而不是造图
        result = render_figures({"walk": {"rows": [{"time": None}]}, "track": {"points": []}, "model": {"t": [], "chainage": []}})
        self.assertEqual([i["key"] for i in result["figures"]], ["walk"])
        self.assertEqual(len(result["skipped"]), 2)
        # 纯空数据：全部 skipped，不抛异常
        empty = render_figures({"walk": {"rows": []}, "track": None, "model": None})
        self.assertEqual(empty["figures"], [])
        self.assertEqual(len(empty["skipped"]), 3)


class FigureDocumentTests(unittest.TestCase):
    def _build(self, session):
        snapshot = {
            "river_ui": {"init": {"河道名称": "测试河", "河段长度_km": 1.2, "断面数": 50},
                         "form": {"river_name": "测试河", "duration_h": 1.0, "upstream_flow_m3s": 3.0, "high_water_mean_m": 2.5},
                         "hydro": {"工况": "恒定流", "模拟时长_h": 1.0, "引擎": "pure_py", "状态": "完成"},
                         "pollution": {"污染物": "ammonia", "排放位置_m": 300.0, "排放量_kg": 50,
                                       "峰值浓度_mgL": 54.0, "峰值时刻_h": 0.0}},
            "rows": 120, "black_spots": {"黑点总数": 15, "有效判定点数": 120, "黑臭等级分布": {"轻度黑臭": 10, "重度黑臭": 5},
                                         "聚类热点数": 2, "氨氮峰值(mg/L)": 560.0, "溶解氧最低(mg/L)": 0, "聚类详情": []},
            "data_identity": {"kind": "unknown", "label": "来源未核验的数据"},
            "results_revision": 3, "analysis_revision": 2,
            "figures": extract_figure_data(session),
        }
        return build_river_document(snapshot, now=None)

    def test_document_embeds_figures_with_captions_and_audit(self):
        content, _ = self._build(_session())
        self.assertEqual(len(_media(content)), 3)
        text = _doc_text(content)
        for needle in ("图 1", "图 2", "图 3", "内嵌图（离线生成，无外部数据/模型调用）", "绘图数据上限（锁内复制）", "绘图数据抽样与限制"):
            self.assertIn(needle, text)
        # 审计记录 PNG 字节数；没有跳过的图就不出现“未绘制的图”
        self.assertIn("PNG", text)
        self.assertNotIn("未绘制的图及原因", text)

    def test_expired_model_not_drawn_but_audit_explains(self):
        content, _ = self._build(_session(expired=True))
        self.assertEqual(len(_media(content)), 2)
        text = _doc_text(content)
        self.assertIn("未绘制模型浓度图", text)
        self.assertIn("未绘制的图及原因（不造图）", text)

    def test_document_without_figures_snapshot_still_exports(self):
        content, _ = build_river_document({"river_ui": {"init": {"河道名称": "无图河"}}, "rows": 0}, now=None)
        self.assertEqual(_media(content), [])
        self.assertTrue(content.startswith(b"PK"))


if __name__ == "__main__":
    unittest.main()
