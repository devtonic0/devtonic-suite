"""Only explicit desktop decisions can expand project access or start pairing."""
from concurrent.futures import Future
import json
from pathlib import Path
from queue import Queue
from threading import Event, Thread
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from devtonic_suite.desktop import Desktop
from devtonic_suite.project import ProjectError
from devtonic_suite.studio import decode


class AccessControlTests(unittest.TestCase):
    def setUp(self):
        self.host = h = Desktop.__new__(Desktop)
        h._native = lambda fn: fn()
        h.confirm = Mock(return_value=False)
        h.decision = Mock(return_value=False)
        h.closed = h.modal = h.writing = h.code_dirty = h.restarting = False
        h.signing_in = h.switching = None
        h.pending = set()
        h.permissions = Mock()
        h.permissions.allows.return_value = False
        h.permissions.full_access.return_value = False
        h.permissions.count.return_value = 0
        h.phone = None
        h.state = {'epoch': 33, 'project': 'demo', 'chat': {'busy': False, 'pending': []},
                   'review': {'locked': False}}
        self.project = NS(root=Path('demo'))
        h.worker = NS(studio=NS(project=self.project, epoch=33), jobs=Queue())
        h.reply = Mock()
        self.scope = self.project, 'First chat', 'local', 'fixture'

    def request(self, name, **args):
        return decode(json.dumps(dict(id=3, epoch=33, token='fixture', name=name, args=args)), 'fixture')

    def test_one_time_approval_decline_and_close_never_remember(self):
        h = self.host
        for answer in (False, None, 'unexpected', True):
            h.decision.return_value = answer
            self.assertIs(h.approve_project(*self.scope, 'edit', 'Edit', 'private diff'), answer is True)
            h.permissions.remember.assert_not_called()

    def test_always_allow_is_explicit_and_kind_specific(self):
        h = self.host
        h.decision.return_value = 'always'
        for kind in ('read', 'edit', 'terminal', 'output', 'context'):
            with self.subTest(kind=kind):
                preview = '["git", "status"]' if kind == 'terminal' else 'preview'
                self.assertTrue(h.approve_project(*self.scope, kind, 'Check details', preview))
                h.permissions.remember.assert_called_once_with(self.project, 'local', 'fixture', kind, preview)
                self.assertIn('Always allow', str(h.decision.call_args))
                h.permissions.remember.reset_mock()
        h.permissions.allows.return_value = True
        h.decision.reset_mock()
        self.assertTrue(h.approve_project(*self.scope, 'edit', 'Edit', 'diff'))
        h.decision.assert_not_called()
        h.code_dirty = True
        for kind in ('edit', 'terminal'):
            with self.assertRaises(ProjectError):
                h.approve_project(*self.scope, kind, 'Action', 'detail')
        h.modal = True
        self.assertFalse(h.approve_project(*self.scope, 'read', 'Action', 'detail'))

    def test_native_confirmation_and_idle_state_are_required_for_full_access(self):
        h = self.host
        for args in ({'enabled': 1}, {'enabled': True, 'project': 'bad'}, {'enabled': None}, {}):
            self.assertIsNone(self.request('access.full', **args))
        self.assertIsNone(self.request('access.remember', kind='edit'))
        self.assertIsNone(self.request('access.clear', id=1))
        enable = self.request('access.full', enabled=True)
        self.assertIsNotNone(enable)
        h.access_request(enable)
        h.permissions.set_full_access.assert_not_called()
        h.confirm.assert_called_once()
        self.assertIn('demo', str(h.confirm.call_args))
        h.confirm.return_value = True
        h.state['chat']['busy'] = True
        h.access_request(enable)
        h.permissions.set_full_access.assert_not_called()
        h.state['chat']['busy'] = False
        h.access_request(enable)
        h.permissions.set_full_access.assert_called_once_with(self.project, True)
        h.state['chat']['busy'] = True
        h.access_request(self.request('access.full', enabled=False))
        h.permissions.set_full_access.assert_called_with(self.project, False)
        h.access_request(self.request('access.clear'))
        h.permissions.clear.assert_called_once_with(self.project)
        self.assertEqual(h.confirm.call_count, 2)

    def test_replaced_project_cannot_inherit_confirmation_even_in_the_same_epoch(self):
        h = self.host

        def replace_project(_prompt):
            h.worker.studio.project = NS(root=self.project.root)
            return True

        h.confirm.side_effect = replace_project
        h.access_request(self.request('access.full', enabled=True))
        h.confirm.assert_called_once()
        h.permissions.set_full_access.assert_not_called()
        self.assertIn('error', h.reply.call_args.kwargs)
        self.assertFalse(h.modal)

    def test_switch_revokes_window_grant_and_link(self):
        h = self.host
        del h.reply
        h.frame = Mock()
        h.browser = Mock()
        h.send = Mock()
        phone = h.phone = Mock()
        h.reply(state={**h.state, 'epoch': 34})
        phone.close.assert_called_once()
        self.assertIsNone(h.phone)
        h.permissions.set_full_access.assert_called_once_with(None, False)

    def test_an_active_turn_paused_queue_review_or_save_still_blocks_both_prompts(self):
        h = self.host
        h.confirm.return_value = True
        h.pair_phone = Mock()
        for owner, key, value in [(h.state['chat'], 'busy', True), (h.state['chat'], 'pending', ['test']),
                                  (h.state['review'], 'locked', True), (h.__dict__, 'writing', True),
                                  (h.__dict__, 'signing_in', 23)]:
            with self.subTest(key=key):
                old, owner[key] = owner[key], value
                try:
                    h.access_request(self.request('access.full', enabled=True))
                    h.access_request(self.request('phone.pair'))
                    h.confirm.assert_not_called()
                    h.permissions.set_full_access.assert_not_called()
                    h.pair_phone.assert_not_called()
                finally:
                    owner[key] = old

    def test_phone_link_can_only_be_initiated_by_an_idle_native_owner(self):
        h = self.host
        for args in ({'url': 'ws://a'}, {'allow': True}, {'key': 'abc'}):
            self.assertIsNone(self.request('phone.pair', **args))
        pair = self.request('phone.pair')
        self.assertIsNotNone(pair)
        h.pending.add(9)
        with patch.object(h, 'pair_phone') as show:
            h.access_request(pair)
            show.assert_not_called()
            h.pending.clear()
            h.access_request(pair)
            show.assert_called_once()
        h.phone = old = Mock()
        h.access_request(self.request('phone.unlink'))
        self.assertIsNone(h.phone)
        old.close.assert_called_once()

    def test_pairing_panel_is_the_only_authority_and_always_releases_the_transport(self):
        h = self.host
        h.wx, h.frame = Mock(), Mock()
        for outcome in ('cancel', 'error', 'changed', 'approved'):
            received = []

            def phone(origin, confirm, dispatch):
                self.client = Thread(target=lambda: received.append(confirm('012345')), daemon=True)
                return Mock(start=self.client.start)

            def invitation(wx, frame, link, requested, answer, root):
                self.assertEqual(requested.result(timeout=1), '012345')
                self.assertEqual(root, self.project.root)
                if outcome == 'error':
                    raise ValueError
                if outcome == 'cancel':
                    return False
                if outcome == 'changed':
                    h.worker.studio.epoch += 1
                answer.set_result(True)
                self.client.join(1)
                return outcome == 'approved'

            h.worker.studio.epoch = 33
            with self.subTest(outcome=outcome), patch('devtonic_suite.phone_link.PhoneLink', phone), \
                    patch('devtonic_suite.phone_pairing.invite', invitation), \
                    patch('devtonic_suite.phone_pairing.relay_origin', return_value='wss://example.test'):
                h.access_request(self.request('phone.pair'))
                self.client.join(1)
                self.assertEqual(received, [outcome == 'approved'])
                self.assertEqual(h.phone is not None, outcome == 'approved')
                self.assertFalse(h.modal)
                h.confirm.assert_not_called()

    def test_first_phone_request_cannot_race_the_pairing_dialog(self):
        h = self.host
        h.wx, h.frame = Mock(), Mock()
        h.wx.CallAfter = lambda fn, *args: fn(*args)
        arrived, queued = Event(), Event()
        received = []

        def enqueue(owner, actions, name, args, result):
            queued.set()
            result.set_result('snapshot')

        h.queue_phone = enqueue

        def phone(origin, confirm, dispatch):
            def ask():
                arrived.set()
                received.append(dispatch('state', {}))
            self.client = Thread(target=ask, daemon=True)
            return Mock(start=self.client.start)

        def invitation(*_):
            self.assertTrue(arrived.wait(1))
            self.assertFalse(queued.wait(.1))  # The QR dialog is still modal.
            return True

        with patch('devtonic_suite.phone_link.PhoneLink', phone), \
                patch('devtonic_suite.phone_pairing.invite', invitation), \
                patch('devtonic_suite.phone_pairing.relay_origin', return_value='wss://example.test'):
            h.pair_phone()
            self.client.join(2)
        self.assertEqual(received, ['snapshot'])

    def test_queued_phone_write_rechecks_link_and_generation_on_worker(self):
        h = self.host
        h.wx = Mock()
        h.wx.CallAfter = lambda fn, *args, **kwargs: fn(*args, **kwargs)
        # A draft or layout save can still be awaiting its renderer ack. It
        # must serialize with the phone action, not randomly refuse it.
        h.pending.add(42)
        for close, change in ((True, False), (False, True), (False, False)):
            with self.subTest(close=close, change=change):
                h.phone = old = Mock()
                h.worker.studio.epoch = 33
                h.worker.studio.state = Mock(return_value=h.state)
                h.reply.reset_mock()
                actions = Mock(epoch=33)
                result = Future()
                h.queue_phone(old, actions, 'stop', {}, result)
                if close:
                    h.phone = None
                if change:
                    h.worker.studio.epoch += 1
                h.worker.jobs.get_nowait()()
                self.assertEqual(h.pending, {42})
                if close or change:
                    self.assertIsInstance(result.exception(timeout=.2), ValueError)
                    actions.call.assert_not_called()
                else:
                    self.assertEqual(result.result(timeout=.2), actions.call.return_value)
                    h.reply.assert_called_once_with(state=h.state)

    def test_phone_mutation_holds_gui_guard_until_state_delivery_even_on_failure(self):
        h = self.host
        h.wx = Mock()
        callbacks = Queue()
        h.wx.CallAfter = lambda fn, *args, **kwargs: callbacks.put(lambda: fn(*args, **kwargs))
        h.worker.studio.state = Mock(return_value=h.state)
        for outcome in ('accepted', 'error', 'cancelled', 'unlinked'):
            with self.subTest(outcome=outcome):
                h.phone = phone = Mock()
                h.reply.reset_mock()
                actions = Mock(epoch=33)
                result = Future()
                if outcome == 'error':
                    actions.call.side_effect = ValueError('refused')
                h.queue_phone(phone, actions, 'new', {}, result)
                self.assertFalse(h._idle())
                event = Mock()
                h.close(event)
                event.Veto.assert_called_once()
                if outcome == 'cancelled':
                    self.assertTrue(result.cancel())
                if outcome == 'unlinked':
                    h.access_request(self.request('phone.unlink'))
                    phone.close.assert_called_once()
                h.worker.jobs.get_nowait()()
                self.assertFalse(h._idle())
                callbacks.get_nowait()()
                self.assertTrue(h._idle())
                self.assertTrue(callbacks.empty())
                if outcome == 'accepted':
                    h.reply.assert_called_once_with(state=h.state)
                if outcome in ('cancelled', 'unlinked'):
                    actions.call.assert_not_called()

    def test_phone_read_does_not_block_idle_actions(self):
        h = self.host
        h.phone = Mock()
        actions = Mock(epoch=33)
        result = Future()
        h.queue_phone(h.phone, actions, 'state', {}, result)
        self.assertTrue(h._idle())
        h.worker.jobs.get_nowait()()
        self.assertEqual(result.result(timeout=.1), actions.call.return_value)
        h.reply.assert_not_called()
