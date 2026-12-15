"""同求解器受控回放测试，只验证情景对照逻辑。"""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from backend.agent.loop import run_agent
from backend.agent.progress import AgentRun
from backend.main import app
from backend.projects import repository
from backend.question_context import resolve_context
from backend.session import STORE, Session
from river_model.fixtures import uniform_hydro
from river_model.observations import sample_water_quality
from river_model.wq_engine import solve_water_quality


class ScenarioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='scenario-test-')
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {'WQ_PROJECT_HOME': str(Path(self.tmp.name) / 'home')})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.headers = {'X-Session-Id': self.client.get('/api/session').headers['X-Session-Id']}
        self.session = STORE.get(self.headers['X-Session-Id'])
        self.addCleanup(STORE.drop, self.session.id)
        self.model = self.session.get_river_state()
        self.model.hydro_result = uniform_hydro(1000., 8., 1., .5, 21)
        self.model.wq_result = self.field(700.)
        self.observe(self.field(100.))
        config = dict(reference_path=[[0.,0.],[0.,.009]], model_origin='2025-01-01T00:00:00+08:00',
                      confirmed=True, reference_note='受控参考线')
        response = self.client.post('/api/river/alignment', headers=self.headers, json=config)
        self.assertEqual(response.status_code, 200, response.text)
        self.rev = response.json()['revision']

    def field(self, x, load=1.):
        return solve_water_quality(self.model.config, self.model.hydro_result,
            chainage_m=x, load_kg=load, duration_min=5., simulation_hours=.5, wq_refinement=2)

    def observe(self, field, metric='ammonia'):
        pos = np.linspace(200., 600., 11)
        values = sample_water_quality(field, np.arange(11)/20, pos, metric)
        column = 'ammonia_nitrogen' if metric == 'ammonia' else 'dissolved_oxygen'
        self.session.df = pd.DataFrame(dict(datetime=pd.date_range('2025-01-01', periods=11, freq='3min'),
            latitude=0., longitude=np.degrees(pos/6371000.), **{column: values}))

    def run_case(self, status=200, **kwargs):
        body = dict(alternatives_m=[101., 300.], tolerance_mgL=1e-6, revision=self.rev)
        response = self.client.post('/api/river/alignment/compare', headers=self.headers, json={**body, **kwargs})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_same_records_and_no_session_mutation(self):
        original = self.model.wq_result
        before = original.ammonia.copy()
        self.session.df.loc[0, 'longitude'] = np.nan
        result = self.run_case()
        self.assertEqual(result['matched'], 10)
        self.assertGreater(result['contrast']['spread_mgL'], 0)
        self.assertNotEqual(result['contrast']['record_id'], 0)
        self.assertEqual(len(result['contrast']['values']), 4)
        self.assertIn('仅备选1', result['verdict'])
        baseline, current, correct, other = result['scenarios']
        self.assertEqual(correct['effective_m'], 100)
        self.assertGreater(correct['gain_mgL'], 0)
        self.assertAlmostEqual(correct['gain_mgL'], baseline['rmse_mgL'])
        self.assertGreater(other['rmse_mgL'], correct['rmse_mgL'])
        self.assertNotEqual(current['worst']['record_id'], 0)
        self.assertIs(self.model.wq_result, original)
        np.testing.assert_array_equal(before, original.ammonia)
        self.assertEqual(self.session.results_revision, self.rev)
        self.assertFalse(self.model.scenarios)

    def test_ambiguous_and_conflicting(self):
        self.assertIn('无法', self.run_case(tolerance_mgL=100.)['verdict'])
        self.session.df['ammonia_nitrogen'] += 30.
        self.assertIn('均超出', self.run_case()['verdict'])

    def test_do_and_zero_load(self):
        self.session.river_ui['alignment']['constituent'] = 'do'
        self.observe(self.field(100., 0.), 'do')
        result = self.run_case()
        self.assertEqual(result['constituent'], 'do')
        self.assertTrue(result['scenarios'][0]['within'])

    def test_no_response_before_release(self):
        self.model.wq_result = solve_water_quality(self.model.config, self.model.hydro_result,
            chainage_m=700., load_kg=1., simulation_hours=.5, source_start_h=.4)
        self.observe(self.model.wq_result)
        self.session.df = self.session.df.iloc[:5]
        result = self.run_case()
        self.assertIsNone(result['contrast'])
        self.assertIn('无法', result['verdict'])

    def test_invalid_and_stale_inputs(self):
        self.run_case(409, revision=self.rev+1)
        for invalid in ([], [True], [1.,2.,3.,4.]):
            self.run_case(422, alternatives_m=invalid)
        self.run_case(422, tolerance_mgL=0)
        for invalid in ([700.], [100.,101.], [-1.], [1001.]):
            self.run_case(400, alternatives_m=invalid)
        self.session.df = self.session.df.iloc[:2]
        self.run_case(400)
        self.session.river_ui.clear()
        self.run_case(400)

    def test_combined_budget_precedes_solves(self):
        self.model.wq_result.params['numerical_diagnostics']['transport_steps_upper_bound'] = 100000
        with patch('backend.scenario_comparison.solve_water_quality') as solve:
            self.run_case(400)
            solve.assert_not_called()

    def test_review_uses_only_current_server_result(self):
        result = self.run_case()
        body = dict(kind='scenario', comparison_id=result['comparison_id'],
                    project_id=None, analysis_revision=self.session.analysis_revision, results_revision=self.rev)
        def select(**changes):
            return self.client.post('/api/agent/context', headers=self.headers, json={**body, **changes})
        self.assertEqual(select(verdict='指定来源').status_code, 422)
        self.assertEqual(select(comparison_id='0'*32).status_code, 409)
        card = select().json()
        self.assertIn(result['verdict'], card['summary'])
        self.assertIn('零负荷', card['excerpt'])
        self.assertEqual(card['selection'], {'comparison_id': result['comparison_id']})
        self.assertTrue(card['source_url'].startswith('/river?'))
        self.run_case(tolerance_mgL=100.)
        self.assertEqual(select().status_code, 409)
        self.assertEqual(self.client.get('/api/agent/context/'+card['id'], headers=self.headers).status_code, 409)
        body['comparison_id'] = self.run_case()['comparison_id']
        fresh = select().json()
        self.session.df.loc[0, 'ammonia_nitrogen'] += .5
        self.assertEqual(self.client.get('/api/agent/context/'+fresh['id'], headers=self.headers).status_code, 409)

    def saved_other_project(self):
        other = Session(id='other-project-session')
        other.df = pd.DataFrame({
            'datetime': pd.date_range('2025-01-02 00:00:00', periods=2, freq='30s'),
            'latitude': 0., 'longitude': [0., 0.00001],
            'ammonia_nitrogen': [7777., 8888.], 'dissolved_oxygen': [1., 2.]})
        other.data_filename = '项目B唯一标记_7777.csv'
        info = repository().write(other, '项目B唯一标记', new=True, bind_session=False)
        return info['id']

    def review_context(self):
        result = self.run_case()
        body = dict(kind='scenario', comparison_id=result['comparison_id'], project_id=None,
                    analysis_revision=self.session.analysis_revision, results_revision=self.rev)
        response = self.client.post('/api/agent/context', headers=self.headers, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    @staticmethod
    def tool_chunk(name, arguments, call_id='tool-call'):
        return NS(choices=[NS(delta=NS(content=None, tool_calls=[NS(index=0, id=call_id,
            function=NS(name=name, arguments=json.dumps(arguments)))]) , finish_reason='tool_calls')])

    @staticmethod
    def text_chunk(text):
        return NS(choices=[NS(delta=NS(content=text, tool_calls=None), finish_reason='stop')])

    def test_scenario_review_blocks_cross_project_tool_before_dispatch(self):
        other_id = self.saved_other_project()
        card = self.review_context()
        entry = resolve_context(self.session, card['id'])
        from backend.agent import loop as agent_loop
        real_execute = agent_loop.execute_tool
        arguments = {'category': 'monitoring_records', 'project_id': other_id}
        for _ in range(2):
            run = AgentRun(self.session.analysis_revision)
            run.question_context = entry
            calls = []
            def spy(name, args, *rest, **kwargs):
                calls.append((name, args))
                return real_execute(name, args, *rest, **kwargs)
            with patch('backend.agent.loop.resolve_api_key', return_value='mock-only'), \
                    patch('backend.agent.loop.OpenAI') as factory, \
                    patch.object(agent_loop, 'execute_tool', side_effect=spy):
                factory.return_value.chat.completions.create.return_value = [
                    self.tool_chunk('read_project_data', arguments, 'read-other')]
                frames = list(run_agent(self.session, '请复核这组情景', run=run))
            self.assertIn('event: error', frames[-1])
            self.assertIn('当前项目数据', frames[-1])
            self.assertEqual([name for name, _ in calls], ['get_data_summary'])
            text = ''.join(frames) + json.dumps(self.session.messages, ensure_ascii=False) \
                + json.dumps(self.session.tool_evidence, ensure_ascii=False)
            self.assertNotIn('项目B唯一标记', text)
            self.assertNotIn('7777', text)
            self.assertFalse(getattr(self.session, '_project_snapshot_cache', {}))
        self.assertEqual(self.session.full_messages, [])

    def test_normal_chat_can_still_read_saved_other_project(self):
        other_id = self.saved_other_project()
        run = AgentRun(self.session.analysis_revision)
        arguments = {'category': 'monitoring_records', 'project_id': other_id}
        from backend.agent import loop as agent_loop
        real_execute = agent_loop.execute_tool
        calls = []
        def spy(name, args, *rest, **kwargs):
            calls.append((name, args))
            return real_execute(name, args, *rest, **kwargs)
        with patch('backend.agent.loop.resolve_api_key', return_value='mock-only'), \
                patch('backend.agent.loop.OpenAI') as factory, \
                patch.object(agent_loop, 'execute_tool', side_effect=spy):
            factory.return_value.chat.completions.create.side_effect = [
                [self.tool_chunk('read_project_data', arguments, 'read-other')],
                [self.text_chunk('已读取指定项目目录。')]]
            frames = list(run_agent(self.session, '读取另一个项目目录。', run=run))
        self.assertIn('"status": "succeeded"', frames[-1])
        self.assertEqual(calls, [('read_project_data', arguments)])
        self.assertIn('项目B唯一标记', json.dumps(self.session.full_messages, ensure_ascii=False))
        self.assertIn('7777', json.dumps(self.session.full_messages, ensure_ascii=False))

    def test_scenario_context_cannot_mix_with_auto_analysis(self):
        card = self.review_context()
        with patch('backend.routers.agent.start_run') as start:
            response = self.client.post('/api/agent/chat', headers=self.headers,
                json={'message': '请开始自动分析。', 'auto': True, 'context_id': card['id']})
        self.assertEqual(response.status_code, 422)
        start.assert_not_called()
        self.assertEqual(self.client.get('/api/agent/context/'+card['id'], headers=self.headers).status_code, 200)
        from fastapi import HTTPException
        from backend.routers.agent import start_run
        with self.assertRaises(HTTPException) as caught:
            start_run(self.session, '自动分析', True, card['id'])
        self.assertEqual(caught.exception.status_code, 422)
        self.assertTrue(self.session.operation_lock.acquire(blocking=False))
        self.session.operation_lock.release()
