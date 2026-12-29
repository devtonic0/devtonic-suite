"""The native host owns the restart, never the renderer or a webview URL."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from devtonic_suite.desktop import Desktop
from devtonic_suite.project import ProjectError
from devtonic_suite.studio import decode


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.host = Desktop.__new__(Desktop)
        self.host.__dict__.update(ready=True, closed=False, modal=False, pending=set(), entry=Path(__file__).resolve(),
                                  signing_in=None, dirty=False, writing=False, restarting=False, lease=Mock(),
                                  state={'epoch': 1, 'chat': {'busy': False, 'pending': []}, 'review': {'locked': False},
                                         'workspace': {'warning': ''}}, wx=Mock(), browser=Mock(),
                                  token='ui', frame=Mock(), updates=Mock(), view=Mock(), reply=Mock(), worker=Mock())
        self.host.worker.studio.warning = ''
        self.host.worker.studio.chat.blocked = False
        self.host.worker.library.status.return_value = {'busy': False}
        self.host.view.GetCurrentURL.return_value = self.host.entry.as_uri()
        self.host.updates.action.return_value = dict(phase='ready', enabled=True, version='0.1.0a9')
        self.host.updates.prepare_restart.return_value = True
        self.host.wx.CallAfter.side_effect = lambda fn, *args: fn(*args)
        self.host._start_restart = Mock(side_effect=lambda fn: fn())

    def event(self, **kw):
        return SimpleNamespace(GetString=lambda: json.dumps(dict(id=1, epoch=1, name='app.restart', token='ui',
                                                                  args={'version': '0.1.0a9'}) | kw))

    def test_no_arbitrary_arguments_or_stale_version(self):
        for args in ({}, {'version': 'x'}, {'version': []}, {'version': '0.1.0a9', 'command': 'anything'}):
            self.assertIsNone(decode(self.event(args=args).GetString(), 'ui'))
        for event in (self.event(epoch=0), self.event(token='wrong'), self.event(args={'version': '0.1.0a8'})):
            self.host.message(event)
        self.host.updates.prepare_restart.assert_not_called()
        self.host.frame.Close.assert_not_called()

    def test_restart_does_not_interrupt_work_or_bypass_disabled_updates(self):
        h = self.host
        for obj, field, value in [(h.__dict__, 'dirty', True), (h.__dict__, 'writing', True),
                                  (h.__dict__, 'pending', {5}), (h.__dict__, 'signing_in', 4),
                                  (h.__dict__, 'modal', True), (h.__dict__, 'restarting', True),
                                  (h.state['workspace'], 'warning', 'Not saved'), (h.state['review'], 'locked', True),
                                  (h.state['chat'], 'pending', ['waiting']), (h.state['chat'], 'busy', True),
                                  (h.updates.action.return_value, 'enabled', False),
                                  (h.updates.action.return_value, 'phase', 'downloading')]:
            with self.subTest(field=field):
                original, obj[field] = obj[field], value
                h.message(self.event())
                obj[field] = original
                h.updates.prepare_restart.assert_not_called()
                h.frame.Close.assert_not_called()
                self.assertFalse(h.closed)

    def test_failed_reservation_keeps_app_open_and_reenables_actions(self):
        h = self.host
        h.updates.prepare_restart.side_effect = ProjectError('Close the other windows.')
        h.message(self.event())
        h.reply.assert_called_with(id=1, error='Close the other windows.')
        h.frame.Close.assert_not_called()
        self.assertFalse(h.closed or h.restarting)
        h.view.Enable.assert_called_with(True)

    def test_local_model_job_blocks_restart_before_and_after_queuing(self):
        h = self.host
        for busy in ([True], [False, True]):
            with self.subTest(busy=busy):
                h.worker.library.status.side_effect = [{'busy': flag} for flag in busy]
                h.message(self.event())
                h.updates.prepare_restart.assert_not_called()
                h.frame.Close.assert_not_called()
                self.assertFalse(h.restarting)
                self.assertIn('model', h.reply.call_args.kwargs['error'])

    def test_normal_quit_must_confirm_interrupting_a_model_download(self):
        h, event = self.host, Mock()
        h.worker.library.status.return_value = {'busy': True}
        h.confirm = Mock(return_value=False)
        event.CanVeto.return_value = True
        h.close(event)
        event.Veto.assert_called_once()
        self.assertIn('model', h.confirm.call_args.args[0])
        self.assertFalse(h.closed)
        h.worker.library.cancel.assert_not_called()
        h.frame.Destroy.assert_not_called()

    def test_verified_handoff_closes_only_once_after_last_workspace_save(self):
        h = self.host
        order = []
        h.worker.studio.flush.side_effect = lambda: order.append('save')
        h.updates.prepare_restart.side_effect = lambda lease, version: order.append('handoff') or True
        h.frame.Close.side_effect = lambda force: order.append('close')
        h.message(self.event())
        h.message(self.event())
        self.assertEqual(order, ['save', 'handoff', 'close'])
        h.updates.prepare_restart.assert_called_once_with(h.lease, '0.1.0a9')
        h.updates.finish.assert_not_called()
        h.view.Enable.assert_called_once_with(False)

    def test_save_failure_is_not_a_restart(self):
        h = self.host
        h.worker.studio.flush.side_effect = ProjectError('Not saved.')
        h.message(self.event())
        h.reply.assert_called_with(id=1, error='Not saved.')
        h.updates.prepare_restart.assert_not_called()
        h.frame.Close.assert_not_called()
