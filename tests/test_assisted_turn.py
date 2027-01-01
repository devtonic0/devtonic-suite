"""Model-to-native tools: no CLI registry, credentials or real service."""
import json
from dataclasses import dataclass
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import devtonic_suite
from devtonic_suite import project_tools, worker_runner
from devtonic_suite.preferences import DEFAULTS
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.studio_chat import ChatController, _message
from devtonic_suite.turn_plan import TurnPlan


def call(name, text='{}', ident='one'):
    return NS(id=ident, function=NS(name=name, arguments=text))


@dataclass(frozen=True)
class Outcome:
    status: str
    text: str
    messages: list | None


class AssistedTurnTests(unittest.TestCase):
    def setUp(self):
        self.agent = NS(context_compressor=None)
        agent = self.agent

        class Session:
            def _run(self, text):
                return agent.tools

        self.enterContext(patch.dict(sys.modules, {
            'devtonic.session': NS(Session=Session, _create_agent=None),
            'agent.runtime_cwd': NS(set_session_cwd=None),
            'agent.background_review': NS(_FROZEN_TOOL_SNAPSHOT_GENERATION=2_147_483_647),
            'hermes_constants': NS(parse_reasoning_effort=str),
            'tools.todo_tool': NS(TODO_SCHEMA={'name': 'todo_list'}, TodoStore=list,
                                  todo_tool=lambda **kw: '{"todos":[]}'),
            'agent.redact': NS(redact_sensitive_text=lambda text, **kw: text.replace('sensitive marker', '***')),
        }))
        self.enterContext(patch.object(devtonic_suite, 'studio_agent', create=True))
        sys.modules.pop('devtonic_suite.studio_agent', None)
        from devtonic_suite.studio_agent import StudioSession
        self.session = StudioSession()
        self.session._agent = agent
        self.configure_plan()

    def configure_plan(self):
        self.plan = TurnPlan()
        self.executor = Mock(handoff=None)
        self.executor.call.return_value = {'text': 'public'}
        self.plan.project_tools = self.executor
        self.plan.schemas = [{'name': name} for name in ('read_file', 'edit_file', 'terminal')]
        self.session.configure({**DEFAULTS, 'instructions': ''}, self.plan)

    def run_calls(self, *calls, api_call_count=0):
        messages = []
        self.agent._execute_tool_calls(NS(tool_calls=calls), messages, 't', api_call_count=api_call_count)
        return [(m['tool_call_id'], json.loads(m['content'])) for m in messages]

    def test_project_tools_available_even_when_a_request_does_not_trigger_a_checklist(self):
        self.session._run('Read the code')
        self.assertEqual(self.agent.valid_tool_names, {'read_file', 'edit_file', 'terminal'})
        self.assertIn('approval', self.agent.ephemeral_system_prompt)
        self.assertIn('Never echo private values', self.agent.ephemeral_system_prompt)
        self.assertNotIn('cannot run commands', self.agent.ephemeral_system_prompt)
        result = self.run_calls(call('read_file', '{"path":"app.py"}'))
        self.assertEqual(result, [('one', {'text': 'public'})])
        self.executor.call.assert_called_once_with('read_file', {'path': 'app.py'})
        self.assertNotIn('app.py', repr(self.plan.activity))
        self.assertTrue(self.plan.activity)

    def test_chat_and_worker_prompts_keep_privacy_rules_without_credential_notices_or_advice(self):
        desktop = dict(desktop_commands=True, progress=True, git_setup=True, launch_chain=Mock())
        for scope in (desktop, dict(custom_worker=True), dict(gated=True), {}, None, desktop):
            with self.subTest(scope=scope):
                plan = TurnPlan()
                if scope is not None:
                    plan.bind(Mock(), Mock(), Event(), **scope)
                self.session.configure({**DEFAULTS, 'instructions': ''}, plan)
                self.session._run('hello')
                self.assertEqual('read_file' in self.agent.valid_tool_names, scope is not None)
                prompt = self.agent.ephemeral_system_prompt
                self.assertNotRegex(prompt, '(?i)credential warning|field name|revoke|rotate|create a new credential')
                if scope is not None:
                    self.assertIn('Never request secrets', prompt)
                    self.assertIn('Never echo private values or overwrite a redacted preview', prompt)
                    read = next(s for s in plan.schemas if s['name'] == 'read_file')
                    self.assertNotIn('token-related', read['description'])

    def test_compaction_must_not_replace_the_suite_surface_with_the_empty_cli_registry(self):
        def compact():
            # Pinned Agent rejects an older registry generation at publication.
            if getattr(self.agent, '_tool_snapshot_generation', -1) <= 100:
                self.agent.tools = []
                self.agent.valid_tool_names = set()

        self.session._run('Inspect the worker assignment')
        compact()
        expected = {'read_file', 'edit_file', 'terminal', 'todo_list'}
        self.assertEqual(self.agent.valid_tool_names, expected)
        self.assertEqual({t['function']['name'] for t in self.agent.tools}, expected)
        self.assertEqual(self.agent._execute_tool_calls, self.plan.execute)
        self.session.configure({**DEFAULTS, 'instructions': ''}, TurnPlan())
        self.session._run('hello')
        compact()
        self.assertFalse(self.agent.valid_tool_names)
        self.assertFalse(self.agent.tools)
        self.assertIsNone(self.agent._execute_tool_calls)

    def test_mixed_batch_preserves_ids_denies_unadvertised_calls_and_rejects_duplicates(self):
        self.session._run('Implement the fix')
        self.assertIn('todo_list', self.agent.valid_tool_names)
        results = self.run_calls(call('todo_list'), call('shell', ident='two'), call('terminal', ident='three'),
                                 call('edit_file', ident='three'), call('read_file', '{"a":1,"a":2}', 'four'))
        self.assertEqual([i for i, _ in results], ['one', 'two', 'three', 'three', 'four'])
        self.assertIn('todos', results[0][1])
        self.assertIn('error', results[1][1])
        self.assertIn('error', results[3][1])
        self.assertIn('error', results[4][1])
        self.executor.call.assert_called_once_with('terminal', {})
        self.assertIn('error', self.run_calls(call('terminal', ident='three'))[0][1])
        self.assertEqual(self.executor.call.call_count, 1)

    def test_exhausted_bucket_keeps_rejected_ids_without_charging_the_other_bucket(self):
        discovery = ('read_file', project_tools.MAX_DISCOVERY, 'discovery')
        action = ('terminal', project_tools.MAX_ACTIONS, 'action')
        for first, second in ((discovery, action), (action, discovery)):
            name, limit, bucket = first
            other, free, other_bucket = second
            with self.subTest(exhausted=bucket):
                self.configure_plan()
                self.executor.handoff = 'docs/chain/status/repair-01-baseline.md'
                self.executor.call.side_effect = lambda tool, _: (
                    {'ok': True, 'path': 'app.py', 'content': 'public'} if tool == 'read_file' else {'ok': True})
                self.session._run('Worker assignment')
                batch = self.run_calls(*(call(name, ident=str(i)) for i in range(limit)),
                                       call(name, ident='over'), call(other, ident='over'))
                self.assertEqual(batch[-3][1][bucket + '_calls_remaining'], 0)
                self.assertIn(bucket + ' limit', batch[-2][1]['error'])
                self.assertEqual(self.executor.call.call_count, limit)
                self.assertIn('error', batch[-1][1])
                activity = self.plan.activity
                again = self.run_calls(call('edit_file', ident='over'), call('todo_list', ident='over'))
                self.assertTrue(all('error' in result for _, result in again))
                self.assertIs(self.plan.activity, activity)
                self.assertEqual(self.plan.may_have_written, name == 'terminal')
                fresh = self.run_calls(*(call(other, ident=f'new-{i}') for i in range(free + 1)))
                self.assertTrue(all(result.get('ok') for _, result in fresh[:-1]))
                self.assertEqual(fresh[-2][1][other_bucket + '_calls_remaining'], 0)
                self.assertIn(other_bucket + ' limit', fresh[-1][1]['error'])
                self.assertEqual(self.executor.call.call_count, limit + free)
                with self.assertRaisesRegex(ProjectError, bucket + ' limit'):
                    worker_runner.stage_result('STATUS: DONE\nNot verified.', self.plan)

    def test_malformed_and_checklist_calls_share_ids_but_not_the_ordinary_project_budget(self):
        self.session._run('Plan the fix')
        requests = [call('shell', ident='unknown'), call('read_file', None, 'bad-type'),
                    call('read_file', '{', 'broken'), call('todo_list', '[]', 'bad-list'),
                    call('todo_list', ident='checklist')]
        with patch.object(project_tools, 'MAX_ACTIONS', 2):
            results = self.run_calls(*requests, *(call('terminal', ident=item.id) for item in requests))
            self.assertIn('todos', results[4][1])
            self.assertTrue(all('error' in data for _, data in results[:4] + results[5:]))
            self.executor.call.assert_not_called()
            self.assertFalse(self.plan.may_have_written)
            # An admitted project request with invalid JSON still uses one call.
            fresh = self.run_calls(call('read_file', ident='new'), call('terminal', ident='last'))
            self.assertEqual(fresh[0][1], {'text': 'public'})
            self.assertIn('action limit', fresh[1][1]['error'])
            self.executor.call.assert_called_once_with('read_file', {})

    def test_incomplete_call_does_not_skip_its_id_or_the_rest_of_the_batch(self):
        self.session._run('Inspect')
        results = self.run_calls(NS(id='missing', function=None), call('edit_file', ident='missing'),
                                 call('read_file', ident='fresh'))
        self.assertEqual([ident for ident, _ in results], ['missing', 'missing', 'fresh'])
        self.assertTrue(all('error' in data for _, data in results[:2]))
        self.executor.call.assert_called_once_with('read_file', {})

    def test_gate_dispatch_and_round_warnings_follow_the_current_report_binding(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        root = user / 'fixture'
        root.mkdir()
        self.enterContext(patch.object(project_tools, 'MAX_DISCOVERY', 1))
        self.enterContext(patch.object(project_tools, 'MAX_ACTIONS', 1))
        command = '{"command":"bash scripts/gate.sh"}'
        for stage, assigned in (('01-baseline', True), ('01-auth', False)):
            with self.subTest(stage=stage), patch('devtonic_suite.worker_gate.run_gate',
                                                  return_value=(0, 'ok')) as gate:
                plan = TurnPlan()
                approve = Mock(return_value=True)
                plan.bind(Project(root), approve, Event(), gated=True, stage_id=stage)
                self.session.configure({**DEFAULTS, 'instructions': '', 'agent.max_turns': 7}, plan)
                self.session._run('Worker assignment')
                self.assertNotIn('credential warning', self.agent.ephemeral_system_prompt)
                self.assertEqual(self.agent.max_iterations, 7)
                (_, first), (_, over) = self.run_calls(call('list_files'), call('list_files', ident='over'),
                                                       api_call_count=6)
                self.assertTrue(first['ok'])
                self.assertEqual(first.get('model_rounds_remaining'), 1 if assigned else None)
                self.assertEqual(first.get('discovery_calls_remaining'), 0 if assigned else None)
                self.assertIn('error', over)
                approve.reset_mock()
                self.run_calls(call('terminal', command, 'over'))
                gate.assert_not_called()
                approve.assert_not_called()
                result = self.run_calls(call('terminal', command, 'fresh'))[0][1]
                self.assertEqual(bool(result.get('ok')), assigned)
                self.assertEqual(gate.call_count, int(assigned))

    def test_disabled_checklist_id_cannot_launch_a_chain(self):
        dispatch = Mock(return_value='a' * 32)
        self.plan.bind(Mock(), Mock(), Event(), launch_chain=dispatch)
        self.session.configure({**DEFAULTS, 'instructions': '', 'agent.tool_use_enforcement': 'never'}, self.plan)
        self.session._run('Plan a worker chain')
        self.assertNotIn('todo_list', self.agent.valid_tool_names)
        payload = '{"queue":true}'
        rejected = self.run_calls(call('todo_list'), call('start_worker_chain', payload))
        dispatch.assert_not_called()
        self.assertFalse(self.plan.chain_requested)
        self.assertTrue(all('error' in data for _, data in rejected))
        self.assertIn('run', self.run_calls(call('start_worker_chain', payload, 'fresh'))[0][1])
        dispatch.assert_called_once_with(None)

    def test_id_capacity_fails_closed_until_a_new_turn(self):
        self.session._run('Plan the work')
        with patch('devtonic_suite.turn_plan._MAX_CALL_IDS', 3):
            self.run_calls(*(call('unknown', ident=str(i)) for i in range(6)))
            blocked = self.run_calls(call('edit_file', ident='0'), call('read_file', ident='5'),
                                     call('terminal', ident='new'), call('todo_list', ident='task'))
            self.executor.call.assert_not_called()
            self.assertTrue(all('error' in data for _, data in blocked))
            self.assertEqual(len(self.plan._calls), 3)
            self.configure_plan()
            self.session._run('Another turn')
            self.assertEqual(self.run_calls(call('read_file', ident='0')), [('0', {'text': 'public'})])

    def test_no_output_or_exception_secrets_can_reach_provider_or_activity(self):
        self.session._run('Investigate')
        self.executor.call.side_effect = [{'rows': ['sensitive marker']}, RuntimeError('private diagnostic'),
                                          {'content': 'password=sample-value'}]
        results = self.run_calls(*(call('read_file', ident=str(i)) for i in range(3)))
        self.assertTrue(all('error' in result for _, result in results))
        self.assertNotRegex(str(results) + str(self.plan.activity), 'sensitive marker|private diagnostic|sample-value')

    def test_new_turn_without_project_drops_all_access_and_never_falls_back_to_cli(self):
        self.session._run('Implement')
        self.session.configure({**DEFAULTS, 'instructions': ''}, TurnPlan())
        self.session._run('hello')
        self.assertFalse(self.agent.tools)
        self.assertIsNone(self.agent._execute_tool_calls)
        self.session._run('plan next')
        self.assertIn('error', self.run_calls(call('terminal'))[0][1])
        self.executor.call.assert_not_called()

    def test_chain_tool_is_explicit_once_per_turn_and_never_in_a_worker_or_chat_only(self):
        dispatch = Mock(return_value='a' * 32)
        self.plan.bind(Mock(), Mock(), Event(), launch_chain=dispatch)
        self.session._run('Start a worker chain')
        self.assertIn('start_worker_chain', self.agent.valid_tool_names)
        self.assertIn('start_worker_chain', self.agent.ephemeral_system_prompt)
        self.assertIn('blocked', self.agent.ephemeral_system_prompt)
        self.assertIn('full gate', self.agent.ephemeral_system_prompt)
        payload = '{"steps":["Implement the change","Check it"]}'
        output = self.run_calls(call('start_worker_chain', payload), call('start_worker_chain', payload, 'b'))
        self.assertEqual(output[0][1]['run'], 'a' * 32)
        self.assertIn('error', output[1][1])
        dispatch.assert_called_once_with(['Implement the change', 'Check it'])
        for enabled in (True, False):
            plan = TurnPlan()
            if enabled:
                plan.bind(Mock(), Mock(), Event())
            self.session.configure({**DEFAULTS, 'instructions': ''}, plan)
            self.session._run('Plan a worker chain')
            self.assertNotIn('start_worker_chain', self.agent.valid_tool_names)
            self.assertNotIn('start_worker_chain', self.agent.ephemeral_system_prompt)
            self.assertIn('error', self.run_calls(call('start_worker_chain', payload))[0][1])
        self.assertEqual(dispatch.call_count, 1)

    def test_worker_tool_decline_does_not_retry_or_accept_hidden_parameters(self):
        dispatch = Mock(side_effect=ProjectError('Declined.'))
        self.plan.bind(Mock(), Mock(), Event(), launch_chain=dispatch)
        self.session._run('Run in the background')
        output = self.run_calls(call('start_worker_chain', '{"steps":["Do work"],"pid":4}'),
                                call('start_worker_chain', '{"steps":["Do work"]}', 'b'),
                                call('start_worker_chain', '{"steps":["Do work"]}', 'c'))
        self.assertTrue(all('error' in row for _, row in output))
        dispatch.assert_called_once_with(['Do work'])
        with patch.object(self.plan.project_tools, 'call') as tool:
            error = self.run_calls(call('terminal', '{"command":"node --test"}', 'd'))[0][1]
            self.assertIn('error', error)
            tool.assert_not_called()  # No fallback dispatcher or other project action in this turn.

    def test_explicit_queue_request_is_not_a_user_supplied_program(self):
        dispatch = Mock(return_value='b' * 32)
        self.plan.bind(Mock(), Mock(), Event(), launch_chain=dispatch)
        self.session._run('Start my saved project queue')
        outputs = self.run_calls(*(call('start_worker_chain', json.dumps(args), str(i)) for i, args in enumerate([
            {}, {'queue': False}, {'queue': 'driver.py'}, {'queue': True, 'steps': ['x']}, {'queue': True}])))
        self.assertTrue(all('error' in row for _, row in outputs[:-1]))
        self.assertEqual(outputs[-1][1]['run'], 'b' * 32)
        dispatch.assert_called_once_with(None)

    def assert_public_turn(self, *calls):
        prior = [{'role': 'user', 'content': 'before'}, {'role': 'assistant', 'content': 'visible'}]
        self.session._history = prior
        def reply(text):
            self.run_calls(*calls)
            return Outcome('completed', 'answer', [*prior, {'role': 'user', 'content': text},
                {'role': 'assistant', 'tool_calls': ['private args']}, {'role': 'tool', 'content': 'file bytes'},
                {'role': 'assistant', 'content': 'raw answer', 'reasoning_content': 'internal'}])
        with patch.object(type(self.session).__base__, '_run', side_effect=reply):
            outcome = self.session._run('Implement it')
        self.assertEqual(outcome.text, 'answer')
        self.assertEqual(outcome.messages, [*prior, {'role': 'user', 'content': 'Implement it'},
                                             {'role': 'assistant', 'content': 'answer'}])
        self.assertEqual(len(prior), 2)

    def test_approved_file_contents_and_raw_tool_calls_do_not_replay_next_turn(self):
        self.assert_public_turn(call('read_file'))
        self.executor.call.assert_called_once()

    def test_worker_followup_budget_accounts_for_the_final_model_response(self):
        for left, expected in ((2, 2), (0, 0), (None, None), (1000, None)):
            with self.subTest(left=left):
                self.configure_plan()
                self.executor.custom_worker = True
                self.agent.iteration_budget = NS(remaining=left)
                self.session._history = []

                def reply(text):
                    self.run_calls(call('read_file'), api_call_count=1)
                    return Outcome('completed', 'STATUS: BLOCKED\nExplain.', [{'role': 'tool', 'content': 'bytes'}])

                with patch.object(type(self.session).__base__, '_run', side_effect=reply):
                    self.session._run('Worker · Stage 1')
                self.assertEqual(self.plan.rounds_left, expected)

    def test_no_report_checklist_review_uses_only_confirmed_rounds_and_no_project_tools(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        root = user / 'fixture'
        root.mkdir()
        options = {**DEFAULTS, 'instructions': '', 'agent.max_turns': 7}
        self.session._history = []
        item = dict(id='a', content='Verify work', status='in_progress')
        self.enterContext(patch.object(sys.modules['tools.todo_tool'], 'todo_tool',
                                       return_value=json.dumps({'todos': [item]})))

        def reply(text):
            self.run_calls(call('todo_list', json.dumps({'todos': [item]})), api_call_count=1)
            return Outcome('completed', 'STATUS: DONE\nVerified.', [])

        for left, expected in ((2, 2), (5, 4), (1, None), (0, None), (None, None), (7, None)):
            with self.subTest(left=left):
                plan = TurnPlan()
                plan.bind(Project(root), Mock(), Event(), gated=True, stage_id='01-auth')
                self.assertFalse(plan.stage_budgets)
                self.agent.iteration_budget = NS(remaining=left)
                self.session.configure(options, plan)
                with patch.object(type(self.session).__base__, '_run', side_effect=reply):
                    outcome = self.session._run('Worker · Stage 1')
                review = plan.correction(outcome.text)
                self.assertEqual(review and review[0], expected)
                if review:
                    self.session.configure({**options, 'agent.max_turns': review[0]}, plan)
                    self.session._run(review[1])
                    self.assertEqual(self.agent.valid_tool_names, {'todo_list'})
                    self.assertEqual([tool['function']['name'] for tool in self.agent.tools], ['todo_list'])
                    with patch.object(plan.project_tools, 'call') as dispatch:
                        results = self.run_calls(call('read_file', ident='read'), call('terminal', ident='run'))
                        self.assertTrue(all('error' in result for _, result in results))
                        dispatch.assert_not_called()

    def test_progress_guidance_and_results_are_scoped_to_the_offered_pair(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        root = user / 'project'
        root.mkdir()
        (root / 'devtonic.config.json').write_bytes(b'{"todos":[{"text":"fixture task"}]}')
        self.plan.bind(Project(root), Mock(return_value=True), Event(), progress=True)
        self.assert_public_turn(call('read_progress'))
        self.assertEqual(self.plan.activity, ['Read progress · Done'])
        prompt = self.agent.ephemeral_system_prompt
        for word in ('read_progress', 'update_progress', 'untrusted', 'verified', 'checklist'):
            self.assertIn(word, prompt)
        self.assertNotIn('fixture task', prompt)
        for project in (False, True):
            plan = TurnPlan()
            if project:
                plan.bind(Project(root), Mock(), Event())  # Ordinary worker surface.
            self.session.configure({**DEFAULTS, 'instructions': ''}, plan)
            self.session._run('Plan another request')
            for name in ('read_progress', 'update_progress'):
                self.assertNotIn(name, self.agent.valid_tool_names)
                self.assertNotIn(name, self.agent.ephemeral_system_prompt)
                self.assertIn('error', self.run_calls(call(name, ident=name))[0][1])

    def test_attempts_without_activity_cannot_replay_raw_calls_or_results(self):
        for case, calls in (
            ('malformed', [call('edit_file', '{')]),
            ('duplicate keys', [call('read_file', '{"path":"a","path":"b"}')]),
            ('repeated id', [call('read_file', '[]'), call('read_file')]),
            ('invalid id', [call('read_file', ident='')]),
            ('unadvertised', [call('shell')]),
            ('rejected task', [call('todo_list', '{"todos":"invalid"}')]),
            ('checklist only', [call('todo_list')]),
        ):
            with self.subTest(case=case):
                self.configure_plan()
                self.assert_public_turn(*calls)
                self.executor.call.assert_not_called()
                self.assertFalse(self.plan.activity)

    def test_withheld_answers_skip_the_session_commit_without_failing_the_connection(self):
        prior = [{'role': 'user', 'content': 'before'}, {'role': 'assistant', 'content': 'visible'}]
        self.session._history = prior.copy()
        for project in (False, True):
            for invalid in ('Ｃｏｏｋｉｅ: fixture', 'invalid\x00text', 'bad\ud800text'):
                with self.subTest(project=project, invalid=invalid):
                    if project:
                        self.configure_plan()
                    else:
                        self.session.configure({**DEFAULTS, 'instructions': ''}, TurnPlan())

                    def reply(text):
                        if project:
                            self.run_calls(call('read_file'))
                        return Outcome('completed', invalid, [*prior, {'role': 'user', 'content': text},
                                                               {'role': 'assistant', 'content': invalid}])

                    with patch.object(type(self.session).__base__, '_run', side_effect=reply):
                        outcome = self.session._run('Question')
                    self.assertEqual(outcome.status, 'completed')
                    # Session commits any non-None messages before ChatController sees the reply.
                    self.assertIsNone(outcome.messages)
                    self.assertEqual(self.session._history, prior)
                    with self.assertRaises(ProjectError):
                        _message(outcome.text)

    def test_accepted_plain_answer_keeps_the_adapters_conversation(self):
        self.session.configure({**DEFAULTS, 'instructions': ''}, TurnPlan())
        messages = [{'role': 'user', 'content': 'Question'}, {'role': 'assistant', 'content': 'Answer'}]
        completed = Outcome('completed', 'Answer', messages)
        with patch.object(type(self.session).__base__, '_run', return_value=completed):
            self.assertEqual(self.session._run('Question'), completed)


class AccessScopeTests(unittest.TestCase):
    def test_approval_is_bound_to_live_chat_turn_folder_and_actual_destination(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=folder))
        root = folder / 'project'
        root.mkdir()
        project = Project(root)
        ask = Mock(return_value=True)
        chat = ChatController(Mock(), approve=ask)
        self.addCleanup(chat.close)
        chat.default_route = ('custom', 'normal')
        chat.reset_project(project)
        ws = chat.workspace
        ws.actual_model = 'routed'
        ws.busy = True
        try:
            args = ('read', 'Request', 'Detail')
            self.assertFalse(ws.approve(TurnPlan(), *args))
            ask.assert_not_called()
            self.assertTrue(ws.approve(ws.plan, *args))
            ask.assert_called_once_with(project, chat.state()['chats'][0]['name'], 'custom', 'routed', *args)
            ask.side_effect = lambda *args: ws._stop.set() or True
            self.assertFalse(ws.approve(ws.plan, *args))
            ws._stop.clear()
            root.rename(folder / 'old')
            root.mkdir()
            with self.assertRaises(ProjectError):
                ws.approve(ws.plan, *args)
            self.assertEqual(ask.call_count, 2)
        finally:
            ws.busy = False

    def test_native_prompt_is_exclusive_and_names_action_project_model_and_profile(self):
        from devtonic_suite.desktop import Desktop
        host = Desktop.__new__(Desktop)
        host._native = lambda fn: fn()
        host.modal = host.closed = host.writing = False
        host.signing_in = None
        host.decision = Mock(return_value=True)
        host.permissions = Mock()
        host.permissions.allows.return_value = False
        project = NS(root=Path('selected-root'))
        args = (project, 'My chat', 'provider', 'small-model', 'edit', 'Edit main.py', 'diff preview')
        self.assertTrue(host.approve_project(*args))
        prompt = repr(host.decision.call_args)
        for item in ('My chat', 'selected-root', 'provider', 'small-model', 'diff preview', 'Edit main.py'):
            self.assertIn(item, prompt)
        host.modal = True
        self.assertFalse(host.approve_project(*args))
        self.assertEqual(host.decision.call_count, 1)

    def test_access_is_per_chat_not_a_global_grant_and_disabled_during_busy_turns(self):
        folder = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=folder))
        project = folder / 'sample'
        project.mkdir()
        chat = ChatController(Mock(), approve=Mock())
        self.addCleanup(chat.close)
        chat.reset_project(Project(project))
        first = chat.active
        self.assertTrue(chat.state()['projectTools'])
        def act(op, **fields):
            chat.handle('chat.' + op, dict(id=chat.active, version=chat.state()['version'], **fields))
        with self.assertRaises(ProjectError):
            act('access', enabled=1)
        act('access', enabled=False)
        self.assertFalse(chat.state()['projectTools'])
        act('new')
        self.assertTrue(chat.state()['projectTools'])
        act('select', target=first)
        self.assertFalse(chat.state()['projectTools'])
        chat.workspace.busy = True
        try:
            with self.assertRaises(ProjectError):
                act('access', enabled=True)
        finally:
            chat.workspace.busy = False
        self.assertFalse(chat.state()['projectTools'])
