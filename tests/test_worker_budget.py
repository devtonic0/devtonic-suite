"""Custom stages must retain room for changes and verification after inventory."""
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, project_command, project_tools, worker_runner
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.turn_plan import TurnPlan
from devtonic_suite.workspace import Workspace


_DONE = 'STATUS: DONE\nVerified.'


class WorkerBudgetTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        keep = {k: os.environ[k] for k in ('PATH', 'TMPDIR', 'TEMP', 'TMP', 'SYSTEMROOT') if k in os.environ}
        self.enterContext(patch.dict(os.environ, dict(keep, HOME=str(user), USERPROFILE=str(user)), clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        home.initialize()
        self.root = user / 'fixture'
        self.root.mkdir()
        self.project = Project(self.root)
        self.session = Mock()
        self.enterContext(patch.dict(sys.modules, {
            'devtonic_suite.studio_agent': NS(StudioSession=Mock(return_value=self.session)),
            'agent.redact': NS(redact_sensitive_text=lambda text, **kw: text.replace('private-marker', '***')),
            'tools.todo_tool': NS(TodoStore=list, todo_tool=self.todo),
        }))
        self.enterContext(patch('devtonic_suite.connections.runtime_provider', return_value='local'))
        self.approve = Mock(return_value=True)
        self.messages = []

    @staticmethod
    def todo(*, store, todos=None, merge=False):
        if todos is not None:
            store[:] = todos
        return json.dumps({'todos': list(store)})

    def call(self, name, ident=None, **args):
        call = NS(id=ident or str(len(self.messages)), function=NS(name=name, arguments=json.dumps(args)))
        self.plan.execute(NS(tool_calls=[call]), self.messages, 'worker')
        return json.loads(self.messages[-1]['content'])

    def custom(self, *, desktop=False):
        ws = Workspace()
        ws.project, ws.project_access, ws.approve = self.project, True, self.approve
        ws.worker_check = ws.worker_preflight = lambda: None
        ws.worker_commands = desktop
        ws.options = {'suite.env_prompts': False}
        self.session.ask.return_value = _DONE
        ws.send(self.root, 'fixture', 'local', 'Worker · Stage 1 of 2')
        end = monotonic() + 5
        while not (result := ws.receive()):
            self.assertLess(monotonic(), end)
            sleep(.005)
        self.assertEqual(result[0], 'answer')
        self.plan = ws.plan
        self.messages = []
        self.assertEqual(self.plan.project_tools.desktop_commands, desktop)
        self.assertIsNone(self.plan.project_tools.handoff)
        self.assertNotIn('git_init', [s['name'] for s in self.plan.schemas])

    def test_worker_discovery_cannot_use_up_the_build_or_edit_budget(self):
        for desktop in (True, False):
            with self.subTest(desktop=desktop):
                self.custom(desktop=desktop)
                make = self.root / 'Makefile'
                make.write_bytes(b'check:\n\t@echo before\n')
                self.assertTrue(self.call('read_file', path='Makefile')['ok'])
                for i in range(110):
                    (self.root / f'item-{i}.txt').write_bytes(b'fixture')
                    result = self.call('read_file', path=f'item-{i}.txt')
                    self.assertTrue(result.get('ok'), (i, result))
                self.assertTrue(self.call('edit_file', path='Makefile', old_string='before', new_string='after')['ok'])
                self.assertIn(b'after', make.read_bytes())
                self.assertTrue(self.call('write_file', path=f'notes-{desktop}.md', content='Updated.')['ok'])
                if os.name == 'posix' and shutil.which('make', path=project_command._PATH):
                    result = self.call('terminal', command='make -k check')
                    self.assertEqual(result.get('exit_code'), 0, result)
                    self.assertEqual(result['output'].strip(), 'after')
                self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')

    def test_remaining_counts_separate_writes_commands_and_reads_on_both_routes(self):
        with (patch.object(project_tools, 'MAX_ACTIONS', 2), patch.object(project_tools, 'MAX_DISCOVERY', 2),
              patch.object(project_command, 'run', return_value=(0, 'ok')) as run):
            for gated in (False, True):
                with self.subTest(gated=gated):
                    if gated:
                        self.plan = TurnPlan()
                        self.plan.bind(self.project, self.approve, Event(), gated=True, stage_id='01-baseline')
                    else:
                        self.custom()
                    run.reset_mock()
                    for i in (1, 0):
                        self.assertEqual(self.call('terminal', command='make check').get('action_calls_remaining'), i)
                        self.assertEqual(self.call('list_files').get('discovery_calls_remaining'), i)
                        self.assertEqual(self.call('write_file', path=f'{gated}-{i}.txt', content='ok').get('edit_calls_remaining'), i)
                    for name, args, bucket in [('terminal', {'command': 'make check'}, 'action'),
                                               ('list_files', {}, 'discovery'),
                                               ('write_file', {'path': 'denied.txt', 'content': 'no'}, 'edit')]:
                        self.assertIn(bucket + ' limit', self.call(name, **args)['error'])
                    self.assertFalse((self.root / 'denied.txt').exists())
                    self.assertEqual(run.call_count, 2)
                    with self.assertRaises(ProjectError):
                        worker_runner.stage_result(_DONE, self.plan)

    def test_checklist_allows_empty_optional_parent_and_explains_bad_input_without_leaking_it(self):
        self.custom()
        item = dict(id='build', content='Check build', status='in_progress')
        self.assertIn('todos', self.call('todo_list', todos=[dict(item, parent='')]))
        bad = self.call('todo_list', todos=[dict(item, status='wrong-state')])
        self.assertIn('in_progress', bad['error'])
        self.assertNotIn('wrong-state', str(bad))
        self.assertEqual(self.plan.rows, [item])
        with self.assertRaisesRegex(ProjectError, 'checklist'):
            worker_runner.stage_result(_DONE, self.plan)
        self.assertIn('todos', self.call('todo_list', todos=[dict(item, status='completed')]))
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')
        self.call('todo_list', todos=[dict(item, content='private-marker')])
        self.call('todo_list', todos=[item])
        with self.assertRaises(ProjectError):
            worker_runner.stage_result(_DONE, self.plan)
        self.assertNotIn('private-marker', str(self.messages))

    def test_repeated_id_and_failed_checks_cannot_be_cleared_by_checklist(self):
        self.custom()
        self.call('list_files', ident='unique')
        repeated = self.call('todo_list', ident='unique')
        self.assertIn('ID', repeated['error'])
        for command, code in (('git status', 128), ('make -k check', 1)):
            with patch.object(project_command, 'run', return_value=(code, 'not for the journal')):
                self.assertEqual(self.call('terminal', command=command)['exit_code'], code)
        self.call('todo_list', todos=[dict(id='build', content='Build', status='completed')])
        with self.assertRaises(ProjectError) as blocked:
            worker_runner.stage_result(_DONE, self.plan)
        text = str(blocked.exception)
        for clue in ('Git', 'exit 128', 'Make', 'exit 1)', 'ID'):
            self.assertIn(clue, text)
        self.assertNotIn('not for the journal', text)
        self.assertNotIn('make -k check', text)

    def test_private_read_is_not_an_edit_grant_or_a_missing_file(self):
        self.custom()
        (self.root / 'a.txt').write_text('private-marker')
        result = self.call('read_file', path='a.txt')
        self.assertIn('withheld', result['error'])
        self.assertIn('not missing', result['error'])
        self.assertNotIn('private-marker', str(result))
        self.assertNotIn('content', result)
        self.assertIn('error', self.call('write_file', path='a.txt', content='replacement'))
        self.assertEqual((self.root / 'a.txt').read_text(), 'private-marker')
        with self.assertRaises(ProjectError):
            worker_runner.stage_result(_DONE, self.plan)

    def test_worker_lists_git_presence_without_reading_metadata_or_running_a_command(self):
        self.custom()
        with patch('subprocess.Popen', side_effect=AssertionError):
            self.assertIs(self.call('list_files').get('git_directory'), False)
            (self.root / '.git').mkdir()
            result = self.call('list_files', path='.')
            self.assertIs(result.get('git_directory'), True)
            self.assertNotIn('.git', str(result))
            self.assertNotIn('git_directory', self.call('list_files', path='no-folder'))
