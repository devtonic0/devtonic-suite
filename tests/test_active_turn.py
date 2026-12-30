"""Current-turn public tasks and environment requests, no real keys or processes."""
import json
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import devtonic_suite
from devtonic_suite.preferences import DEFAULTS
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.turn_plan import TurnPlan


class StudioPlanTests(unittest.TestCase):
    def test_reused_agent_sees_only_this_turns_store_even_when_planning_is_off(self):
        agent = NS(_todo_store=[], context_compressor=None)
        agent._hydrate_todo_store = lambda history: agent._todo_store.extend(history)
        history = []

        class Session:
            def _run(self, text):
                # The pinned turn context restores an empty store from earlier tool results.
                if history and not agent._todo_store:
                    agent._hydrate_todo_store(history)

        def todo_tool(*, store, todos):
            store[:] = todos
            return json.dumps({'todos': store})

        modules = {
            'devtonic.session': NS(Session=Session, _create_agent=None),
            'agent.background_review': NS(_FROZEN_TOOL_SNAPSHOT_GENERATION=2_147_483_647),
            'agent.runtime_cwd': NS(set_session_cwd=None),
            'hermes_constants': NS(parse_reasoning_effort=str),
            'tools.todo_tool': NS(TODO_SCHEMA={'name': 'todo_list'}, TodoStore=list, todo_tool=todo_tool),
            'agent.redact': NS(redact_sensitive_text=lambda text, **kwargs: text),
        }
        with patch.dict(sys.modules, modules), patch.object(devtonic_suite, 'studio_agent', create=True):
            sys.modules.pop('devtonic_suite.studio_agent', None)
            from devtonic_suite.studio_agent import StudioSession

            session = StudioSession()
            session._agent = agent
            first = TurnPlan()
            session.configure({**DEFAULTS, 'instructions': ''}, first)
            session._run('Plan the work')
            row = {'id': '1', 'content': 'Inspect inputs', 'status': 'pending'}
            call = NS(id='call', function=NS(name='todo_list', arguments=json.dumps({'todos': [row]})))
            messages = []
            agent._execute_tool_calls(NS(tool_calls=[call]), messages, 'fixture')
            history.extend(json.loads(messages[0]['content'])['todos'])
            self.assertEqual(first.rows, [row])
            with self.subTest(mode='current'):
                self.assertIs(agent._todo_store, first.store)
                self.assertEqual(agent._todo_store, first.rows)

            for mode in ('never', 'always'):
                with self.subTest(mode=mode):
                    previous = agent._todo_store
                    plan = TurnPlan()
                    session.configure({**DEFAULTS, 'instructions': '', 'agent.tool_use_enforcement': mode}, plan)
                    session._run('Plan something else')
                    self.assertFalse(agent._todo_store)
                    self.assertIs(agent._todo_store, plan.store)
                    self.assertIsNot(agent._todo_store, previous)
                    names = ['todo_list'] if mode == 'always' else []
                    self.assertEqual([tool['function']['name'] for tool in agent.tools], names)
                    self.assertEqual(agent.valid_tool_names, set(names))
                    self.assertEqual(agent._execute_tool_calls, plan.execute if mode == 'always' else None)
                    self.assertFalse(plan.rows)
                    self.assertEqual(first.rows, [row])


class ActiveTurnTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        folder = self.home / 'project'
        folder.mkdir()
        self.session = Mock()
        self.chat = ChatController(Mock(return_value=self.session))
        self.addCleanup(self.chat.close)
        self.chat.configure({'suite.env_prompts': True, 'suite.env_target': '.env.local'})
        self.chat.default_route = ('custom', 'one')
        self.chat.reset_project(Project(folder))

    def act(self, action, **args):
        if action in ('send', 'resume'):
            args.update(provider='custom', model='one')
        self.chat.handle('chat.' + action, {**args, 'id': self.chat.active, 'version': self.chat.state()['version']})

    def drain(self):
        deadline = monotonic() + 3
        while self.chat.workspace.busy:
            self.assertLess(monotonic(), deadline)
            self.chat.tick()
            sleep(.004)
        return self.chat.state()

    def test_live_plan_reset_is_per_execution_not_enqueue_and_preserves_prior_chat(self):
        release = Event()
        self.addCleanup(release.set)
        self.session.ask.side_effect = lambda _: release.wait(3) and 'done'
        self.act('send', text='check three things')
        first = self.chat.active
        plan = self.chat.workspace.plan
        plan.rows = [{'id': '1', 'content': 'First check', 'status': 'in_progress'}]
        self.assertTrue(self.chat.tick())
        self.act('send', text='next')
        self.assertEqual(self.chat.state()['plan'], plan.rows)
        self.act('remove', index=0)
        release.set()
        self.assertEqual(self.drain()['plan'], plan.rows)
        self.act('new')
        self.assertFalse(self.chat.state()['plan'])
        self.act('select', target=first)
        self.assertEqual(self.chat.state()['plan'], plan.rows)
        self.act('send', text='unrelated')
        self.assertFalse(self.drain()['plan'])

    def test_visible_request_pauses_before_the_next_dispatch_and_is_not_replayed(self):
        self.session.ask.side_effect = ['Configure this project.\nDEVTONIC_SECRET_REQUEST: EXAMPLE_API_KEY\n'
                                        'DEVTONIC_SECRET_REQUEST: EXAMPLE_API_KEY', 'done']
        self.act('send', text='first')
        self.act('send', text='second')
        state = self.drain()
        self.assertTrue(state['paused'])
        self.assertEqual(self.session.ask.call_count, 1)
        self.assertEqual(state['requests'], ['EXAMPLE_API_KEY'])
        self.assertEqual(self.chat.take_request(), ('EXAMPLE_API_KEY', '.env.local'))
        self.assertIsNone(self.chat.take_request())
        self.chat.check_env(state['id'], state['version'])
        self.act('resume')
        self.assertFalse(self.drain()['requests'])
        with self.assertRaises(ProjectError):
            self.chat.check_env(state['id'], state['version'])
        self.assertEqual([call.args[0] for call in self.session.ask.call_args_list], ['first', 'second'])

    def test_disabled_prompts_still_offer_manual_entry_and_never_deliver_stale_requests(self):
        self.chat.configure({'suite.env_prompts': False})
        self.session.ask.return_value = 'DEVTONIC_SECRET_REQUEST: SERVICE_URL'
        self.act('send', text='setup')
        self.assertEqual(self.drain()['requests'], ['SERVICE_URL'])
        self.assertIsNone(self.chat.take_request())
        self.chat.configure({'suite.env_prompts': True})
        self.act('send', text='setup')
        self.drain()
        self.act('new')
        self.assertIsNone(self.chat.take_request())
        self.assertFalse(self.chat.state()['requests'])

    def test_stopped_or_private_reply_never_prompts(self):
        self.session.ask.return_value = 'DEVTONIC_SECRET_REQUEST: EXAMPLE_API_KEY\npassword=do-not-display'
        self.act('send', text='setup')
        self.assertFalse(self.drain()['requests'])
        self.assertIsNone(self.chat.take_request())
        self.session.ask.return_value = 'DEVTONIC_SECRET_REQUEST: SERVICE_URL'
        self.act('send', text='again')
        self.act('stop')
        self.assertFalse(self.drain()['requests'])
        self.assertIsNone(self.chat.take_request())
