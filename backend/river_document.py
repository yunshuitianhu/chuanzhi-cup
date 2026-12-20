"""把当前会话的河道模型分析结果导出为可编辑的 DOCX 报告（原生 Word 版式，无第三方排版 Skill）。

设计边界
--------
- 只读取会话快照，不运行模型、不推进 revision、不写项目。
- 只导出会话中已经存在的结果；未运行的步骤明确写“本次未运行”。
- 不输出本机绝对路径；`输出文件`/`文件生成说明` 等运行产物字段被排除。
- 版式由本模块按 A4 深青层级直接生成（标题 22pt 深青、一级 15pt 青、二级 13pt、
  正文 12pt、表头深青浅底重复、表格列宽与不拆行、避免孤标题）；不调用任何外部 Skill。
"""

from __future__ import annotations

import io
import json
import logging
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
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
    report.heading("溯源候选与证据边界", 2)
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


class _ReportBuilder:
    """原生 Word 版式（A4 深青层级；无第三方排版 Skill、无外部依赖的样式引擎）。"""

    TEAL_DARK = "0E4F5A"
    TEAL = "11626D"
    TEAL_MID = "2C7A85"
    INK = "1F2E36"
    MUTED = "5A6B73"
    WARN = "B45309"
    ERROR = "B42318"

    def __init__(self, now: datetime):
        from docx import Document
        from docx.enum.style import WD_STYLE_TYPE
        from docx.shared import Mm

        self.now = now
        self.doc = Document()
        section = self.doc.sections[0]
        section.page_width = Mm(210)
        section.page_height = Mm(297)
        section.top_margin = Mm(20)
        section.bottom_margin = Mm(18)
        section.left_margin = Mm(20)
        section.right_margin = Mm(20)
        section.footer_distance = Mm(8)
        section.header_distance = Mm(10)
        self.content_width_cm = 17.0

        self._style_type = WD_STYLE_TYPE
        self._add_style("WQ Report Title", "微软雅黑", 22, bold=True, alignment="left", line_pt=30, color=self.TEAL_DARK, space_after=4)
        self._add_style("WQ Subtitle", "微软雅黑", 11, alignment="left", line_pt=17, color=self.MUTED, space_after=10)
        self._add_style("WQ Heading 1", "微软雅黑", 15, bold=True, alignment="left", line_pt=22, space_before=14, space_after=4, color=self.TEAL, keep_with_next=True)
        self._add_style("WQ Heading 2", "微软雅黑", 13, bold=True, alignment="left", line_pt=19, space_before=10, space_after=3, color=self.TEAL_DARK, keep_with_next=True)
        self._add_style("WQ Heading 3", "微软雅黑", 12, bold=True, alignment="left", line_pt=17, space_before=7, space_after=2, color=self.TEAL_MID, keep_with_next=True)
        self._add_style("WQ Body", "微软雅黑", 12, alignment="justify", line_pt=19, space_after=3, color=self.INK)
        self._add_style("WQ Body No Indent", "微软雅黑", 12, alignment="left", line_pt=19, space_after=3, color=self.INK)
        self._add_style("WQ Bullet", "微软雅黑", 12, alignment="left", left_indent_chars=1, line_pt=19, space_after=2, color=self.INK)
        self._add_style("WQ Meta", "微软雅黑", 10, alignment="left", line_pt=15, color=self.MUTED)
        self._add_style("WQ Note Title", "微软雅黑", 11, bold=True, alignment="left", line_pt=16, color=self.WARN)
        self._add_style("WQ Note", "微软雅黑", 10.5, alignment="left", line_pt=15, color="5C4217")
        self._add_style("WQ Caption", "微软雅黑", 9.5, alignment="left", line_pt=13, color=self.MUTED)
        self._add_style("WQ Table", "微软雅黑", 10, alignment="left", line_pt=15, color=self.INK)
        self._add_style("WQ Table Header", "微软雅黑", 10, bold=True, alignment="left", line_pt=15, color="FFFFFF")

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
        self._add_header_footer(section)

    def _add_header_footer(self, section) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Pt, RGBColor

        header = section.header.paragraphs[0]
        header.text = ""
        run = header.add_run("水质监测溯源助手  ·  河道分析报告  ·  情景模拟与筛查整理")
        run.font.size = Pt(8.5)
        run.font.color.rgb = RGBColor.from_string(self.MUTED)
        footer = section.footer.paragraphs[0]
        footer.text = ""
        footer.add_run("依据当前会话已保存结果自动整理  ·  第 ")
        fld = OxmlElement("w:fldSimple")
        fld.set(qn("w:instr"), "PAGE")
        footer._p.append(fld)
        footer.add_run(" 页  ·  非现场监测报告")

    def _add_style(
        self,
        name: str,
        eastasia: str,
        size: float,
        *,
        bold: bool = False,
        alignment: str = "left",
        left_indent_chars: int = 0,
        line_pt: float = 19,
        space_before: float = 0,
        space_after: float = 0,
        color: str | None = None,
        keep_with_next: bool = False,
    ) -> None:
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Pt, RGBColor

        style = self.doc.styles.add_style(name, self._style_type.PARAGRAPH)
        style.base_style = self.doc.styles["Normal"]
        style.quick_style = True
        style.font.name = "微软雅黑"
        style.font.size = Pt(size)
        style.font.bold = bold
        if color:
            style.font.color.rgb = RGBColor.from_string(color)
        fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
        fonts.set(qn("w:eastAsia"), "微软雅黑")
        fonts.set(qn("w:ascii"), "微软雅黑")
        fonts.set(qn("w:hAnsi"), "微软雅黑")
        fonts.set(qn("w:cs"), "微软雅黑")
        paragraph = style.paragraph_format
        paragraph.alignment = {
            "left": WD_ALIGN_PARAGRAPH.LEFT,
            "center": WD_ALIGN_PARAGRAPH.CENTER,
            "right": WD_ALIGN_PARAGRAPH.RIGHT,
            "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
        }[alignment]
        paragraph.left_indent = Pt(size * left_indent_chars) if left_indent_chars else None
        paragraph.line_spacing = Pt(line_pt)
        paragraph.space_before = Pt(space_before)
        paragraph.space_after = Pt(space_after)
        paragraph.keep_with_next = keep_with_next
        paragraph.widow_control = True
        # 关闭中文自动两端拉伸导致的稀疏行
        pPr = style.element.get_or_add_pPr()
        adjust = OxmlElement("w:adjustRightInd")
        adjust.set(qn("w:val"), "0")
        pPr.append(adjust)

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
        paragraph = self.paragraph(f"WQ Heading {min(max(level, 1), 3)}", text)
        return paragraph

    def body(self, text: str) -> None:
        self.paragraph("WQ Body", text)

    def no_indent(self, text: str) -> None:
        self.paragraph("WQ Body No Indent", text)

    def caption(self, text: str) -> None:
        self.paragraph("WQ Caption", text)

    def bullets(self, items: list[str]) -> None:
        for item in items:
            self.paragraph("WQ Bullet", f"• {item}")

    def spacer(self) -> None:
        self.paragraph("WQ Meta", "")

    def page_break(self) -> None:
        self.doc.add_page_break()

    def page_from(self): 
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

    def _no_wrap(self, cell) -> None:
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        properties = cell._tc.get_or_add_tcPr()
        if properties.find(qn("w:noWrap")) is None:
            properties.append(OxmlElement("w:noWrap"))

    def _cell_margins(self, cell, *, top: int = 50, bottom: int = 50, left: int = 90, right: int = 90) -> None:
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

    def _table_borders(self, table, *, color: str = "C9D6DA", left_color: str | None = None, left_size: int = 18) -> None:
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

    def _auto_widths(self, headers: list[str], rows: list[list[Any]]) -> list[float]:
        cols = len(headers)
        weights = []
        for i in range(cols):
            values = [str(headers[i])] + [str(row[i] if i < len(row) else "") for row in rows]
            longest = max(len(v) for v in values)
            weights.append(min(max(longest, 2), 24))
        total = sum(weights) or 1
        widths = [round(self.content_width_cm * w / total, 2) for w in weights]
        widths[-1] = round(self.content_width_cm - sum(widths[:-1]), 2)
        return widths

    def table(
        self,
        headers: list[str],
        rows: list[list[Any]] | list[tuple[Any, ...]],
        *,
        widths: list[Any] | None = None,
        header_fill: str | None = None,
    ):
        from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Cm

        if not headers:
            return None
        table = self.doc.add_table(rows=1, cols=len(headers))
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = False
        # 用于避免表格跨页断行：设置 tblLayout fixed
        settings = OxmlElement("w:tblLayout")
        settings.set(qn("w:type"), "fixed")
        table._tbl.tblPr.append(settings)
        if not widths:
            auto = self._auto_widths(list(headers), [list(r) for r in rows])
            # 四字短枚举列（如“轻度黑臭/重度黑臭”）保证足够列宽，避免被拆行
            for i, h in enumerate(headers):
                if h in ("等级", "黑臭等级", "类型", "类别"):
                    auto[i] = max(auto[i], 2.6)
            scale = self.content_width_cm / sum(auto)
            auto = [round(w * scale, 2) for w in auto]
            auto[-1] = round(self.content_width_cm - sum(auto[:-1]), 2)
            widths = [Cm(w) for w in auto]
        keep_columns = {i for i, h in enumerate(headers) if h in ("等级", "黑臭等级", "类型", "类别")}
        for index, header_ in enumerate(headers):
            cell = table.rows[0].cells[index]
            if index in keep_columns:
                self._no_wrap(cell)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            self._cell_text(cell, _text(header_), "WQ Table Header")
            self._shade(cell, header_fill or self.TEAL_DARK)
            if index < len(widths):
                cell.width = widths[index]
        header_properties = table.rows[0]._tr.get_or_add_trPr()
        repeat = OxmlElement("w:tblHeader")
        repeat.set(qn("w:val"), "true")
        header_properties.append(repeat)
        header_properties.append(OxmlElement("w:cantSplit"))
        # 固定布局下必须同步 tblGrid 列宽，否则 Word 会按等宽/内容重排造成标题列被拆
        grid = table._tbl.tblGrid
        for index, grid_col in enumerate(list(grid)):
            if index < len(widths):
                grid_col.set(qn("w:w"), str(int(widths[index].twips)))
        for row_index, row in enumerate(rows):
            cells = table.add_row().cells
            row_properties = table.rows[-1]._tr.get_or_add_trPr()
            row_properties.append(OxmlElement("w:cantSplit"))
            for index, value in enumerate(row):
                if index >= len(cells):
                    break
                cell = cells[index]
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
                self._cell_text(cell, _text(value), "WQ Table")
                if index < len(widths):
                    cell.width = widths[index]
                if index in keep_columns:
                    self._no_wrap(cell)
                if row_index % 2 == 1:
                    self._shade(cell, "F4F8F9")
        self._table_borders(table)
        for row in table.rows:
            for cell in row.cells:
                self._cell_margins(cell)
        return table

    def kv_table(self, rows: list[tuple[Any, Any]]) -> None:
        from docx.shared import Cm

        self.table(["项目", "内容"], rows, widths=[Cm(4.8), Cm(12.2)])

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

    def bar_compare(self, title: str, rows: list[tuple[str, float, str]]) -> None:
        """原生轻重预警可视对比条：实心块数量与数值成比例，剩余用空白（不使用等长底线），
        不嵌入图片、不硬编码比例。仅列要对比的分项，不再追加合计条。"""
        if not rows:
            return
        total_blocks = 20
        max_value = max((value for _, value, _ in rows if isinstance(value, (int, float))), default=0) or 1
        grid_rows = []
        for label, value, unit in rows:
            if isinstance(value, (int, float)) and value >= 0:
                count = max(1, int(round(total_blocks * value / max_value))) if value > 0 else 0
                bar = "█" * count + "　" * (total_blocks - count)
                grid_rows.append((label, f"{_text(value)} {unit}", bar))
            else:
                grid_rows.append((label, "—", "—"))
        self.table(["类别", "数量", "预警数量对比"], grid_rows)
        self.caption(f"{title}：最长条代表点数最多的等级，准确点数见数量列。")

    def theme_block(self, title: str, text: str, *, fill: str = "E8F3F4", accent: str = "11626D") -> None:
        from docx.enum.table import WD_TABLE_ALIGNMENT

        table = self.doc.add_table(rows=1, cols=1)
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        cell = table.cell(0, 0)
        self._shade(cell, fill)
        self._cell_margins(cell, top=90, bottom=90, left=140, right=140)
        first = cell.paragraphs[0]
        first.style = self.doc.styles["WQ Heading 3"]
        first.clear()
        first.add_run(title)
        paragraph = cell.add_paragraph(style="WQ Body")
        paragraph.add_run(text)
        self._table_borders(table, color="C5DDE2", left_color=accent, left_size=24)

    def figure(self, png: bytes, caption: str, *, width_cm: float = 16.4, max_height_cm: float = 14.5) -> None:
        """内嵌离线图片 + 图注：按原始宽高比缩放，最大宽度 width_cm、最大高度 max_height_cm（不拉伸）；
        图片段单倍行距且与图注 keep_with_next，图注 keep_together，避免图与解释分离。"""
        from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
        from docx.shared import Cm, Pt

        width_px, height_px = _PngSize(png)
        if width_px and height_px:
            width_pt = width_cm * 72.0 / 2.54
            height_pt = max_height_cm * 72.0 / 2.54
            if width_pt * height_px / width_px > height_pt:
                picture_height = Cm(max_height_cm)
            else:
                picture_height = None
        else:
            picture_height = None
        paragraph = self.doc.add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        pf = paragraph.paragraph_format
        pf.keep_with_next = True
        pf.space_before = Pt(6)
        pf.space_after = Pt(2)
        pf.line_spacing = 1.0
        pf.line_spacing_rule = WD_LINE_SPACING.SINGLE
        run = paragraph.add_run()
        if picture_height is not None:
            run.add_picture(io.BytesIO(png), height=picture_height)
        else:
            run.add_picture(io.BytesIO(png), width=Cm(width_cm))
        cap = self.paragraph("WQ Caption", caption)
        cap.paragraph_format.space_after = Pt(8)
        cap.paragraph_format.keep_together = True

    def save(self) -> bytes:
        output = io.BytesIO()
        self.doc.save(output)
        return output.getvalue()


def _num_text(value: Any, unit: str = "") -> str:
    number = _number(value)
    if number is None:
        return "—"
    if unit:
        return f"{_text(value)} {unit}"
    return _text(value)


def _u(value: Any, unit: str) -> str:
    """带单位的数值文本；缺值写“未提供”，不渲染“— h”这类空单位伪值。"""
    if value is None or value == "":
        return "未提供"
    return f"{_text(value)} {unit}"


def _summary_sentence(snapshot: dict, black: dict, pollution: dict, rows_count: int, data_filename: str) -> str:
    """首页一句自然语言概括：监测记录、预警、质控、热点与建议（只用本会话已有数字，缺项如实写未运行）。"""
    parts: list[str] = []
    if rows_count:
        parts.append(f"本期走航记录 {rows_count} 条")
    else:
        parts.append("本期未载入走航记录")
    if black:
        total = _number(black.get("黑点总数"))
        distribution = _dict(black.get("黑臭等级分布"))
        if total is not None:
            if distribution:
                parts.append(f"规则筛查预警 {_text(total)} 点（" + "，".join(f"{k} {_text(v)}" for k, v in distribution.items()) + "）")
            else:
                parts.append(f"规则筛查预警 {_text(total)} 点")
        quality = _dict(black.get("数据质量"))
        qc = _number(quality.get("需质控复核预警点数"))
        if qc:
            parts.append(f"其中 {_text(qc)} 点需质控复核")
        hot = _number(black.get("聚类热点数"))
        if hot is not None:
            parts.append(f"形成 {_text(hot)} 个热点聚类（热点不等于污染源）")
    else:
        parts.append("本次尚未保存筛查结果")
    if pollution:
        peak = pollution.get("峰值浓度_mgL")
        if peak is not None and peak != "":
            parts.append(f"给定排放情景下模拟峰值为 {_u(peak, 'mg/L')}")
        else:
            parts.append("给定排放情景下模拟峰值未提供")
    else:
        parts.append("本次未运行污染事件模拟")
    if black:
        parts.append("建议先复核需质控的读数与热点段，再按复测优先事项安排采样与核实")
    else:
        parts.append("建议先补充筛查或运行情景模拟后再安排现场核实")
    return "。".join(parts) + "。"


def _PngSize(png: bytes) -> tuple[int, int]:
    """读取 PNG 宽高（像素）；非 PNG 或读取失败返回 (0, 0)。"""
    try:
        if len(png) >= 24 and png[:8] == b"\x89PNG\r\n\x1a\n" and png[12:16] == b"IHDR":
            return int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
    except Exception:
        pass
    return 0, 0


def _build_base_docx(snapshot: dict, now: datetime) -> bytes:
    """原生 Word 报告：先筛查、再情景、后行动；详细参数后置，保留审计依据。"""
    river_ui = _dict(snapshot.get("river_ui"))
    init = _dict(river_ui.get("init"))
    form = _dict(river_ui.get("form"))
    hydro = _dict(river_ui.get("hydro"))
    pollution = _dict(river_ui.get("pollution"))
    black = _dict(snapshot.get("black_spots"))
    prediction = _dict(snapshot.get("prediction"))
    identity = _dict(snapshot.get("data_identity"))
    investigations = snapshot.get("investigations")
    river_name = _text(_river_name(init, form))
    rows_count = _row_count(snapshot)
    data_filename = _safe_data_filename(snapshot.get("data_filename"))
    sample = _dict(snapshot.get("sample_meta"))
    synthetic = identity.get("kind") == "synthetic" or bool(sample)
    has_screening = bool(black)
    has_pollution = bool(pollution)
    has_hydro = bool(hydro)

    # 锁外绘图：有界快照数据已由 routers/river.py 锁内复制到 snapshot["figures"]；缺失/过期不造图不重算
    figure_data = snapshot.get("figures") if isinstance(snapshot.get("figures"), dict) else None
    rendered_figures: dict = {"figures": [], "skipped": [], "cjk": False}
    if figure_data is not None:
        try:
            from .river_document_figures import render_figures
            rendered_figures = render_figures(figure_data)
        except Exception as exc:  # 绘图失败不阻断文档导出
            rendered_figures = {"figures": [], "skipped": [f"绘图不可用：{type(exc).__name__}"], "cjk": False}
    figure_by_key = {item["key"]: item for item in rendered_figures.get("figures", [])}

    report = _ReportBuilder(now)
    # 首屏：河名标题
    report.title(f"{river_name} 河道分析报告")
    report.subtitle(f"走航筛查与情景模拟    ·    生成于 {now:%Y-%m-%d %H:%M}")
    period = snapshot.get("time_range")
    if isinstance(period, (list, tuple)) and len(period) == 2:
        report.caption(f"监测时段    {_text(period[0])} 至 {_text(period[1])}")
    # 首页一句话概括：记录/预警/质控/热点和建议（全部来自当前快照，不硬编码）
    summary_sentence = _summary_sentence(snapshot, black, pollution, rows_count, data_filename)
    if summary_sentence:
        report.paragraph("WQ Body", summary_sentence)

    # 数据身份与核对提示（项目名仿真 / 未核验文件并存）
    project_name = _text(_first(snapshot.get("project_name"), "临时会话（未保存项目）"))
    check_lines = []
    if synthetic or "仿真" in project_name:
        check_lines.append(
            f"数据身份：{_text(_first(identity.get('label'), '来源未核验的数据'))}；"
            f"项目名为“{project_name}”，文件“{data_filename or '未载入'}”。"
            "请核对文件来源和模型参数。"
            "仿真结果仅用于算法校验。"
        )
    if _first(identity.get("kind"), "") == "unknown" or identity.get("independently_verified") is False:
        check_lines.append(
            "来源未独立核验。请核实仪器校准记录、断面几何和流量。"
            ""
        )
    if check_lines:
        report.note_box("先核对数据来源与身份", check_lines)



    # 一、预警、质控与热点（先筛查）
    report.heading("一、预警、质控与热点", 1)
    if has_screening:
        total_warn = _number(black.get("黑点总数"))
        distribution = _dict(black.get("黑臭等级分布"))
        bar_rows: list[tuple[str, float, str]] = []
        for key in ("轻度黑臭", "重度黑臭"):
            if key in distribution:
                value = _number(distribution.get(key))
                if value is not None:
                    bar_rows.append((key, value, "点"))
        if bar_rows:
            report.bar_compare("轻重预警对比", bar_rows)
        else:
            report.body("本次未提供黑臭等级分布，无法绘制轻重对比；仅列示预警总数。")
        quality = _dict(black.get("数据质量"))
        qc_flagged = _number(quality.get("需质控复核预警点数"))
        if qc_flagged is not None or quality:
            qc_table: list[tuple[str, str]] = []
            if quality.get("记录数") is not None:
                qc_table.append(("数据质量检查版本", _text(quality.get("版本"))))
                qc_table.append(("检查记录数", _text(quality.get("记录数"))))
                qc_table.append(("需复核记录数（质控标记口径）", _text(quality.get("需复核记录数"))))
                qc_table.append(("输入无效记录数", _text(quality.get("输入无效记录数"))))
                qc_table.append(("关键指标缺测记录数", _text(quality.get("关键指标缺测记录数"))))
            if qc_flagged is not None:
                qc_table.append(("需质控复核预警点数", _text(qc_flagged)))
            if quality.get("其余阈值预警点数") is not None:
                qc_table.append(("其余阈值预警点数", _text(quality.get("其余阈值预警点数"))))
            if qc_table:
                report.kv_table(qc_table)
            report.body("质控复核标记不撤销预警、不确认仪器故障，原始观测与预警均保留；复核后请记录处置意见。")
        if quality:
            zero_bits = []
            if str(quality.get("输入无效记录数")) in ("0", "0.0"):
                zero_bits.append("输入无效记录 0 条")
            if str(quality.get("关键指标缺测记录数")) in ("0", "0.0"):
                zero_bits.append("关键指标缺测 0 条")
            missing_metrics = black.get("缺失指标")
            if zero_bits:
                report.body("零缺失说明：" + "、".join(zero_bits) + "（原始观测完整，并不代表仪器校准已核验）。")
            if isinstance(missing_metrics, list) and missing_metrics:
                report.body("仍缺失的指标：" + "、".join(_text(v) for v in missing_metrics) + "（系统未接入，与零缺失记录不是一回事）。")
        metric_rows = [
            ("有效判定点数", _text(black.get("有效判定点数"))),
            ("未判定点数", _text(black.get("未判定点数"))),
            ("非黑臭指数异常点数", _text(black.get("非黑臭指数异常点数"))),
            ("增强评分最高", _text(black.get("增强评分最高"))),
            ("内梅罗指数最高", _text(black.get("内梅罗指数最高"))),
            ("氨氮峰值", _u(black.get("氨氮峰值(mg/L)"), "mg/L")),
            ("溶解氧最低", _u(black.get("溶解氧最低(mg/L)"), "mg/L")),
        ]
        report.kv_table([(k, v) for k, v in metric_rows if v != "—"])
        if "walk" in figure_by_key:
            item = figure_by_key["walk"]
            report.body("下图按时间顺序展示走航氨氮、溶解氧原始观测（缺测断开不插值，零值保留），橙色/红色为规则预警点；为展示抽样，不替代上方筛查统计。")
            report.figure(item["png"], item["caption"])
        clusters = [c for c in _parse_list(black.get("聚类详情")) if isinstance(c, dict)]
        if clusters:
            report.heading("热点（按点位数从多到少）", 2)
            ordered = sorted(clusters, key=lambda c: -(_number(c.get("count")) or 0))
            report.table(
                ["热点", "点位数", "等级", "空间跨度 m", "观测跨度 min", "主要触发指标", "需质控复核"],
                [(
                    _text(c.get("cluster_id")),
                    _text(c.get("count")),
                    _text(c.get("黑臭等级")),
                    _text(c.get("空间跨度_m")),
                    _text(c.get("首末观测跨度_min")),
                    _text(c.get("主要触发指标")),
                    _text(c.get("需质控复核点数")),
                ) for c in ordered[:10]],
            )
            report.body("热点是规则筛查的空间聚类，不是污染源数量；孤立超标点仍保留点级预警。")
        if "track" in figure_by_key:
            item = figure_by_key["track"]
            report.body("下图为走航轨迹与预警/热点分布示意：按时间先后绘制并带行进方向箭头，局部等比例米制投影；不显示经纬度数值，不标企业或排口。")
            report.figure(item["png"], item["caption"])
        missing = black.get("缺失指标")
        if isinstance(missing, list) and missing:
            report.body("缺失指标：" + "、".join(_text(v) for v in missing) + "；缺失会影响完整黑臭分级，不能把未判定点当作达标。")
        if black.get("筛查口径"):
            report.body("筛查口径：" + _text(black.get("筛查口径")))
        standards = _dict(black.get("判定标准"))
        if standards:
            report.body("判定标准：" + "；".join(f"{k}：{_text(v)}" for k, v in standards.items()) + "。")
    else:
        report.body("本次会话尚未保存黑臭筛查结果；可在工具页运行「黑臭筛查」后再导出。筛查方法：以氨氮和溶解氧的点级阈值做黑臭判定，参考《城市黑臭水体整治工作指南》(2015)；时空增强评分只用于排序，热点数量不是污染源数量。")

    # 二、模拟峰值与比较基准（再情景）
    report.heading("二、情景模拟：峰值与比较基准", 1)
    if has_hydro or has_pollution:
        if has_pollution:
            standard = _dict(pollution.get("相对标准限值"))
            baseline = _dict(pollution.get("相对监测基线"))
            arrival = _dict(pollution.get("下游到达判定"))
            arrival_h = _number(pollution.get("下游到达时间_h"))
            if arrival_h is not None:
                arrival_text = f"{_u(arrival_h, 'h')}（{_text(arrival.get('判定口径')) or '下游末断面浓度首次超过该断面初始浓度 1.3 倍'}）"
            else:
                arrival_text = _text(_first(arrival.get("说明"), "本模拟时段内未达到浓度阈值"))
                if arrival.get("判定口径"):
                    arrival_text += f"（判定口径：{_text(arrival.get('判定口径'))}）"
            scenario_summary = [
                ("污染物", {"ammonia": "氨氮", "cbod": "CBOD"}.get(str(pollution.get("污染物")), _text(pollution.get("污染物")))),
                ("排放位置", _u(pollution.get("排放位置_m"), "m")),
                ("排放量 / 排放开始 / 时长", f"{_u(pollution.get('排放量_kg'), 'kg')} / {_u(pollution.get('排放开始_h'), 'h')} 起 / {_u(pollution.get('排放时长_min'), 'min')}"),
                ("模拟时长", _u(_first(pollution.get("模拟时长_h"), form.get("duration_h")), "h")),
                ("峰值浓度", f"{_u(pollution.get('峰值浓度_mgL'), 'mg/L')}（出现在 {_u(pollution.get('峰值时刻_h'), 'h')}）"),
                ("下游到达", arrival_text),
            ]
            report.kv_table(scenario_summary)
            criteria_rows = []
            for label, item in (("相对标准限值", standard), ("相对监测基线", baseline)):
                if not item:
                    continue
                base_value = _number(item.get("基准_mgL"))
                if label == "相对监测基线" and base_value is not None:
                    threshold = round(base_value * 1.5, 2)
                    # 基准_mgL 是监测基线值本身（不是判线）；按说明口径“超过基线 1.5 倍”显示实际判线。
                    basis = f"基线 {base_value:g} mg/L（判线 = 基线 × 1.5 = {threshold:g} mg/L）"
                    note = _text(item.get("说明")) + f"；本次超过基线 1.5 倍的判线为 {threshold:g} mg/L"
                else:
                    basis = f"{_text(item.get('基准_mgL'))} mg/L"
                    note = _text(item.get("说明"))
                range_value = item.get("桩号范围_m")
                range_text = "—"
                if isinstance(range_value, (list, tuple)) and len(range_value) == 2:
                    range_text = f"{_text(range_value[0])}—{_text(range_value[1])} m"
                criteria_rows.append((label, basis, _text(item.get("断面数")), range_text, note))
            if criteria_rows:
                report.heading("比较基准（两个口径不能混用）", 2)
                report.table(["口径", "基准/判线", "超过基准的节点数", "桩号范围", "说明"], criteria_rows)
                report.body("两个口径的基准不同：一个回答“是否超过所选标准限值”，另一个回答“本次排放相对监测基线改变了多少”。节点数随水质网格细分变化，且不能与走航预警数直接比较。")
            snap_info = _dict(pollution.get("源位置离散"))
            if snap_info.get("说明"):
                report.body(_text(snap_info.get("说明")))
        report.heading("水动力与计算条件（简述）", 2)
        tidal = _is_tidal(form, hydro)
        simple_cond = [
            ("工况", "非恒定（潮汐）" if tidal else _text(_first(hydro.get("工况"), "恒定流"))),
            ("上游流量", _u(_first(form.get("upstream_flow_m3s"), init.get("平均流量_m3s")), "m³/s")),
            ("下游水位", _u(form.get("high_water_mean_m"), "m")),
            ("模拟时长", _u(_first(hydro.get("模拟时长_h"), form.get("duration_h")), "h")),
            ("河道长度 / 断面数", f"{_text(init.get('河段长度_km'))} km / {_text(_first(init.get('断面数'), form.get('n_cross_sections')))} 个断面"),
        ]
        report.kv_table(simple_cond)
        if tidal:
            report.body("本次结果标记为非恒定/潮汐工况：该求解器存在已确认的连续性方程缺陷（质量不守恒），结果不得作为正式结论。")
        if "model" in figure_by_key:
            item = figure_by_key["model"]
            report.body("下图为当前会话已保存的同版情景模拟结果（氨氮时空浓度与峰值断面过程线），为情景计算、不是实测或实时预报；过期或缺失时不绘制、不重算。")
            report.figure(item["png"], item["caption"])
        elif figure_data is not None:
            report.caption("未绘制模型浓度图：" + ("；".join(rendered_figures.get("skipped") or []) or "缺少同版模型水质结果") + "。")
    else:
        report.body("本次尚未运行水动力或污染事件模拟；筛查结果与治理方向仍可参考，但无模型浓度预测。")

    # 三、行动：复测优先事项
    report.heading("三、复测优先事项（先做什么）", 1)
    top = prediction.get("首选企业") if isinstance(prediction.get("首选企业"), dict) else None
    peak_chainage = pollution.get("排放位置_m")
    priority_rows: list[tuple[str, str, str, str]] = []
    if has_screening:
        priority_rows.append((
            "1. 热点与异常点原位复测",
            "热点聚类中心及上下游 50—200 m；孤立异常点原位复测",
            "氨氮、DO、COD、浊度、pH；建议补充透明度和 ORP",
            "验证筛查结果，区分真实异常与仪器/扰动",
        ))
    if top or prediction:
        priority_rows.append((
            "2. 候选排口/企业下游及上游对照",
            ("首选候选下游及上游对照：" + _text(top.get("名称"))) if top else "候选排口下游及上游对照（待现场确认）",
            "氨氮、DO、COD、特征污染物、流量/流向",
            "核实排口连接、同期排放与水流输移；不以距离或排序分认定责任",
        ))
    if has_pollution:
        priority_rows.append((
            "3. 模型峰值与下游到达断面",
            (f"排放位置附近及下游到达断面：{_text(peak_chainage)} m" if peak_chainage is not None else "模型峰值桩号及下游到达断面"),
            "氨氮/CBOD、DO；记录采样时间与流量",
            "验证情景预测；模型值不能替代现场实测",
        ))
    priority_rows.append((
        ("4. " if priority_rows else "1. ") + "治理效果前后对比",
        "治理前后同点位、同方法对比，并保留上游对照",
        "上述指标 + 质控样；记录治理措施与运行时段",
        "评估治理效果；单次复测不能确认污染责任",
    ))
    report.table(["优先事项", "建议位置", "指标", "目的/判定"], priority_rows)
    report.body("当前系统未接入透明度和 ORP 的走航观测；补充这两项有助于按《城市黑臭水体整治工作指南》(2015)完整判定。复测应记录采样时间、坐标、仪器校准、质控样和现场水流信息，并与本次结果同口径比较。")
    _investigation_block(report, investigations)

    # 四、治理方向（精简：案例摘要 + 通用方向）
    report.heading("四、治理方向与案例参考", 1)
    treatment = _dict(snapshot.get("treatment"))
    cases = [item for item in _parse_list(treatment.get("检索结果")) if isinstance(item, dict)]
    if cases:
        report.body("以下为当前会话最近一次治理案例检索结果；资料为本地整理参考，原始发布内容未独立核验，相似度不是治理效果或责任概率。")
        report.table(
            ["案例", "地点", "污染程度", "治理方法", "证据ID"],
            [(
                _text(case.get("标题")),
                _text(case.get("地点")),
                _text(case.get("污染程度")),
                _text(case.get("治理方法")),
                "、".join(_text(s.get("证据ID")) for s in _parse_list(case.get("证据片段"))[:2] if isinstance(s, dict)),
            ) for case in cases[:3]],
        )
    else:
        report.body("本次会话未取得治理案例检索结果；不补造案例，以下直接给出通用治理方向。")
    report.heading("通用治理方向与本次核查重点", 2)
    report.body("下表是结合本次筛查/模型结果和通用治理框架给出的候选方向，不是知识库检索结论，不是治理效果承诺，也不认定具体责任主体。")
    report.table(["治理方向", "候选措施", "核查/适用要点", "本次依据"], _governance_rows(black, prediction, pollution))
    report.body("一般实施顺序建议：先控源截污和排口核查，再评估内源治理与曝气复氧，同步开展监测复测和效果评估；具体方案需现场调查、技术经济比选和审批。")
    if _dict(identity).get("kind") == "synthetic":
        report.body("当前数据身份为仿真，以上治理方向仅用于流程演示，不能作为真实治理方案。")

    # 五、溯源候选（精简）
    report.heading("五、溯源候选（排序不是概率）", 1)
    _trace_block(
        report, _dict(snapshot.get("trace")), prediction,
        bool(snapshot.get("trace_stale")), snapshot.get("trace_stale_reason"), identity,
    )

    # 六、参数来源与不确定性
    report.heading("六、参数来源与不确定性", 1)
    source_text = init.get("参数来源")
    confidence = _dict(init.get("参数置信度"))
    if source_text:
        report.body(_text(source_text))
    if confidence:
        labels = {
            "river_name": "河道名称", "location": "位置", "length_m": "河段长度", "width_avg_m": "平均宽度",
            "depth_avg_m": "平均水深", "mannings_n": "曼宁糙率", "longitudinal_slope": "纵向坡降",
            "avg_discharge_m3s": "平均流量", "tidal_range_m": "潮差", "bed_elevation_avg_m": "平均河底高程",
            "high_water_mean_m": "下游水位", "ammonia_nh3_mgL": "初始氨氮", "dissolved_oxygen_mgL": "初始 DO",
        }
        report.table(["参数", "估计参考置信度"], [(labels.get(key, key), _pct(value)) for key, value in confidence.items()])
        report.body("置信度是参数估计的参考信息，不是统计概率或现场率定结果；缺失值请手工核对。")
    else:
        report.body("本次未保存自动参数检测结果；模型使用手工情景参数或通用模板，未经当前河道现场率定。")
    report.bullets([
        "河段断面为规则化几何，不是实测断面；河宽、水深和坡降的误差会直接进入水动力与浓度结果。",
        "流量、下游水位和糙率需要现场或可靠资料核实；GPS 累计航程建议未经参考线配准。",
        "反应速率、底泥耗氧和复氧参数为通用情景参数，未按当前河道率定。",
        "水质网格细分只增加计算节点，不增加实测几何信息；源位置被映射到最近计算节点。",
    ])

    # 七、适用边界
    report.heading("七、适用边界与禁止用途", 1)
    report.bullets([
        "当前 Web 只开放一维恒定流情景；潮汐、支汊、二维回流和实时预报不在本次结果范围内。",
        "模拟浓度与超标统计是情景计算结果，不能替代现场采样、实验室分析和执法监测。",
        "候选来源排序、扩散范围和到达时间不能直接用于认定污染责任、排污单位或处罚金额。",
        "仿真数据只用于受控算法校验，不能用于认定当地污染、真实单位责任或现场准确率。",
        "对外引用本报告时，应同时保留数据身份、参数来源和本节的适用边界。",
    ])

    # 附录：审计依据（关键参数摘要，不堆机器字段墙）
    report.heading("附录  审计依据与生成信息", 1)
    report.body("以下保留核对本次结果所必需的参数快照与来源信息；其余运行产物路径和内部提示不进入报告。")
    audit_rows: list[tuple[str, str]] = [
        ("生成系统", "水质监测溯源助手（传智杯备赛版本）"),
        ("生成时间", now.strftime("%Y-%m-%d %H:%M")),
        ("项目", project_name),
        ("数据文件", data_filename or "未载入走航监测数据"),
        ("数据身份", _text(_first(identity.get("label"), "来源未核验的数据"))),
        ("分析修订 / 结果修订", f"{_text(snapshot.get('analysis_revision'))} / {_text(snapshot.get('results_revision'))}"),
        ("计算引擎", _text(_first(hydro.get("引擎"), init.get("计算引擎")))),
        ("初始化状态", _text(init.get("状态"))),
    ]
    if has_hydro:
        audit_rows += [
            ("水动力状态 / 输出帧数", f"{_text(hydro.get('状态'))} / {_text(hydro.get('输出帧数'))}"),
            ("最高/最低水位", _u(hydro.get("最高水位_m"), "m") + " / " + _u(hydro.get("最低水位_m"), "m")),
            ("最大/平均流速", _u(hydro.get("最大流速_ms"), "m/s") + " / " + _u(hydro.get("平均流速_ms"), "m/s")),
        ]
    if has_pollution:
        snap = _dict(pollution.get("源位置离散"))
        numerical = _dict(pollution.get("数值诊断"))
        audit_rows += [
            ("污染事件实际注入量", _u(pollution.get("实际注入量_kg"), "kg")),
            ("实际计算桩号", (_u(snap.get("实际计算桩号_m"), "m") + "（与请求位置差 " + _u(snap.get("与请求位置距离_m"), "m") + "）") if snap else "未提供"),
            ("水质网格节点数", _text(numerical.get("grid_nodes"))),
            ("水质网格细分 / 输出间隔", f"{_text(_first(numerical.get('wq_refinement'), form.get('wq_refinement')))} / {_text(pollution.get('输出间隔_s'))} s"),
        ]
        balance = _dict(pollution.get("质量核算"))
        if balance:
            names = {"cbod": "CBOD", "ammonia": "氨氮", "do": "溶解氧", "nitrate": "硝酸盐氮"}
            balance_rows = []
            for key, item in balance.items():
                item = _dict(item)
                if item:
                    balance_rows.append((
                        names.get(key, key), _text(item.get("initial_kg")), _text(item.get("injected_kg")),
                        _text(item.get("inflow_kg")), _text(item.get("outflow_kg")),
                        _text(item.get("reaction_change_kg")), _text(item.get("final_kg")),
                        _text(item.get("residual_kg")),
                    ))
            if balance_rows:
                report.table(["组分", "初始 kg", "注入 kg", "流入 kg", "流出 kg", "反应变化 kg", "最终 kg", "残差 kg"], balance_rows)
                report.caption("质量核算为模型内部守恒检查；残差不为零表示数值误差，不等于现场排放量误差。")
    if figure_data is not None or rendered_figures.get("figures"):
        figure_items = [f"{item.get('title')}（{item.get('key')}；PNG {len(item.get('png', b''))} 字节）" for item in rendered_figures.get("figures", [])]
        figure_notes = list(figure_data.get("notes") or []) if isinstance(figure_data, dict) else []
        bounded = figure_data.get("bounded") if isinstance(figure_data, dict) else None
        audit_rows.append(("内嵌图（离线生成，无外部数据/模型调用）", "；".join(figure_items) if figure_items else "未生成任何图"))
        if bounded:
            audit_rows.append(("绘图数据上限（锁内复制）", f"走航≤{bounded.get('max_walk_rows')} 行；轨迹≤{bounded.get('max_track_points')} 点；网格≤{bounded.get('max_grid_t')}×{bounded.get('max_grid_x')}；聚类≤{bounded.get('max_clusters')}"))
        if figure_notes:
            audit_rows.append(("绘图数据抽样与限制", "；".join(str(n) for n in figure_notes[:6])))
        skipped = rendered_figures.get("skipped") or []
        if skipped:
            audit_rows.append(("未绘制的图及原因（不造图）", "；".join(str(n) for n in skipped[:6])))
    report.kv_table(audit_rows)
    if sample:
        report.kv_table([("示例编号", _text(sample.get("id"))), ("示例版本", _text(sample.get("version")))])
    appendix: list[tuple[str, str]] = []
    for label, data in (("初始化", init), ("水动力", hydro), ("污染事件", pollution)):
        if data:
            _flatten(label, data, appendix)
    if appendix:
        report.caption(f"完整字段明细共 {len(appendix)} 项已保存在当前会话的接口结果中，本报告仅列出关键审计依据；未运行的结果不会凭空出现。")
    report.body("本报告正文与数据均由本项目依据当前会话快照自动整理生成，未调用外部排版或模型服务。")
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
    return base, _filename(_river_name(_dict(river_ui.get("init")), _dict(river_ui.get("form"))), now)
