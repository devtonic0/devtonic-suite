"""Window operations must not leave user input or a child command behind."""
import json
import os
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from devtonic_suite import project_command
from devtonic_suite.desktop import Desktop, Worker
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.project_tools import ProjectTools
from devtonic_suite.studio import Request


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.host = Desktop.__new__(Desktop)
        self.host.__dict__.update(ready=True, closed=False, modal=False, pending=set(), entry=Path(__file__).resolve(),
                                  signing_in=None, dirty=False, code_dirty=False, writing=False, restarting=False,
                                  state={'epoch': 1, 'chat': {'busy': False, 'pending': []}, 'review': {'locked': False},
                                         'workspace': {'warning': ''}}, wx=Mock(), browser=Mock(), frame=Mock(),
                                  token='ui', view=Mock(), send=Mock(), worker=Mock())
        self.host.view.GetCurrentURL.return_value = self.host.entry.as_uri()
        self.host.worker.library.status.return_value = {'busy': False}

    def send(self, number, name, **args):
        raw = json.dumps(dict(token='ui', id=number, epoch=1, name=name, args=args))
        self.host.message(SimpleNamespace(GetString=lambda: raw))

    def test_settings_prompts_do_not_wait_for_background_views_but_close_still_does(self):
        h = self.host
        h.worker.studio.epoch = 1
        h.worker.studio.project = SimpleNamespace(root=Path('fixture'))
        h.phone = None
        h.permissions = Mock()
        h.permissions.full_access.return_value = False
        h.permissions.count.return_value = 0
        h.confirm = Mock(return_value=False)
        h.pair_phone = Mock()
        self.send(1, 'workspace.view', drafts={})
        self.send(2, 'files.list', path='')
        self.send(3, 'git.status')
        self.assertEqual(h.pending, {1, 2, 3})
        self.send(4, 'access.full', enabled=True)
        self.send(5, 'phone.pair')
        h.confirm.assert_called_once()
        h.pair_phone.assert_called_once()
        h.permissions.set_full_access.assert_not_called()
        event = Mock(CanVeto=lambda: True)
        h.close(event)
        event.Veto.assert_called_once()
        # One actual mutation amid background acknowledgements must still block
        # both. Reuse a completed request ID to catch stale exemptions.
        h.reply(id=1, error='View could not be saved')
        self.send(1, 'chat.send', id=1, version=0, text='Fixture')
        self.send(6, 'access.full', enabled=True)
        self.send(7, 'phone.pair')
        h.confirm.assert_called_once()
        h.pair_phone.assert_called_once()
        self.assertIn('error', h.send.call_args.args[1])
        self.assertFalse(h._idle())
        h.reply(id=1)
        self.assertTrue(h._idle())
        self.assertEqual(h.pending, {2, 3})

    def test_view_save_arriving_in_native_confirmation_does_not_discard_a_decision(self):
        h = self.host
        h.worker.studio.epoch = 1
        h.worker.studio.project = SimpleNamespace(root=Path('fixture'))
        h.phone = None
        h.permissions = Mock()
        h.permissions.full_access.return_value = True
        h.permissions.count.return_value = 0
        h.confirm = lambda _: self.send(12, 'workspace.view', drafts={}) or True
        self.send(11, 'access.full', enabled=True)
        h.permissions.set_full_access.assert_called_once_with(h.worker.studio.project, True)
        self.assertEqual(h.pending, {12})
        h.reply(id=12)
        h.permissions.set_full_access.reset_mock()
        h.confirm = lambda _: self.send(14, 'ui.guard', writing=True, dirty=False) or True
        self.send(13, 'access.full', enabled=True)
        h.permissions.set_full_access.assert_not_called()

    def test_switch_freezes_input_until_matching_reply_even_on_failure(self):
        h = self.host
        for name, args in [('workspace.open', {'id': 'a'*32}), ('workspace.close', {}), ('project.pick', {})]:
            with self.subTest(name=name):
                h.view.Enable.reset_mock()
                h.worker.jobs.put.reset_mock()
                h.wx.DirDialog = Mock()
                h.wx.DirDialog.return_value = picker = Mock()
                picker.__enter__ = Mock(return_value=picker)
                picker.__exit__ = Mock(return_value=False)
                picker.ShowModal.return_value = h.wx.ID_OK
                picker.GetPath.return_value = str(h.entry.parent)
                h.wx.DD_DIR_MUST_EXIST = 1
                self.send(1, name, **args)
                h.view.Enable.assert_called_once_with(False)
                self.assertIn(1, h.pending)
                self.send(2, 'chat.new', id=1)
                h.worker.jobs.put.assert_called_once()
                h.reply(id=3, data=True)
                h.view.Enable.assert_called_once_with(False)
                h.reply(id=1, error='Cannot switch workspaces.')
                self.assertEqual(h.view.Enable.call_args_list, [call(False), call(True)])
                self.assertFalse(h.pending)
        self.send(5, 'workspace.close')
        h.view.Enable.side_effect = lambda enabled: self.assertEqual(h.state['epoch'], 2) if enabled else None
        h.reply(id=5, data=True, state={**h.state, 'epoch': 2})
        h.view.Enable.assert_called_with(True)
        self.assertEqual(h.state['epoch'], 2)

    def test_view_save_publishes_warning_and_recovery_not_every_keystroke(self):
        studio, replies = Mock(), Queue()
        studio.chat.workspace.busy = False
        studio.warning = ''
        studio.state.side_effect = lambda: {'epoch': 0, 'workspace': {'warning': studio.warning}}

        def update(epoch, name, args):
            if args['drafts']:
                studio.warning = 'Not saved.'
                raise ProjectError(studio.warning)
            studio.warning = ''
            return True

        studio.handle.side_effect = update
        worker = Worker(studio, lambda **reply: replies.put(reply), Mock())
        try:
            for i, drafts in enumerate(({'1': 'draft'}, {}, {}), 1):
                worker.jobs.put((Request(i, 0, 'workspace.view', {'drafts': drafts}), None))
            first, retry, unchanged = [replies.get(timeout=3) for _ in range(3)]
            self.assertEqual(first['state']['workspace']['warning'], 'Not saved.')
            self.assertEqual(retry['state']['workspace']['warning'], '')
            self.assertNotIn('state', unchanged)
        finally:
            worker.jobs.put(None)
            worker.thread.join(3)

    def test_close_waits_for_local_command_cleanup_not_provider_completion(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.enterContext(patch.dict(os.environ, HERMES_HOME=str(home / 'private')))
        folder = home / 'project'
        folder.mkdir()
        started, stopped, cleaning, release, idle, provider = [Event() for _ in range(6)]
        commands = ProjectTools(Project(folder), lambda *_: True, stopped)
        studio = Mock()
        studio.chat.workspace.busy = False
        studio.chat.workspace.plan.project_tools = commands
        studio.close.side_effect = stopped.set
        host = self.host
        host.worker = Worker(studio, Mock(), Mock())
        host.state['chat']['busy'] = True
        host.confirm = Mock(return_value=True)
        event = Mock(CanVeto=lambda: True)
        destroyed = Event()
        host.frame.Destroy.side_effect = destroyed.set

        def running(project, text, ask, cancel, *, consent_read):
            self.assertTrue(callable(consent_read))
            ask('terminal', 'Run?', 'fixture')
            started.set()
            cancel.wait(4)
            cleaning.set()
            release.wait(4)
            idle.set()
            raise ProjectError('Stopped')

        def turn():
            commands.call('terminal', {'command': 'python -m unittest'})
            provider.wait(4)

        with patch.object(project_command, 'run', side_effect=running):
            agent = Thread(target=turn)
            closing = Thread(target=host.close, args=(event,))
            agent.start()
            try:
                self.assertTrue(started.wait(2))
                closing.start()
                self.assertTrue(cleaning.wait(2))
                self.assertFalse(destroyed.wait(.15), 'destroyed frame with live command')
                release.set()
                self.assertTrue(destroyed.wait(2), 'unrelated provider I/O blocked closing')
                self.assertTrue(idle.is_set() and agent.is_alive())
            finally:
                stopped.set()
                release.set()
                provider.set()
                if closing.ident:
                    closing.join(3)
                agent.join(3)
                host.worker.jobs.put(None)
                host.worker.thread.join(3)
