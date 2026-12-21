"""Quoted-text explanation streams, isolated from the main agent history."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
import threading
from contextvars import copy_context
from queue import Queue, Empty, Full
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from ..deps import get_session, get_exclusive_session
from ..agent.progress import AgentRun
from ..question_context import resolve_context, scope
from .. import side_chat as core
from .agent import AgentStreamResponse

router = APIRouter(prefix='/side', tags=['side'])


class Create(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    context_id: str = Field(pattern=r'^[0-9a-f]{32}$')


class Ask(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    message: str = Field(min_length=1, max_length=10000)
    request_id: str = Field(pattern=r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')


def run_status(session):
    run = getattr(session, '_side_run', None)
    return {**(run.snapshot() if run else {'run_id': None, 'status': 'idle', 'busy': False}),
        'thread_id': getattr(session, '_side_thread_id', None),
        'save_notice': getattr(session, '_side_save_notice', '')}


@router.get('/run')
def status(session=Depends(get_session)):
    return run_status(session)


def _validation_cache_key(session, selection, current):
    try:
        selection_key = json.dumps(selection, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    except (TypeError, ValueError):
        selection_key = repr(selection)
    investigations = session.investigations if isinstance(session.investigations, dict) else {}
    last_comparison = getattr(session, '_last_comparison', None)
    comparison_token = None
    if isinstance(last_comparison, tuple) and last_comparison:
        comparison_token = (last_comparison[0],
                            id(last_comparison[2]) if len(last_comparison) > 2 else None)
    try:
        alignment_key = json.dumps(
            session.river_ui.get('alignment') if isinstance(session.river_ui, dict) else None,
            sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=str)
    except (TypeError, ValueError):
        alignment_key = repr(getattr(session, 'river_ui', None))
    return (
        selection_key,
        current.get('project_id'), current.get('analysis_revision'),
        current.get('results_revision'), current.get('data_version'),
        id(getattr(session, '_last_source_candidates', None)),
        id(getattr(session, '_last_source_comparison', None)),
        comparison_token,
        investigations.get('revision'),
        alignment_key,
    )


def _revalidated_review(session, selection, current):
    from ..source_review import validate_source_review
    # 阶段C（预览/任务）依赖排查板 revision、预览过期/确认状态与 _current_comparison，且任务快照可能
    # 被就地篡改而 selection 摘要不变：始终重算不走缓存，避免展示与发送校验不一致。
    if isinstance(selection, dict) and (
            selection.get('task_id') or selection.get('preview_id') or selection.get('stage') == 'retest'):
        return validate_source_review(session, selection)
    cache = getattr(session, '_source_review_validation_cache', None)
    if not isinstance(cache, dict):
        cache = {}
        session._source_review_validation_cache = cache
    key = _validation_cache_key(session, selection, current)
    cached = cache.get(key)
    if cached is not None:
        if cached[0] == 'error':
            raise HTTPException(cached[1], cached[2])
        return cached[1]
    try:
        review = validate_source_review(session, selection)
    except HTTPException as exc:
        if len(cache) > 256:
            cache.clear()
        cache[key] = ('error', exc.status_code, str(exc.detail))
        raise
    if len(cache) > 256:
        cache.clear()
    cache[key] = ('review', review)
    return review


def _public_thread(session, thread, current):
    item = deepcopy(thread)
    item['historical'] = item['quote'].get('scope') != current
    if item['quote'].get('kind') == 'source_review':
        try:
            review = _revalidated_review(session, item['quote']['selection'], current)
            # 持久化正文与服务器重算快照不一致即视为被篡改/不可信，不因可重算而当作当前有效引用。
            if any(item['quote'].get(key) != review.get(key)
                   for key in ('title', 'summary', 'notice', 'excerpt')):
                raise HTTPException(409, '来源复核卡片持久化正文与当前服务器快照不一致或已被篡改。')
            for key in ('title', 'summary', 'notice', 'excerpt', 'selection', 'excerpt_truncated'):
                if key in review:
                    item['quote'][key] = review[key]
            item['quote_text_source'] = 'server_revalidated'
        except HTTPException:
            item['quote_unverified'] = True
            item['quote_text_source'] = 'unverified_historical'
            quote = item.get('quote')
            if isinstance(quote, dict):
                # 未核验/可能被篡改的正文不作为当前证据返回；保留选择/范围仅供界面标识，前端仍隐藏正文并禁用发送。
                quote['title'] = '未核验历史引用'
                quote['summary'] = '未核验历史引用，不能作为当前证据。'
                quote['notice'] = '该历史来源引用未通过服务器核验或已发生变化；原卡片正文已隐藏，请从当前来源重新带入 AI 复核。'
                quote['excerpt'] = ''
    return item


@router.get('/threads')
def threads(session=Depends(get_session)):
    current = scope(session)
    with session.side_lock:
        snapshot = deepcopy(session.side_threads)
        run = run_status(session)
    return {'threads': [_public_thread(session, t, current) for t in snapshot],
            'run': run}


@router.post('/threads')
def create(payload: Create, session=Depends(get_exclusive_session)):
    entry = resolve_context(session, payload.context_id)
    if entry['public']['kind'] not in ('text_quote', 'video_frame', 'image_asset', 'source_review'):
        raise HTTPException(422, '侧边问答需要先选择文字、视频帧、图片附件或只读来源复核。')
    # Reopening the same selected passage does not create duplicate threads.
    with session.side_lock:
        found = next((t for t in session.side_threads if t['quote']['scope'] == entry['public']['scope']
            and t['quote']['selection'] == entry['public']['selection']), None)
        if found is None:
            if len(session.side_threads) >= core.MAX_THREADS:
                raise HTTPException(409, '本项目已达20个解释线程，请使用已有线程；新一轮调查可新建项目。')
            thread = {'id': uuid4().hex, 'quote': entry['public'], 'messages': [], 'requests': [],
                'updated_at': datetime.now(timezone.utc).isoformat()}
            try:
                core.validate_threads([thread])
            except ValueError as exc:
                raise HTTPException(422, '侧边引用格式或长度无效，未创建线程：' + str(exc)) from exc
            session.side_threads.append(thread)
    if found is not None:
        # 复用已有线程也必须经同一核验/脱敏路径，避免篡改正文从 reopen 响应绕过。
        return _public_thread(session, found, scope(session))
    return deepcopy(thread)


@router.post('/runs/{run_id}/stop')
def stop(run_id: str, session=Depends(get_session)):
    run = getattr(session, '_side_run', None)
    if run is None or run.id != run_id:
        raise HTTPException(404, '该侧边任务不存在，请刷新状态。')
    run.request_stop()
    return run_status(session)


@router.post('/threads/{thread_id}/chat')
def chat(thread_id: str, payload: Ask, request: Request, session=Depends(get_session)):
    if not payload.message.strip():
        raise HTTPException(422, '请输入问题。')
    if not session.operation_lock.acquire(blocking=False):
        raise HTTPException(409, '当前项目任务尚未收尾，请稍后发送；引用和草稿可以保留。',headers={'X-Session-Conflict':'busy'})
    try:
        thread = core.find_thread(session, thread_id)
        core.check_quote(session, thread['quote'])
        if payload.request_id in thread['requests']:
            raise HTTPException(409, '该请求已接收，请核对已有回答；显式重试会创建新请求。')
        if len(thread['messages']) > core.MAX_MESSAGES - 3:
            raise HTTPException(409, '本解释线程已达消息上限，请选择新的文字开启线程。')
        run = AgentRun(session.analysis_revision, managed=True)
    except BaseException:
        session.operation_lock.release()
        raise
    session._side_run = run
    session._side_thread_id = thread_id
    session._side_save_notice = ''
    events = Queue(maxsize=256)

    def worker():
        frames = None
        try:
            frames = core.explain(session, thread, payload.message, payload.request_id, run)
            for frame in frames:
                while not run.transport_closed.is_set():
                    try:
                        events.put(frame, timeout=.2)
                        break
                    except Full:
                        continue
                if run.transport_closed.is_set():
                    break
        except Exception:
            run.end('failed')
            from ..agent.loop import _sse
            try:
                events.put_nowait(_sse('error', {'run_id':run.id,'thread_id':thread_id,
                    'status':'failed','message':'解释初始化或执行失败，请核对当前任务状态；问题草稿仍可保留。',
                    'progress':run.snapshot()}))
            except Full:
                pass
        finally:
            try:
                if frames is not None and callable(getattr(frames,'close',None)):
                    try:
                        frames.close()
                    except Exception:
                        if run.ended is None:
                            run.end('failed')
                if run.ended is None:
                    run.end('cancelled')
                recorded=any(message.get('run_id')==run.id for message in thread['messages'])
                if not recorded:
                    session._side_save_notice='本轮没有新增问答记录；问题草稿未写入项目。'
                elif session.project_id:
                    try:
                        from ..projects import repository
                        repository().write(session)
                        session._side_save_notice = '本轮侧边问答已随项目保存。'
                    except Exception:
                        session._side_save_notice = '本轮仍在当前会话中，但项目保存失败；请手动保存或导出。'
                else:
                    session._side_save_notice = '临时会话尚未保存，请保存项目以便重启恢复。'
            finally:
                session.operation_lock.release()
                run.finished.set()

    thread_worker = threading.Thread(target=copy_context().run, args=(worker,), name='quote-' + run.id[:8], daemon=True)
    try:
        thread_worker.start()
    except BaseException:
        run.end('failed'); run.finished.set(); session.operation_lock.release()
        raise

    async def stream():
        while not run.finished.is_set() or not events.empty():
            if await request.is_disconnected():
                run.request_stop('disconnect')
                break
            try:
                yield events.get_nowait()
            except Empty:
                await asyncio.sleep(.1)
                yield ': heartbeat\n\n'

    return AgentStreamResponse(stream(), run=run, media_type='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Session-Id': session.id, 'X-Agent-Run-Id': run.id})
