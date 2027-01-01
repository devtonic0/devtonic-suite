"""Saved tracker operations in one desktop turn, with disposable projects and no provider."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite.progress import MAX_ITEMS
from devtonic_suite.project import LEGACY_MISSION, MISSION_FILE, PROGRESS_FILE, Project
from devtonic_suite.project_tools import ProjectTools, SCHEMAS
from devtonic_suite.turn_plan import TurnPlan
from devtonic_suite.workspace import Workspace


class TrackerToolsTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.root = user / 'project'
        self.root.mkdir()
        self.project = Project(self.root)
        self.path = self.root / MISSION_FILE
        self.approve = Mock(return_value=True)
        self.stopped = Event()
        self.redact = Mock(side_effect=lambda text, **kw: text.replace('screened marker', '***'))
        self.enterContext(patch.dict(sys.modules, {'agent.redact': NS(redact_sensitive_text=self.redact)}))
        self.data = {
            'todos': [{'id': 52, 'text': 'Add export', 'tag': 'hidden tag'},
                      {'id': 'old', 'text': 'Check export', 'done': True}],
            'phases': [{'id': 'p4', 'name': 'Build', 'status': 'active', 'meta': [1, 2]}, {'name': 'Ship'}],
            'notes': 'hidden notes', 'features': [{'name': 'hidden feature', 'refs': [{'file': 'app.py'}]}],
            'extra': {'custom': 'hidden data'},
        }

    def write(self):
        self.path.write_bytes(json.dumps(self.data, indent=2).replace('\n', '\r\n').encode('utf-8-sig'))

    def turn(self, **options):
        self.plan = TurnPlan()
        self.plan.bind(self.project, self.approve, self.stopped, progress=True, **options)
        self.tools = self.plan.project_tools
        self.call_id = 0

    def execute(self, tool, **args):
        self.call_id += 1
        calls = [NS(id=str(self.call_id), function=NS(name=tool, arguments=json.dumps(args)))]
        messages = []
        self.plan.execute(NS(tool_calls=calls), messages, 'fixture')
        return json.loads(messages[0]['content'])

    def test_closed_schemas_require_explicit_binding_and_cannot_upgrade_a_worker(self):
        self.turn()
        params = {s['name']: s['parameters'] for s in self.plan.schemas}
        self.assertEqual(params['read_progress']['properties'], {})
        self.assertEqual(params['update_progress']['properties'].keys(),
                         {'text', 'done', 'task_index', 'phase_index', 'name', 'status', 'remove'})
        for name in ('read_progress', 'update_progress'):
            self.assertFalse(params[name]['additionalProperties'])
        self.turn(gated=True)
        self.assertEqual(self.plan.schemas, SCHEMAS)
        ordinary = TurnPlan()
        ordinary.bind(self.project, self.approve, self.stopped)
        self.assertEqual(ordinary.schemas, SCHEMAS)
        no_filter = ProjectTools(self.project, self.approve, self.stopped, progress=True)
        for tools in (ordinary.project_tools, self.tools, no_filter):
            self.assertIn('error', tools.call('read_progress', {}))
            self.assertIn('error', tools.call('update_progress', {'text': 'Task', 'done': False}))
        self.approve.assert_not_called()

    def test_workspace_offers_the_pair_only_for_foreground_desktop_project_turns(self):
        base = {'list_files', 'read_file', 'search_files', 'edit_file', 'write_file', 'terminal'}
        pair = {'read_progress', 'update_progress'}
        session = Mock()
        self.enterContext(patch.dict(sys.modules, {'devtonic_suite.studio_agent': NS(StudioSession=session)}))
        self.enterContext(patch('devtonic_suite.workspace.connections.runtime_provider', return_value='local'))
        setup = {'git_status', 'git_init', 'git_stage', 'git_commit', 'github_status', 'github_publish_private'}
        workflow = {'git_create_branch', 'git_switch_branch', 'git_pull', 'git_push', 'github_create_pr',
                    'github_pr_status', 'github_review_pr', 'github_merge_pr'}
        cases = [({}, base | pair | setup | workflow),
                 ({'launch_chain': Mock()}, base | pair | setup | workflow |
                  {'start_worker_chain', 'read_worker_status', 'steer_worker_chain'}),
                 ({'worker_check': Mock()}, base), ({'worker_preflight': Mock()}, base),
                 ({'gated_worker': True, 'worker_stage_id': '01-baseline'}, base),
                 ({'phone_turn': True, 'phone_work': True}, base | setup), ({'phone_turn': True}, set()),
                 ({'project_access': False}, set())]
        for settings, expected in cases:
            with self.subTest(flags=list(settings)):
                ws = Workspace()
                ws.options = {'instructions': ''}
                ws.project, ws.project_access, ws.approve = self.project, True, self.approve
                for key, value in settings.items():
                    setattr(ws, key, value)
                with patch.object(ws, '_run_turn', return_value='ok'):
                    ws._ask((self.root, 'test', 'local'), 'fixture', None)
                self.assertEqual(ws.receive(), ('answer', 'ok'))
                self.assertEqual({s['name'] for s in ws.plan.schemas}, expected)
                if ws.plan.project_tools and not pair <= expected:
                    self.assertIn('error', ws.plan.project_tools.call('read_progress', {}))
        self.assertEqual({s['name'] for s in SCHEMAS}, base)
        tools = ProjectTools(self.project, self.approve, self.stopped)
        self.assertIn('error', tools.call('read_progress', {}))
        self.approve.assert_not_called()
        session.return_value.ask.assert_not_called()

    def test_desktop_review_bypasses_tool_binding_even_with_project_access(self):
        ws = Workspace()
        ws.options = {'instructions': ''}
        ws.project, ws.project_access, ws.approve = self.project, True, self.approve
        with (patch('devtonic_suite.workspace.connections.runtime_provider', return_value='local'),
              patch.object(ws, '_review', return_value=('review', 'ok'))):
            ws._ask((self.root, 'test', 'local'), None, object())
        self.assertEqual(ws.receive(), ('review', 'ok'))
        self.assertFalse(ws.plan.schemas)
        self.assertIsNone(ws.plan.project_tools)

    def test_read_consent_precedes_even_presence_and_denial_is_sticky(self):
        self.turn()
        self.approve.return_value = False
        with patch.object(self.tools.project, 'read_mission') as read:
            self.assertIn('error', self.tools.call('read_progress', {'path': MISSION_FILE}))
            self.approve.assert_not_called()
            self.assertIn('denied', self.tools.call('read_progress', {})['error'])
            self.approve.return_value = True
            self.assertIn('denied', self.tools.call('read_progress', {})['error'])
            read.assert_not_called()
        self.approve.assert_called_once()
        self.assertEqual(self.approve.call_args.args[0], 'read')
        self.assertIn('Progress', self.approve.call_args.args[2])
        self.assertIn('Mission', self.approve.call_args.args[2])

    def test_only_the_root_tracker_counts_and_missing_is_not_a_request_to_create_or_migrate(self):
        self.write()
        legacy = self.root / LEGACY_MISSION
        legacy.parent.mkdir()
        self.path.rename(legacy)
        old = self.root / PROGRESS_FILE
        old.write_bytes(b'not a shared document')
        before = legacy.read_bytes(), old.read_bytes()
        self.turn()
        reply = self.execute('read_progress')
        self.assertTrue(reply.get('ok'), reply)
        self.assertIs(reply['configured'], False)
        for text in ('Mission', 'Scan project', 'Create shared config'):
            self.assertIn(text, reply['hint'])
        self.assertNotIn('export', str(reply))
        self.assertIn('error', self.execute('update_progress', text='New task', done=False))
        self.assertFalse(self.path.exists())
        self.assertEqual((legacy.read_bytes(), old.read_bytes()), before)

    def test_read_shares_only_checked_indexed_fields_and_never_unblocks_raw_file_tools(self):
        self.write()
        self.turn()
        reply = self.execute('read_progress')
        self.assertEqual(reply, {'ok': True, 'configured': True,
                                 'tasks': [{'index': 0, 'text': 'Add export', 'done': False},
                                           {'index': 1, 'text': 'Check export', 'done': True}],
                                 'phases': [{'index': 0, 'name': 'Build', 'status': 'active'},
                                            {'index': 1, 'name': 'Ship', 'status': 'pending'}]})
        self.assertFalse(self.plan.may_have_written)
        self.assertEqual(self.plan.activity, ['Read progress · Done'])
        self.redact.assert_any_call('Check export', force=True, redact_url_credentials=True)
        self.redact.assert_any_call('Build', force=True, redact_url_credentials=True)
        for name, args in [('read_file', {}), ('edit_file', {'old_string': '52', 'new_string': '3'}),
                           ('write_file', {'content': '{}'})]:
            self.assertIn('error', self.tools.call(name, dict(path=MISSION_FILE, **args)))
        self.assertEqual(self.tools.call('list_files', {})['entries'], [])
        self.assertEqual(self.tools.call('search_files', {'query': 'export'})['hits'], [])
        self.approve.assert_called_once()

    def test_invalid_private_or_linked_config_is_withheld_not_treated_as_missing(self):
        self.turn()
        for raw in ('{"todos":[],"todos":[]}', '{"todos":[{"text":"Bad","done":1}]}',
                    '{"phases":[{"name":"screened marker"}]}', '{"todos":[{"text":"a\\u202e"}]}',
                    '{"notes":"password=fixture"}', '{"other":"npm_' + 'a' * 20 + '"}',
                    json.dumps({'todos': [{'text': 'ｐｙｐｉ－' + 'a' * 16}]})):
            with self.subTest(raw=raw):
                self.path.write_bytes(raw.encode())
                reply = self.tools.call('read_progress', {})
                self.assertIn('error', reply)
                self.assertNotIn('configured', reply)
                self.assertNotRegex(str(reply), 'screened marker|fixture|aaaa')
        if os.name == 'posix':
            self.path.unlink()
            self.path.symlink_to(self.root / 'missing')
            self.assertIn('error', self.tools.call('read_progress', {}))
        self.approve.assert_called_once()

    def test_change_during_sharing_checks_cannot_disclose_the_previous_projection(self):
        self.write()
        self.turn()

        def change(text, **kw):
            if text == 'Add export':
                self.path.write_bytes(b'{}')
            return text

        self.redact.side_effect = change
        reply = self.tools.call('read_progress', {})
        self.assertEqual(self.path.read_bytes(), b'{}')
        self.assertIn('error', reply)
        self.assertNotIn('export', str(reply))

    def test_incremental_edits_preserve_other_fields_and_never_copy_the_live_checklist(self):
        self.write()
        old = self.root / PROGRESS_FILE
        old.write_bytes(b'untouched')
        self.turn()
        row = {'id': '1', 'content': 'Transient step', 'status': 'in_progress'}
        todo = NS(TodoStore=list, todo_tool=lambda **kw: json.dumps({'todos': kw['todos']}))
        with patch.dict(sys.modules, {'tools.todo_tool': todo}):
            self.assertEqual(self.execute('todo_list', todos=[row], merge=False)['todos'], [row])
        self.approve.assert_not_called()
        self.assertTrue(self.execute('read_progress')['configured'])
        view = self.tools.project
        with patch.object(view, 'save_mission', wraps=view.save_mission) as save:
            self.assertEqual(self.execute('update_progress', task_index=0, done=True),
                             {'ok': True, 'task_index': 0, 'done': True})
            self.assertTrue(self.plan.may_have_written)
            self.assertEqual(self.execute('update_progress', phase_index=0, status='done'),
                             {'ok': True, 'phase_index': 0, 'status': 'done'})
            self.assertEqual(self.execute('update_progress', text='Ship export', done=False),
                             {'ok': True, 'task_index': 2, 'done': False})
            self.assertEqual(save.call_count, 3)
            for call in save.call_args_list:
                self.assertEqual(call.kwargs, dict(reviewed=sys.platform == 'linux', stopped=self.stopped))
        self.assertEqual(self.plan.rows, [row])
        self.assertEqual(self.plan.activity, ['Read progress · Done'] + ['Update progress · Done'] * 3)
        self.assertEqual(self.plan.edits, [])
        self.assertEqual([c.args[0] for c in self.approve.call_args_list], ['read', 'edit', 'edit', 'edit'])
        for call, labels in zip(self.approve.call_args_list[1:], [('Add export', 'true'), ('Build', 'done'),
                                                                 ('Ship export', 'false')], strict=True):
            _, summary, detail = call.args
            self.assertIn(MISSION_FILE, summary)
            for label in labels:
                self.assertIn(label, detail)
            self.assertNotRegex(summary + detail, 'hidden|Check export|app.py|Transient|"id"|meta')
        raw = self.path.read_bytes()
        self.assertTrue(raw.startswith(b'\xef\xbb\xbf{\r\n'))
        saved = json.loads(raw)
        appended = saved['todos'].pop()
        self.assertTrue(appended.pop('id'))
        self.assertEqual(appended, {'text': 'Ship export', 'done': False})
        self.data['todos'][0]['done'] = True
        self.data['phases'][0]['status'] = 'done'
        self.assertEqual(saved, self.data)
        self.assertEqual(old.read_bytes(), b'untouched')

    def test_no_blind_cross_turn_or_withheld_read_authority(self):
        self.write()
        before = self.path.read_bytes()
        self.turn()
        self.assertTrue(self.tools.call('read_progress', {})['configured'])
        self.turn()
        with patch.object(self.tools.project, 'read_mission') as read:
            self.assertIn('read_progress', self.execute('update_progress', task_index=0, done=True)['error'])
            read.assert_not_called()
        self.assertTrue(self.tools.call('read_progress', {})['configured'])
        self.redact.side_effect = lambda text, **kw: text.replace('Check export', '***')
        self.assertIn('error', self.tools.call('read_progress', {}))
        self.redact.side_effect = lambda text, **kw: text
        self.assertIn('read_progress', self.execute('update_progress', task_index=0, done=True)['error'])
        self.assertEqual([c.args[0] for c in self.approve.call_args_list], ['read', 'read'])
        self.assertEqual(self.path.read_bytes(), before)

    def test_refresh_and_edit_in_one_response_cannot_authorize_an_unseen_index(self):
        self.write()
        self.turn()
        self.assertEqual(self.execute('read_progress')['tasks'][0]['text'], 'Add export')
        self.data['todos'].pop(0)
        self.data['phases'].pop(0)
        self.write()
        before = self.path.read_bytes()
        calls = [NS(id=f'batch{i}', function=NS(name=name, arguments=json.dumps(args)))
                 for i, (name, args) in enumerate([
                     ('read_progress', {}), ('list_files', {}),
                     ('update_progress', {'task_index': 0, 'done': False}),
                     ('update_progress', {'phase_index': 0, 'status': 'active'}),
                 ])]
        messages = []
        self.plan.execute(NS(tool_calls=calls), messages, 'fixture')
        results = [json.loads(m['content']) for m in messages]
        self.assertEqual(results[0]['tasks'][0]['text'], 'Check export')
        self.assertTrue(results[1]['ok'])
        for result in results[2:]:
            self.assertIn('read_progress', result.get('error', ''))
        self.approve.assert_called_once()
        self.assertEqual(before, self.path.read_bytes())
        self.assertTrue(self.execute('update_progress', task_index=0, done=False)['ok'])

    def test_scope_evolves_without_resetting_ids_or_hidden_data(self):
        self.write()
        self.turn()
        self.assertTrue(self.execute('read_progress')['configured'])
        for args in ({'task_index': 1, 'text': 'Check CSV export'}, {'task_index': 1, 'done': False},
                     {'phase_index': 0, 'name': 'Build CSV'}, {'phase_index': 0, 'status': 'done'},
                     {'name': 'Verify CSV', 'status': 'active'}, {'text': 'Verify CSV quotes', 'done': False}):
            result = self.execute('update_progress', **args)
            self.assertTrue(result.get('ok'), result)
        saved = json.loads(self.path.read_bytes())
        task, phase = saved['todos'].pop(), saved['phases'].pop()
        self.assertEqual(len({phase['id'], task['id'], 'old', 'p4'}), 4)
        self.assertEqual((phase['name'], phase['status']), ('Verify CSV', 'active'))
        self.assertEqual((task['text'], task['done']), ('Verify CSV quotes', False))
        self.data['todos'][1].update(text='Check CSV export', done=False)
        self.data['phases'][0].update(name='Build CSV', status='done')
        self.assertEqual(saved, self.data)
        self.assertNotIn('hidden', str(self.approve.call_args_list))
        self.turn()
        current = self.execute('read_progress')
        self.assertEqual(current['tasks'][1]['text'], 'Check CSV export')
        self.assertEqual(current['phases'][2]['status'], 'active')

    def test_remove_requires_a_local_decision_and_new_indices_after_each_removal(self):
        self.write()
        self.turn()
        for key, section, title in [('task_index', 'todos', 'Add export'), ('phase_index', 'phases', 'Build')]:
            args = {key: 0, 'remove': True}
            self.assertTrue(self.execute('read_progress')['configured'])
            self.approve.return_value = False
            self.assertIn('denied', self.execute('update_progress', **args)['error'])
            self.assertEqual(json.loads(self.path.read_bytes()), self.data)
            kind, _, detail = self.approve.call_args.args
            self.assertEqual(kind, 'remove_progress')
            self.assertIn(title, detail)
            self.assertNotIn('hidden', detail)
            self.approve.return_value = True
            self.assertTrue(self.execute('read_progress')['configured'])
            self.assertTrue(self.execute('update_progress', **args)['removed'])
            self.assertIn('read_progress', self.execute('update_progress', **args)['error'])
            self.data[section].pop(0)
            self.assertEqual(json.loads(self.path.read_bytes()), self.data)

    def test_file_edits_remind_the_foreground_agent_to_reconcile_saved_work(self):
        self.write()
        self.turn()
        result = self.execute('write_file', path='first.py', content='print(1)\n')
        self.assertIn('read_progress', result['tracker'])
        self.assertTrue(self.execute('read_progress')['configured'])
        result = self.execute('edit_file', path='first.py', old_string='1', new_string='2')
        self.assertIn('update_progress', result['tracker'])
        self.assertEqual(json.loads(self.path.read_bytes()), self.data)
        self.turn(gated=True)
        result = self.execute('write_file', path='next.py', content='print(3)\n')
        self.assertTrue(result['ok'])
        self.assertNotIn('tracker', result)

    def test_any_document_or_identity_change_invalidates_indices_before_approval(self):
        self.write()
        self.turn()
        for change in ('metadata', 'replace', 'remove'):
            self.assertTrue(self.execute('read_progress')['configured'])
            if change == 'metadata':
                self.data['extra']['custom'] = 'new hidden data'
                self.write()
            elif change == 'replace':
                other = self.root / 'other'
                other.write_bytes(self.path.read_bytes())
                other.replace(self.path)
            else:
                self.path.unlink()
            reply = self.execute('update_progress', task_index=0, done=True)
            self.assertIn('read_progress', reply['error'])
            self.assertNotIn('hidden', str(reply))
            if change != 'remove':
                self.assertEqual(json.loads(self.path.read_bytes()), self.data)
        self.assertFalse(self.path.exists())
        self.approve.assert_called_once()

    def test_decline_stop_and_concurrent_save_during_edit_decision_never_publish(self):
        self.write()
        self.turn()
        self.assertTrue(self.execute('read_progress')['configured'])
        for action in ('decline', 'concurrent', 'stop'):
            with self.subTest(action=action):
                def decide(kind, summary, detail):
                    if action == 'concurrent':
                        self.data['notes'] = 'new hidden notes'
                        self.write()
                    if action == 'stop':
                        self.stopped.set()
                    return action != 'decline'

                self.approve.side_effect = decide
                self.assertIn('error', self.execute('update_progress', phase_index=0, status='done'))
                self.assertEqual(self.approve.call_args.args[0], 'edit')
                self.assertEqual(json.loads(self.path.read_bytes()), self.data)
                if action != 'stop':
                    self.assertTrue(self.execute('read_progress')['configured'])
        self.assertTrue(self.stopped.is_set())
        self.assertEqual(self.approve.call_count, 4)

    def test_one_typed_operation_only_and_no_private_argument_in_edit_previews(self):
        self.write()
        self.turn()
        self.assertTrue(self.execute('read_progress')['configured'])
        before = self.path.read_bytes()
        invalid = [{}, {'todos': []}, {'text': 'Task'}, {'task_index': True, 'done': True},
                   {'task_index': 0, 'done': 1}, {'task_index': 0, 'done': False},
                   {'task_index': -1, 'done': False}, {'task_index': 2, 'done': False},
                   {'phase_index': 0, 'status': 'live'}, {'phase_index': 2, 'status': 'done'},
                   {'phase_index': 0, 'status': 'done', 'done': False},
                   {'text': 'Task', 'done': True, 'path': MISSION_FILE},
                   {'text': 'Task', 'task_index': 0, 'done': True},
                   {'name': ' build ', 'status': 'active'}, {'phase_index': 0, 'name': 'ship'},
                   {'task_index': 0, 'text': 'Check export'}, {'task_index': 0, 'remove': False},
                   {'phase_index': 0, 'remove': 1}, {'phase_index': 0, 'remove': True, 'name': 'other'},
                   {'phase_index': 0, 'name': 'screened marker'}, {'name': 'x' * 241, 'status': 'done'}]
        for text in (' ', 'two\nlines', 'x\u202e', 'x' * 241, 'password=fixture', 'screened marker', ' add EXPORT ',
                     'ｎｐｍ＿' + 'a' * 16):
            invalid.append({'text': text, 'done': True})
        for args in invalid:
            with self.subTest(args=args):
                self.assertIn('error', self.tools.call('update_progress', args))
        self.assertEqual(self.path.read_bytes(), before)
        self.approve.assert_called_once()
        self.assertTrue(self.tools.call('update_progress', {'text': 'Task', 'done': True})['ok'])

    def test_task_limit_and_bounded_preview_for_long_existing_titles(self):
        self.data['todos'] = [{'text': 'a' * 4096}] + [{'text': 'other'}] * (MAX_ITEMS - 1)
        self.write()
        self.turn()
        self.assertTrue(self.tools.call('read_progress', {})['configured'])
        self.assertIn('error', self.tools.call('update_progress', {'text': 'New', 'done': False}))
        self.approve.assert_called_once()
        self.assertTrue(self.tools.call('update_progress', {'task_index': 0, 'done': True})['ok'])
        self.assertLess(len(self.approve.call_args.args[2]), 600)
        self.assertEqual(json.loads(self.path.read_bytes())['todos'][0], {'text': 'a' * 4096, 'done': True})
