"""Saved stages can recover from incomplete discovery, never from a denied action."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from devtonic_suite.project import Project, ProjectError
from devtonic_suite.turn_plan import TurnPlan
from devtonic_suite.worker_runner import stage_result


_REPORT = 'docs/chain/status/repair-01-baseline.md'
_DONE = 'STATUS: DONE\nReady for verification.'


class QueueLookupTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.enterContext(patch.dict(os.environ, {'HERMES_HOME': str(user / 'profile')}))
        redactor = Mock(redact_sensitive_text=lambda text, **kw: text)
        self.enterContext(patch.dict(sys.modules, {'agent.redact': redactor}))
        self.root = user / 'workspace'
        (self.root / 'docs/chain/status').mkdir(parents=True)
        (self.root / 'programs/sample-token').mkdir(parents=True)
        (self.root / 'programs/Cargo.toml').write_bytes(b'[workspace]\nmembers = ["sample-token", "not-built"]\n')
        for path in ('programs/sample-token/Cargo.toml', 'docs/TOKEN.md', '.bazelrc', '.env'):
            (self.root / path).write_bytes(b'never-share-this-marker')
        self.project = Project(self.root)
        self.stop = Event()
        self.approve = Mock(return_value=True)
        self.bind()

    def bind(self, *, gated=True):
        self.plan = TurnPlan()
        self.plan.bind(self.project, self.approve, self.stop, gated=gated, stage_id='01-baseline' if gated else None)
        self.messages = []

    def call(self, name, **args):
        tool = SimpleNamespace(id=str(len(self.messages)), function=SimpleNamespace(name=name, arguments=json.dumps(args)))
        self.plan.execute(SimpleNamespace(tool_calls=[tool]), self.messages, 'fixture')
        return json.loads(self.messages[-1]['content'])

    def publish(self, path=_REPORT):
        reply = self.call('write_file', path=path, content='STATUS: DONE\nChecks: inventory\n')
        self.assertTrue(reply['ok'], reply)
        self.assertEqual((self.root / path).read_bytes(), b'STATUS: DONE\nChecks: inventory\n')

    def test_filtered_source_probe_does_not_poison_later_verified_work(self):
        for path in ('docs/TOKEN.md', 'programs/sample-token/Cargo.toml', '.bazelrc'):
            reply = self.call('read_file', path=path)
            self.assertFalse(reply['ok'])
            self.assertNotIn('content', reply)
        self.assertFalse(self.call('list_files', path='programs/sample-token')['ok'])
        self.assertNotIn('never-share-this-marker', str(self.messages))
        self.assertEqual(self.call('read_file', path='programs/Cargo.toml')['member_manifests'],
                         {'sample-token': True, 'not-built': False})
        self.publish()
        self.assertEqual(stage_result(_DONE, self.plan), 'Ready for verification.')
        self.assertIn('Read a file · Unavailable', self.plan.activity)
        self.assertIn('member_manifests', reply['hint'])
        self.assertEqual([c.args[0] for c in self.approve.call_args_list], ['read', 'edit'])

    def test_missing_first_report_and_directory_probe_do_not_block_creating_the_report(self):
        self.assertFalse(self.call('read_file', path=_REPORT)['ok'])
        self.assertFalse(self.call('read_file', path='docs')['ok'])
        self.assertTrue(self.call('list_files', path='docs')['ok'])
        self.publish()
        self.assertEqual(stage_result(_DONE, self.plan), 'Ready for verification.')

    def test_nested_build_metadata_is_still_filtered_but_can_be_reported(self):
        (self.root / 'programs/.cargo').mkdir()
        for path in ('programs/.cargo/config.toml', 'programs/.bazelversion'):
            (self.root / path).write_bytes(b'not-for-the-model')
            result = self.call('read_file', path=path)
            self.assertFalse(result['ok'])
            self.assertNotIn('content', result)
        self.approve.assert_not_called()
        self.assertNotIn('not-for-the-model', str(self.messages))
        self.publish()
        self.assertEqual(stage_result(_DONE, self.plan), 'Ready for verification.')

    def test_filtered_lookup_never_hides_the_workers_actual_blocker(self):
        self.call('read_file', path='docs/TOKEN.md')
        with self.assertRaisesRegex(ProjectError, '^Missing a required compiler'):
            stage_result('STATUS: BLOCKED\nMissing a required compiler.', self.plan)

    def test_only_later_confirmed_assigned_report_can_resolve_a_lookup(self):
        self.publish()
        self.call('read_file', path='docs/TOKEN.md')
        self.call('read_file', path='programs/Cargo.toml')
        self.publish('docs/chain/baseline.md')
        with self.assertRaisesRegex(ProjectError, 'handoff|report'):
            stage_result(_DONE, self.plan)
        self.assertTrue(self.call('edit_file', path=_REPORT, old_string='inventory', new_string='build')['ok'])
        self.assertEqual(stage_result(_DONE, self.plan), 'Ready for verification.')

    def test_private_data_invalid_requests_and_mutations_remain_hard_failures(self):
        (self.root / 'notes.md').write_text('Bearer ' + 'do-not-share-this', encoding='utf-8')
        for name, args in [('read_file', {'path': '.env'}), ('read_file', {'path': '../outside'}),
                           ('read_file', {'path': 'credentials/.cargo/config.toml'}),
                           ('read_file', {'path': 'programs/.cargo/credentials.toml'}),
                           ('read_file', {'path': 'notes.md'}), ('read_file', {'path': 'docs', 'limit': -1}),
                           ('write_file', {'path': _REPORT + '.gate', 'content': 'no'}),
                           ('terminal', {'command': 'unsupported'})]:
            with self.subTest(name=name, args=args):
                self.bind()
                self.call('read_file', path='docs/TOKEN.md')
                self.assertIn('error', self.call(name, **args))
                self.publish()
                with self.assertRaises(ProjectError):
                    stage_result(_DONE, self.plan)
                self.assertNotIn('never-share-this-marker', str(self.messages))
                self.assertNotIn('do-not-share-this', str(self.messages))
                (self.root / _REPORT).unlink()
        self.assertFalse((self.root / (_REPORT + '.gate')).exists())

    def test_approved_command_failure_survives_a_later_report(self):
        def run(project, command, ask, stopped, *, consent_read, queue_check):
            self.assertTrue(queue_check)
            ask('terminal', command, 'fixture')
            return 7, 'local output'

        self.call('read_file', path='docs/TOKEN.md')
        with patch('devtonic_suite.project_command.run', side_effect=run):
            result = self.call('terminal', command='npm test')
        self.assertEqual(result['exit_code'], 7)
        self.assertFalse(result['ok'])
        self.publish()
        self.assertEqual([c.args[0] for c in self.approve.call_args_list], ['terminal', 'output', 'read', 'edit'])
        with self.assertRaisesRegex(ProjectError, 'non-zero status') as error:
            stage_result(_DONE, self.plan)
        self.assertNotIn('local output', str(error.exception))

    def test_denied_approval_cannot_be_cleared_by_a_successful_report(self):
        self.call('read_file', path='docs/TOKEN.md')
        self.approve.side_effect = lambda kind, *args: kind != 'edit'
        self.assertFalse(self.call('write_file', path='note.md', content='no')['ok'])
        self.approve.side_effect = None
        self.publish()
        with self.assertRaisesRegex(ProjectError, 'Permission denied'):
            stage_result(_DONE, self.plan)
        self.assertFalse((self.root / 'note.md').exists())

    def test_custom_chain_does_not_have_a_selector_to_verify_recovery(self):
        self.bind(gated=False)
        self.call('read_file', path='docs/TOKEN.md')
        self.publish()
        with self.assertRaisesRegex(ProjectError, 'Read a file'):
            stage_result(_DONE, self.plan)
