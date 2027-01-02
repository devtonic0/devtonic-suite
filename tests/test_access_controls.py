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
from devtonic_suite.phone_actions import PhoneActions
from devtonic_suite.phone_link import PhoneLink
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
        h.phone_record = Mock()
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

    def test_learning_worker_edits_and_git_are_never_inherited_from_saved_rules(self):
        h = self.host
        h.permissions.allows.return_value = True
        for kind in ('learning', 'learning_global', 'steer', 'git_setup'):
            for answer in (False, 'always', True):
                h.decision.return_value = answer
                self.assertIs(h.approve_project(*self.scope, kind, 'Library', 'Preview'), answer is True)
                self.assertIsNone(h.decision.call_args.kwargs['always'])
                self.assertIn('Preview', h.decision.call_args.args[1])
        h.permissions.remember.assert_not_called()
        h.permissions.allows.assert_not_called()

    def test_full_access_skips_git_and_steering_but_not_learning_or_chat_only(self):
        h = self.host
        h.permissions.full_access.return_value = True
        for kind in ('git_setup', 'steer'):
            with self.subTest(kind=kind):
                self.assertTrue(h.approve_project(*self.scope, kind, 'Review', 'Preview'))
                self.assertFalse(h.approve_project(*self.scope, kind, 'Review', 'Preview', project_access=False))
        h.decision.assert_not_called()
        for kind in ('learning', 'learning_global'):
            self.assertFalse(h.approve_project(*self.scope, kind, 'Review', 'Preview'))
        self.assertEqual(h.decision.call_count, 2)
        h.permissions.allows.assert_not_called()
        h.permissions.remember.assert_not_called()

    def test_full_access_rechecks_worker_stop_and_editor_after_checking_permissions(self):
        from devtonic_suite.access_controls import approve_for
        h = self.host
        running = Event()
        running.set()
        h.permissions.full_access.side_effect = lambda project: running.clear() or True
        h.decision.return_value = True
        self.assertFalse(approve_for(running.is_set, h.approve_project, *self.scope, 'git_setup', 'Push', 'Preview'))
        h.permissions.full_access.side_effect = lambda project: setattr(h, 'code_dirty', True) or True
        with self.assertRaises(ProjectError):
            h.approve_project(*self.scope, 'steer', 'Edit', 'Preview')
        h.decision.assert_not_called()

    def test_tracker_removal_is_always_a_single_local_decision(self):
        h = self.host
        h.permissions.allows.return_value = h.permissions.full_access.return_value = True
        h.worker.studio.config = Mock()
        h.worker.studio.config.state.return_value = {'suite.review_tools': False}
        for answer in (False, 'always', True):
            h.decision.return_value = answer
            self.assertIs(h.approve_project(*self.scope, 'remove_progress', 'Remove', 'Check export'), answer is True)
            self.assertIsNone(h.decision.call_args.kwargs['always'])
            self.assertIn('Check export', h.decision.call_args.args[1])
        h.permissions.remember.assert_not_called()
        h.permissions.allows.assert_not_called()
        h.code_dirty = True
        with self.assertRaises(ProjectError):
            h.approve_project(*self.scope, 'remove_progress', 'Remove', 'Task')

    def test_always_allow_is_explicit_and_kind_specific(self):
        h = self.host
        h.decision.return_value = 'always'
        for kind in ('read', 'worker_status', 'edit', 'terminal', 'output', 'context'):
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

    def test_worker_status_is_routine_for_project_access_but_not_chat_only(self):
        h = self.host
        h.worker.studio.config = Mock()
        h.worker.studio.config.state.return_value = {'suite.review_tools': False}
        request = (*self.scope, 'worker_status', 'Check status', 'Recent runs')
        self.assertTrue(h.approve_project(*request))
        h.permissions.allows.assert_called_once_with(self.project, 'local', 'fixture', 'worker_status', 'Recent runs')
        h.permissions.allows.return_value = True
        self.assertFalse(h.approve_project(*request, project_access=False))
        h.decision.assert_not_called()
        h.permissions.remember.assert_not_called()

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
        description = h.confirm.call_args.args[0].lower()
        for term in ('worker chains', 'charges', 'gate', 'push', 'merge', 'github', 'phone'):
            self.assertIn(term, description)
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

    def test_switch_pauses_phone_and_revokes_only_window_grant(self):
        h = self.host
        del h.reply
        h.frame = Mock()
        h.browser = Mock()
        h.send = Mock()
        phone = h.phone = Mock()
        record = h.phone_record
        h.reply(state={**h.state, 'epoch': 34})
        phone.close.assert_called_once_with()
        record.clear.assert_not_called()
        self.assertIsNone(h.phone_record)
        self.assertIsNone(h.phone)
        h.permissions.set_full_access.assert_called_once_with(None, False)

    def test_saved_window_restores_only_its_own_link_then_explicit_unlink_forgets_it(self):
        h = self.host
        del h.reply
        h.frame, h.browser, h.send = Mock(), Mock(), Mock()
        h.worker.studio.saving = True
        h.worker.studio.store = Mock()
        h.worker.studio.epoch = 34
        h.phone = before = Mock()
        with patch('devtonic_suite.phone_link.PhoneLink.restore') as restore, \
                patch('devtonic_suite.phone_store.PhoneStore') as record:
            h.reply(state={**h.state, 'workspace': {'slot': 1}, 'epoch': 34})
            before.close.assert_called_once_with()
            self.assertIs(h.phone, restore.return_value)
            self.assertIs(restore.call_args.args[0], record.return_value)
            h.phone.start.assert_called_once()
            h.reply(state=h.state)
            restore.assert_called_once()
            h.access_request(NS(name='phone.unlink', id=3, epoch=34, args={}))
            restore.return_value.close.assert_called_once_with(unlink=True)
            self.assertIsNone(h.phone)

    def test_unreadable_record_does_not_dial_or_allow_replacement_until_unlink(self):
        h = self.host
        h.worker.studio.saving = True
        h.worker.studio.store = Mock()
        h.state['workspace'] = {'slot': 1}
        with patch('devtonic_suite.phone_link.PhoneLink.restore', side_effect=ValueError('private')), \
                patch('devtonic_suite.phone_store.PhoneStore') as record, \
                patch('devtonic_suite.phone_pairing.relay_origin') as relay:
            h.restore_phone()
            h.access_request(self.request('access.status'))
            self.assertEqual(h.reply.call_args.kwargs['data']['phone'], 'unavailable')
            h.access_request(self.request('phone.pair'))
            relay.assert_not_called()
            record.return_value.clear.side_effect = OSError('private')
            h.access_request(self.request('phone.unlink'))
            self.assertIn('error', h.reply.call_args.kwargs)
            self.assertNotIn('private', str(h.reply.call_args))
            record.return_value.clear.side_effect = None
            h.access_request(self.request('phone.unlink'))
            self.assertEqual(h.reply.call_args.kwargs['data']['phone'], 'closed')

    def test_a_link_cannot_replace_another_or_be_saved_in_a_temporary_window(self):
        h = self.host
        h.phone = Mock()
        h.phone.status.return_value = 'reconnecting'
        with patch('devtonic_suite.phone_pairing.relay_origin') as relay:
            h.access_request(self.request('phone.pair'))
            self.assertIn('error', h.reply.call_args.kwargs)
            h.phone.close.assert_not_called()
            h.phone = h.phone_record = None
            h.access_request(self.request('phone.pair'))
            self.assertIn('error', h.reply.call_args.kwargs)
            relay.assert_not_called()

    def test_unverifiable_folder_does_not_prompt_for_a_relay_or_issue_a_qr(self):
        h = self.host
        h.wx, h.frame = Mock(), Mock()
        h.phone_record.check_identity.side_effect = ProjectError('A stable creation time is required.')
        with patch('devtonic_suite.phone_pairing.relay_origin') as relay:
            h.access_request(self.request('phone.pair'))
            relay.assert_not_called()
            self.assertIn('stable creation time', h.reply.call_args.kwargs['error'])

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
        old.close.assert_called_once_with(unlink=True)

    def test_pairing_panel_is_the_only_authority_and_always_releases_the_transport(self):
        h = self.host
        h.wx, h.frame = Mock(), Mock()
        for outcome in ('cancel', 'error', 'changed', 'approved'):
            received = []

            def phone(origin, confirm, dispatch):
                self.client = Thread(target=lambda: received.append(confirm('012345')), daemon=True)
                return Mock(start=self.client.start)

            def invitation(wx, frame, link, requested, answer, root, *, can_share):
                self.assertIs(can_share, False)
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
                if h.phone:
                    h.phone.remember.assert_called_once_with(h.phone_record)
                self.assertFalse(h.modal)
                h.confirm.assert_not_called()

    def test_failed_pairing_save_offers_unlink_without_reopening_the_workspace(self):
        h = self.host
        h.wx, h.frame = Mock(), Mock()
        with patch('devtonic_suite.phone_link.PhoneLink') as link, \
                patch('devtonic_suite.phone_pairing.invite', return_value=True), \
                patch('devtonic_suite.phone_pairing.relay_origin', return_value='wss://example.test') as relay:
            link.return_value.remember.side_effect = ProjectError('private')
            h.access_request(self.request('phone.pair'))
            link.return_value.close.assert_called_once_with(unlink=True)
            self.assertNotIn('private', h.reply.call_args.kwargs['error'])
            self.assertIsNone(h.phone)
            h.access_request(self.request('access.status'))
            self.assertEqual(h.reply.call_args.kwargs['data']['phone'], 'unavailable')
            h.access_request(self.request('phone.pair'))
            relay.assert_called_once()
            h.phone_record.clear.assert_not_called()
            h.access_request(self.request('phone.unlink'))
            h.phone_record.clear.assert_called_once_with()
            self.assertEqual(h.reply.call_args.kwargs['data']['phone'], 'closed')

    def test_first_phone_request_cannot_race_the_pairing_dialog(self):
        h = self.host
        h.wx, h.frame = Mock(), Mock()
        h.wx.CallAfter = lambda fn, *args: fn(*args)
        arrived, queued = Event(), Event()
        received = []

        def enqueue(owner, actions, name, args, result):
            queued.set()
            result.set_result({'project': 'snapshot'})

        h.queue_phone = enqueue

        def phone(origin, confirm, dispatch):
            def ask():
                arrived.set()
                received.append(dispatch('state', {}))
            self.client = Thread(target=ask, daemon=True)
            return Mock(start=self.client.start)

        def invitation(*_, can_share):
            self.assertTrue(arrived.wait(1))
            self.assertFalse(queued.wait(.1))  # The QR dialog is still modal.
            return True

        with patch('devtonic_suite.phone_link.PhoneLink', phone), \
                patch('devtonic_suite.phone_pairing.invite', invitation), \
                patch('devtonic_suite.phone_pairing.relay_origin', return_value='wss://example.test'):
            h.pair_phone()
            self.client.join(2)
        self.assertEqual([row['project'] for row in received], ['snapshot'])
        self.assertRegex(received[0].get('draftScope', ''), '^[0-9a-f]{32}$')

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

    def test_phone_receives_only_the_specific_missing_queue_refusal(self):
        from devtonic_suite.worker_queue import MissingQueueSelector
        h = self.host
        h.phone, h.wx = Mock(), Mock()
        actions = Mock(epoch=33)
        for name, failure, expected in (('workerQueue', MissingQueueSelector(), MissingQueueSelector),
                                        ('workerQueue', ProjectError('local detail'), ValueError),
                                        ('workerStart', MissingQueueSelector(), ValueError)):
            actions.call.side_effect = failure
            result = Future()
            h.queue_phone(h.phone, actions, name, {}, result)
            h.worker.jobs.get_nowait()()
            self.assertIs(type(result.exception()), expected)
            self.assertNotIn('local detail', str(result.exception()))

    def test_open_edits_block_project_work_in_the_snapshot_and_at_admission(self):
        h = self.host
        h.phone = Mock()
        h.wx = Mock()
        actions = Mock(epoch=33)
        actions.call.return_value = {'work': dict(canPrompt=True, canStart=True)}
        h.code_dirty = True
        result = Future()
        h.queue_phone(h.phone, actions, 'state', {}, result)
        h.worker.jobs.get_nowait()()
        work = result.result()['work']
        self.assertFalse(work['canStart'] or work['canPrompt'])
        self.assertIn('Save', work['startReason'])
        self.assertEqual(work['promptReason'], work['startReason'])
        for name in ('work', 'workerStart', 'workerQueue'):
            h.code_dirty = False
            result = Future()
            h.queue_phone(h.phone, actions, name, {}, result)
            h.code_dirty = True
            h.worker.jobs.get_nowait()()
            with self.assertRaises(ValueError):
                result.result()
        actions.call.assert_called_once()

    def test_new_project_guards_block_final_admission_but_only_restrict_an_admitted_reply(self):
        h = self.host
        h.wx = NS(CallAfter=lambda fn, *args: fn(*args))
        h.worker.studio.state = lambda: h.state
        h.phone = PhoneLink('wss://example.test', bool, dict)
        h.phone._status = 'linked'  # Exercise real final admission without a transport.
        actions = PhoneActions(h.worker.studio, controls=True, work=True)

        def guard():
            h.modal = h._project_decision = approval
            h.code_dirty = not approval

        def call(name, args, *, admission, worker_titles):
            self.assertIs(worker_titles, False)
            if before:
                guard()
            with admission:
                admitted.append(name)
            guard()  # The turn can open its own approval while building the snapshot.
            return dict(chat=dict(canSend=True, canStop=True), workers=[dict(canResume=True)],
                        work=dict(canPrompt=True, canStart=True))

        actions.call = call
        for name in ('work', 'workerStart', 'workerQueue'):
            for approval in (True, False):
                for before in (True, False):
                    with self.subTest(action=name, approval=approval, before=before):
                        h.modal = h._project_decision = h.code_dirty = False
                        admitted, result = [], Future()
                        h.queue_phone(h.phone, actions, name, {}, result)
                        h.worker.jobs.get_nowait()()
                        self.assertFalse(h.pending)
                        self.assertEqual(admitted, [] if before else [name])
                        if before:
                            self.assertIsInstance(result.exception(), ValueError)
                            continue
                        self.assertIsNone(result.exception())
                        data = result.result()
                        self.assertTrue(data['chat']['canStop'])
                        self.assertIs(data['chat']['canSend'], not approval)
                        self.assertIs(data['workers'][0]['canResume'], not approval)
                        self.assertFalse(data['work']['canPrompt'] or data['work']['canStart'])
                        self.assertIn('approval' if approval else 'Save', data['work']['startReason'])
                        self.assertEqual(data['work']['promptReason'], data['work']['startReason'])

    def test_late_visibility_or_owner_change_still_withholds_the_phone_snapshot(self):
        h = self.host
        h.wx = NS(CallAfter=lambda fn, *args: fn(*args))
        h.worker.studio.state = lambda: h.state
        h.phone = Mock()
        actions = Mock(epoch=33)

        def call(*args, **kwargs):
            setattr(h, field, changed)
            return {'project': 'demo'}

        actions.call.side_effect = call
        for name in ('state', 'work'):
            for field, changed in [('phone', None), ('state', {'epoch': 34}), ('modal', True), ('closed', True),
                                   ('restarting', True), ('writing', True), ('switching', 1), ('signing_in', 1)]:
                with self.subTest(name=name, field=field), patch.object(h, field, getattr(h, field)):
                    result = Future()
                    h.queue_phone(h.phone, actions, name, {}, result)
                    h.worker.jobs.get_nowait()()
                    self.assertIsInstance(result.exception(), ValueError)

    def test_no_discovery_grant_is_shown_as_active_without_a_window_bus(self):
        h = self.host
        h.phone = Mock(work=True, windows=True)
        h.phone.status.return_value = 'linked'
        h.access_request(self.request('access.status'))
        self.assertIs(h.reply.call_args.kwargs['data']['windows'], False)
        self.assertIs(h.reply.call_args.kwargs['data']['work'], True)
        h._phone_windows = Mock()
        h.access_request(self.request('access.status'))
        self.assertIs(h.reply.call_args.kwargs['data']['windows'], True)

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

    def test_project_decision_keeps_phone_connected_and_stop_available_but_not_approval(self):
        h = self.host
        h.wx = Mock()
        h.wx.CallAfter = lambda fn, *args, **kwargs: fn(*args, **kwargs)
        h.worker.studio.state = Mock(return_value=h.state)
        actions = Mock(epoch=33)
        h.phone = Mock()
        def choose(*args, **kwargs):
            self.assertTrue(h.modal)
            for name in ('state', 'stop', 'workerStop', 'workerPause', 'send', 'workerResume', 'new'):
                reply = Future()
                h.queue_phone(h.phone, actions, name, {}, reply)
                if name in ('state', 'stop', 'workerStop', 'workerPause'):
                    self.assertFalse(h.worker.jobs.empty(), name)
                    h.worker.jobs.get_nowait()()
                    self.assertEqual(reply.result(timeout=.1), actions.call.return_value)
                else:
                    self.assertIsInstance(reply.exception(timeout=.1), ValueError)
            return False
        h.decision.side_effect = choose
        self.assertFalse(h.approve_project(*self.scope, 'edit', 'Review', 'diff'))
        self.assertFalse(h.pending)
        self.assertFalse(h.modal)
        h.permissions.remember.assert_not_called()
