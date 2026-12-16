"""交付入口契约：网页/API同源，资源缺失不伪装成功，不暴露项目文件。"""

from io import BytesIO
import json
import socket
import tempfile
import unittest
import zipfile
from types import SimpleNamespace
from pathlib import Path

from fastapi.testclient import TestClient

from backend.main import app as api_app
from backend.session import STORE
from backend.web import create_app
from scripts.serve_web import bind_port, check_frontend
from scripts.package_delivery import source_allowed, write_bundle, worktree_problems
from scripts.frontend_build import frontend_build_details, inspect_frontend
from scripts.verify_delivery import fingerprint, verify_package


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dist = Path(self.temp.name) / 'dist'
        (self.dist / 'assets').mkdir(parents=True)
        (self.dist / 'assets' / 'app-abcd.js').write_text('export const ok=true;', encoding='utf-8')
        (self.dist / 'index.html').write_text('<html><script src="/assets/app-abcd.js"></script></html>', encoding='utf-8')
        (self.dist / '.vite').mkdir()
        (self.dist / '.vite' / 'manifest.json').write_text(json.dumps({'index.html': {'file': 'assets/app-abcd.js'}}), encoding='utf-8')
        self.write_marker()
        self.client = TestClient(create_app(self.dist))

    def write_marker(self, revision='test-revision', dirty=False):
        (self.dist / '.vite' / 'build-meta.json').write_text(json.dumps({
            'format_version': 1, 'source_revision': revision, 'source_dirty': dirty,
            'built_at': '2026-12-16T00:00:00Z'}), encoding='utf-8')

    def test_routes_refresh_without_creating_sessions(self):
        before = STORE.count
        for path in ('/', '/chat', '/charts', '/river', '/tech'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertIn('text/html', response.headers['content-type'])
            self.assertEqual(response.headers['cache-control'], 'no-cache')
            self.assertNotIn('x-session-id', response.headers)
            self.assertEqual(self.client.head(path).status_code, 200)
        self.assertEqual(STORE.count, before)

    def test_unknown_api_and_page_paths_are_404_not_the_home_page(self):
        for path in ('/api/does-not-exist', '/nope', '/river/extra'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 404, path)
            self.assertNotIn('<html', response.text.lower(), path)

    def test_running_service_keeps_lazy_assets_when_build_directory_is_replaced(self):
        old = self.client.get('/assets/app-abcd.js').content
        (self.dist/'assets/app-abcd.js').unlink()
        (self.dist/'assets/app-new.js').write_text('export const changed=true;',encoding='utf-8')
        (self.dist/'index.html').write_text('<html><script src="/assets/app-new.js"></script></html>',encoding='utf-8')
        (self.dist/'.vite'/'manifest.json').write_text(json.dumps({'index.html': {'file': 'assets/app-new.js'}}),encoding='utf-8')
        self.assertIn('app-abcd.js',self.client.get('/river').text)
        self.assertEqual(self.client.get('/assets/app-abcd.js').content,old)
        self.assertEqual(self.client.get('/assets/app-new.js').status_code,404)
        updated=TestClient(create_app(self.dist))
        self.assertIn('app-new.js',updated.get('/tech').text)
        self.assertEqual(updated.get('/assets/app-new.js').status_code,200)

    def test_homepage_references_must_match_manifest_closure(self):
        (self.dist / 'assets' / 'old.js').write_text('export const old=true;', encoding='utf-8')
        self.assertEqual(self.client.get('/assets/old.js').status_code, 404)
        (self.dist / 'index.html').write_text('<html><script src="/assets/old.js"></script></html>', encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, '不一致|资源不完整'):
            check_frontend(self.dist)
        with self.assertRaisesRegex(RuntimeError, '不一致|资源不完整'):
            create_app(self.dist)
        output = Path(self.temp.name) / 'mixed.zip'
        source = BytesIO()
        with zipfile.ZipFile(source, 'w') as archive:
            archive.writestr('README.md', 'source')
        with self.assertRaisesRegex(RuntimeError, '不一致|资源不完整'):
            write_bundle(source.getvalue(), self.dist, output, 'test-revision')
        self.assertFalse(output.exists())
        # 清单含首页不可达的旧资源同样视为混用版本。
        (self.dist / 'index.html').write_text('<html><script src="/assets/app-abcd.js"></script></html>', encoding='utf-8')
        (self.dist / '.vite' / 'manifest.json').write_text(json.dumps({
            'index.html': {'file': 'assets/app-abcd.js'},
            'stale-old': {'file': 'assets/old.js'}}), encoding='utf-8')
        with self.assertRaisesRegex(RuntimeError, '不可达|混用'):
            check_frontend(self.dist)

    def test_build_marker_revision_dirty_and_legacy_dist_are_enforced(self):
        source = BytesIO()
        with zipfile.ZipFile(source, 'w') as archive:
            archive.writestr('README.md', 'source')
            archive.writestr('frontend/dist/assets/legacy.js', 'stale legacy dist')
            for path in sorted((Path(__file__).resolve().parents[1] / 'data' / 'samples').iterdir()):
                if path.is_file():
                    archive.writestr('data/samples/' + path.name, path.read_bytes())
        self.assertFalse(source_allowed('frontend/dist/assets/legacy.js'))
        for marker_kwargs, revision, message in (
            ({'revision': 'other-revision'}, 'test-revision', '不一致|混用旧dist'),
            ({'dirty': True}, 'test-revision', '未提交或已修改'),
        ):
            self.write_marker(**marker_kwargs)
            output = Path(self.temp.name) / ('reject-' + str(len(marker_kwargs)) + '.zip')
            with self.assertRaisesRegex(RuntimeError, message):
                write_bundle(source.getvalue(), self.dist, output, revision)
            self.assertFalse(output.exists())
        (self.dist / '.vite' / 'build-meta.json').unlink()
        output = Path(self.temp.name) / 'reject-missing.zip'
        with self.assertRaisesRegex(RuntimeError, '缺少版本标记'):
            write_bundle(source.getvalue(), self.dist, output, 'test-revision')
        self.assertFalse(output.exists())
        self.write_marker()
        output = Path(self.temp.name) / 'fresh.zip'
        write_bundle(source.getvalue(), self.dist, output, 'test-revision')
        with zipfile.ZipFile(output) as archive:
            names = set(archive.namelist())
            self.assertNotIn('frontend/dist/assets/legacy.js', names)
            self.assertNotIn('frontend/dist/assets/old.js', names)
            self.assertIn('frontend/dist/index.html', names)
            self.assertIn('frontend/dist/assets/app-abcd.js', names)
            self.assertIn('frontend/dist/.vite/build-meta.json', names)
            record = json.loads(archive.read('delivery-manifest.json'))
            details = frontend_build_details(self.dist)
            self.assertEqual(record['frontend_build']['digest'], details['digest'])
            self.assertEqual(record['frontend_build']['index_sha256'], details['index_sha256'])
            self.assertEqual(record['frontend_build']['manifest_sha256'], details['manifest_sha256'])
            self.assertEqual(record['frontend_build']['assets'], details['assets'])
            self.assertEqual(record['frontend_build']['source_revision'], 'test-revision')
            self.assertFalse(record['frontend_build']['source_dirty'])
            self.assertIn('frontend/dist/assets/app-abcd.js', record['files'])
            self.assertEqual(record['files']['frontend/dist/assets/app-abcd.js'],
                             details['assets']['assets/app-abcd.js'])

    def test_verify_package_checks_extracted_copy_hashes_and_frontend_build(self):
        root = Path(self.temp.name) / 'extracted'
        (root / 'frontend').mkdir(parents=True)
        import shutil
        shutil.copytree(self.dist, root / 'frontend' / 'dist')
        dist = root / 'frontend' / 'dist'
        info = inspect_frontend(dist)
        details = frontend_build_details(dist, info)
        marker = (dist / '.vite' / 'build-meta.json').read_bytes()
        from hashlib import sha256
        files = {}
        for name in ('index.html', '.vite/manifest.json', '.vite/build-meta.json', 'assets/app-abcd.js'):
            raw = (dist / name).read_bytes()
            files['frontend/dist/' + name] = sha256(raw).hexdigest()
        record = {'format_version': 1, 'revision': 'test-revision', 'files': files,
                  'frontend_build': {'digest': details['digest'], 'index_sha256': details['index_sha256'],
                                     'manifest_sha256': details['manifest_sha256'], 'assets': details['assets'],
                                     'build_marker_sha256': sha256(marker).hexdigest(),
                                     'source_revision': 'test-revision', 'source_dirty': False}}
        (root / 'delivery-manifest.json').write_text(json.dumps(record), encoding='utf-8')
        verified, verified_details, _ = verify_package(root)
        self.assertEqual(verified['homepage_refs'], ['assets/app-abcd.js'])
        self.assertEqual(verified_details['digest'], details['digest'])
        # 混入旧资源或篡改清单摘要必须被解压副本校验拒绝。
        (dist / 'assets' / 'app-abcd.js').write_text('export const changed=true;', encoding='utf-8')
        with self.assertRaises(AssertionError):
            verify_package(root)
        (dist / 'assets' / 'app-abcd.js').write_text('export const ok=true;', encoding='utf-8')
        record['revision'] = 'other-revision'
        (root / 'delivery-manifest.json').write_text(json.dumps(record), encoding='utf-8')
        with self.assertRaises(AssertionError):
            verify_package(root)

    def test_asset_cache_and_head_describe_the_same_immutable_bytes(self):
        reply=self.client.get('/assets/app-abcd.js')
        self.assertEqual(reply.headers['cache-control'],'public, max-age=31536000, immutable')
        self.assertEqual(self.client.get('/assets/app-abcd.js',headers={'If-None-Match':reply.headers['etag']}).status_code,304)
        head=self.client.head('/assets/app-abcd.js')
        self.assertEqual(head.content,b'')
        self.assertEqual(int(head.headers['content-length']),len(reply.content))
        self.assertEqual(head.headers['etag'],reply.headers['etag'])
        self.assertNotIn('x-session-id',reply.headers)

    def test_api_same_origin_and_separate_api_entry_still_work(self):
        self.assertEqual(self.client.get('/api/health').json()['service'], 'water-quality-api')
        self.assertEqual(TestClient(api_app).get('/').json()['service'], '水质监测与污染溯源 API')
        self.assertEqual(self.client.get('/openapi.json').status_code, 200)

    def test_static_missing_and_sensitive_paths_never_return_spa(self):
        self.assertEqual(self.client.get('/assets/app-abcd.js').status_code, 200)
        for path in ('/assets/missing.js', '/api/missing', '/.env', '/README.md', '/data/projects/projects.sqlite3', '/assets/%2e%2e/%2e%2e/.env'):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 404, path)
            self.assertNotIn('<html>', response.text)

    def test_incomplete_frontend_fails_preflight(self):
        check_frontend(self.dist)
        (self.dist / 'assets' / 'app-abcd.js').unlink()
        with self.assertRaisesRegex(RuntimeError, '资源不完整'):
            check_frontend(self.dist)
        (self.dist / 'index.html').unlink()
        with self.assertRaisesRegex(RuntimeError, '缺少前端构建'):
            check_frontend(self.dist)
        with self.assertRaisesRegex(RuntimeError, '缺少前端构建'):
            create_app(self.dist)

    def test_occupied_port_is_reported_and_not_stopped(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            with self.assertRaisesRegex(RuntimeError, '不可绑定或已占用'):
                bind_port(listener.getsockname()[1])
            self.assertGreater(listener.fileno(), -1)

    def test_auto_port_keeps_an_available_socket_when_first_port_is_busy(self):
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1', 0))
            occupied.listen()
            port = occupied.getsockname()[1]
            if port == 65535:
                self.skipTest('系统分配到最后一个端口，无法向后查找')
            with bind_port(port, auto_port=True) as selected:
                self.assertGreater(selected.getsockname()[1], port)
                with self.assertRaisesRegex(RuntimeError, '不可绑定或已占用'):
                    bind_port(selected.getsockname()[1])
                self.assertGreater(occupied.fileno(), -1)

    def test_missing_lazy_chunk_and_traversal_in_manifest_are_rejected(self):
        manifest = self.dist / '.vite' / 'manifest.json'
        for entry in ({'file': 'assets/missing-river.js'}, {'file': '../private.txt'},
                      {'file': 'assets/app-abcd.js', 'dynamicImports': ['missing']}):
            manifest.write_text(json.dumps({'index.html': entry}), encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError, '构建清单缺失或资源不完整'):
                check_frontend(self.dist)

    def test_bundle_contains_checked_frontend_not_runtime_data(self):
        source=BytesIO()
        with zipfile.ZipFile(source,'w') as archive:
            archive.writestr('README.md','source')
            archive.writestr('.env.example','placeholder')
            archive.writestr('.rag_index/chroma.sqlite3','runtime')
            archive.writestr('data/projects/private.wqproj','user project')
            for path in sorted((Path(__file__).resolve().parents[1]/'data'/'samples').iterdir()):
                if path.is_file():
                    archive.writestr('data/samples/'+path.name,path.read_bytes())
        output=Path(self.temp.name)/'delivery.zip'
        write_bundle(source.getvalue(),self.dist,output,'test-revision')
        with zipfile.ZipFile(output) as archive:
            names=set(archive.namelist())
            self.assertIn('frontend/dist/assets/app-abcd.js',names)
            self.assertIn('frontend/dist/.vite/manifest.json',names)
            self.assertIn('.env.example',names)
            self.assertNotIn('.rag_index/chroma.sqlite3',names)
            self.assertNotIn('data/projects/private.wqproj',names)
            self.assertIn('data/samples/manifest.json',names)
            self.assertIn('data/samples/README.md',names)
            self.assertTrue(any(name.startswith('data/samples/S01_') and name.endswith('.csv') for name in names))
            self.assertEqual(json.loads(archive.read('delivery-manifest.json'))['revision'],'test-revision')
        with self.assertRaises(FileExistsError):
            write_bundle(source.getvalue(),self.dist,output,'test-revision')

    def test_packaging_blocks_uncommitted_and_untracked_source_but_ignores_runtime_paths(self):
        self.assertEqual(worktree_problems([], []), [])
        dirty = worktree_problems(['backend/new.py'], [])
        self.assertEqual(len(dirty), 1)
        self.assertIn('未提交源码', dirty[0])
        pending = worktree_problems([], ['scripts/new_feature.py'])
        self.assertEqual(len(pending), 1)
        self.assertIn('未跟踪文件', pending[0])
        self.assertIn('scripts/new_feature.py', pending[0])
        for name in ('work/tmp.zip', 'data/projects/x/projects.sqlite3',
                     '.rag_index/chroma.sqlite3', '仿真数据/a.xlsx'):
            self.assertEqual(worktree_problems([name], [name]), [], name)
        many = worktree_problems([], [f'src/{index}.py' for index in range(12)])
        self.assertIn('等 12 个', many[0])

    def test_bundle_requires_sample_manifest_and_hashes(self):
        source=BytesIO()
        with zipfile.ZipFile(source,'w') as archive:
            archive.writestr('README.md','source')
            archive.writestr('data/samples/README.md','samples')
        output=Path(self.temp.name)/'missing-samples.zip'
        with self.assertRaisesRegex(ValueError,'缺少 data/samples'):
            write_bundle(source.getvalue(),self.dist,output,'test-revision')
        self.assertFalse(output.exists())

    def test_bundle_rejects_tracked_secret_file(self):
        source=BytesIO()
        with zipfile.ZipFile(source,'w') as archive:
            archive.writestr('.env','placeholder')
        output=Path(self.temp.name)/'unsafe.zip'
        with self.assertRaisesRegex(ValueError,'包含本机配置文件'):
            write_bundle(source.getvalue(),self.dist,output,'test-revision')
        self.assertFalse(output.exists())

    def test_migration_fingerprint_accepts_new_directory_but_checks_file_bytes(self):
        import pandas as pd
        def sample(folder):
            folder.mkdir()
            image=folder/'river_hydro_profile.png'
            image.write_bytes(b'same artifact')
            return SimpleNamespace(df=pd.DataFrame({'value':[0.,1.]}),data_identity={'kind':'synthetic'},
                river_state=SimpleNamespace(output_dir=str(folder)),black_spots_json='{}',analysis_done=False,
                river_ui={'hydro':{'输出文件':[str(image)]}})
        first=sample(Path(self.temp.name)/'original')
        second=sample(Path(self.temp.name)/'restored')
        self.assertEqual(fingerprint(first),fingerprint(second))
        (Path(second.river_state.output_dir)/'river_hydro_profile.png').write_bytes(b'corrupt artifact')
        self.assertNotEqual(fingerprint(first),fingerprint(second))


if __name__ == '__main__':
    unittest.main()
