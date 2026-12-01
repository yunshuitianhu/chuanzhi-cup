"""受控单源反演 Web 接口：固定场景、拒绝、下游预览与输入边界。"""
import json
import unittest

from fastapi.testclient import TestClient

from backend.main import app
from backend.session import STORE


class RiverInverseApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._context = TestClient(app)
        cls.client = cls._context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._context.__exit__(None, None, None)

    def test_catalog_has_fixed_scenarios_without_observations_or_truth(self):
        response = self.client.get('/api/river/inverse/scenarios')
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        ids = [item['id'] for item in body['scenarios']]
        self.assertEqual(ids, [
            'controlled_uniform_600m_pass',
            'controlled_uniform_1800m_pass',
            'controlled_uniform_600m_wrong_velocity',
            'controlled_uniform_600m_before_emission',
        ])
        self.assertIn('不是现场准确率', body['scope_notice'])
        for item in body['scenarios']:
            self.assertEqual(item['n_cross_sections'], 50)
            self.assertNotIn('truth', item)
            self.assertNotIn('observations', item)

    def test_pass_scenario_returns_estimate_and_downstream_preview(self):
        sid = self.client.get('/api/session').json()['session_id']
        self.addCleanup(STORE.drop, sid)
        session = STORE.get(sid)
        before = (session.results_revision, dict(session.tool_evidence), dict(session.river_ui))
        response = self.client.post('/api/river/inverse', headers={'X-Session-Id': sid}, json={
            'scenario_id': 'controlled_uniform_600m_pass',
        })
        self.assertEqual(response.status_code, 200, response.text)
        after = (session.results_revision, dict(session.tool_evidence), dict(session.river_ui))
        self.assertEqual(before, after)
        body = response.json()
        self.assertEqual(body['status'], 'identified_in_scenario')
        self.assertIsNotNone(body['estimate'])
        self.assertLessEqual(abs(body['estimate']['source_m'] - 150.), 5.)
        self.assertLess(abs(body['estimate']['load_kg'] - .5) / .5, .2)
        self.assertEqual(body['truth']['source_m'], 150.)
        self.assertEqual(body['truth']['load_kg'], .5)
        self.assertIsNotNone(body['preview'])
        self.assertEqual(len(body['preview']['series']), 3)
        self.assertEqual(len(body['preview']['peaks']), 3)
        self.assertTrue(all(len(item['times_h']) == len(item['concentrations_mgL'])
                            and item['times_h'] for item in body['preview']['series']))
        self.assertGreater(body['runtime_seconds'], 0)
        json.dumps(body, ensure_ascii=False, allow_nan=False)

    def test_negative_scenarios_refuse_without_estimate_or_preview(self):
        for scenario_id, expected in (
            ('controlled_uniform_600m_wrong_velocity', 'model_mismatch'),
            ('controlled_uniform_600m_before_emission', 'unidentifiable'),
        ):
            with self.subTest(scenario_id=scenario_id):
                response = self.client.post('/api/river/inverse', json={'scenario_id': scenario_id})
                self.assertEqual(response.status_code, 200, response.text)
                body = response.json()
                self.assertEqual(body['status'], expected)
                self.assertIsNone(body['estimate'])
                self.assertIsNone(body['preview'])
                self.assertIsNotNone(body['reason'])
                self.assertIsNotNone(body['truth'])

    def test_invalid_scenario_and_chainages_are_rejected(self):
        cases = (
            {'scenario_id': 'not-a-scenario'},
            {'scenario_id': 'controlled_uniform_600m_pass', 'downstream_chainages_m': [600, 300]},
            {'scenario_id': 'controlled_uniform_600m_pass', 'downstream_chainages_m': [700]},
            {'scenario_id': 'controlled_uniform_600m_pass', 'downstream_chainages_m': []},
            {'scenario_id': 'controlled_uniform_600m_pass', 'config': {}},
        )
        for body in cases:
            with self.subTest(body=body):
                response = self.client.post('/api/river/inverse', json=body)
                self.assertEqual(response.status_code, 422, response.text)

    def test_upstream_chainage_keeps_fit_but_does_not_fake_preview(self):
        response = self.client.post('/api/river/inverse', json={
            'scenario_id': 'controlled_uniform_600m_pass',
            'downstream_chainages_m': [100.],
        })
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body['status'], 'identified_in_scenario')
        self.assertIsNone(body['preview'])
        self.assertIn('下游桩号', body['preview_error'])


if __name__ == '__main__':
    unittest.main()
