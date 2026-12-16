"""Shared strict validation for the Vite dist used by serve, web and delivery."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re

INDEX_REF = re.compile(r'''(?:src|href)=["'](/assets/[^"']+)["']''')
MANIFEST_ERROR = '前端构建清单缺失或资源不完整，请重新执行 npm run build。'
BUILD_MARKER_PATH = '.vite/build-meta.json'


class FrontendBuildError(RuntimeError):
    pass


def _manifest_error(detail: str = '') -> FrontendBuildError:
    return FrontendBuildError(MANIFEST_ERROR + (detail or ''))


def _relative_file(dist: Path, name: object) -> str:
    if (not isinstance(name, str) or not name or '\\' in name or name.startswith('/')
            or ':' in name or any(part in ('', '.', '..') for part in PurePosixPath(name).parts)):
        raise _manifest_error('路径不安全。')
    root = dist.resolve()
    target = (dist / name).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise _manifest_error('文件缺失。')
    return name


def inspect_frontend(dist: Path) -> dict:
    """Validate index.html references against the Vite manifest closure.

    Returns bytes and file sets; never depends on files being present outside the
    manifest closure.  Raises FrontendBuildError with actionable Chinese text.
    """
    dist = Path(dist)
    index = dist / 'index.html'
    asset_root = dist / 'assets'
    if not index.is_file() or not asset_root.is_dir():
        raise FrontendBuildError('缺少前端构建：请在frontend目录执行 npm ci，再执行 npm run build。')
    try:
        html = index.read_bytes()
        text = html.decode('utf-8')
    except (OSError, UnicodeError) as exc:
        raise FrontendBuildError('缺少前端构建：index.html无法读取，请重新执行 npm run build。') from exc
    try:
        manifest_bytes = (dist / '.vite' / 'manifest.json').read_bytes()
        manifest = json.loads(manifest_bytes.decode('utf-8'))
    except (OSError, UnicodeError, ValueError) as exc:
        raise _manifest_error() from exc
    if not isinstance(manifest, dict) or not manifest:
        raise _manifest_error()
    all_files: set[str] = set()
    for key, entry in manifest.items():
        if not isinstance(key, str) or not key or not isinstance(entry, dict):
            raise _manifest_error()
        name = _relative_file(dist, entry.get('file'))
        all_files.add(name)
        for field in ('css', 'assets'):
            values = entry.get(field, [])
            if not isinstance(values, list):
                raise _manifest_error()
            for item in values:
                all_files.add(_relative_file(dist, item))
        for field in ('imports', 'dynamicImports'):
            values = entry.get(field, [])
            if not isinstance(values, list):
                raise _manifest_error()
            for ref in values:
                if not isinstance(ref, str) or ref not in manifest:
                    raise _manifest_error('清单引用不存在。')
    home_key = 'index.html' if isinstance(manifest.get('index.html'), dict) else None
    if home_key is None:
        src_matches = [(key, entry) for key, entry in manifest.items()
                       if isinstance(entry, dict) and entry.get('src') == 'index.html']
        if len(src_matches) == 1:
            home_key = src_matches[0][0]
        else:
            entry_matches = [(key, entry) for key, entry in manifest.items()
                             if isinstance(entry, dict) and entry.get('isEntry') is True]
            if len(entry_matches) == 1:
                home_key = entry_matches[0][0]
            else:
                raise _manifest_error('缺少唯一首页入口。')
    closure: set[str] = set()
    seen: set[str] = set()
    stack = [home_key]
    while stack:
        key = stack.pop()
        if key in seen:
            continue
        seen.add(key)
        entry = manifest[key]
        closure.update([entry['file'], *entry.get('css', []), *entry.get('assets', [])])
        stack.extend([*entry.get('imports', []), *entry.get('dynamicImports', [])])
    raw_refs = INDEX_REF.findall(text)
    if not raw_refs:
        raise FrontendBuildError('前端构建资源不完整：前端index.html没有构建资源引用，请重新执行 npm run build。')
    refs: set[str] = set()
    for link in raw_refs:
        if not link.startswith('/assets/'):
            raise _manifest_error('首页引用路径不在assets目录。')
        refs.add(_relative_file(dist, link.lstrip('/')))
    home_entry = manifest[home_key]
    if not refs <= closure or home_entry.get('file') not in refs:
        raise _manifest_error('首页引用与清单不一致或含旧资源。')
    if all_files != closure:
        raise _manifest_error('清单包含首页不可达的旧资源，可能混用版本。')
    if any(not name.startswith('assets/') for name in closure):
        raise _manifest_error('构建资源不在assets目录。')
    return {
        'index': html,
        'manifest_bytes': manifest_bytes,
        'manifest': manifest,
        'home_key': home_key,
        'homepage_refs': sorted(refs),
        'closure_files': sorted(closure),
        'manifest_files': sorted(all_files),
    }


def frontend_build_details(dist: Path, info: dict | None = None) -> dict:
    """Deterministic digest over index.html, manifest.json and all required assets."""
    dist = Path(dist)
    info = info or inspect_frontend(dist)
    assets = {}
    for name in info['closure_files']:
        target = (dist / name).resolve()
        try:
            raw = target.read_bytes()
        except OSError as exc:
            raise _manifest_error('资源读取失败。') from exc
        assets[name] = sha256(raw).hexdigest()
    payload = {
        'index_sha256': sha256(info['index']).hexdigest(),
        'manifest_sha256': sha256(info['manifest_bytes']).hexdigest(),
        'assets': assets,
    }
    digest = sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
    return {'digest': digest, **payload}


def read_build_marker(dist: Path) -> tuple[dict, bytes]:
    try:
        raw = (Path(dist) / BUILD_MARKER_PATH).read_bytes()
        meta = json.loads(raw.decode('utf-8'))
    except (OSError, UnicodeError, ValueError) as exc:
        raise FrontendBuildError('前端构建缺少版本标记，请在当前源码提交重新执行 npm run build。') from exc
    if (not isinstance(meta, dict) or meta.get('format_version') != 1
            or not isinstance(meta.get('source_revision'), str) or not meta['source_revision']
            or type(meta.get('source_dirty')) is not bool):
        raise FrontendBuildError('前端构建版本标记无效，请在当前源码提交重新执行 npm run build。')
    return meta, raw


def check_build_revision(dist: Path, revision: str) -> tuple[dict, bytes]:
    meta, raw = read_build_marker(dist)
    if meta['source_dirty'] is not False:
        raise FrontendBuildError('前端构建来自未提交或已修改的源码，请在干净提交上重新执行 npm run build 后再打包。')
    if meta['source_revision'] != revision:
        raise FrontendBuildError('前端构建版本与当前源码提交不一致（混用旧dist），请在当前提交重新执行 npm run build 后再打包。')
    return meta, raw
