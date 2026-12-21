import io
import os
import unittest
import zipfile
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient
from backend.main import app
from backend.session import STORE
from backend.project_codec import dump_project
from water_quality_mcp.src.water_quality_mcp.config import resolve_api_key

class KeyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, DEEPSEEK_API_KEY='', AMAP_KEY='', CLOUD_TOKEN=''))
        self.client = self.enterContext(TestClient(app))
        self.headers = []
        for _ in range(2):
            sid = self.client.get('/api/session').json()['session_id']
            self.addCleanup(STORE.drop, sid)
            self.headers.append({'X-Session-Id':sid})
        self.marker = 'session-only-fixture-12345'

    def send(self, provider, action, **extra):
        r = self.client.post('/api/config/keys', headers=self.headers[0],
                             json=dict(provider=provider, action=action, **extra))
        self.assertNotIn(self.marker,r.text)
        self.assertEqual(r.headers['cache-control'],'no-store')
        return r

    def test_isolation_clear_and_export(self):
        os.environ['DEEPSEEK_API_KEY']='server-fixture'
        with patch('backend.routers.system.requests.get') as get:
            for provider in ('deepseek','amap','starcloud'):
                r=self.send(provider,'save',value=self.marker)
                self.assertEqual(r.json()['key_state'][provider]['source'],'session')
            get.assert_not_called()
        self.assertEqual(resolve_api_key('DEEPSEEK_API_KEY'),'server-fixture')
        self.assertFalse(self.client.get('/api/config',headers=self.headers[1]).json()['keys']['amap'])
        live=STORE.get(self.headers[0]['X-Session-Id'])
        with zipfile.ZipFile(io.BytesIO(dump_project(live,'demo'))) as z:
            self.assertNotIn(self.marker.encode(),b''.join(z.read(i) for i in z.namelist()))
        self.assertEqual(self.send('deepseek','clear').json()['key_state']['deepseek']['source'],'server')
        self.assertFalse(self.send('amap','clear').json()['keys']['amap'])

    def test_probe_and_replace(self):
        self.send('deepseek','save',value=self.marker)
        with patch('backend.routers.system.requests.get') as get:
            resp=get.return_value.__enter__.return_value
            resp.status_code=200
            resp.json.return_value={'data':[{'id':'demo'}]}
            self.assertTrue(self.send('deepseek','test').json()['key_state']['deepseek']['verified'])
            self.assertFalse(get.call_args.kwargs['allow_redirects'])
            get.side_effect=RuntimeError(self.marker)
            self.assertFalse(self.send('deepseek','test').json()['key_state']['deepseek']['verified'])
            r=self.send('deepseek','save',value='changed-fixture')
            self.assertIn('尚未验证',r.json()['key_state']['deepseek']['notice'])

    def test_bad_input_does_not_echo(self):
        for v in ([self.marker],self.marker+' bad',self.marker*300,''):
            self.assertEqual(self.send('deepseek','save',value=v).status_code,400)
        self.assertEqual(self.send('unsupported','save',value=self.marker).status_code,400)
        r=self.client.post('/api/config/keys',headers={**self.headers[0],'Content-Type':'application/json'},content='{'+self.marker)
        self.assertEqual(r.status_code,400)
        self.assertNotIn(self.marker,r.text)

    def test_worker_gets_scoped_value(self):
        self.send('deepseek','save',value=self.marker)
        seen=[]
        def fake(*args,**kwargs):
            seen.append(resolve_api_key('DEEPSEEK_API_KEY'))
            yield 'data: {}\n\n'
        with patch('backend.routers.agent.run_agent',side_effect=fake):
            self.client.post('/api/agent/chat',headers=self.headers[0],json={'message':'test'})
        self.assertEqual(seen,[self.marker])
        self.assertIsNone(resolve_api_key('DEEPSEEK_API_KEY'))

    def test_map_uses_header_only(self):
        for provider,url,mime,body in [
            ('amap','/api/maps/amap-static?lat=20&lon=110&zoom=10&width=100&height=100','image/png',bytes.fromhex('89504e470d0a1a0a')),
            ('starcloud','/api/maps/starcloud/1/0/1','image/webp',b'RIFF1234WEBP')]:
            self.send(provider,'save',value=self.marker)
            with patch('requests.get') as get:
                resp=get.return_value.__enter__.return_value
                resp.status_code=200
                resp.headers={'Content-Type':mime}
                resp.iter_content.side_effect=lambda *a:iter([body])
                self.assertTrue(self.send(provider,'test').json()['key_state'][provider]['verified'])
                self.assertEqual(self.client.get(url,headers=self.headers[0]).status_code,200)
                self.assertIn(self.marker,get.call_args.kwargs['params'].values())
                self.assertEqual(self.client.get(url,headers=self.headers[1]).status_code,503)
                self.assertEqual(self.client.get(url).status_code,503)

    def test_side_thread_and_busy_edit(self):
        self.send('deepseek','save',value=self.marker)
        seen=[]
        def fake(*args):
            seen.append(resolve_api_key('DEEPSEEK_API_KEY'))
            yield 'data: {}\n\n'
        thread=dict(quote={},requests={},messages=[])
        with patch('backend.routers.side.core.find_thread',return_value=thread), \
             patch('backend.routers.side.core.check_quote'), \
             patch('backend.routers.side.core.explain',side_effect=fake):
            r=self.client.post('/api/side/threads/test/chat',headers=self.headers[0],
                json=dict(message='test',request_id='12345678-abcd-abcd-abcd-000000000001'))
            self.assertEqual(r.status_code,200)
        self.assertEqual(seen,[self.marker])
        live=STORE.get(self.headers[0]['X-Session-Id'])
        with live.operation_lock:
            self.assertEqual(self.send('deepseek','clear').status_code,409)
        self.assertTrue(self.client.get('/api/config',headers=self.headers[0]).json()['keys']['deepseek'])

    def test_drop_forgets_saved_key(self):
        self.send('deepseek','save',value=self.marker)
        STORE.drop(self.headers[0]['X-Session-Id'])
        self.assertFalse(self.client.get('/api/config',headers=self.headers[0]).json()['keys']['deepseek'])
