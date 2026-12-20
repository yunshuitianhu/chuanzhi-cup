"""河道模型路由：参数自动检测、水动力模拟、污染事件、浓度剖面。

⚠️ 已知局限（必须随响应一起返回给前端，不得省略）
------------------------------------------------
本模型的**非恒定（潮汐）工况存在已确认的数值缺陷**：连续性方程遗漏
水面宽 `B_mid`，导致质量不守恒（实测残差达蓄水率的 103%）。
详见 `docs/代码审计与修改方案.md` 第 2.8 节。

因此：
  - **恒定流工况（tidal_amplitude_m=0）** 仅作情景分析，样例不代表实际河道已标定
  - **非恒定/潮汐工况** 的结果不可作为结论依据
作品的说明文档与演示中不应把"潮汐模拟"作为宣传点。
"""

from __future__ import annotations

import copy
import json
import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, field_validator
from typing import Literal

from water_quality_mcp.src.water_quality_mcp.config import resolve_api_key

from ..deps import get_session, get_exclusive_session, exclusive_session, locked_read_route
from ..session import Session
from ..cruise_alignment import AlignmentRequest
from ..scenario_comparison import ComparisonRequest
from .. import model_state

router = APIRouter(prefix="/river", tags=["river"])
logger = logging.getLogger(__name__)


class PlaybackReferenceRequest(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    start: int = Field(ge=0)
    end: int = Field(ge=1)
    reverse: bool = False
    confirmed: Literal[True]
    analysis_revision: int
    project_id: str | None = None


@router.get('/playback/reference')
def suggest_playback_reference(session: Session = Depends(get_session)):
    from ..playback_reference import suggest_reference
    with exclusive_session(session):
        try:
            return suggest_reference(session.df)
        except ValueError as exc:
            raise HTTPException(400,str(exc)) from exc


@router.post('/playback/reference')
def set_playback_reference(payload: PlaybackReferenceRequest, session: Session = Depends(get_exclusive_session)):
    from ..playback_reference import reference_segment
    if payload.analysis_revision != session.analysis_revision or payload.project_id != (session.project_id or None):
        raise HTTPException(409,'项目或数据已变化，请重新生成候选航段')
    try:
        selected = reference_segment(session.df,payload.start,payload.end,payload.reverse)
    except ValueError as exc:
        raise HTTPException(400,str(exc)) from exc
    session.river_ui['playback_reference'] = {**selected,'confirmed':True}
    return selected


@router.get('/alignment/audit')
@locked_read_route
def alignment_audit(timezone: str = 'Asia/Shanghai', session: Session = Depends(get_session)):
    if session.df is None or session.df.empty:
        raise HTTPException(400, '请先加载走航数据')
    from river_model.cruise_alignment import audit_track
    try:
        return audit_track(session.df, timezone)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/alignment/recommend')
@locked_read_route
def alignment_recommend(timezone: str = 'Asia/Shanghai', limit: int = Query(3, ge=1, le=5),
                          session: Session = Depends(get_session)):
    """按当前轨迹单向性检查推荐可预览的连续片段；只读，不写配置、不确认流向、不调用外部。"""
    if session.df is None or session.df.empty:
        raise HTTPException(400, '请先加载走航数据')
    from ..playback_reference import suggest_alignment_segments
    try:
        return suggest_alignment_segments(session.df, timezone, limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/alignment')
def get_alignment(limit: int = Query(100, ge=1, le=500), session: Session = Depends(get_session)):
    from ..cruise_alignment import alignment_result
    with exclusive_session(session):
        try:
            result = alignment_result(session)
            return {**result, 'revision':session.results_revision, 'rows':result['rows'][:limit]}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


@router.get('/alignment/reference')
@locked_read_route
def reference_candidate(start: int = Query(0, ge=0), end: int = Query(..., ge=1, le=19999),
                        reverse: bool = False, session: Session = Depends(get_session)):
    if session.df is None or not start < end < len(session.df):
        raise HTTPException(400, '请选择当前数据中的有效记录范围，序号从0开始')
    import numpy as np
    from river_model.cruise_alignment import audit_track
    segment = session.df.iloc[start:end+1]
    audit = audit_track(segment)
    if audit['warnings']:
        raise HTTPException(400, '所选参考段有返航、坐标缺失或时间问题，请缩小为单向完整航段，或提供独立测绘参考线')
    selected = segment.iloc[np.unique(np.linspace(0,len(segment)-1,min(len(segment),200),dtype=int))]
    points = selected[['latitude','longitude']].to_numpy(dtype=float).tolist()
    if reverse:
        points.reverse()
    return {'reference_path':points, 'reference_note':f'当前走航记录{start}至{end}选段；抽样参考线，尚未独立测绘核验',
            'notice':'此结果仅是候选参考线；船的行驶方向不等于水流方向，需核对后确认。'}


@router.post('/alignment')
def set_alignment(payload: AlignmentRequest, session: Session = Depends(get_exclusive_session)):
    from ..cruise_alignment import alignment_result
    config = payload.model_dump(mode='json')
    try:
        result = alignment_result(session, config)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    session.river_ui['alignment'] = config
    session.invalidate_report()
    session.results_revision += 1
    return {**result, 'revision':session.results_revision, 'rows':result['rows'][:100]}


@router.post('/alignment/compare')
def compare_scenarios(payload: ComparisonRequest, session: Session = Depends(get_session)):
    from ..scenario_comparison import compare
    # 一次受控计算：在处理器内持锁、完成即释放，避免响应发送后的锁尾；不自动重试。
    with exclusive_session(session):
        if payload.revision != session.results_revision:
            raise HTTPException(409, '当前项目结果已变化，请刷新配准结果后重新对照')
        try:
            from ..question_context import remember_comparison
            result = compare(session, payload)
            return {**result, 'comparison_id': remember_comparison(session, result)}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


@router.get('/playback')
def playback(constituent: Literal['ammonia', 'cbod', 'do'] = 'ammonia',
             max_frames: int = Query(121, ge=6, le=241), session: Session = Depends(get_session)):
    with exclusive_session(session):
        state = session.river_state
        if state is None or not state.has_wq():
            raise HTTPException(400, '请先初始化河段、运行水动力并模拟污染事件，再播放扩散过程。')
        if not state.has_hydro() or state.hydro_result.params.get('tidal_amplitude_m', 0) != 0:
            raise HTTPException(400, '当前播放器只支持已运行的一维恒定流情景，请重新运行恒定流模型。')
        from ..river_playback import playback_data
        try:
            return playback_data(state, session.df, constituent, session.target_water_class, max_frames,
                                 alignment_config=session.river_ui.get('alignment'),
                                 map_reference=session.river_ui.get('playback_reference'))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

MODEL_CAVEAT = (
    "当前支持一维恒定流情景；河段几何、边界和反应参数须核实并率定。"
    "GPS累计航程建议未经参考线配准，不能自动当作真实河长。"
    "潮汐、支汊和二维回流暂不支持。来源估计不能用于直接认定污染责任。"
)


def _json(raw) -> dict:
    result = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(result, dict):
        raise HTTPException(502, '模型返回格式无效')
    if 'error' in result:
        raise HTTPException(400, result['error'])
    return result


class ModelRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class RiverParameters(ModelRequest):
    river_name: str | None = Field(None, min_length=1, max_length=100)
    location: str | None = Field(None, min_length=1, max_length=100)
    length_m: FiniteFloat | None = Field(None, ge=10, le=100000)
    width_avg_m: FiniteFloat | None = Field(None, ge=.5, le=5000)
    depth_avg_m: FiniteFloat | None = Field(None, ge=.1, le=100)
    mannings_n: FiniteFloat | None = Field(None, gt=0, le=.2)
    longitudinal_slope: FiniteFloat | None = Field(None, ge=0, le=.05)
    avg_discharge_m3s: FiniteFloat | None = Field(None, ge=0)
    bed_elevation_avg_m: FiniteFloat | None = None
    high_water_mean_m: FiniteFloat | None = None
    ammonia_nh3_mgL: FiniteFloat | None = Field(None, ge=0)
    dissolved_oxygen_mgL: FiniteFloat | None = Field(None, ge=0)
    bod_cbod_mgL: FiniteFloat | None = Field(None, ge=0)
    water_temp_C: FiniteFloat | None = Field(None, ge=0, le=45)
    k_nitrification: FiniteFloat | None = Field(None, ge=0, le=10)
    k_cbod_decay: FiniteFloat | None = Field(None, ge=0, le=10)
    k_sediment_oxygen_demand: FiniteFloat | None = Field(None, ge=0, le=100)
    do_saturation_mgL: FiniteFloat | None = Field(None, gt=0, le=20)


class InitRequest(ModelRequest):
    n_cross_sections: int = Field(50, ge=3, le=100)
    mannings_n: FiniteFloat | None = Field(None, gt=0, le=.2)
    auto_detect: bool = False
    parameters: RiverParameters | None = None


class HydroRequest(ModelRequest):
    upstream_flow_m3s: FiniteFloat | None = Field(None, ge=0)
    downstream_stage_m: FiniteFloat | None = None
    tidal_amplitude_m: FiniteFloat = Field(0, ge=0, le=0)
    tidal_period_h: FiniteFloat | None = Field(None, gt=0)
    duration_h: FiniteFloat = Field(6, ge=.5, le=48)
    dt_s: FiniteFloat = Field(60, ge=1, le=300)


class PollutionRequest(ModelRequest):
    chainage_m: FiniteFloat | None = Field(None, ge=0)
    pollutant_type: Literal['ammonia', 'cbod'] = 'ammonia'
    load_kg: FiniteFloat = Field(50, ge=0)
    duration_min: FiniteFloat = Field(30, gt=0)
    simulation_hours: FiniteFloat = Field(6, ge=.5, le=48)
    source_start_h: FiniteFloat = Field(0, ge=0)
    output_interval_s: FiniteFloat = Field(60, ge=1, le=3600)
    wq_refinement: int = Field(4, ge=1, le=8)

    @field_validator('wq_refinement')
    @classmethod
    def supported_refinement(cls, value):
        if value not in (1, 2, 4, 8):
            raise ValueError('水质网格细分数须为 1、2、4 或 8')
        return value


class InverseRequest(ModelRequest):
    scenario_id: str = Field(min_length=1, max_length=80)
    downstream_chainages_m: list[FiniteFloat] | None = Field(default=None, min_length=1, max_length=20)


@router.get('/inverse/scenarios')
def inverse_scenarios() -> dict:
    """固定受控场景列表；不读取当前项目数据，不返回观测或真值。"""
    from ..river_inverse import catalog
    return catalog()


@router.post('/inverse')
def inverse(payload: InverseRequest) -> dict:
    """运行固定受控单源反演；纯 fixture 计算，不占用会话锁、不写项目状态。"""
    from ..river_inverse import run as run_inverse
    try:
        return run_inverse(payload.scenario_id, payload.downstream_chainages_m)
    except KeyError as exc:
        raise HTTPException(422, '未知的受控反演场景') from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/params")
@locked_read_route
def detect_params(session: Session = Depends(get_session)) -> dict:
    """基于当前走航数据生成带来源标识的参数建议，不代表现场率定。"""
    if session.df is None or len(session.df) == 0:
        raise HTTPException(400, "数据未加载")

    from river_model.parameter_estimator import estimate_config_from_data

    try:
        cfg = estimate_config_from_data(session.df, amap_key=resolve_api_key('AMAP_KEY'),
                                        cloud_token=resolve_api_key('CLOUD_TOKEN'))
    except ValueError as exc:
        raise HTTPException(400, f'{exc}；请使用手工河段配置') from exc
    return {
        "river_name": cfg.river_name,
        "location": cfg.location,
        "length_m": cfg.length_m,
        "width_avg_m": cfg.width_avg_m,
        "depth_avg_m": cfg.depth_avg_m,
        "mannings_n": cfg.mannings_n,
        "longitudinal_slope": cfg.longitudinal_slope,
        "avg_discharge_m3s": cfg.avg_discharge_m3s,
        "tidal_range_m": cfg.tidal_range_m,
        "bed_elevation_avg_m": cfg.bed_elevation_avg_m,
        "high_water_mean_m": cfg.high_water_mean_m,
        "ammonia_nh3_mgL": cfg.ammonia_nh3_mgL,
        "dissolved_oxygen_mgL": cfg.dissolved_oxygen_mgL,
        "param_sources": cfg.param_sources,
        "param_confidence": cfg.param_confidence,
        "局限说明": MODEL_CAVEAT,
    }


@router.post("/init")
def init_model(payload: InitRequest | None = None,
               session: Session = Depends(get_exclusive_session)) -> dict:
    """初始化模型（生成断面序列）。auto_detect=true 时从数据推断参数。"""
    payload = payload or InitRequest()
    from river_model.tools import tool_river_init

    kwargs = payload.model_dump(exclude_none=True)
    if kwargs["auto_detect"]:
        if session.df is None or len(session.df) == 0:
            raise HTTPException(400, "自动检测模式需要先加载走航数据")
        kwargs["auto_detect_data"] = session.df
        kwargs["amap_key"] = resolve_api_key("AMAP_KEY")
        kwargs["cloud_token"] = resolve_api_key("CLOUD_TOKEN")

    session.river_ui = {'form':session.river_ui.get('form',{})}
    st = session.get_river_state()
    before = model_state.snapshot(st)
    try:
        result = _json(tool_river_init(st, **kwargs))
    except HTTPException:
        model_state.invalidate_if_changed(session, before, st)
        raise
    session.river_ui['init'] = result
    session.invalidate_report()
    session.results_revision += 1
    return {**result, "局限说明": MODEL_CAVEAT}


@router.post("/hydro")
def hydro(payload: HydroRequest | None = None,
          session: Session = Depends(get_exclusive_session)) -> dict:
    """运行恒定流情景。当前请求模型拒绝非零潮汐振幅。"""
    payload = payload or HydroRequest()
    from river_model.tools import tool_river_hydro_simulation

    st = session.get_river_state()
    if not getattr(st, "model_initialized", False):
        raise HTTPException(400, "请先调用 /api/river/init 初始化模型")

    session.river_ui.pop('hydro',None)
    session.river_ui.pop('pollution',None)
    before = model_state.snapshot(st)
    try:
        result = _json(tool_river_hydro_simulation(st, **payload.model_dump(exclude_none=True)))
    except HTTPException:
        model_state.invalidate_if_changed(session, before, st)
        raise
    session.river_ui['hydro'] = result
    session.invalidate_report()
    session.results_revision += 1
    amp = payload.tidal_amplitude_m
    return {
        **result,
        "工况": "非恒定（潮汐）" if amp else "恒定流",
        "结果可信度": MODEL_CAVEAT if amp else "恒定流情景模拟；样例验收不代表真实河道已标定，请核查断面和边界条件",
    }


@router.post("/pollution")
def pollution(payload: PollutionRequest | None = None,
              session: Session = Depends(get_exclusive_session)) -> dict:
    """模拟污染事件（ADR 对流-扩散-反应模型）。"""
    payload = payload or PollutionRequest()
    from river_model.tools import tool_river_pollution_event

    st = session.get_river_state()
    if not getattr(st, "has_hydro", lambda: False)():
        raise HTTPException(400, "请先运行水动力模拟")

    kwargs = payload.model_dump(exclude_none=True)
    kwargs.setdefault('chainage_m', float((st.hydro_result.chainage[0] + st.hydro_result.chainage[-1]) / 2))
    session.river_ui.pop('pollution',None)
    before = model_state.snapshot(st)
    try:
        result = _json(tool_river_pollution_event(st, **kwargs, target_water_class=session.target_water_class,
                                                monitoring_data=session.df, alignment_config=session.river_ui.get('alignment')))
    except HTTPException:
        model_state.invalidate_if_changed(session, before, st)
        raise
    session.river_ui['pollution'] = result
    session.invalidate_report()
    session.results_revision += 1
    return result


@router.get("/profile")
@locked_read_route
def profile(time_h: float = 6.0, constituent: str = "ammonia",
            session: Session = Depends(get_session)) -> dict:
    """查询指定时刻的沿程浓度剖面。"""
    from river_model.tools import tool_river_concentration_profile

    st = session.get_river_state()
    if not getattr(st, "has_wq", lambda: False)():
        raise HTTPException(400, "请先模拟污染事件")
    return _json(tool_river_concentration_profile(st, time_h, constituent, session.target_water_class))


def _project_name(project_id: str) -> str:
    if not project_id:
        return ""
    try:
        from ..projects import repository
        return str(repository().info(project_id).get("name") or "")
    except Exception:
        logger.debug("无法读取项目名称，报告使用临时会话标签", exc_info=True)
        return ""


def _json_object(value):
    try:
        data = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _tool_data(value):
    """工具证据可能是 data 或 {ok,data} 包装；统一取出 data。"""
    data = _json_object(value)
    if data and isinstance(data.get("data"), dict) and "检索结果" not in data:
        return data["data"]
    return data


@router.get("/export/document")
def export_document(session: Session = Depends(get_session)) -> Response:
    """导出当前会话的河道模型分析报告（DOCX）。

    只读快照：不运行模型、不推进 revision、不写项目或报告。
    生成在会话锁之外执行，第三方排版耗时不会阻塞其他请求。
    """
    from ..river_document import (
        DOCX_MIME, RiverDocumentError, RiverDocumentUnavailable,
        build_river_document,
    )

    if not session.operation_lock.acquire(blocking=False):
        raise HTTPException(409, "当前会话正在处理任务，请完成后再重试",
                            headers={"X-Session-Conflict": "busy"})
    try:
        try:
            identity = session.data_identity
        except Exception:
            identity = {}
        df = session.df
        try:
            rows = int(len(df)) if df is not None else 0
        except Exception:
            rows = 0
        time_range = None
        if df is not None and rows and "datetime" in getattr(df, "columns", []):
            try:
                time_range = [str(df["datetime"].min()), str(df["datetime"].max())]
            except Exception:
                time_range = None
        sample_meta = None
        if df is not None:
            value = getattr(df, "attrs", {}).get("sample_meta")
            sample_meta = dict(value) if isinstance(value, dict) else None
        try:
            river_ui = copy.deepcopy(session.river_ui) if isinstance(session.river_ui, dict) else {}
        except Exception as exc:
            logger.exception("河道分析文档快照复制失败")
            raise HTTPException(503, "文档生成暂不可用，请稍后重试；当前会话数据未改变") from exc
        from ..source_prediction import current_prediction

        black_spots = _json_object(session.black_spots_json)
        stored_trace = _json_object(session.tool_evidence.get("search_nearby_pollution_sources"))
        try:
            prediction = current_prediction(session)
        except Exception:
            logger.exception("读取多源溯源预测失败，报告将标注未取得")
            prediction = None
        trace_stale = bool(stored_trace) and prediction is None
        trace_stale_reason = ""
        if trace_stale and stored_trace:
            stored_prediction = stored_trace.get("污染源预测")
            scope = stored_prediction.get("作用域") if isinstance(stored_prediction, dict) else None
            current_scope = [session.project_id or "", session.analysis_revision, session.results_revision]
            if isinstance(scope, list) and len(scope) == 3:
                if scope[0] != current_scope[0]:
                    trace_stale_reason = "项目已变化"
                elif scope[1] != current_scope[1]:
                    trace_stale_reason = "分析版本已变化"
                elif scope[2] != current_scope[2]:
                    trace_stale_reason = "结果版本已变化（例如运行了河道模型或其它分析）"
                else:
                    trace_stale_reason = "查询快照与当前会话不一致"
            else:
                trace_stale_reason = "查询快照缺少版本信息"
        trace = stored_trace
        treatment = (
            _tool_data(session.tool_evidence.get("search_treatment_cases"))
            or _tool_data(session.tool_evidence.get("report_treatment_cases"))
        )
        try:
            investigation_items = (
                session.investigations.get("items")
                if isinstance(session.investigations, dict) else None
            )
            investigations = (
                copy.deepcopy(investigation_items[:20])
                if isinstance(investigation_items, list) else []
            )
        except Exception:
            logger.exception("复制排查任务快照失败，报告将标注未取得")
            investigations = []
        snapshot = {
            "river_ui": river_ui,
            "data_identity": identity,
            "data_filename": session.data_filename,
            "rows": rows,
            "time_range": time_range,
            "sample_meta": sample_meta,
            "analysis_revision": session.analysis_revision,
            "results_revision": session.results_revision,
            "target_water_class": session.target_water_class,
            "black_spots": black_spots,
            "trace": trace,
            "prediction": prediction,
            "trace_stale": trace_stale,
            "trace_stale_reason": trace_stale_reason,
            "treatment": treatment,
            "investigations": investigations,
            "project_name": "",
        }
        # 报告内嵌图数据：锁内有界复制（走航时间序列/轨迹/热点/同版模型网格），锁外绘图；失败不阻断导出
        try:
            from ..river_document_figures import extract_figure_data
            snapshot["figures"] = extract_figure_data(session)
        except Exception as exc:
            logger.warning("河道报告绘图快照提取失败，将仅导出无图版：%s", type(exc).__name__)
            snapshot["figures"] = None
        project_id = session.project_id
    finally:
        session.operation_lock.release()

    snapshot["project_name"] = _project_name(project_id)
    try:
        content, filename = build_river_document(snapshot)
    except RiverDocumentError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RiverDocumentUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:
        logger.exception("河道分析文档生成失败")
        raise HTTPException(503, "文档生成暂不可用，请稍后重试；当前会话数据未改变") from exc
    disposition = (
        "attachment; filename=\"river_analysis_report.docx\"; "
        f"filename*=UTF-8''{quote(filename, safe='')}"
    )
    return Response(content=content, media_type=DOCX_MIME, headers={
        "Content-Disposition": disposition,
        "Cache-Control": "no-store",
    })
