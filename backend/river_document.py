"""把当前会话的河道模型分析结果导出为可编辑的 DOCX 报告。

设计边界
--------
- 只读取会话快照，不运行模型、不推进 revision、不写项目。
- 只导出会话中已经存在的结果；未运行的步骤明确写“本次未运行”。
- 不输出本机绝对路径；`输出文件`/`文件生成说明` 等运行产物字段被排除。
- 排版优先调用本机已有的 format-agent-skill（official-cn-gbt9704
  Style Pack，确定性、不调用模型）；未安装或调用失败时使用内置的中文
  报告版式，导出功能不依赖第三方 Skill 是否随仓库交付。
- format-agent-skill 采用 PolyForm Noncommercial License 1.0.0；
  其 Required Notice 与项目地址在报告附录和代码中保留。
"""

from __future__ import annotations

import io
import json
import logging
import math
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_FORMAT_AGENT_NOTICE = (
    "排版规则来源：format-agent-skill 的 official-cn-gbt9704 Style Pack。"
    "Required Notice: Copyright 2026 KaguraNanaga. "
    "Original project: https://github.com/KaguraNanaga/format-agent-skill；"
    "PolyForm Noncommercial License 1.0.0。"
)
_SKILL_ROLE_BY_STYLE = {
    "WQ Report Title": "title",
    "WQ Subtitle": "subtitle",
    "WQ Heading 1": "heading_1",
    "WQ Heading 2": "heading_2",
    "WQ Heading 3": "heading_3",
    "WQ Body": "body",
    "WQ Body No Indent": "body",
    "WQ Bullet": "body",
    "WQ Meta": "body",
    "WQ Note": "body",
    "WQ Note Title": "body",
    "WQ Caption": "body",
    "WQ Table": "body",
    "WQ Table Header": "body",
}
_SKILL_SCRIPT = r"""
import json
import sys

from core.agent import Agent
from core.extract import extract_paragraphs

target, out, mapping_path = sys.argv[1:4]
with open(mapping_path, encoding="utf-8") as handle:
    mapping = json.load(handle)
paragraphs = extract_paragraphs(target)
rolemap = {}
for paragraph in paragraphs:
    if not paragraph.get("editable", True) or paragraph.get("in_table"):
        continue
    rolemap[paragraph["idx"]] = mapping.get(paragraph.get("style_name") or "", "body")
Agent().run(
    target_path=target,
    out_path=out,
    style_pack="official-cn-gbt9704",
    rolemap=rolemap,
)
"""
_SKIP_KEYS = {"输出文件", "文件生成说明", "提示"}
_PATH_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s,;，；。)）\]\}]*|\\\\[^\s,;，；。)）\]\}]*")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_SAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|\r\n\t]+')


class RiverDocumentError(ValueError):
    """请求缺少可导出的河道结果。"""


class RiverDocumentUnavailable(RuntimeError):
    """服务端缺少文档导出组件。"""


def _text(value: Any) -> str:
    """把任意结果值变成可放进表格的文本；不补造缺失值。"""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return "—"
        if isinstance(value, int):
            return str(value)
        if value == 0:
            return "0"
        if abs(value) >= 1_000_000 or abs(value) < 1e-4:
            return f"{value:.3e}"
        return f"{value:.4f}".rstrip("0").rstrip(".")
    if isinstance(value, (list, tuple)):
        return _PATH_RE.sub(
            "（本机路径已隐藏）",
            "、".join(_text(item) for item in value),
        ) if value else "—"
    if isinstance(value, dict):
        return _PATH_RE.sub(
            "（本机路径已隐藏）",
            json.dumps(value, ensure_ascii=False),
        )
    text = _CONTROL_RE.sub("", str(value))
    return _PATH_RE.sub("（本机路径已隐藏）", text)


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _first(*values: Any) -> Any:
    for value in values:
        if value is not None and value != "":
            return value
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _pct(value: Any) -> str:
    number = _number(value)
    if number is None:
        return "—"
    if 0 <= number <= 1:
        return f"{number * 100:.1f}%".replace(".0%", "%")
    if 1 < number <= 100:
        return f"{number:.1f}%".replace(".0%", "%")
    return _text(value)


def _flatten(prefix: str, value: Any, out: list[tuple[str, str]]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _SKIP_KEYS:
                continue
            _flatten(f"{prefix}.{key}" if prefix else str(key), item, out)
        return
    if isinstance(value, list) and any(isinstance(item, (dict, list)) for item in value):
        out.append((prefix, _text(value)))
        return
    out.append((prefix, _text(value)))


def _safe_data_filename(name: Any) -> str:
    text = _CONTROL_RE.sub("", str(name or "")).strip()
    if not text:
        return ""
    # 浏览器上传通常只有文件名；这里仍剥掉目录，避免把本机路径带进报告。
    return Path(text.replace("\\", "/")).name


def _identity_rows(snapshot: dict) -> list[tuple[str, str]]:
    identity = _dict(snapshot.get("data_identity"))
    filename = _safe_data_filename(snapshot.get("data_filename"))
    rows_count = _row_count(snapshot)
    if rows_count == 0 and not filename:
        return [
            ("数据身份", "未载入走航监测数据；本次使用手工情景参数"),
            ("监测记录", "0 条"),
        ]
    rows: list[tuple[str, str]] = [("数据身份", _text(_first(identity.get("label"), "来源未核验的数据")))]
    if identity.get("independently_verified") is not None:
        rows.append(("是否独立核验", _text(identity.get("independently_verified"))))
    note = identity.get("说明")
    if note:
        rows.append(("数据身份说明", _text(note)))
    rows.append(("数据文件", filename or "未载入走航监测数据"))
    rows.append(("监测记录", f"{rows_count} 条"))
    time_range = snapshot.get("time_range")
    if isinstance(time_range, (list, tuple)) and len(time_range) == 2:
        rows.append(("监测时间范围", f"{_text(time_range[0])} 至 {_text(time_range[1])}"))
    sample = _dict(snapshot.get("sample_meta"))
    if sample:
        rows.append(("示例编号", _text(sample.get("id"))))
        rows.append(("示例版本", _text(sample.get("version"))))
    return rows


def _parse_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _row_count(snapshot: dict) -> int:
    try:
        return int(snapshot.get("rows") or 0)
    except (TypeError, ValueError):
        return 0


def _truncate(value: Any, limit: int = 600) -> str:
    text = _text(value)
    return text if len(text) <= limit else text[:limit] + "…（节选）"


def _black_spot_block(report: "_ReportBuilder", black: dict, identity: dict) -> None:
    report.heading("（一）黑臭与异常筛查", 2)
    if not isinstance(black, dict) or not black:
        report.body("本次会话尚未保存黑臭筛查结果；可在工具页运行「黑臭筛查」后再导出。")
        report.body(
            "筛查方法：以氨氮和溶解氧的点级阈值做黑臭判定，参考《城市黑臭水体整治工作指南》(2015)；"
            "时空增强评分只用于排序，热点数量不是污染源数量。"
        )
        return
    metrics = [
        ("黑点总数", "黑点总数"),
        ("聚类热点数", "聚类热点数"),
        ("增强评分最高", "增强评分最高"),
        ("内梅罗指数最高", "内梅罗指数最高"),
        ("氨氮峰值", "氨氮峰值(mg/L)"),
        ("溶解氧最低", "溶解氧最低(mg/L)"),
        ("非黑臭指数异常点数", "非黑臭指数异常点数"),
        ("有效判定点数", "有效判定点数"),
        ("未判定点数", "未判定点数"),
        ("算法版本", "算法版本"),
        ("证据版本", "证据版本"),
    ]
    rows = [(label, _text(black.get(key))) for label, key in metrics if black.get(key) is not None]
    if rows:
        report.kv_table(rows)
    distribution = _dict(black.get("黑臭等级分布"))
    if distribution:
        report.table(
            ["黑臭等级", "点位数"],
            [(key, _text(value)) for key, value in distribution.items()],
        )
    clusters = _parse_list(black.get("聚类详情"))
    cluster_rows = []
    for cluster in clusters[:6]:
        if not isinstance(cluster, dict):
            continue
        cluster_rows.append((
            _text(cluster.get("cluster_id")),
            _text(cluster.get("count")),
            _text(cluster.get("黑臭等级")),
            _text(cluster.get("空间跨度_m")),
            _text(cluster.get("首末观测跨度_min")),
            _text(cluster.get("主要触发指标")),
            _text(cluster.get("需质控复核点数")),
        ))
    if cluster_rows:
        report.table(
            ["热点", "点位数", "等级", "空间跨度 m", "观测跨度 min", "主要触发指标", "需质控复核"],
            cluster_rows,
        )
        report.body("热点是筛查聚类，不是污染源数量；孤立超标点仍保留点级预警。")
    else:
        report.body("本次未形成聚类热点；孤立超标点仍保留点级预警。")
    if black.get("提示"):
        report.body(_text(black.get("提示")))
    standards = _dict(black.get("判定标准"))
    if standards:
        report.body("判定标准：" + "；".join(f"{key}：{_text(value)}" for key, value in standards.items()) + "。")
    if black.get("筛查口径"):
        report.body("筛查口径：" + _text(black.get("筛查口径")))
    missing = black.get("缺失指标")
    if isinstance(missing, list) and missing:
        report.body(
            "缺失指标：" + "、".join(_text(value) for value in missing)
            + "；缺失会影响完整黑臭分级，不能把未判定点当作达标。"
        )
    quality = _dict(black.get("数据质量"))
    if quality.get("需质控复核预警点数") is not None:
        report.body(
            "质控复核提示：本次有 " + _text(quality.get("需质控复核预警点数"))
            + " 个预警点需要复核；标记不等于确认仪器故障，原始预警仍保留。"
        )
    if _dict(identity).get("kind") == "synthetic":
        report.body("数据身份：仿真数据，仅用于受控算法校验，不能用于认定当地污染或现场准确率。")


def _trace_block(report: "_ReportBuilder", trace: dict | None, prediction: dict | None,
                 stale: bool, stale_reason: str | None, identity: dict) -> None:
    report.heading("（二）多源污染溯源候选", 2)
    method = (
        "溯源方法：高德 POI、排污许可证、重点排污单位名录和国控站点分别查询、去重融合；"
        "任一来源失败不阻断其他来源；政府公开数据优先于商业地图。"
    )
    if stale:
        report.body(method)
        reason = _text(_first(stale_reason, "项目或分析版本已变化"))
        report.body(
            f"当前会话保存过一次多源溯源查询，但查询后{reason}；"
            "以下内容标注为上次查询快照，仅用于说明当时返回的候选，不得作为本次结论。"
            "请重新运行「多源溯源排查」后再导出。"
        )
        stale_prediction = _dict(_dict(trace).get("污染源预测"))
        if stale_prediction:
            _render_stale_snapshot(report, _dict(trace), stale_prediction)
        return
    if not prediction:
        report.body(method)
        report.body("本次会话尚未保存多源溯源结果；可在工具页运行「多源溯源排查」或在对话中查询周边候选。")
        return
    trace = _dict(trace)
    report.body(method)
    status = str(prediction.get("状态") or "")
    status_text = {
        "predicted": "已生成候选排序",
        "no_candidates": "没有可定位候选",
        "synthetic": "仿真模式，不关联真实企业",
    }.get(status, status or "未提供")
    report.kv_table([
        ("查询状态", status_text),
        ("搜索中心", _text(_first(trace.get("搜索中心"), prediction.get("搜索中心")))),
        ("搜索半径", f"{_text(_first(trace.get('搜索半径_m'), prediction.get('搜索半径_m')))} m"),
        ("查询生成时间", _text(prediction.get("生成时间"))),
        ("补充候选数", _text(trace.get("补充候选数")) if trace.get("补充候选数") is not None else "—"),
        ("未纳入候选数", _text(prediction.get("未纳入企业数"))),
        ("预测方向", _text(prediction.get("预测方向"))),
    ])
    if status == "synthetic":
        report.body("当前数据身份为仿真；真实周边企业资料不作为仿真污染来源，本报告不展示真实企业候选。")
        return
    contributions = _dict(trace.get("各数据源贡献"))
    if contributions:
        report.table(
            ["数据源", "返回记录数"],
            [(key, _text(value)) for key, value in contributions.items()],
        )
        report.body(
            "排污许可证、国控站点和重点排污单位名录为政府公开数据；"
            "高德 POI 为商业地图补充资料，点位不等于实测排口。"
        )
    if trace.get("证据边界"):
        report.body("证据边界：" + _text(trace.get("证据边界")))
    candidates = [item for item in _parse_list(prediction.get("候选企业")) if isinstance(item, dict)]
    top = prediction.get("首选企业")
    if isinstance(top, dict) and top not in candidates:
        candidates.insert(0, top)
    if candidates:
        review = _dict(prediction.get("假设核验"))
        if review:
            report.body("排序敏感性：" + _text(review.get("摘要")))
            report.body("反证与复测：" + _text(review.get("反证与复测")))
        report.table(
            ["候选", "类型", "距离 m", "排序分", "数据来源", "匹配指标"],
            [
                (
                    _text(candidate.get("名称")),
                    _text(candidate.get("类型")),
                    _text(candidate.get("距离_m")),
                    _text(candidate.get("排序分")),
                    _text(candidate.get("数据来源")),
                    _text(candidate.get("匹配指标")),
                )
                for candidate in candidates[:5]
            ],
        )
        for index, candidate in enumerate(candidates[:3], 1):
            report.heading(f"候选 {index}：{_text(candidate.get('名称'))}", 3)
            support = candidate.get("支持依据")
            if isinstance(support, list) and support:
                report.bullets([_text(value) for value in support])
            gaps = candidate.get("缺口")
            if isinstance(gaps, list) and gaps:
                report.body("待核实：" + "；".join(_text(value) for value in gaps) + "。")
        same = prediction.get("同分候选")
        if isinstance(same, list) and len(same) > 1:
            report.body("同分候选：" + "、".join(_text(value) for value in same) + "；现有依据不能区分先后。")
    elif status == "no_candidates":
        report.body("当前没有可定位候选。可补充含经纬度的数据、扩大搜索半径，或补充许可/排口 CSV 后重新查询。")
        if trace.get("建议"):
            report.body("查询建议：" + _text(trace.get("建议")))
    else:
        report.body("本次未返回可定位候选；请补充坐标、扩大搜索半径或重新查询。")
    if prediction.get("排序说明"):
        report.body("排序说明：" + _text(prediction.get("排序说明")))
    if prediction.get("依据等级"):
        report.body("依据等级：" + _text(prediction.get("依据等级")) + "。")
    limitations = prediction.get("限制")
    if isinstance(limitations, list) and limitations:
        report.bullets([_text(value) for value in limitations])
    report.body("候选排序分不是概率，也不代表已确认排放或污染责任；需现场核实排口连接、排放时段和水流输移。")
    if _dict(identity).get("kind") == "synthetic" and status != "synthetic":
        report.body("当前数据身份为仿真；候选资料只能作为受控流程测试，不得与真实企业或现场污染关联。")


def _render_stale_snapshot(report: "_ReportBuilder", trace: dict, prediction: dict) -> None:
    """明确标注为过期快照；展示当时返回的候选，不作当前结论。"""
    status = str(prediction.get("状态") or "")
    report.body(
        "上次查询生成时间：" + _text(prediction.get("生成时间"))
        + "；状态：" + _text(status or "未提供") + "。"
    )
    contributions = _dict(trace.get("各数据源贡献"))
    if contributions:
        report.table(
            ["数据源（上次快照）", "返回记录数"],
            [(key, _text(value)) for key, value in contributions.items()],
        )
    candidates = [item for item in _parse_list(prediction.get("候选企业")) if isinstance(item, dict)]
    top = prediction.get("首选企业")
    if isinstance(top, dict) and top not in candidates:
        candidates.insert(0, top)
    if candidates:
        report.table(
            ["上次快照候选", "类型", "距离 m", "排序分", "数据来源"],
            [
                (
                    _text(candidate.get("名称")),
                    _text(candidate.get("类型")),
                    _text(candidate.get("距离_m")),
                    _text(candidate.get("排序分")),
                    _text(candidate.get("数据来源")),
                )
                for candidate in candidates[:5]
            ],
        )
        report.body("以上为上次查询快照，已过期；不得作为本次排查或责任认定依据。")
    elif status == "no_candidates":
        report.body("上次查询状态为没有可定位候选；当时建议：" + _text(trace.get("建议") or "补充坐标或扩大半径"))
    else:
        report.body("上次查询未返回可定位候选。")
    if prediction.get("排序说明"):
        report.body("上次查询的排序说明：" + _text(prediction.get("排序说明")))
    report.body("请重新运行多源溯源，并确保查询发生在最近一次数据/模型结果变化之后，再导出当前候选。")


def _prediction_layer_block(report: "_ReportBuilder") -> None:
    report.heading("（三）预测的两层含义", 2)
    report.bullets([
        "第一层是源候选预测：按距离接近度、已披露污染物匹配和多来源同名支持做可解释排序；"
        "排序分不是概率，用于确定优先排查顺序。",
        "第二层是污染扩散预测：在给定河段几何、流量、水位、排放位置/强度和反应参数下做恒定流情景计算；"
        "不是实时预报，下一节给出本次情景结果。",
        "两层都不确认污染源或责任；需要现场排口核查、同期排放资料和复测来验证。",
    ])


def _treatment_block(report: "_ReportBuilder", treatment: dict | None) -> None:
    report.heading("（一）治理案例参考", 2)
    if not isinstance(treatment, dict) or not treatment:
        report.body(
            "本次会话未取得治理案例检索结果；不补造案例，以下直接给出通用治理方向。"
            "可在工具页或对话中检索治理案例后重新导出，以纳入资料证据。"
        )
        return
    cases = [item for item in _parse_list(treatment.get("检索结果")) if isinstance(item, dict)]
    if not cases:
        report.body("本次治理案例检索没有返回可用案例；不补造引用。以下为通用治理方向。")
        return
    if treatment.get("查询"):
        report.body("本次检索查询：" + _text(treatment.get("查询")) + "。")
    report.body(
        "以下为当前会话最近一次治理案例检索结果；未记录检索时的数据版本，使用前请核对。"
        "治理案例来自本地整理资料，原始发布内容未独立核验；相似度不是治理效果或责任概率。"
        "具体方法或数值引用须以证据ID和原文片段为准。"
    )
    report.table(
        ["案例", "地点", "污染程度", "治理方法", "检索相似度"],
        [
            (
                _text(case.get("标题")),
                _text(case.get("地点")),
                _text(case.get("污染程度")),
                _text(case.get("治理方法")),
                _text(case.get("相似度")),
            )
            for case in cases[:4]
        ],
    )
    for index, case in enumerate(cases[:3], 1):
        report.heading(f"案例 {index}：{_text(case.get('标题'))}", 3)
        report.body(
            f"地点：{_text(case.get('地点'))}；污染程度：{_text(case.get('污染程度'))}；"
            f"检索相似度：{_text(case.get('相似度'))}（不是效果概率）。"
        )
        if case.get("治理方法"):
            report.body("资料列出的治理方法：" + _text(case.get("治理方法")))
        for snippet in _parse_list(case.get("证据片段"))[:2]:
            if not isinstance(snippet, dict):
                continue
            report.body(
                f"证据片段 {_text(snippet.get('证据ID'))}（{_text(snippet.get('章节'))}）："
                + _truncate(snippet.get("原文"), 600)
            )
        source = case.get("来源文件")
        notice = case.get("出处状态")
        if source or notice:
            report.body("来源：" + "；".join(_text(item) for item in (source, notice) if item) + "。")
    total = treatment.get("共检索到")
    if isinstance(total, int) and total > 4:
        report.body(f"本次共返回 {total} 个案例；报告只列出前 4 个，其余未列出的案例不作为本报告依据。")
    if treatment.get("引用要求"):
        report.body("引用要求：" + _text(treatment.get("引用要求")))


def _governance_rows(black: dict, prediction: dict, pollution: dict) -> list[tuple[str, str, str, str]]:
    ammonia = _number(black.get("氨氮峰值(mg/L)"))
    do_min = _number(black.get("溶解氧最低(mg/L)"))
    hot_spots = _number(black.get("聚类热点数"))
    black_total = _number(black.get("黑点总数"))
    peak = _number(pollution.get("峰值浓度_mgL"))
    exceed = _number(pollution.get("超标倍数"))
    top = prediction.get("首选企业") if isinstance(prediction.get("首选企业"), dict) else None

    def evidence(*parts: str) -> str:
        values = [part for part in parts if part]
        return "；".join(values) if values else "通用方向；本次未取得对应实测证据"

    control_evidence = []
    if top:
        control_evidence.append(
            f"首选候选 {_text(top.get('名称'))}，距离 {_text(top.get('距离_m'))} m，"
            f"排序分 {_text(top.get('排序分'))}"
        )
    if ammonia is not None:
        control_evidence.append(f"氨氮峰值 {_text(ammonia)} mg/L")
    if do_min is not None:
        control_evidence.append(f"DO 最低 {_text(do_min)} mg/L")
    if peak is not None:
        control_evidence.append(
            f"模型峰值 {_text(peak)} mg/L"
            + (f"，超标倍数 {_text(exceed)}" if exceed is not None else "")
        )
    oxygen_evidence = []
    if do_min is not None and do_min < 2:
        oxygen_evidence.append(f"DO 最低 {_text(do_min)} mg/L，存在低氧条件")
    if black_total is not None and black_total > 0:
        oxygen_evidence.append(f"黑点 {_text(black_total)} 个")
    if hot_spots is not None and hot_spots > 0:
        oxygen_evidence.append(f"热点 {_text(hot_spots)} 个")
    organic_evidence = []
    if peak is not None:
        organic_evidence.append(f"模型峰值 {_text(peak)} mg/L")
    if black_total is not None and black_total > 0:
        organic_evidence.append(f"黑点 {_text(black_total)} 个")
    return [
        (
            "控源截污与排口核查",
            "建立入河排口清单，核查雨污混接、沿岸企业/养殖/施工排水；对候选排口和首选候选开展连接关系、排放时段核查。",
            "先核实排口是否存在、是否入河、是否在排放；不能用距离或排序分直接认定责任。",
            evidence(*control_evidence),
        ),
        (
            "内源治理（底泥）",
            "开展底泥污染调查；必要时清淤、原位覆盖或稳定化，并妥善处置底泥。",
            "先检测底泥和上覆水；未评估扰动风险时不宜直接清淤，避免二次释放。",
            evidence(*oxygen_evidence[:2]),
        ),
        (
            "曝气复氧",
            "在低 DO 热点和下游影响段评估曝气复氧，优化运行时段和能耗。",
            "适用于 DO 偏低、耗氧负荷高的河段；需评估设备、岸电和运维条件。",
            evidence(*oxygen_evidence),
        ),
        (
            "活水循环与生态补水",
            "评估引水/补水、泵站调度和活水循环，提升流速与复氧能力。",
            "需保障水源水质和水量，避免把污染输移到下游敏感区。",
            evidence(*oxygen_evidence),
        ),
        (
            "生态修复",
            "在控源和复氧基础上，评估水生植物、微生物、生态湿地等修复措施。",
            "需适配河段、季节和水力条件；历史案例效果不能直接承诺为本地效果。",
            evidence(*organic_evidence),
        ),
        (
            "监测复测与效果评估",
            "在热点、候选排口下游、模型峰值桩号和下游到达断面复测氨氮、DO、COD、浊度、pH；建议补充透明度和 ORP。",
            "同点位、同方法、同口径对比；记录采样时间、坐标、流量和质控样。",
            evidence(
                "本次筛查/模型结果需要复测验证"
                if (black_total or hot_spots or peak is not None or top) else ""
            ),
        ),
    ]


def _generic_governance_block(report: "_ReportBuilder", black: dict, prediction: dict,
                              pollution: dict, identity: dict) -> None:
    report.heading("（二）通用治理方向与本次核查重点", 2)
    report.body(
        "下表是结合本次筛查/模型结果和通用治理框架给出的候选方向，不是知识库检索结论，"
        "不是治理效果承诺，也不认定具体责任主体。"
    )
    report.table(
        ["治理方向", "候选措施", "核查/适用要点", "本次依据"],
        _governance_rows(black, prediction, pollution),
    )
    report.body(
        "一般实施顺序建议：先控源截污和排口核查，再评估内源治理与曝气复氧，"
        "同步开展监测复测和效果评估；具体方案需现场调查、技术经济比选和审批。"
    )
    report.bullets([
        "不得把候选排序、热点数量或模型浓度直接当作污染责任认定或处罚依据。",
        "不得把历史治理案例的地点、数值和效果直接套用到当前河段；案例只借鉴思路。",
        "涉及清淤、曝气、补水和生态修复时，应评估二次污染、能耗、水源和下游影响。",
        "仿真数据只用于受控算法校验；治理方向不针对真实河段或真实企业。",
    ])
    if _dict(identity).get("kind") == "synthetic":
        report.body("当前数据身份为仿真，以上治理方向仅用于流程演示，不能作为真实治理方案。")


def _retest_block(report: "_ReportBuilder", black: dict, prediction: dict, pollution: dict) -> None:
    report.heading("（三）复测与效果验证建议", 2)
    top = prediction.get("首选企业") if isinstance(prediction.get("首选企业"), dict) else None
    peak_chainage = pollution.get("排放位置_m")
    rows = [
        (
            "热点/异常点",
            "热点聚类中心及上下游 50—200 m；孤立异常点原位复测",
            "氨氮、DO、COD、浊度、pH；建议补充透明度和 ORP",
            "验证筛查结果和局部影响，区分真实异常与仪器/扰动",
        ),
        (
            "候选排口/企业",
            ("首选候选下游及上游对照：" + _text(top.get("名称"))) if top else "候选排口下游及上游对照（待现场确认）",
            "氨氮、DO、COD、特征污染物、流量/流向",
            "核实排口连接、同期排放和水流输移；不以距离或排序分认定责任",
        ),
        (
            "模型峰值/下游",
            ("模型排放位置附近及下游到达断面：" + _text(peak_chainage) + " m")
            if peak_chainage is not None else "模型峰值桩号及下游到达断面（本次未运行模型时跳过）",
            "氨氮/CBOD、DO；记录采样时间与流量",
            "验证情景预测；模型值不能替代现场实测",
        ),
        (
            "治理效果",
            "治理前后同点位、同方法对比，并保留上游对照",
            "上述指标 + 质控样；记录治理措施和运行时段",
            "评估治理效果；单次复测不能确认污染责任",
        ),
    ]
    report.table(["复测对象", "建议位置", "指标", "目的/判定"], rows)
    report.body(
        "当前系统未接入透明度和 ORP 的走航观测；补充这两项有助于按《城市黑臭水体整治工作指南》(2015)完整判定。"
        "复测应记录采样时间、坐标、仪器校准、质控样和现场水流信息，并与本次结果同口径比较。"
    )


def _investigation_block(report: "_ReportBuilder", investigations: list) -> None:
    items = [item for item in _parse_list(investigations) if isinstance(item, dict)]
    if not items:
        return
    status_text = {
        "open": "待排查", "planned": "已安排复测", "sampled": "已记录复测",
        "reviewed": "已检查记录", "closed": "已结束本轮排查",
    }
    indicator_text = {
        "ammonia": "氨氮", "do": "溶解氧", "cod": "COD", "ph": "pH",
        "turbidity": "浊度", "sd": "透明度", "orp": "ORP",
        "flow": "流量", "connection": "排口连接",
    }
    rows = []
    for item in items[:8]:
        draft = _dict(item.get("draft"))
        retest = _dict(draft.get("retest"))
        indicators = retest.get("indicators")
        indicators_text = "、".join(
            indicator_text.get(str(value), str(value))
            for value in (indicators if isinstance(indicators, list) else [])
        ) or "—"
        origin = _dict(item.get("origin"))
        rows.append((
            _text(draft.get("title")),
            status_text.get(str(draft.get("status")), _text(draft.get("status"))),
            _text(retest.get("location")),
            indicators_text,
            _text(retest.get("plan")),
            "AI 辅助建议（经用户确认）" if origin.get("analysis_card") else "人工录入",
        ))
    if not rows:
        return
    report.heading("（四）已建立的排查任务", 2)
    report.table(["任务", "状态", "复测位置", "指标", "复测计划", "来源"], rows)
    report.body(
        "排查任务为人工录入或经用户确认的 AI 建议，均未独立核验；"
        "完成排查不代表确认污染源或法律责任。"
    )


def _governance_block(report: "_ReportBuilder", snapshot: dict, black: dict,
                      prediction: dict, pollution: dict, investigations: list,
                      identity: dict) -> None:
    report.heading("四、治理建议", 1)
    report.body(
        "以下分为知识库案例参考和通用治理方向。案例与资料未独立核验，通用方向也不是针对具体责任主体的治理方案；"
        "实施前需现场调查、方案比选和效果评估。"
    )
    _treatment_block(report, _dict(snapshot.get("treatment")))
    _generic_governance_block(report, black, prediction, pollution, identity)
    _retest_block(report, black, prediction, pollution)
    _investigation_block(report, investigations)


def _river_name(init: dict, form: dict) -> str:
    return str(_first(init.get("河道名称"), form.get("river_name"), "当前河段") or "当前河段")


def _is_tidal(form: dict, hydro: dict) -> bool:
    amplitude = _number(form.get("tidal_amplitude_m"))
    if amplitude is not None and amplitude != 0:
        return True
    text = f"{hydro.get('工况') or ''} {hydro.get('结果可信度') or ''}"
    return "非恒定" in text or "潮汐" in text


def _filename(river_name: str, now: datetime) -> str:
    safe = _SAFE_FILENAME_RE.sub("_", str(river_name or "河道")).strip(" ._")[:40] or "河道"
    return f"河道分析报告_{safe}_{now:%Y%m%d_%H%M}.docx"


def _skill_home() -> Path | None:
    if str(os.environ.get("WQ_DISABLE_FORMAT_AGENT", "")).strip().lower() in {"1", "true", "yes", "on"}:
        return None
    configured = os.environ.get("WQ_FORMAT_AGENT_HOME")
    candidates: list[Path] = []
    if configured:
        candidates.append(Path(configured))
    from . import PROJECT_ROOT

    candidates.append(Path(PROJECT_ROOT) / "work" / "format-agent-skill")
    for candidate in candidates:
        try:
            home = candidate.expanduser().resolve()
        except OSError:
            continue
        if (home / "core" / "agent.py").is_file() and (home / "core" / "extract.py").is_file():
            return home
    return None


def _apply_format_agent_skill(docx_bytes: bytes) -> bytes | None:
    """本机存在 format-agent-skill 时调用其确定性排版；失败不阻断导出。"""
    home = _skill_home()
    if home is None:
        return None
    with tempfile.TemporaryDirectory(prefix="wq-river-doc-") as temporary:
        work = Path(temporary)
        target = work / "base.docx"
        output = work / "formatted.docx"
        mapping = work / "rolemap.json"
        target.write_bytes(docx_bytes)
        mapping.write_text(json.dumps(_SKILL_ROLE_BY_STYLE, ensure_ascii=False), encoding="utf-8")
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(home) if not existing else str(home) + os.pathsep + existing
        try:
            completed = subprocess.run(
                [sys.executable, "-c", _SKILL_SCRIPT, str(target), str(output), str(mapping)],
                cwd=str(home),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("format-agent-skill 调用失败，使用内置版式：%s", exc)
            return None
        if completed.returncode != 0 or not output.is_file() or output.stat().st_size <= 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            logger.warning(
                "format-agent-skill 未完成（returncode=%s），使用内置版式：%s",
                completed.returncode,
                detail[-600:],
            )
            return None
        try:
            return output.read_bytes()
        except OSError as exc:
            logger.warning("format-agent-skill 输出读取失败，使用内置版式：%s", exc)
            return None


def _add_page_number_footer(docx_bytes: bytes) -> bytes:
    """内置版式补页码；第三方排版成功时它已写入页码，不再重复。"""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt

    document = Document(io.BytesIO(docx_bytes))
    for section in document.sections:
        footer = section.footer
        footer.is_linked_to_previous = False
        paragraph = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.clear()
        paragraph.add_run("第 ")
        run = paragraph.add_run()
        begin = OxmlElement("w:fldChar")
        begin.set(qn("w:fldCharType"), "begin")
        instruction = OxmlElement("w:instrText")
        instruction.set(qn("xml:space"), "preserve")
        instruction.text = " PAGE "
        end = OxmlElement("w:fldChar")
        end.set(qn("w:fldCharType"), "end")
        run._r.append(begin)
        run._r.append(instruction)
        run._r.append(end)
        paragraph.add_run(" 页")
        for item in paragraph.runs:
            item.font.size = Pt(14)
            item.font.name = "Times New Roman"
            item._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "宋体")
    settings = document.settings.element
    existing = settings.find(qn("w:updateFields"))
    if existing is not None:
        settings.remove(existing)
    update = OxmlElement("w:updateFields")
    update.set(qn("w:val"), "true")
    settings.append(update)
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


class _ReportBuilder:
    """内置中文报告版式；与 official-cn-gbt9704 的常用参数保持一致。"""

    def __init__(self, now: datetime):
        from docx import Document
        from docx.enum.style import WD_STYLE_TYPE
        from docx.shared import Mm

        self.now = now
        self.doc = Document()
        section = self.doc.sections[0]
        section.page_width = Mm(210)
        section.page_height = Mm(297)
        section.top_margin = Mm(37)
        section.bottom_margin = Mm(35)
        section.left_margin = Mm(28)
        section.right_margin = Mm(26)
        section.footer_distance = Mm(7)
        section.header_distance = Mm(15)

        self._style_type = WD_STYLE_TYPE
        self._add_style(
            "WQ Report Title", "方正小标宋简体", 22, alignment="center",
            line_pt=28,
        )
        self._add_style(
            "WQ Subtitle", "楷体_GB2312", 16, alignment="center", line_pt=28,
        )
        self._add_style(
            "WQ Heading 1", "黑体", 16, alignment="justify",
            first_line_chars=2, line_pt=28, space_before=6, keep_with_next=True,
        )
        self._add_style(
            "WQ Heading 2", "楷体_GB2312", 16, alignment="justify",
            first_line_chars=2, line_pt=28, space_before=3, keep_with_next=True,
        )
        self._add_style(
            "WQ Heading 3", "仿宋_GB2312", 16, bold=True, alignment="justify",
            first_line_chars=2, line_pt=28, space_before=3, keep_with_next=True,
        )
        self._add_style(
            "WQ Body", "仿宋_GB2312", 16, alignment="justify",
            first_line_chars=2, line_pt=28,
        )
        self._add_style(
            "WQ Body No Indent", "仿宋_GB2312", 16, alignment="left",
            line_pt=28,
        )
        self._add_style(
            "WQ Bullet", "仿宋_GB2312", 16, alignment="justify",
            left_indent_chars=2, line_pt=28,
        )
        self._add_style(
            "WQ Meta", "仿宋_GB2312", 12, alignment="left", line_pt=20,
        )
        self._add_style(
            "WQ Note Title", "楷体_GB2312", 14, bold=True, alignment="left",
            line_pt=24, color="7C4A03",
        )
        self._add_style(
            "WQ Note", "楷体_GB2312", 14, alignment="justify", line_pt=24,
            color="7C4A03",
        )
        self._add_style(
            "WQ Caption", "宋体", 10.5, alignment="center", line_pt=14,
            color="595959",
        )
        self._add_style(
            "WQ Table", "宋体", 10.5, alignment="left", line_pt=14,
        )
        self._add_style(
            "WQ Table Header", "宋体", 10.5, bold=True, alignment="center",
            line_pt=14,
        )

        properties = self.doc.core_properties
        properties.title = "河道水动力—水质模型分析报告"
        properties.subject = "当前会话河道模型情景模拟结果"
        properties.author = "水质监测溯源助手"
        properties.last_modified_by = "水质监测溯源助手"
        properties.comments = "自动生成的情景分析报告；不是现场监测报告，不构成污染责任认定。"
        properties.category = "情景模拟"
        properties.keywords = "河道模型; 水动力; 水质; 情景模拟"
        properties.created = now.replace(tzinfo=None)
        properties.modified = now.replace(tzinfo=None)

    def _add_style(
        self,
        name: str,
        eastasia: str,
        size: float,
        *,
        bold: bool = False,
        alignment: str = "left",
        first_line_chars: int = 0,
        left_indent_chars: int = 0,
        line_pt: float = 28,
        space_before: float = 0,
        space_after: float = 0,
        color: str | None = None,
        keep_with_next: bool = False,
    ) -> None:
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml.ns import qn
        from docx.shared import Pt, RGBColor

        style = self.doc.styles.add_style(name, self._style_type.PARAGRAPH)
        style.base_style = self.doc.styles["Normal"]
        style.quick_style = True
        style.font.name = "Times New Roman"
        style.font.size = Pt(size)
        style.font.bold = bold
        if color:
            style.font.color.rgb = RGBColor.from_string(color)
        fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
        fonts.set(qn("w:eastAsia"), eastasia)
        fonts.set(qn("w:ascii"), "Times New Roman")
        fonts.set(qn("w:hAnsi"), "Times New Roman")
        fonts.set(qn("w:cs"), "Times New Roman")
        paragraph = style.paragraph_format
        paragraph.alignment = {
            "left": WD_ALIGN_PARAGRAPH.LEFT,
            "center": WD_ALIGN_PARAGRAPH.CENTER,
            "right": WD_ALIGN_PARAGRAPH.RIGHT,
            "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
        }[alignment]
        paragraph.first_line_indent = Pt(size * first_line_chars) if first_line_chars else None
        paragraph.left_indent = Pt(size * left_indent_chars) if left_indent_chars else None
        paragraph.line_spacing = Pt(line_pt)
        paragraph.space_before = Pt(space_before)
        paragraph.space_after = Pt(space_after)
        paragraph.keep_with_next = keep_with_next
        paragraph.widow_control = True

    def paragraph(self, style: str, text: str = ""):
        paragraph = self.doc.add_paragraph(style=style)
        if text:
            paragraph.add_run(text)
        return paragraph

    def title(self, text: str) -> None:
        self.paragraph("WQ Report Title", text)

    def subtitle(self, text: str) -> None:
        self.paragraph("WQ Subtitle", text)

    def heading(self, text: str, level: int) -> None:
        self.paragraph(f"WQ Heading {level}", text)

    def body(self, text: str) -> None:
        self.paragraph("WQ Body", text)

    def no_indent(self, text: str) -> None:
        self.paragraph("WQ Body No Indent", text)

    def bullets(self, items: list[str]) -> None:
        for item in items:
            self.paragraph("WQ Bullet", f"• {item}")

    def spacer(self) -> None:
        self.paragraph("WQ Body", "")

    def page_break(self) -> None:
        self.doc.add_page_break()

    def _shade(self, cell, fill: str) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        properties = cell._tc.get_or_add_tcPr()
        existing = properties.find(qn("w:shd"))
        if existing is not None:
            properties.remove(existing)
        shading = OxmlElement("w:shd")
        shading.set(qn("w:val"), "clear")
        shading.set(qn("w:color"), "auto")
        shading.set(qn("w:fill"), fill)
        properties.append(shading)

    def _cell_margins(self, cell, *, top: int = 40, bottom: int = 40, left: int = 80, right: int = 80) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        properties = cell._tc.get_or_add_tcPr()
        existing = properties.find(qn("w:tcMar"))
        if existing is not None:
            properties.remove(existing)
        margins = OxmlElement("w:tcMar")
        for side, value in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
            element = OxmlElement(f"w:{side}")
            element.set(qn("w:w"), str(value))
            element.set(qn("w:type"), "dxa")
            margins.append(element)
        properties.append(margins)

    def _table_borders(
        self,
        table,
        *,
        color: str = "BFBFBF",
        left_color: str | None = None,
        left_size: int = 18,
    ) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        tbl_properties = table._tbl.tblPr
        existing = tbl_properties.find(qn("w:tblBorders"))
        if existing is not None:
            tbl_properties.remove(existing)
        borders = OxmlElement("w:tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            element = OxmlElement(f"w:{edge}")
            element.set(qn("w:val"), "single")
            element.set(qn("w:sz"), str(left_size if edge == "left" and left_color else 4))
            element.set(qn("w:space"), "0")
            element.set(qn("w:color"), left_color if edge == "left" and left_color else color)
            borders.append(element)
        tbl_properties.append(borders)

    def _cell_text(self, cell, text: str, style_name: str) -> None:
        paragraph = cell.paragraphs[0]
        paragraph.style = self.doc.styles[style_name]
        paragraph.clear()
        paragraph.add_run(text)

    def table(
        self,
        headers: list[str],
        rows: list[list[Any]] | list[tuple[Any, ...]],
        *,
        widths: list[Any] | None = None,
        header_fill: str = "E7E6E6",
    ):
        from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        table = self.doc.add_table(rows=1, cols=len(headers))
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = True
        for index, header in enumerate(headers):
            cell = table.rows[0].cells[index]
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            self._cell_text(cell, _text(header), "WQ Table Header")
            self._shade(cell, header_fill)
            if widths and index < len(widths):
                cell.width = widths[index]
        header_properties = table.rows[0]._tr.get_or_add_trPr()
        repeat = OxmlElement("w:tblHeader")
        repeat.set(qn("w:val"), "true")
        header_properties.append(repeat)
        for row in rows:
            cells = table.add_row().cells
            row_properties = table.rows[-1]._tr.get_or_add_trPr()
            row_properties.append(OxmlElement("w:cantSplit"))
            for index, value in enumerate(row):
                cell = cells[index]
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
                self._cell_text(cell, _text(value), "WQ Table")
                if widths and index < len(widths):
                    cell.width = widths[index]
        self._table_borders(table)
        for row in table.rows:
            for cell in row.cells:
                self._cell_margins(cell)
        return table

    def kv_table(self, rows: list[tuple[Any, Any]]) -> None:
        from docx.shared import Cm

        self.table(["项目", "内容"], rows, widths=[Cm(4.8), Cm(10.4)])

    def note_box(self, title: str, lines: list[str]) -> None:
        from docx.enum.table import WD_TABLE_ALIGNMENT

        table = self.doc.add_table(rows=1, cols=1)
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        cell = table.cell(0, 0)
        self._shade(cell, "FFF7E6")
        self._cell_margins(cell, top=100, bottom=100, left=160, right=160)
        first = cell.paragraphs[0]
        first.style = self.doc.styles["WQ Note Title"]
        first.clear()
        first.add_run(title)
        for line in lines:
            paragraph = cell.add_paragraph(style="WQ Note")
            paragraph.add_run(line)
        self._table_borders(table, color="F0D9B5", left_color="B45309", left_size=18)

    def save(self) -> bytes:
        output = io.BytesIO()
        self.doc.save(output)
        return output.getvalue()


def _build_base_docx(snapshot: dict, now: datetime) -> bytes:
    river_ui = _dict(snapshot.get("river_ui"))
    init = _dict(river_ui.get("init"))
    form = _dict(river_ui.get("form"))
    hydro = _dict(river_ui.get("hydro"))
    pollution = _dict(river_ui.get("pollution"))
    river_name = _text(_river_name(init, form))

    report = _ReportBuilder(now)
    report.title("河道水动力—水质模型分析报告")
    report.subtitle(f"—— {river_name} · 情景模拟结果")
    report.spacer()

    identity = _dict(snapshot.get("data_identity"))
    rows_count = _row_count(snapshot)
    data_filename = _safe_data_filename(snapshot.get("data_filename"))
    identity_label = (
        _text(_first(identity.get("label"), "来源未核验的数据"))
        if (rows_count or data_filename) else
        "未载入走航监测数据；本次使用手工情景参数"
    )
    meta_rows: list[tuple[str, str]] = [
        ("生成时间", now.strftime("%Y-%m-%d %H:%M")),
        ("项目", _text(_first(snapshot.get("project_name"), "临时会话（未保存项目）"))),
        ("河道", river_name),
        ("数据身份", identity_label),
        ("监测记录", f"{rows_count} 条"),
        ("分析修订", f"analysis_revision={snapshot.get('analysis_revision', '—')}；"
                     f"results_revision={snapshot.get('results_revision', '—')}"),
    ]
    report.kv_table(meta_rows)

    caveat_lines = [
        "本报告由当前会话的模型输入与计算结果自动生成，未新增现场采样、仪器校准或人员复核。",
        "结果为给定河段几何、边界条件和排放情景下的模拟，不是实时预报，也不等于现场监测达标结论。",
        "模型浓度、超标统计和候选来源排序均不能直接用于认定污染责任、处罚或整改责任。",
        "多源溯源候选和治理案例只作排查参考：排序分不是概率，案例未独立核验，均不构成责任认定。",
        "河段几何、糙率、流量和反应参数须经现场核实与率定；GPS 累计航程建议未经独立参考线核验。",
    ]
    if _is_tidal(form, hydro):
        caveat_lines.append(
            "本次结果标记为非恒定/潮汐工况。该求解器存在已确认的连续性方程缺陷（质量不守恒），"
            "结果不得作为正式结论；Web 当前只开放恒定流情景。"
        )
    report.note_box("使用边界（必读）", caveat_lines)
    report.spacer()

    # 一、分析对象与数据基础
    report.heading("一、分析对象与数据基础", 1)
    report.heading("（一）河段与模型参数", 2)
    init_rows: list[tuple[str, str]] = [
        ("河道名称", _text(_first(init.get("河道名称"), form.get("river_name")))),
        ("位置", _text(_first(init.get("位置"), init.get("location")))),
        ("河段长度", f"{_text(init.get('河段长度_km'))} km" if init.get("河段长度_km") is not None else "—"),
        ("断面数", _text(_first(init.get("断面数"), form.get("n_cross_sections")))),
        ("断面间距", f"{_text(init.get('断面间距_m'))} m" if init.get("断面间距_m") is not None else "—"),
        ("平均河宽", f"{_text(_first(init.get('平均河宽_m'), form.get('width_avg_m')))} m"),
        ("平均水深", f"{_text(_first(init.get('平均水深_m'), form.get('depth_avg_m')))} m"),
        ("河底宽", f"{_text(init.get('河底宽_m'))} m" if init.get("河底宽_m") is not None else "—"),
        ("曼宁糙率", _text(_first(init.get("曼宁糙率"), form.get("mannings_n")))),
        ("纵向坡降", _text(_first(init.get("纵向坡降"), form.get("longitudinal_slope")))),
        ("下游潮差", f"{_text(init.get('下游潮差_m'))} m" if init.get("下游潮差_m") is not None else "—"),
        ("平均流量", f"{_text(_first(init.get('平均流量_m3s'), form.get('upstream_flow_m3s')))} m³/s"),
        ("计算引擎", _text(init.get("计算引擎"))),
        ("初始化状态", _text(init.get("状态"))),
    ]
    report.kv_table(init_rows)
    report.spacer()

    report.heading("（二）本次情景输入", 2)
    report.body(
        "以下为当前项目保存的表单输入；模型结果以初始化、水动力和污染事件接口返回值为准。"
        "表单修改后若未重新运行，不会改变已经生成的结果。"
    )
    scenario_rows: list[tuple[str, str]] = [
        ("断面数", _text(form.get("n_cross_sections"))),
        ("河段长度", f"{_text(form.get('length_m'))} m"),
        ("参考水面宽", f"{_text(form.get('width_avg_m'))} m"),
        ("参考水深", f"{_text(form.get('depth_avg_m'))} m"),
        ("河底坡降", _text(form.get("longitudinal_slope"))),
        ("平均河底高程", f"{_text(form.get('bed_elevation_avg_m'))} m"),
        ("曼宁糙率", _text(form.get("mannings_n"))),
        ("上游流量", f"{_text(form.get('upstream_flow_m3s'))} m³/s"),
        ("下游水位", f"{_text(form.get('high_water_mean_m'))} m"),
        ("模拟时长", f"{_text(form.get('duration_h'))} h"),
        ("潮汐振幅", f"{_text(form.get('tidal_amplitude_m'))} m"),
        ("初始氨氮", f"{_text(form.get('ammonia_nh3_mgL'))} mg/L"),
        ("初始 DO", f"{_text(form.get('dissolved_oxygen_mgL'))} mg/L"),
        ("初始 CBOD", f"{_text(form.get('bod_cbod_mgL'))} mg/L"),
        ("水温", f"{_text(form.get('water_temp_C'))} °C"),
        ("硝化速率", f"{_text(form.get('k_nitrification'))} d⁻¹"),
        ("CBOD 衰减", f"{_text(form.get('k_cbod_decay'))} d⁻¹"),
        ("底泥耗氧", f"{_text(form.get('k_sediment_oxygen_demand'))} g/m²/d"),
        ("饱和 DO", f"{_text(form.get('do_saturation_mgL'))} mg/L"),
    ]
    report.kv_table(scenario_rows)
    report.spacer()

    report.heading("（三）监测数据概况", 2)
    report.kv_table(_identity_rows(snapshot))
    report.spacer()

    # 二、异常筛查与污染溯源（核心能力）
    report.heading("二、异常筛查与污染溯源", 1)
    _black_spot_block(report, _dict(snapshot.get("black_spots")), identity)
    _trace_block(
        report,
        _dict(snapshot.get("trace")),
        _dict(snapshot.get("prediction")),
        bool(snapshot.get("trace_stale")),
        snapshot.get("trace_stale_reason"),
        identity,
    )
    _prediction_layer_block(report)
    report.spacer()

    # 三、污染扩散预测（原河道模型结果）
    report.heading("三、污染扩散预测（情景模拟）", 1)
    report.body(
        "本节是预测的第二层：在给定河段几何、上游流量、下游水位、排放位置/强度和反应参数下，"
        "计算污染物沿河迁移与浓度变化。它是恒定流情景模拟，不是实时预报；源强和参数需现场核实。"
    )
    if hydro:
        report.heading("（一）水动力计算设置", 2)
        hydro_settings: list[tuple[str, str]] = [
            ("工况", _text(_first(hydro.get("工况"), "恒定流" if not _is_tidal(form, hydro) else "非恒定（潮汐）"))),
            ("上游流量", f"{_text(_first(form.get('upstream_flow_m3s'), init.get('平均流量_m3s')))} m³/s"),
            ("下游水位", f"{_text(form.get('high_water_mean_m'))} m"),
            ("模拟时长", f"{_text(_first(hydro.get('模拟时长_h'), form.get('duration_h')))} h"),
            ("时间步长", f"{_text(hydro.get('时间步长_s'))} s"),
            ("潮汐振幅", f"{_text(form.get('tidal_amplitude_m'))} m"),
        ]
        report.kv_table(hydro_settings)
        report.spacer()
        report.heading("（二）水动力结果摘要", 2)
        tidal = _is_tidal(form, hydro)
        credibility = hydro.get("结果可信度") or (
            "非恒定/潮汐工况存在已确认的数值缺陷，结果不得作为正式结论"
            if tidal else
            "恒定流情景模拟；样例验收不代表真实河道已标定，请核查断面和边界条件"
        )
        hydro_rows: list[tuple[str, str]] = [
            ("状态", _text(hydro.get("状态"))),
            ("输出帧数", _text(hydro.get("输出帧数"))),
            ("最高水位", f"{_text(hydro.get('最高水位_m'))} m"),
            ("最低水位", f"{_text(hydro.get('最低水位_m'))} m"),
            ("水位变幅", f"{_text(hydro.get('水位变幅_m'))} m"),
            ("最大流速", f"{_text(hydro.get('最大流速_ms'))} m/s"),
            ("平均流速", f"{_text(hydro.get('平均流速_ms'))} m/s"),
            ("最大流量", f"{_text(hydro.get('最大流量_m3s'))} m³/s"),
            ("计算引擎", _text(hydro.get("引擎"))),
            ("结果可信度", _text(credibility)),
        ]
        report.kv_table(hydro_rows)
    else:
        report.body("本次尚未运行水动力模拟。缺少流速场时，污染事件模拟不可用。")
    report.spacer()

    # 污染事件结果（继续第三节）
    report.body(
        "以下污染事件结果是在上述水动力场上叠加给定排放情景得到的浓度预测；"
        "源强、排放位置和排放时段是情景假设，不是已确认的排污事实。"
    )
    if pollution:
        report.heading("（三）污染事件情景设置", 2)
        pollutant = _text(pollution.get("污染物"))
        pollutant_name = {"ammonia": "氨氮", "cbod": "CBOD"}.get(str(pollution.get("污染物")), pollutant)
        standard = _dict(pollution.get("相对标准限值"))
        scenario: list[tuple[str, str]] = [
            ("污染物", pollutant_name),
            ("目标水质等级", _text(_first(standard.get("目标水质"), snapshot.get("target_water_class")))),
            ("排放量", f"{_text(pollution.get('排放量_kg'))} kg"),
            ("排放位置", f"{_text(pollution.get('排放位置_m'))} m"),
            ("排放开始", f"{_text(pollution.get('排放开始_h'))} h"),
            ("排放时长", f"{_text(pollution.get('排放时长_min'))} min"),
            ("模拟时长", f"{_text(pollution.get('模拟时长_h'))} h"),
            ("输出时间点数", _text(pollution.get("输出时间点数"))),
            ("输出间隔", f"{_text(pollution.get('输出间隔_s'))} s"),
            ("水质网格细分", _text(_first(
                _dict(pollution.get("数值诊断")).get("wq_refinement"),
                form.get("wq_refinement"),
            ))),
            ("情景名称", _text(pollution.get("情景名称"))),
        ]
        report.kv_table(scenario)
        report.spacer()

        report.heading("（四）污染事件结果摘要", 2)
        result_rows: list[tuple[str, str]] = [
            ("峰值浓度", f"{_text(pollution.get('峰值浓度_mgL'))} mg/L"),
            ("峰值时刻", f"{_text(pollution.get('峰值时刻_h'))} h"),
            ("超标倍数", _text(pollution.get("超标倍数"))),
            ("实际注入量", f"{_text(pollution.get('实际注入量_kg'))} kg"),
            ("下游到达时间", f"{_text(pollution.get('下游到达时间_h'))} h"
                if pollution.get("下游到达时间_h") is not None else "本模拟时段内未达到判定阈值"),
        ]
        snap = _dict(pollution.get("源位置离散"))
        if snap:
            result_rows.append(("实际计算桩号", f"{_text(snap.get('实际计算桩号_m'))} m"))
            result_rows.append(("与请求位置距离", f"{_text(snap.get('与请求位置距离_m'))} m"))
        report.kv_table(result_rows)
        if snap.get("说明"):
            report.body(_text(snap.get("说明")))
        arrival = _dict(pollution.get("下游到达判定"))
        if arrival.get("判定口径"):
            report.body("下游到达判定：" + _text(arrival.get("判定口径")) + "。")
        report.spacer()

        report.heading("（五）两种统计口径", 2)
        report.body(
            "两个口径的基准不同，结论未必一致：一个回答“是否超过所选标准限值”，"
            "另一个回答“本次排放相对监测基线改变了多少”。节点数随水质网格细分变化，"
            "应同时比较桩号范围。"
        )
        baseline = _dict(pollution.get("相对监测基线"))
        criteria_rows: list[tuple[str, str, str, str, str]] = []
        for name, item in (("相对标准限值", standard), ("相对监测基线", baseline)):
            if not item:
                continue
            range_value = item.get("桩号范围_m")
            range_text = "—"
            if isinstance(range_value, (list, tuple)) and len(range_value) == 2:
                range_text = f"{_text(range_value[0])}—{_text(range_value[1])}"
            criteria_rows.append((
                name,
                _text(item.get("基准_mgL")),
                _text(item.get("断面数")),
                range_text,
                _text(item.get("说明")),
            ))
        report.table(
            ["口径", "基准 (mg/L)", "超过基准的节点数", "桩号范围 (m)", "说明"],
            criteria_rows,
        )
        report.spacer()

        reaction = _dict(pollution.get("反应模型"))
        diagnostics = _dict(pollution.get("反应核算"))
        if reaction or diagnostics:
            report.heading("（六）反应核算", 2)
            if reaction:
                reaction_rows: list[tuple[str, str]] = [
                    ("反应模型版本", _text(reaction.get("version"))),
                    ("参数状态", _text(reaction.get("parameter_status"))),
                    ("简化说明", _text(reaction.get("simplifications"))),
                ]
                report.kv_table(reaction_rows)
                report.spacer()
            if diagnostics:
                diagnostic_rows: list[tuple[str, str]] = [
                    ("硝化氮量", f"{_text(diagnostics.get('nitrified_n_kg'))} kg N"),
                    ("生成硝酸盐氮", f"{_text(diagnostics.get('nitrate_n_produced_kg'))} kg N"),
                    ("硝化耗氧量", f"{_text(diagnostics.get('nitrification_oxygen_demand_kg'))} kg O₂"),
                    ("末时刻最低 DO", f"{_text(diagnostics.get('final_minimum_do_mgL'))} mg/L"),
                    ("末时刻最高 DO", f"{_text(diagnostics.get('final_maximum_do_mgL'))} mg/L"),
                ]
                report.kv_table(diagnostic_rows)
                report.body("反应参数为通用情景参数，未经当前河道现场率定。")
                report.spacer()

        balance = _dict(pollution.get("质量核算"))
        if balance:
            report.heading("（七）质量核算", 2)
            balance_rows: list[tuple[str, ...]] = []
            names = {"cbod": "CBOD", "ammonia": "氨氮", "do": "溶解氧", "nitrate": "硝酸盐氮"}
            for key, item in balance.items():
                item = _dict(item)
                if not item:
                    continue
                balance_rows.append((
                    names.get(key, key),
                    _text(item.get("initial_kg")),
                    _text(item.get("injected_kg")),
                    _text(item.get("inflow_kg")),
                    _text(item.get("outflow_kg")),
                    _text(item.get("reaction_change_kg")),
                    _text(item.get("final_kg")),
                    _text(item.get("residual_kg")),
                ))
            report.table(
                ["组分", "初始 kg", "注入 kg", "流入 kg", "流出 kg", "反应变化 kg", "最终 kg", "残差 kg"],
                balance_rows,
            )
            report.body("质量核算为模型内部守恒检查；残差不为零表示数值误差，不等于现场排放量误差。")
            report.spacer()

        numerical = _dict(pollution.get("数值诊断"))
        if numerical:
            report.heading("（八）数值诊断", 2)
            numerical_rows: list[tuple[str, str]] = [
                ("请求时间步长", f"{_text(numerical.get('requested_dt_s'))} s"),
                ("实际最小步长", f"{_text(numerical.get('actual_min_dt_s'))} s"),
                ("实际最大步长", f"{_text(numerical.get('actual_max_dt_s'))} s"),
                ("输运子步数", _text(numerical.get("transport_substeps"))),
                ("水质网格节点数", _text(numerical.get("grid_nodes"))),
                ("水动力网格节点数", _text(numerical.get("hydro_grid_nodes"))),
                ("水质网格细分", _text(numerical.get("wq_refinement"))),
                ("最小网格间距", f"{_text(numerical.get('min_spacing_m'))} m"),
                ("最大网格间距", f"{_text(numerical.get('max_spacing_m'))} m"),
                ("离散系数范围", f"{_text(numerical.get('dispersion_min_m2s'))}—"
                                 f"{_text(numerical.get('dispersion_max_m2s'))} m²/s"),
                ("最大单元 Peclet 数", _text(numerical.get("max_cell_peclet"))),
                ("网格方法", _text(numerical.get("grid_method"))),
                ("几何信息", _text(numerical.get("geometry_information"))),
                ("输运格式", _text(numerical.get("scheme"))),
                ("限制说明", _text(numerical.get("limits"))),
            ]
            report.kv_table(numerical_rows)
            report.spacer()

        if pollution.get("提示"):
            report.body(_text(pollution.get("提示")))
    else:
        report.body("本次尚未运行污染事件模拟。水动力结果可单独用于流速与水位情景分析，但不含浓度预测。")
    report.spacer()

    # 四、治理建议
    _governance_block(
        report,
        snapshot,
        _dict(snapshot.get("black_spots")),
        _dict(snapshot.get("prediction")),
        pollution,
        snapshot.get("investigations"),
        identity,
    )
    report.spacer()

    # 五、参数来源与不确定性
    report.heading("五、参数来源与不确定性", 1)
    source_text = init.get("参数来源")
    confidence = _dict(init.get("参数置信度"))
    if source_text:
        report.body(_text(source_text))
    if confidence:
        labels = {
            "river_name": "河道名称",
            "location": "位置",
            "length_m": "河段长度",
            "width_avg_m": "平均宽度",
            "depth_avg_m": "平均水深",
            "mannings_n": "曼宁糙率",
            "longitudinal_slope": "纵向坡降",
            "avg_discharge_m3s": "平均流量",
            "tidal_range_m": "潮差",
            "bed_elevation_avg_m": "平均河底高程",
            "high_water_mean_m": "下游水位",
            "ammonia_nh3_mgL": "初始氨氮",
            "dissolved_oxygen_mgL": "初始 DO",
        }
        report.table(
            ["参数", "估计参考置信度"],
            [(labels.get(key, key), _pct(value)) for key, value in confidence.items()],
            widths=None,
        )
        report.body("置信度是参数估计的参考信息，不是统计概率或现场率定结果；缺失值请手工核对。")
    else:
        report.body(
            "本次未保存自动参数检测结果；模型使用手工情景参数或通用模板，"
            "未经当前河道现场率定。"
        )
    report.bullets([
        "河段断面为规则化几何，不是实测断面；河宽、水深和坡降的误差会直接进入水动力与浓度结果。",
        "流量、下游水位和糙率需要现场或可靠资料核实；GPS 累计航程建议未经参考线配准。",
        "反应速率、底泥耗氧和复氧参数为通用情景参数，未按当前河道率定。",
        "水质网格细分只增加计算节点，不增加实测几何信息；源位置被映射到最近计算节点。",
    ])
    report.spacer()

    # 六、适用边界
    report.heading("六、适用边界与禁止用途", 1)
    report.bullets([
        "当前 Web 只开放一维恒定流情景；潮汐、支汊、二维回流和实时预报不在本次结果范围内。",
        "模拟浓度与超标统计是情景计算结果，不能替代现场采样、实验室分析和执法监测。",
        "候选来源排序、扩散范围和到达时间不能直接用于认定排污单位、污染责任或处罚金额。",
        "仿真数据只用于受控算法校验，不能用于认定当地污染、真实单位责任或现场准确率。",
        "对外引用本报告时，应同时保留数据身份、参数来源和本节的适用边界。",
    ])
    report.spacer()

    # 附录
    report.page_break()
    report.heading("附录 A  结果字段明细", 1)
    report.body(
        "本附录只列出当前会话已经保存的字段；未运行的结果不会凭空出现。"
        "运行产物路径和文件生成说明不进入报告。"
    )
    appendix: list[tuple[str, str]] = []
    for label, data in (("初始化", init), ("水动力", hydro), ("污染事件", pollution)):
        if data:
            _flatten(label, data, appendix)
    if appendix:
        report.table(["字段", "值"], appendix[:240], widths=None)
        if len(appendix) > 240:
            report.body(f"字段较多，报告仅列出前 240 项；其余 {len(appendix) - 240} 项未写入。")
    else:
        report.body("没有可列出的结果字段。")
    report.spacer()

    report.heading("附录 B  生成信息与排版来源", 1)
    info_rows: list[tuple[str, str]] = [
        ("生成系统", "水质监测溯源助手（传智杯备赛版本）"),
        ("生成时间", now.strftime("%Y-%m-%d %H:%M")),
        ("分析修订", _text(snapshot.get("analysis_revision"))),
        ("结果修订", _text(snapshot.get("results_revision"))),
        ("计算引擎", _text(_first(hydro.get("引擎"), init.get("计算引擎")))),
        ("报告范围", "异常筛查、溯源候选、扩散预测、治理参考；未运行步骤明确标注"),
        ("溯源与治理", "多源候选排序不是概率；治理案例为本地资料参考，未独立核验"),
        ("排版来源", _FORMAT_AGENT_NOTICE),
    ]
    report.kv_table(info_rows)
    report.body(
        "本报告正文和数据由本项目根据当前会话生成。"
        "若本机存在 format-agent-skill，导出流程会调用其确定性排版引擎；"
        "未安装或调用失败时使用等价的内置中文报告版式。"
    )
    return report.save()


def build_river_document(snapshot: dict, *, now: datetime | None = None) -> tuple[bytes, str]:
    """返回 (docx 字节, 建议文件名)；缺少可导出结果时抛出 RiverDocumentError。"""
    try:
        import docx  # noqa: F401
    except ImportError as exc:
        raise RiverDocumentUnavailable(
            "文档导出组件未安装；请安装 python-docx 后重试。"
        ) from exc
    if not isinstance(snapshot, dict):
        raise RiverDocumentError("文档导出参数无效。")
    river_ui = snapshot.get("river_ui")
    if not isinstance(river_ui, dict) or not isinstance(river_ui.get("init"), dict):
        raise RiverDocumentError(
            "当前会话尚无可导出的河道模型结果；请先在「河道模型」页完成初始化并运行模拟。"
        )
    now = now or datetime.now()
    base = _build_base_docx(snapshot, now)
    formatted = _apply_format_agent_skill(base)
    if formatted is not None:
        return formatted, _filename(_river_name(_dict(river_ui.get("init")), _dict(river_ui.get("form"))), now)
    try:
        base = _add_page_number_footer(base)
    except Exception:
        logger.exception("为内置版式添加页码失败，保留无页码版本")
    return base, _filename(_river_name(_dict(river_ui.get("init")), _dict(river_ui.get("form"))), now)
