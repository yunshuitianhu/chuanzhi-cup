"""阶段B：确认后的候选同批情景对照路由；只使用本地模型，不保存项目、不调用聊天/外部网络。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..deps import exclusive_session, get_session
from ..session import Session
from ..source_comparison import SourceComparisonRequest, run_source_comparison

router = APIRouter(prefix='/trace', tags=['trace'])


@router.post('/source-comparison')
def source_comparison(payload: SourceComparisonRequest,
                      session: Session = Depends(get_session)):
    # 一次受控计算：在会话排他锁内校验快照并复用现有模型；不自动重试、不改写模型/项目。
    with exclusive_session(session):
        try:
            return run_source_comparison(session, payload)
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
