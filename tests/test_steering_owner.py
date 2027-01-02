"""Panel decisions must not occupy the queue serving the linked phone."""
from concurrent.futures import Future, wait
from contextlib import nullcontext
from queue import Queue
import sys
from threading import Event, current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import test_project_tabs as fixtures
from devtonic_suite.desktop import Worker
from devtonic_suite.phone_actions import PhoneActions
from devtonic_suite.worker_chains import Chains
from devtonic_suite.worker_store import WorkerStore


class SteeringOwnerTests(unittest.TestCase):
    make = fixtures.ProjectTabTests.make
    send = fixtures.ProjectTabTests.send

    def setUp(self):
        fixtures.ProjectTabTests.setUp(self)
        a = self.first
        self.tabs.select(a)
        self.frame._reviewing = False
        studio = self.studio = fixtures.ProjectTabTests.studio(self)
        studio.chat.check_editor = a.check_editor
        redact = SimpleNamespace(redact_sensitive_text=lambda text, **kw: text)
        self.enterContext(patch.dict(sys.modules, {'agent.redact': redact}))
        self.runner = WorkerStore(studio.project)
        self.run_id = self.runner.reserve('local', 'fixture', ['One', 'Two'])
        self.enterContext(self.runner.claim(self.run_id))
        self.runner.enable_steering(self.run_id, queue=False, workflow=False)
        self.runner.begin_stage(self.run_id, 1, 'One')
        self.chains = studio.chains = Chains(studio.project.root.parent, a.confirm_chain, a.approve_project)
        self.chains.bind(studio.project)
        self.chains.poll(studio, force=True)
        a.state = studio.state()
        row, = self.chains.state['runs']
        self.args = dict(run=self.run_id, revision=row['revision'], stage=1, mode='append',
                         text='A private change', enabled=False)
        self.events, self.replies = Queue(), Queue()
        a.wx.CallAfter.side_effect = lambda fn, *args, **kw: fn(*args, **kw) if args or kw else self.events.put(fn)
        a.send.side_effect = lambda name, data: self.replies.put(data) if name == 'receiveStudio' and 'id' in data else None
        a.phone = Mock(worker_titles=False)
        a.phone.admission.return_value = nullcontext()
        self.actions = PhoneActions(studio, controls=True, work=True)
        a.worker = Worker(studio, a.deliver, Mock())
        self.addCleanup(lambda: None if a.closed else a.dispose())

    def phone(self, name, **args):
        reply = Future()
        self.first.queue_phone(self.first.phone, self.actions, name, args, reply)
        self.assertTrue(wait([reply], timeout=1).done, 'The native review blocked phone ' + name)
        return reply.result()

    def decide(self, answer):
        # Exercise the real CallAfter, nested decision and cancellation paths.
        # Surface assertions from the nested loop rather than a generic host error.
        errors = []
        def run():
            try:
                return answer()
            except Exception as error:
                errors.append(error)
                return False

        review = Mock()
        review.run.side_effect = run
        with patch('devtonic_suite.sheets.sheet', return_value=nullcontext(review)):
            self.send(self.first, 'workers.steer', **self.args)
            self.events.get(timeout=2)()
        if errors:
            raise errors[0]
        review.run.assert_called_once()
        return review

    def reply(self):
        reply = self.replies.get(timeout=2)
        self.assertEqual(reply['id'], 5)
        self.assertNotIn(5, self.first.pending)
        self.assertNotIn(self.args['text'], repr(reply))
        return reply

    def test_phone_poll_and_worker_stop_dismiss_review_and_beat_late_yes(self):
        def nested():
            self.assertIn(5, self.first.pending)
            state = self.phone('state')
            self.assertNotIn(self.args['text'], repr(state))
            self.assertFalse(state['work']['canPrompt'])
            worker, = state['workers']
            self.assertTrue(worker['canStop'])
            chat = state['chat']
            stopped = self.phone('workerStop', id=chat['id'], version=chat['version'], run=worker['id'])
            self.assertEqual(stopped['workers'][0]['status'], 'stopping')
            self.events.get(timeout=2)()  # Process cancellation in the sheet's event loop.
            return True

        review = self.decide(nested)
        review.finish.assert_called_once_with()
        self.assertIn('error', self.reply())
        row, = self.runner.rows()
        self.assertEqual(row['status'], 'stopping')
        self.assertEqual(row['steering']['pending'], 0)

    def test_phone_stop_turn_still_available_without_stopping_chain(self):
        ws = self.studio.chat.workspace
        ws.busy = True
        self.addCleanup(setattr, ws, 'busy', False)
        def nested():
            chat = self.phone('state')['chat']
            self.assertTrue(chat['canStop'])
            stopped = self.phone('stop', id=chat['id'], version=chat['version'])
            self.assertFalse(stopped['chat']['canStop'])
            self.assertEqual(stopped['workers'][0]['status'], 'running')
            # Even a fast terminal event cannot revive the pending approval.
            ws._results.put(('answer', 'discarded'))
            self.first.worker.jobs.put(self.studio.tick)
            self.assertFalse(self.phone('state')['chat']['busy'])
            return True

        self.decide(nested)
        self.assertIn('error', self.reply())
        self.assertFalse(self.runner.checkpoint(self.run_id, 1))

    def test_full_access_applies_a_live_edit_without_a_sheet_but_still_checks_revision(self):
        self.first.permissions.full_access.return_value = True
        with patch('devtonic_suite.desktop.sheets.decision', return_value=False) as decision:
            self.send(self.first, 'workers.steer', **self.args)
            self.events.get(timeout=2)()
            reply = self.reply()
            self.assertNotIn('error', reply)
            self.assertTrue(reply['data']['ok'])
            self.send(self.first, 'workers.steer', **self.args)
            self.assertIn('error', self.reply())
            decision.assert_not_called()
        self.assertIn(self.args['text'], self.runner.checkpoint(self.run_id, 1))
        self.assertFalse(self.runner.checkpoint(self.run_id, 1))

    def test_approved_change_applies_once_and_refreshes_reply_on_owner(self):
        owners = []
        for target, name in ((self.chains, 'poll'), (self.chains.store, 'steer'), (self.studio.review, 'state')):
            original = getattr(target, name)
            def record(*args, fn=original, **kw):
                owners.append(current_thread())
                return fn(*args, **kw)
            self.enterContext(patch.object(target, name, side_effect=record))
        review = self.decide(lambda: True)
        reply = self.reply()
        self.assertTrue(reply['data']['ok'], reply)
        self.assertIn(self.args['text'], review.preview.call_args.args[0])
        self.assertEqual(reply['state']['workers']['runs'][0]['steering']['pending'], 1)
        self.chains.store.steer.assert_called_once()
        self.assertEqual(set(owners), {self.first.worker.thread})
        self.assertIn(self.args['text'], self.runner.checkpoint(self.run_id, 1))
        self.assertFalse(self.runner.checkpoint(self.run_id, 1))

    def after_approval(self, change):
        # Order a competing owner job after the native answer but before
        # admission, independently of which thread wakes up first.
        released = Event()
        def approve():
            def ahead():
                released.wait(2)
                change()
            self.first.worker.jobs.put(ahead)
            return True
        try:
            self.decide(approve)
        finally:
            released.set()
        self.assertIn('error', self.reply())
        self.assertFalse(self.runner.checkpoint(self.run_id, 1))

    def test_recheck_project_access_on_owner_after_approval(self):
        self.after_approval(lambda: setattr(self.studio.chat.workspace, 'project_access', False))

    def test_reopening_same_folder_invalidates_original_approval(self):
        self.after_approval(lambda: self.studio.choose(self.studio.project.root))

    def test_inactive_tab_cannot_spend_approval(self):
        def switched():
            self.tabs.select(self.second)
            return True
        self.decide(switched)
        self.assertIn('error', self.reply())
        self.assertFalse(self.runner.checkpoint(self.run_id, 1))

    def test_editor_change_at_journal_publication_cancels_update(self):
        store = self.chains.store
        publish = store._publish
        def dirty(*args, **kwargs):
            self.first.code_dirty = True
            return publish(*args, **kwargs)
        with patch.object(store, '_publish', side_effect=dirty) as write:
            self.decide(lambda: True)
            self.assertIn('error', self.reply())
            write.assert_called_once()
        self.assertFalse(self.runner.checkpoint(self.run_id, 1))

    def test_revision_change_in_another_window_cannot_be_approved(self):
        def changed():
            self.runner.control(self.run_id, 'pause', self.args['revision'])
            return True
        self.decide(changed)
        self.assertIn('error', self.reply())
        self.assertFalse(self.runner.checkpoint(self.run_id, 1))

    def test_decline_and_stale_request_never_leave_a_pending_change(self):
        self.decide(lambda: False)
        self.assertIn('declined', self.reply()['error'])
        self.send(self.first, 'workers.steer', **dict(self.args, run='0' * 32))
        self.assertIn('error', self.reply())
        self.assertTrue(self.events.empty())
        self.assertFalse(self.runner.checkpoint(self.run_id, 1))

    def test_existing_worker_controls_remain_synchronous_without_a_review(self):
        for action, expected in (('pause', 'pausing'), ('resume', 'running'), ('stop', 'stopping')):
            args = {} if action == 'stop' else {'revision': self.runner.rows()[0]['revision']}
            self.send(self.first, 'workers.' + action, run=self.run_id, **args)
            reply = self.reply()
            self.assertIsNone(reply['data'])
            self.assertEqual(reply['state']['workers']['runs'][0]['status'], expected)
            self.assertEqual(self.runner.rows()[0]['status'], expected)
        self.assertTrue(self.events.empty())

    def test_owner_close_before_wx_dispatch_neither_waits_nor_applies(self):
        self.send(self.first, 'workers.steer', **self.args)
        pending = self.events.get(timeout=2)
        try:
            self.first.dispose()
            self.assertFalse(self.first.worker.thread.is_alive())
        finally:
            pending()
        self.assertFalse(self.runner.checkpoint(self.run_id, 1))
