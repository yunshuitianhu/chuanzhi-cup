"""Run the real loop/progress with SDK, scientific tools and bundle I/O stubbed.

This tests completion control and citation wiring, not HTTP, LLM behavior or
scientific correctness. Isolated module names avoid replacing production imports.
"""
import ast
import importlib.util
import json
import math
from uuid import uuid4
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from water_quality_mcp.src.water_quality_mcp.rag_retrieval import compact_tool_result


def chunk(text=None, name=None, args='{}'):
    calls = [NS(index=0,id='test-call',function=NS(name=name,arguments=args))] if name else None
    return NS(choices=[NS(delta=NS(content=text,tool_calls=calls),finish_reason='tool_calls' if name else 'stop')])


def outcome(ok=True, ident='Q07_受控.md_0'):
    return json.dumps({'ok':ok,'data':{'检索结果':[{'标题':'Q07受控，非实测',
        '证据片段':[{'证据ID':ident,'原文':'2018年DO为0 mg/L。'}]}]} if ok else None,
        'error':None if ok else '模拟接口超时','skipped':False},ensure_ascii=False)


def load_loop():
    prefix = '_q07_loop_component'
    packages = {name:ModuleType(name) for name in (prefix, prefix+'.agent')}
    packages[prefix].__path__ = [str(ROOT/'backend')]
    packages[prefix+'.agent'].__path__ = [str(ROOT/'backend/agent')]
    tools = ModuleType(prefix+'.agent.tools')
    tools.SYSTEM_PROMPT_AUTO = tools.SYSTEM_PROMPT_CHAT = '受控组件测试'
    tools.TOOLS = []
    tools.ANALYSIS_CARD_TOOLS = {'get_analysis_card_catalog','submit_analysis_cards'}
    # Keep the pure prerequisite planner real while scientific execution stays stubbed.
    tree = ast.parse((ROOT/'backend/agent/tools.py').read_text(encoding='utf-8'))
    pure = ast.Module(body=[node for node in tree.body if isinstance(node, ast.FunctionDef)
                           and node.name == 'report_prerequisites'], type_ignores=[])
    namespace = {}
    exec(compile(pure, '<report-prerequisite-planner>', 'exec'), namespace)
    tools.report_prerequisites = namespace['report_prerequisites']
    tools.execute_tool = MagicMock()
    tools.truncate = lambda name, text: compact_tool_result(text) if name=='search_treatment_cases' else text
    evidence = ModuleType(prefix+'.report_evidence')
    evidence.utc_now = lambda:'controlled-time'
    evidence.capture_tool = lambda name,args,raw,started: {'name':name,'arguments':args,'output':raw}
    evidence.build_bundle = lambda session,traces,run_id: {'tools':traces}
    cards = ModuleType(prefix+'.analysis_cards')
    cards.CARD_VERSION = 'analysis-cards-v1'
    cards.attach_cards = lambda session,bundle: bundle  # Q15 actual integration has its own regressions.
    codec = ModuleType(prefix+'.project_codec')
    codec._scrubber = lambda: (lambda text:text)
    sdk = ModuleType('openai')
    sdk.OpenAI = MagicMock()
    http = ModuleType('httpx')
    http.Timeout = MagicMock()
    quality = ModuleType('water_quality_mcp.src.water_quality_mcp.data_quality')
    quality.measurement_error = lambda df: None
    modules = {**packages, tools.__name__:tools, evidence.__name__:evidence,codec.__name__:codec,cards.__name__:cards,
        'openai':sdk,'httpx':http,quality.__name__:quality}
    with patch.dict(sys.modules,modules):
        spec = importlib.util.spec_from_file_location(prefix+'.agent.loop',ROOT/'backend/agent/loop.py')
        loop = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loop)
    return loop


class LoopCompletionComponentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.loop = load_loop()

    def setUp(self):
        self.session = NS(analysis_revision=1,results_revision=1,agent_run=None,analysis_status='idle',
            analysis_done=False,analysis_steps={},tool_evidence={},data_identity={'kind':'synthetic'},
            full_messages=[],messages=[],df=None,video_frames=[],black_spots=None)

    def run_sequence(self, sequence, tool_result=None, dispatch=None, auto=False):
        with patch.object(self.loop,'resolve_api_key',return_value='mock-only'), \
                patch.object(self.loop,'OpenAI') as factory, \
                patch.object(self.loop,'execute_tool',side_effect=dispatch,
                    return_value=(tool_result or outcome(),False)):
            factory.return_value.chat.completions.create.side_effect = sequence
            frames = list(self.loop.run_agent(self.session,'Q07受控问题',auto=auto))
            factory.return_value.close.assert_called_once()
        return frames

    def test_scenario_review_uses_summary_never_enterprise_or_model_writes(self):
        for answer, expected in [(chunk(text='无法区分，请复测。'), 'done'),
                                 (chunk(name='run_hydrodynamic_simulation'), 'error'),
                                 (chunk(text=' '), 'error')]:
            run = self.loop.AgentRun(1, False)
            run.question_context = {'public':{'kind':'scenario','summary':'零负荷也符合。'},
                                    'payload':{'comparison':{'matched':5}}}
            with patch.object(self.loop,'resolve_api_key',return_value='mock-only'), \
                    patch.object(self.loop,'OpenAI') as factory, \
                    patch.object(self.loop,'execute_tool',return_value=(outcome(),False)) as dispatch:
                factory.return_value.chat.completions.create.return_value = [answer]
                frames = list(self.loop.run_agent(self.session,'预测污染源是哪家企业',run=run))
                self.assertIn('event: '+expected, frames[-1])
                self.assertEqual([call.args[0] for call in dispatch.call_args_list], ['get_data_summary'])
                self.assertIn('零负荷也符合', ''.join(frames))

    def test_scenario_review_skips_generic_overview_sections(self):
        run = self.loop.AgentRun(1, False)
        run.question_context = {'public':{'kind':'scenario','summary':'零负荷也符合。'},
                                'payload':{'comparison':{'matched':5}}}
        with patch.object(self.loop,'resolve_api_key',return_value='mock-only'), \
                patch.object(self.loop,'OpenAI') as factory, \
                patch.object(self.loop,'execute_tool',return_value=(outcome(),False)) as dispatch:
            factory.return_value.chat.completions.create.return_value = [
                chunk(text='零负荷与当前源均在容限内，需扩大采样时空范围复核。')]
            frames = list(self.loop.run_agent(self.session,'请分析这段河道的污染情况',run=run))
            self.assertIn('"status": "succeeded"',frames[-1])
            self.assertNotIn('本轮说明尚未完整覆盖',''.join(frames))
            messages = factory.return_value.chat.completions.create.call_args.kwargs['messages']
            self.assertNotIn('## 河道污染情况',messages[0]['content'])
            self.assertEqual([call.args[0] for call in dispatch.call_args_list],['get_data_summary'])

    def test_nonempty_project_id_blocked_only_in_scenario_review(self):
        argument=json.dumps({'category':'monitoring_records','project_id':'f'*32})
        run = self.loop.AgentRun(1, False)
        run.question_context = {'public':{'kind':'scenario','summary':'零负荷也符合。'},
                                'payload':{'comparison':{'matched':5}}}
        with patch.object(self.loop,'resolve_api_key',return_value='mock-only'), \
                patch.object(self.loop,'OpenAI') as factory, \
                patch.object(self.loop,'execute_tool',return_value=(outcome(),False)) as dispatch:
            factory.return_value.chat.completions.create.return_value = [
                chunk(name='read_project_data',args=argument)]
            frames = list(self.loop.run_agent(self.session,'复核这个情景',run=run))
            self.assertIn('event: error',frames[-1])
            self.assertIn('当前项目数据',frames[-1])
            self.assertEqual([call.args[0] for call in dispatch.call_args_list],['get_data_summary'])
        self.session = NS(analysis_revision=1,results_revision=1,agent_run=None,analysis_status='idle',
            analysis_done=False,analysis_steps={},tool_evidence={},data_identity={'kind':'synthetic'},
            full_messages=[],messages=[],df=None,video_frames=[],black_spots=None)
        normal_run = self.loop.AgentRun(1, False)
        with patch.object(self.loop,'resolve_api_key',return_value='mock-only'), \
                patch.object(self.loop,'OpenAI') as factory, \
                patch.object(self.loop,'execute_tool',return_value=(outcome(),False)) as dispatch:
            factory.return_value.chat.completions.create.side_effect = [
                [chunk(name='read_project_data',args=argument)],[chunk(text='已读取指定项目目录。')]]
            frames = list(self.loop.run_agent(self.session,'读取另一个项目',run=normal_run))
            self.assertIn('"status": "succeeded"',frames[-1])
            self.assertEqual([call.args[0] for call in dispatch.call_args_list],['read_project_data'])
            self.assertEqual(dispatch.call_args_list[0].args[1], json.loads(argument))

    def test_unknown_citation_does_not_commit_success(self):
        frames = self.run_sequence([[chunk(name='search_treatment_cases')],
            [chunk(text='结论[证据ID:伪造.md_9]')]])
        self.assertIn('event: error',frames[-1])
        self.assertFalse(any(m['role']=='assistant' for m in self.session.messages))
        self.assertFalse(any('event: done' in f for f in frames))

    def test_wrong_concentration_with_valid_id_cannot_commit(self):
        frames = self.run_sequence([[chunk(name='search_treatment_cases')],
            [chunk(text='2018年DO为99 mg/L[证据ID:Q07_受控.md_0]')]])
        self.assertIn('event: error', frames[-1])
        self.assertIn('溶解氧', frames[-1])
        self.assertFalse(any(m['role']=='assistant' for m in self.session.messages))
        self.assertFalse(any('event: done' in f for f in frames))

    def test_valid_current_citation_commits(self):
        frames = self.run_sequence([[chunk(name='search_treatment_cases')],
            [chunk(text='2018年DO为0[证据ID:Q07_受控.md_0]，同期未知。')]])
        self.assertIn('"status": "succeeded"',frames[-1])
        self.assertIn('evidence',self.session.messages[-1])

    def test_old_chat_citation_requires_current_retrieval(self):
        self.session.full_messages = [{'role':'assistant','content':'旧引用[证据ID:Q07_受控.md_0]'}]
        frames = self.run_sequence([[chunk(text='沿用[证据ID:Q07_受控.md_0]')]])
        self.assertIn('event: error',frames[-1])
        self.assertEqual(len(self.session.full_messages),1)

    def test_failed_interface_cannot_be_a_complete_chat(self):
        def dispatch(*args,**kwargs):
            return outcome(ok=False),True
        frames = self.run_sequence([[chunk(name='search_treatment_cases')],
            [chunk(text='接口超时，未取得证据，请稍后重试。')]],dispatch=dispatch)
        self.assertIn('"status": "partial"',frames[-1])
        self.assertTrue(self.session.messages[-1]['incomplete'])
        self.assertNotIn('evidence',self.session.messages[-1])

    def test_partial_answer_stays_visible_but_not_in_next_model_context(self):
        previous=[{'role':'user','content':'上一轮已完成的问题'},{'role':'assistant','content':'上一轮完整回答'}]
        self.session.full_messages=list(previous)
        self.run_sequence([[chunk(name='get_data_summary')],[chunk(text='未完整核验的受控回答')]],
            dispatch=lambda *a,**kw:(outcome(ok=False),True))
        self.assertEqual(self.session.agent_run.status,'partial')
        self.assertTrue(self.session.messages[-1]['incomplete'])
        self.assertEqual(self.session.full_messages,previous)

    def test_failed_auto_answer_cannot_reappear_as_verified_assistant_history(self):
        self.run_sequence([[chunk(name='get_data_summary')],[chunk(text='受控失败正文')]],
            dispatch=lambda *a,**kw:(outcome(ok=False),True),auto=True)
        self.assertEqual(self.session.agent_run.status,'failed')
        self.assertTrue(self.session.messages[-1]['incomplete'])
        self.assertEqual(self.session.full_messages,[])
        with patch.object(self.loop,'resolve_api_key',return_value='mock-only'),patch.object(self.loop,'OpenAI') as factory:
            factory.return_value.chat.completions.create.return_value=[chunk(text='重新核对当前数据')]
            list(self.loop.run_agent(self.session,'普通追问'))
            context=factory.return_value.chat.completions.create.call_args.kwargs['messages']
        self.assertFalse(any(m.get('content')=='受控失败正文' for m in context))

    def test_failed_interface_does_not_allow_data_inside_failed_wrapper(self):
        def dispatch(*args,**kwargs):
            return outcome().replace('"ok": true','"ok": false'),True
        frames = self.run_sequence([[chunk(name='search_treatment_cases')],
            [chunk(text='引用[证据ID:Q07_受控.md_0]')]],dispatch=dispatch)
        self.assertIn('event: error',frames[-1])

    def test_internal_report_references_join_actual_bundle(self):
        def dispatch(*args,**kwargs):
            self.session.tool_evidence['report_treatment_cases'] = json.dumps(json.loads(outcome())['data'])
            return json.dumps({'ok':True,'data':'历史资料[证据ID:Q07_受控.md_0]'}),False
        frames = self.run_sequence([[chunk(name='generate_final_report')],
            [chunk(text='历史资料[证据ID:Q07_受控.md_0]')]],dispatch=dispatch)
        self.assertIn('"status": "succeeded"',frames[-1])
        traces = self.session.messages[-1]['evidence']['tools']
        self.assertTrue(any(t['arguments'].get('via')=='generate_final_report' for t in traces))

    def test_plain_answer_unverified_text_never_streamed_or_stored(self):
        # 普通 AI 问答：未知引用/浓度不符/失败/取消时都不发出任何 delta 或未验正文，历史不写入。
        import random, string
        # 标记含非十六进制字符，避免随机 run_id 中的十六进制串巧合命中。
        uniq = ''.join(random.choice('ghjkpqrstvwxyzXYZ') for _ in range(8))
        cases = [(f'结论{uniq}[证据ID:伪造.md_9]', f'结论{uniq}'),
                 (f'2018年DO为99 mg/L[证据ID:Q07_受控.md_0]', 'DO为99'),
                 (f'2018年DO为99 mg/L[证据ID:Q07_受控.md_0]', '99 mg/L'),
                 (f'先读一下资料再答{uniq}[证据ID:伪造.md_7]', f'先读一下资料再答{uniq}')]
        for text, marker in cases:
            self.setUp()
            frames = self.run_sequence([[chunk(name='search_treatment_cases')], [chunk(text=text)]])
            self.assertIn('event: error', frames[-1])
            self.assertFalse(any(f.startswith('event: delta\n') for f in frames), frames)
            # 只对 error 帧的 data.message 断言（整帧 JSON 含随机 run_id，可能巧合出现数字），且标记避开十六进制。
            error_messages = []
            for f in frames:
                if f.startswith('event: error\n'):
                    payload = json.loads(f.split('data: ', 1)[1].strip())
                    error_messages.append(payload.get('message', ''))
            self.assertTrue(error_messages)
            self.assertFalse(any(marker in msg for msg in error_messages), (marker, error_messages))
            self.assertFalse(any(marker in json.dumps(m, ensure_ascii=False) for m in self.session.messages), marker)
            self.assertFalse(any(m.get('role') == 'assistant' for m in self.session.messages))
            self.assertEqual(self.session.full_messages, [])

    def test_plain_answer_intermediate_tool_chunk_text_dropped_from_context(self):
        frames = self.run_sequence([[chunk(text='未验中间正文', name='search_treatment_cases')],
                                    [chunk(text='2018年DO为0[证据ID:Q07_受控.md_0]，同期未知。')]])
        self.assertIn('"status": "succeeded"', frames[-1])
        joined = ''.join(frames)
        self.assertNotIn('未验中间正文', joined)
        stored = json.dumps(self.session.full_messages, ensure_ascii=False)
        self.assertNotIn('未验中间正文', stored)
        # 成功历史里工具调用轮 content 为 null（不经中间正文进入后续模型上下文）
        tool_turns = [m for m in self.session.full_messages if m.get('tool_calls')]
        self.assertEqual(len(tool_turns), 1)
        self.assertIsNone(tool_turns[0]['content'])
        # 成功最终回答仍按引用校验通过后发出一次完整 delta 并写入完整上下文
        deltas = [f for f in frames if f.startswith('event: delta\n')]
        self.assertEqual(len(deltas), 1)
        self.assertIn('2018年DO为0', deltas[0])
        self.assertIn('evidence', self.session.messages[-1])

    def test_plain_answer_cancel_mid_stream_leaks_no_delta(self):
        from backend.agent.progress import AgentStopped
        class StopStream:
            def __iter__(self):
                yield NS(choices=[NS(delta=NS(content='未验前半段', tool_calls=None), finish_reason=None)])
                run.request_stop()
                yield NS(choices=[NS(delta=NS(content='不应出现', tool_calls=None), finish_reason='stop')])
        from backend.agent.progress import AgentRun as _AR
        run = _AR(1, False)
        class StopStream2:
            def __iter__(self_inner):
                yield NS(choices=[NS(delta=NS(content='未验前半段', tool_calls=None), finish_reason=None)])
                run.request_stop()
                yield NS(choices=[NS(delta=NS(content='不应出现', tool_calls=None), finish_reason='stop')])
        with patch.object(self.loop,'resolve_api_key',return_value='mock-only'), patch.object(self.loop,'OpenAI') as factory:
            factory.return_value.chat.completions.create.side_effect = [StopStream2()]
            frames = list(self.loop.run_agent(self.session, '受控取消提问', run=run))
            factory.return_value.close.assert_called_once()
        self.assertFalse(any(f.startswith('event: delta\n') for f in frames))
        self.assertNotIn('未验前半段', ''.join(frames))
        self.assertIn('"status": "cancelled"', frames[-1])
        self.assertFalse(any(m.get('role') == 'assistant' for m in self.session.messages))

    def test_model_exception_has_error_and_no_complete_answer(self):
        frames = self.run_sequence([TimeoutError('simulated timeout')])
        self.assertIn('event: error',frames[-1])
        self.assertEqual(self.session.agent_run.status,'failed')
        self.assertFalse(any(m['role']=='assistant' for m in self.session.messages))


class ToolParameterComponentTests(unittest.TestCase):
    def test_real_dispatch_rejects_invalid_top_k_before_execution(self):
        # Compile only the existing validator and exact RAG tool specification;
        # the unavailable scientific tool dependencies are outside this unit.
        tree = ast.parse((ROOT/'backend/agent/tools.py').read_text(encoding='utf-8-sig'))
        helper = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_tool')
        validator = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_dispatch_validated')
        specs = next(n.value for n in tree.body if isinstance(n,ast.AnnAssign) and getattr(n.target,'id','')=='TOOLS')
        rag = next(n for n in specs.elts if isinstance(n,ast.Call) and isinstance(n.args[0],ast.Constant)
            and n.args[0].value=='search_treatment_cases')
        ns = {'json':json,'math':math,'_execute_tool':MagicMock(return_value=('{}',False))}
        exec(compile(ast.Module(body=[helper,validator],type_ignores=[]),'<real tool validator>','exec'),ns)
        ns['TOOLS'] = [eval(compile(ast.Expression(rag),'<real RAG spec>','eval'),ns)]
        for value in (0,-1,11,True,1.5,'2'):
            raw,failed = ns['_dispatch_validated']('search_treatment_cases',{'query':'Q07','top_k':value},None)
            self.assertTrue(failed,(value,raw))
        ns['_execute_tool'].assert_not_called()
        raw,failed = ns['_dispatch_validated']('search_treatment_cases',{'query':'Q07','top_k':2},None)
        self.assertFalse(failed)


class ReferenceBundleComponentTests(unittest.TestCase):
    def build(self, cases):
        tree = ast.parse((ROOT/'backend/report_evidence.py').read_text(encoding='utf-8-sig'))
        function = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='build_bundle')
        ns = {'_data':lambda trace:json.loads(trace['output'])['data'],
            'fingerprints':lambda session:{},'uuid4':uuid4,'utc_now':lambda:'component-time',
            'VERSION':'component-test','EVIDENCE_VERSION':'component-test'}
        exec(compile(ast.Module(body=[function],type_ignores=[]),'<real bundle function>','exec'),ns)
        session = NS(df=None,data_identity={'kind':'synthetic'},data_filename='受控.csv',target_water_class='V')
        trace = {'id':'component-trace','name':'search_treatment_cases','status':'succeeded',
            'output':json.dumps({'data':{'检索结果':cases}})}
        return ns['build_bundle'](session,[trace],'component-run')

    def test_null_cases_and_snippets_do_not_crash_completed_bundle(self):
        self.assertEqual(self.build(None)['references'],[])
        refs = self.build([{'标题':'受控','证据片段':None}])['references']
        self.assertEqual(refs[0]['evidence_ids'],[])

    def test_only_literal_string_ids_are_saved(self):
        refs = self.build([{'证据片段':[{'证据ID':None},{'证据ID':'Q07_受控.md_0'}]}])['references']
        self.assertEqual(refs[0]['evidence_ids'],['Q07_受控.md_0'])


if __name__=='__main__':
    unittest.main()
