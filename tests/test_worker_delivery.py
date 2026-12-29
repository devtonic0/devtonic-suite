"""Worker admission and chat delivery with in-memory journals and no child process."""
from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, worker_chains, worker_runner, workspace_state
from devtonic_suite.phone_actions import PhoneActions
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.studio import Studio
from devtonic_suite.studio_chat import ChatController


class WorkerDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        root = self.user / 'Project'
        root.mkdir()
        self.project = Project(root)
        self.approved = (home.active_home(), (1, 2, 3, 4, 5, 6))
        self.replacement = (self.approved[0], (1, 7, 3, 4, 5, 6))
        self.current = self.enterContext(patch.object(home, 'revision', return_value=self.approved))
        self.enterContext(patch.object(home, 'check_runtime'))
        self.popen = self.enterContext(patch('subprocess.Popen', side_effect=AssertionError))
        self.journal = Mock(project=self.project, identity=[1, 2])
        self.journal.rows.return_value = []
        self.reserve = Mock()

        def checked_reserve(*args, check):
            check()
            return self.reserve(*args)

        self.journal.reserve.side_effect = checked_reserve
        self.enterContext(patch.object(worker_chains, 'WorkerStore', return_value=self.journal))
        self.disk = Mock(slot=1)
        self.disk.open.return_value = None
        self.desk()

    def desk(self, *, reopen=False):
        self.chat = ChatController(factory=Mock(side_effect=AssertionError), approve=Mock())
        self.chat.default_route = ('custom', 'demo')
        self.chat.check_connection = Mock()
        self.chains = worker_chains.Chains(self.user, Mock(return_value=True), Mock())
        self.app = Studio(self.chat, store=self.disk, chains=self.chains)
        self.addCleanup(self.app.close)
        if reopen:
            self.disk.reopen.return_value = self.project, deepcopy(self.disk.save.call_args.args[0])
            self.app.reopen()
        else:
            self.app.choose(self.project)
        self.assertFalse(self.app.warning)

    def test_unverifiable_revision_does_not_offer_launch(self):
        self.current.return_value = (self.approved[0], None)
        with self.assertRaises(ProjectError):
            self.chains.start(self.app, ['Inspect'])
        self.chains.confirm.assert_not_called()
        self.journal.reserve.assert_not_called()
        self.popen.assert_not_called()

    def test_native_consent_cannot_follow_a_different_connection_or_folder(self):
        for changed in (self.replacement, (self.user / 'other', self.approved[1])):
            with self.subTest(revision=changed):
                self.current.return_value = self.approved

                def replace(description):
                    self.current.return_value = changed
                    return True

                self.chains.confirm.side_effect = replace
                with self.assertRaises(ProjectError):
                    self.chains.start(self.app, ['Inspect'])
                self.chains.confirm.assert_called_once()
                self.chains.confirm.reset_mock()
                self.reserve.assert_not_called()
                self.popen.assert_not_called()
                self.assertFalse(self.chat.state()['messages'])

    def test_replacement_during_reservation_never_becomes_the_childs_consent(self):
        run = 'ab' * 16

        def reserve(*args):
            self.current.return_value = self.replacement
            self.journal.rows.return_value = [{'id': run, 'status': 'starting'}]
            return run

        self.reserve.side_effect = reserve
        self.popen.side_effect = None
        child = self.popen.return_value
        child.stdout = BytesIO()
        with (patch.object(worker_chains, 'Thread') as thread,
              patch.object(self.chains, 'spawn', wraps=self.chains.spawn) as spawn):
            self.assertEqual(self.chains.start(self.app, ['Inspect']), run)
            thread.call_args.kwargs['target']()  # Run the pipe handler on mocks only.
        raw, = child.stdin.write.call_args.args
        with (patch.object(worker_runner, 'WorkerStore', return_value=self.journal),
              patch.object(worker_runner, 'execute') as execute):
            worker_runner.request(BytesIO(raw), BytesIO())
            execute.assert_not_called()
        self.assertIs(spawn.call_args.kwargs['revision'], self.approved)
        self.assertEqual(json.loads(raw)['revision'], list(self.approved[1]))
        self.assertIn('changed', self.journal.fail.call_args.args[1].lower())

    def test_control_passes_the_observed_revision_and_refreshes_on_rejection(self):
        run = 'cd' * 16
        self.chains.control(self.app, run, 'stop')
        self.journal.control.assert_called_once_with(run, 'stop', None)
        self.journal.rows.reset_mock()
        self.journal.control.side_effect = ProjectError('Changed')
        with self.assertRaises(ProjectError):
            self.chains.control(self.app, run, 'resume', revision=3)
        self.journal.control.assert_called_with(run, 'resume', 3)
        self.journal.rows.assert_called_once()

    def test_only_a_successful_read_retires_missing_reports_once_in_the_original_chat(self):
        lost, kept, live, unrelated = (c * 32 for c in 'abcd')
        origin = self.chat.active
        self.chat.worker_started(lost, 1)
        self.chat.worker_started(kept, 1)
        self.chat.handle('chat.new', {'id': origin})
        self.chat.worker_started(live, 1)
        self.app.close()
        self.journal.rows.side_effect = OSError('unreadable')
        self.desk(reopen=True)
        self.assertTrue(self.chains.state['error'])
        self.assertEqual(self.chat.snapshot()['items'][0]['workers'], [lost, kept])
        self.disk.save.reset_mock()
        self.journal.rows.side_effect = None
        self.journal.rows.return_value = [
            {'id': live, 'status': 'running'},
            {'id': unrelated, 'status': 'done', 'results': ['Other window'], 'labels': ['Inspect']},
            {'id': kept, 'status': 'done', 'results': ['Actual handoff'], 'labels': ['Inspect']},
        ]
        self.assertTrue(self.chains.poll(self.app, force=True))
        self.assertFalse(self.chains.poll(self.app, force=True))
        self.disk.save.assert_called_once()
        saved, _ = workspace_state.restore(self.disk.save.call_args.args[0])
        first, second = saved['items']
        self.assertEqual(first['workers'], [])
        self.assertEqual(second['workers'], [live])
        self.assertEqual([m['run'] for m in self.chat.state()['messages']], [live])
        self.assertEqual([m['run'] for m in first['messages'] if m['status'] == 'done'], [kept])
        notice, = [m for m in first['messages'] if m['status'] == 'interrupted']
        self.assertEqual((notice['who'], notice['run']), ('worker', lost))
        self.assertIn('unavailable', notice['text'].lower())
        self.assertIn('unknown', notice['text'].lower())
        self.app.close()
        self.desk(reopen=True)
        self.chat.handle('chat.select', {'id': self.chat.active, 'target': origin})
        self.assertEqual(self.chat.state()['messages'], first['messages'])
        self.assertFalse(self.chat.state()['pendingWorkers'])
        self.assertEqual(self.chat.state()['contextPairs'], 0)
        phone = PhoneActions(self.app).call('state', {})['chat']
        self.assertEqual(phone['messages'], [])
        self.assertNotIn('pendingWorkers', phone)
        self.popen.assert_not_called()

    def test_launch_at_restore_limit_and_immediate_window_close_preserve_new_receipt(self):
        old = [f'{i:032x}' for i in range(12)]
        for run in old:
            self.chat.worker_started(run, 1)
        current = 'ef' * 16
        self.reserve.return_value = current
        self.journal.rows.side_effect = [[], OSError('poll after launch failed')]
        with patch.object(self.chains, 'spawn'):
            self.chains.start(self.app, ['Inspect'])
        self.app.close()
        for saved in self.disk.save.call_args_list:
            workspace_state.restore(saved.args[0])
        self.journal.rows.side_effect = None
        self.journal.rows.return_value = [{'id': current, 'status': 'starting'}]
        self.desk(reopen=True)
        self.assertEqual(self.chat.turn, 0)
        self.assertTrue(self.chat.state()['pendingWorkers'])
        row, = self.chat.snapshot()['items']
        self.assertEqual(row['workers'], [current])
        self.assertEqual([m['run'] for m in row['messages'] if m['status'] == 'interrupted'], old)
        self.journal.control.assert_not_called()

    def test_snapshot_cannot_overwrite_a_restorable_workspace_with_invalid_pending_ids(self):
        self.chat.worker_started('aa' * 16, 1)
        self.app._save()
        self.disk.save.assert_called_once()
        self.chat.handle('chat.new', {'id': self.chat.active})
        self.chat.worker_started('aa' * 16, 1)
        self.app._save()
        self.assertTrue(self.app.warning)
        self.disk.save.assert_called_once()
