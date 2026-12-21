"""系统路由：健康检查、配置读取与修改。对应 app.py 的侧边栏配置区。"""

from __future__ import annotations

import json
import re

import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from water_quality_mcp.src.water_quality_mcp.config import resolve_api_key

from ..deps import get_session, get_exclusive_session
from ..session import Session

router = APIRouter(tags=["system"])

# 与 analysis_config.GB3838_STANDARDS 一致
VALID_CLASSES = ["I", "II", "III", "IV", "V"]


@router.get("/health")
def health() -> dict:
    return {"status": "ok", "service": "water-quality-api"}


@router.get("/session")
def whoami(session: Session = Depends(get_session)) -> dict:
    """返回会话 id —— 前端首次调用时获取，之后放进 X-Session-Id 头。"""
    from ..session import STORE
    return {"session_id": session.id, "active_sessions": STORE.count}


@router.get("/config")
def read_config(session: Session = Depends(get_session)) -> dict:
    """当前配置状态。

    密钥只返回"是否已配置"，**绝不返回密钥本身** —— 前端只需要知道
    能不能用，不需要拿到值。
    """
    keys = {name: bool(resolve_api_key(env)) for name, env in PROVIDERS.items()}
    notices = {
        "deepseek": "已填写 DeepSeek Key，但本进程尚未验证；实际成功/失败以本次 AI 请求为准。",
        "amap": "已填写高德 Key，但本进程尚未验证；逆地理、POI 或底图失败时会单独提示。",
        "starcloud": "已填写星图 Token，但本进程尚未验证；卫星图失败时可切换备用底图。",
    }
    states = {}
    for name, configured in keys.items():
        own = PROVIDERS[name] in getattr(session, '_service_keys', {})
        source = 'session' if own else ('server' if configured else 'none')
        tested = getattr(session, '_service_tests', {}).get(name)
        notice = notices[name] if configured else "未配置；基础检测仍可使用。"
        if configured and tested is not None:
            notice = ("连接测试成功。" + ("已读取模型列表，未测试对话额度。" if name == 'deepseek' else "已取得测试地图。")
                      if tested else "连接测试失败，请检查网络、密钥、权限及额度。")
        states[name] = dict(configured=configured, verified=configured and tested is True,
                            notice=notice, source=source)
    return {
        "keys": keys,
        "key_state": states,
        "target_water_class": session.target_water_class,
        "valid_classes": VALID_CLASSES,
    }


@router.post("/config/target-class")
def set_target_class(payload: dict, session: Session = Depends(get_exclusive_session)) -> dict:
    """切换目标水质等级（I~V）。

    这会改变黑臭检测的判定基线，因此**清除既有分析结果** ——
    否则界面上会残留按旧基线算出来的黑点数与图表，与原 app.py
    切换等级后行为不一致（原版是下次分析才生效，容易让人误读）。
    """
    cls = str(payload.get("target_water_class", "")).upper()
    if cls not in VALID_CLASSES:
        return {"ok": False, "error": f"无效等级 {cls!r}，可选 {VALID_CLASSES}"}
    changed = cls != session.target_water_class
    session.target_water_class = cls
    if changed:
        session.reset_analysis()
    return {"ok": True, "target_water_class": cls, "analysis_reset": changed}


PROVIDERS = {'deepseek': 'DEEPSEEK_API_KEY', 'amap': 'AMAP_KEY', 'starcloud': 'CLOUD_TOKEN'}


def _probe(provider: str, key: str) -> bool:
    # No user data, arbitrary hosts, redirects, or raw provider errors.
    try:
        if provider == 'deepseek':
            with requests.get('https://api.deepseek.com/v1/models',
                              headers={'Authorization': 'Bearer ' + key},
                              timeout=(4, 8), allow_redirects=False) as response:
                if response.status_code != 200:
                    return False
                models = response.json().get('data')
                return isinstance(models, list) and bool(models)
        elif provider == 'amap':
            url = 'https://restapi.amap.com/v3/staticmap'
            params = dict(key=key, location='116.397,39.908', zoom=10, size='128*128')
        else:
            url = 'https://tiles1.geovisearth.com/base/v1/img/1/1/0'
            params = dict(token=key, format='webp', tmsIds='w')
        with requests.get(url, params=params, timeout=(4, 8), stream=True,
                          allow_redirects=False) as response:
            if response.status_code != 200 or not response.headers.get('Content-Type', '').startswith('image/'):
                return False
            head = next(response.iter_content(64), b'')
            if provider == 'starcloud':
                return head.startswith(b'RIFF') and head[8:12] == b'WEBP'
            return head.startswith((bytes.fromhex('89504e470d0a1a0a'), bytes.fromhex('ffd8ff')))
    except Exception:
        return False


@router.post('/config/keys')
async def manage_key(request: Request, session: Session = Depends(get_exclusive_session)) -> dict:
    # Parse explicitly: validation exceptions must never echo submitted credentials.
    invalid = HTTPException(400, '请检查服务名称、操作和密钥格式。')
    if not request.headers.get('X-Session-Id'):
        raise HTTPException(409, '请先刷新页面建立会话。')
    if request.headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
        raise invalid
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 4096:
            raise invalid
        raw.extend(chunk)
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise invalid from None
    if not isinstance(data, dict):
        raise invalid
    provider, action = data.get('provider'), data.get('action')
    if not isinstance(provider, str) or provider not in PROVIDERS or action not in ('save','test','clear'):
        raise invalid
    if set(data) != ({'provider','action','value'} if action == 'save' else {'provider','action'}):
        raise invalid
    env = PROVIDERS[provider]
    tests = vars(session).setdefault('_service_tests', {})
    if action == 'test':
        key = resolve_api_key(env)
        if not key:
            raise HTTPException(400, '请先保存密钥。')
        tests[provider] = await run_in_threadpool(_probe, provider, key)
    else:
        if action == 'save':
            value = data['value']
            if not isinstance(value, str) or not re.fullmatch(r'[!-~]{8,2048}', value.strip()):
                raise invalid
            key = resolve_api_key(env, value.strip())
            if not key:
                raise invalid
            session._service_keys[env] = key
        else:
            session._service_keys.pop(env, None)
        tests.pop(provider, None)
    return read_config(session)
