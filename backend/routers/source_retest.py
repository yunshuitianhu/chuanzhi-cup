"""阶段C：反证分析与复测草稿预览/确认路由（无 AI、无联网；确认路径显式写入新任务）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..deps import exclusive_session, get_session
from ..investigations import BoardError
from ..session import Session
from ..source_retest import (
    RetestConfirmError, SourceRetestConfirmRequest, SourceRetestRequest,
    build_source_retest_preview, confirm_source_retest,
)

router = APIRouter(prefix='/trace', tags=['trace'])


@router.post('/source-retest')
def source_retest(payload: SourceRetestRequest, session: Session = Depends(get_session)):
    with exclusive_session(session):
        try:
            return build_source_retest_preview(session, payload)
        except RetestConfirmError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


@router.post('/source-retest/confirm')
def source_retest_confirm(payload: SourceRetestConfirmRequest,
                          session: Session = Depends(get_session)):
    with exclusive_session(session):
        try:
            return confirm_source_retest(session, payload)
        except RetestConfirmError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        except BoardError as exc:
            raise HTTPException(409, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
