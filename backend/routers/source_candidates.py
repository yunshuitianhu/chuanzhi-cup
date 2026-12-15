"""阶段A候选清单预览路由；只读、不保存、不联网、不触发模型或聊天。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..deps import get_session
from ..session import Session
from ..source_candidates import CandidateRequest, build_candidate_preview

router = APIRouter(prefix='/trace', tags=['trace'])


@router.post('/source-candidates')
def source_candidates(payload: CandidateRequest, session: Session = Depends(get_session)):
    try:
        return build_candidate_preview(session, payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
