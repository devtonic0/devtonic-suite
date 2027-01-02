"""Project tabs are separate workspace owners, not replacements for the current folder."""
from concurrent.futures import Future
from contextlib import nullcontext
import json
import os
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home
from devtonic_suite.desktop import Desktop, Worker
from devtonic_suite.phone_actions import PhoneActions
from devtonic_suite.project import ProjectError
from devtonic_suite.project_tabs import ProjectTabs
from devtonic_suite.setup import Setup
from devtonic_suite.studio import Studio, decode
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.turn_plan import TurnPlan
from devtonic_suite.worker_chains import Chains


class ProjectTabTests(unittest.TestCase):
    def setUp(self):
        self.frame = Mock()
        self.tabs = ProjectTabs()
        self.first = self.make('one')
        self.second = self.make('two')

    def make(self, project):
        h = Desktop.__new__(Desktop)
        h.__dict__.update(tabs=self.tabs, frame=self.frame, wx=Mock(), view=Mock(), browser=Mock(), worker=Mock(),
                          token=project, entry=Path(__file__).resolve(), ready=True, closed=False, pending=set(),
                          dirty=False, writing=False, code_dirty=False, restarting=False, switching=None,
                          signing_in=None, modal=False, chrome=Mock(), send=Mock(), confirm=Mock(return_value=True),
                          state={'project': project, 'epoch': 1, 'workspace': {'slot': 1, 'view': {'drafts': {'1': 'private'}}},
                                 'chat': {'busy': False, 'pending': []}, 'review': {'locked': False}})
        h.view.GetCurrentURL.return_value = h.entry.as_uri()
        h.worker.library.status.return_value = {'busy': False}
        h.wx.CallAfter.side_effect = lambda fn, *args, **kwargs: fn(*args, **kwargs)
        self.tabs.add(h)
        return h

    def send(self, h, action, **args):
        raw = json.dumps(dict(token=h.token, id=5, epoch=1, name=action, args=args))
        h.message(SimpleNamespace(GetString=lambda: raw))

    def studio(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        home.initialize()
        home.save()
        folder = user / 'one'
        folder.mkdir()
        a = self.first
        a.permissions = Mock()
        a.permissions.allows.return_value = False
        a.permissions.full_access.return_value = False
        chat = ChatController(factory=Mock(), approve=a.approve_project)
        chat.default_route = ('local', 'fixture')
        studio = a.worker.studio = Studio(chat)
        studio.choose(folder)
        self.addCleanup(studio.close)
        a.state = studio.state()
        return studio

    def turn(self):
        studio = self.studio()
        ws = studio.chat.workspace
        ws.busy = True
        ws.actual_model = 'fixture'
        self.addCleanup(setattr, ws, 'busy', False)
        return ws

    def test_strict_protocol_and_stale_or_hidden_controls(self):
        def valid(action, **args):
            return decode(json.dumps(dict(token='x', id=1, epoch=1, name='tabs.' + action, args=args)), 'x')
        self.assertTrue(valid('new'))
        self.assertFalse(valid('new', path='untrusted'))
        for action in ('select', 'close'):
            self.assertTrue(valid(action, id=1))
            self.assertFalse(valid(action, id=True))
            self.assertFalse(valid(action, id=0))
            self.assertFalse(valid(action, id='1'))
            self.assertFalse(valid(action, id=1, path='another'))
        self.send(self.first, 'tabs.close', id=self.second.tab_id)
        self.send(self.second, 'tabs.select', id=99)
        self.assertIs(self.tabs.active, self.second)
        self.send(self.second, 'tabs.close', id=self.first.tab_id)
        third = self.make('three')
        self.assertNotEqual(self.first.tab_id, third.tab_id)
        self.send(third, 'tabs.close', id=self.first.tab_id)
        self.assertEqual(self.tabs.items, [self.second, third])
        self.assertIn('error', third.send.call_args.args[1])

    def test_switch_does_not_close_reset_or_publish_other_studio_state(self):
        a, b = self.first, self.second
        self.send(b, 'ui.guard', dirty=True, writing=False, codeDirty=True)
        b.state['chat']['busy'] = True
        self.send(b, 'tabs.select', id=a.tab_id)
        self.assertIs(self.tabs.active, a)
        b.worker.close.assert_not_called()
        b.browser.suspend.assert_called_with(True)
        a.browser.suspend.assert_called_with(False)
        self.assertTrue(b.dirty and b.code_dirty)
        self.assertTrue(b.state['chat']['busy'])
        self.assertEqual(self.frame._review_backdrop, a._backdrop)
        self.frame.SetTitle.assert_called_with(a.window_title())
        b.reply(state={**b.state, 'project': 'changed', 'chat': {'busy': False, 'pending': []}})
        self.frame.SetTitle.assert_called_with(a.window_title())
        fn, summary = a.send.call_args.args
        self.assertEqual(fn, 'showProjectTabs')
        self.assertIn('changed', str(summary))
        self.assertNotIn('private', str(summary))
        self.send(a, 'tabs.select', id=b.tab_id)
        self.assertIs(self.tabs.active, b)
        self.assertTrue(b.dirty)
        self.assertEqual(b.state['workspace']['view']['drafts'], {'1': 'private'})

    def test_restart_and_close_must_consider_every_tab_before_destroying_any(self):
        a, b = self.first, self.second
        a.writing = True
        event = Mock(CanVeto=lambda: True)
        self.tabs.close(event)
        event.Veto.assert_called_once()
        b.updates = Mock()
        self.send(b, 'app.restart', version='0.1.0a9')
        b.updates.prepare_restart.assert_not_called()
        self.assertIn('tab', b.send.call_args.args[1]['error'])
        a.writing, a.dirty = False, True
        b.confirm.return_value = False
        self.tabs.close(event)
        self.assertIn('one', b.confirm.call_args.args[0])
        self.assertFalse(a.closed or b.closed)
        b.confirm.side_effect = lambda _: a.pending.add(22) or True
        self.tabs.close(event)
        self.assertFalse(a.closed or b.closed)
        self.frame.Destroy.assert_not_called()
        a.pending.clear()
        b.confirm.side_effect = None
        b.confirm.return_value = True
        self.tabs.close(event)
        self.assertTrue(self.tabs.normal_close and a.closed and b.closed)
        self.frame.Destroy.assert_called_once()
        for item in (a, b):
            item.worker.close.assert_called_once()
            item.browser.close.assert_called_once()

    def test_only_target_is_stopped_and_last_tab_stays_open(self):
        a, b = self.first, self.second
        a.state['workers'] = {'runs': [{'ended': False}]}
        b.confirm.return_value = False
        self.send(b, 'tabs.close', id=a.tab_id)
        b.confirm.assert_called_once()
        self.assertFalse(a.closed)
        b.confirm.return_value = True
        self.send(b, 'tabs.close', id=a.tab_id)
        self.assertTrue(a.closed)
        a.worker.close.assert_called_once()
        self.send(b, 'tabs.close', id=b.tab_id)
        self.assertFalse(b.closed)
        self.assertIs(self.tabs.active, b)
        self.frame.Destroy.assert_not_called()
        self.tabs.close(Mock(CanVeto=lambda: False))
        self.assertTrue(b.closed)
        self.assertFalse(self.tabs.normal_close)

    def test_background_review_never_appears_over_another_project(self):
        a, b = self.first, self.second
        ready = Event()
        b.send.side_effect = lambda name, payload: ready.set() if name == 'showProjectTabs' else None
        with patch('devtonic_suite.desktop.sheets.decision', return_value=True) as decision:
            result = []
            def review():
                result.append(a._exclusive(lambda: a.decision('Proceed?', 'private details', 'Yes')))
            thread = Thread(target=review, daemon=True)
            thread.start()
            self.assertTrue(ready.wait(2))
            decision.assert_not_called()
            self.assertNotIn('private details', str(b.send.call_args))
            self.send(b, 'tabs.select', id=a.tab_id)
            thread.join(2)
            self.assertEqual(result, [True])
            decision.assert_called_once()

    def test_phone_stop_releases_hidden_turn_without_reselecting_it(self):
        a, b = self.first, self.second
        ws = self.turn()
        ready, result = Event(), []
        b.send.side_effect = lambda name, data: ready.set() if name == 'showProjectTabs' else None
        actions = PhoneActions(a.worker.studio, controls=True, work=True)
        chat = actions.call('state', {})['chat']
        a.phone = Mock()
        a.phone.admission.return_value = nullcontext()
        a.worker.jobs.put.side_effect = lambda job: job()
        with patch('devtonic_suite.desktop.sheets.decision', return_value='always') as decision:
            thread = Thread(target=lambda: result.append(ws.approve(ws.plan, 'read', 'Review', 'text')), daemon=True)
            thread.start()
            try:
                self.assertTrue(ready.wait(2))
                self.assertIn(a, self.tabs.waiting)
                reply = Future()
                a.queue_phone(a.phone, actions, 'stop', dict(id=chat['id'], version=chat['version']), reply)
                self.assertFalse(reply.result(timeout=1)['chat']['canStop'])
                thread.join(2)
                self.assertEqual(result, [False])
                self.assertNotIn(a, self.tabs.waiting)
                self.assertFalse(b.send.call_args.args[1]['items'][0]['attention'])
            finally:
                self.tabs.select(a)
                thread.join(2)
            decision.assert_not_called()
            a.permissions.remember.assert_not_called()

    def chain_turn(self, steps):
        # A real turn and owner queue, with only the model, wx loop and spawn replaced.
        a, studio = self.first, self.studio()
        ws = studio.chat.workspace
        chains = studio.chains = Chains(studio.project.root.parent, a.confirm_chain, a.approve_project)
        chains.bind(studio.project)
        chains.spawn = Mock()
        self.store = chains.store
        self.events, self.launch = Queue(), Future()
        a.wx.CallAfter.side_effect = lambda fn, *args: fn(*args) if args else self.events.put(fn)
        a.deliver = Mock()
        a.phone = Mock()
        a.phone.admission.return_value = nullcontext()
        self.actions = PhoneActions(studio, controls=True, work=True)

        def ask(text):
            try:
                self.launch.set_result(a.launch_chain(ws.plan, steps))
            except Exception as error:
                self.launch.set_exception(error)
            return 'Finished'

        ws.factory.return_value.ask.side_effect = ask
        a.worker = Worker(studio, a.deliver, Mock())
        self.addCleanup(lambda: None if a.closed else a.dispose())
        request = SimpleNamespace(id=1, epoch=studio.epoch, name='chat.send',
                                  args=dict(id=studio.chat.active, provider='local', model='fixture', text='Start'))
        a.worker.jobs.put((request, None))
        return chains

    def phone_stop(self):
        a = self.first
        def request(name, **args):
            reply = Future()
            a.queue_phone(a.phone, self.actions, name, args, reply)
            return reply.result(timeout=1)

        state = request('state')
        self.assertTrue(state['chat']['canStop'])
        self.assertFalse(state['work']['canStart'])
        self.assertNotIn('Private stage', str(state))
        chat = state['chat']
        self.assertFalse(request('stop', id=chat['id'], version=chat['version'])['chat']['canStop'])

    def test_hidden_project_can_start_its_own_chain_only_with_its_live_full_access(self):
        a = self.first
        chains = self.chain_turn(['Private stage'])
        a.permissions.full_access.return_value = True
        with patch('devtonic_suite.desktop.sheets.decision') as decision:
            try:
                self.events.get(timeout=2)()
                self.assertNotIn(a, self.tabs.waiting)
                run = self.launch.result(timeout=2)
                self.assertEqual(self.store.rows()[0]['id'], run)
                self.assertIs(self.tabs.active, self.second)
                a.permissions.full_access.assert_called_with(self.store.project)
                chains.spawn.assert_called_once()
                decision.assert_not_called()
            finally:
                if not self.launch.done():
                    a.worker.studio.chat.workspace.stop()

    def test_full_access_cannot_launch_after_the_originating_turn_is_replaced(self):
        a = self.first
        self.tabs.select(a)
        chains = self.chain_turn(['Private stage'])
        ws = a.worker.studio.chat.workspace
        a.permissions.full_access.side_effect = lambda project: setattr(ws, 'plan', TurnPlan()) or True
        with patch('devtonic_suite.desktop.sheets.decision', return_value=True) as decision:
            self.events.get(timeout=2)()
            self.assert_no_launch(chains)
            decision.assert_not_called()

    def test_model_chain_hidden_phone_state_and_stop_do_not_need_reselection(self):
        chains = self.chain_turn(['Private stage'])
        self.second.permissions = Mock()
        self.second.permissions.full_access.return_value = True
        with patch('devtonic_suite.desktop.sheets.decision') as decision:
            self.events.get(timeout=2)()
            self.assertIn(self.first, self.tabs.waiting)
            self.phone_stop()
            self.events.get(timeout=2)()  # Cancel the parked decision, without selecting it.
            self.assertNotIn(self.first, self.tabs.waiting)
            self.assertIs(self.tabs.active, self.second)
            decision.assert_not_called()
        self.assert_no_launch(chains)

    def assert_no_launch(self, chains):
        with self.assertRaises(ProjectError):
            self.launch.result(timeout=2)
        chains.spawn.assert_not_called()
        self.assertEqual(self.store.rows(), [])

    def test_model_chain_visible_phone_stop_dismisses_only_its_sheet(self):
        self.tabs.select(self.first)
        self.frame._reviewing = False
        review = Mock()
        def nested_loop():
            self.phone_stop()
            self.events.get(timeout=2)()  # wx dispatches the cancellation inside review.run().
            return True  # A late positive answer cannot defeat Stop.

        review.run.side_effect = nested_loop
        chains = self.chain_turn(None)
        with patch('devtonic_suite.sheets.sheet', return_value=nullcontext(review)):
            self.events.get(timeout=2)()
            review.finish.assert_called_once_with()
        self.assertFalse(self.first.modal or self.first._project_decision)
        self.assertIsNone(self.frame._cancel_decision)
        self.assert_no_launch(chains)

    def test_model_chain_revalidates_on_owner_after_native_approval(self):
        a = self.first
        self.tabs.select(a)
        chains = self.chain_turn(['Private stage'])
        ws = a.worker.studio.chat.workspace
        def approve(*args, **kwargs):
            # Ahead of the final handoff, behind the initial preflight.
            a.worker.jobs.put(lambda: setattr(ws, 'plan', TurnPlan()))
            return True

        with patch('devtonic_suite.desktop.sheets.decision', side_effect=approve) as decision:
            self.events.get(timeout=2)()
            decision.assert_called_once()
        self.assert_no_launch(chains)

    def test_model_chain_requires_clean_editor_after_approval(self):
        a = self.first
        self.tabs.select(a)
        chains = self.chain_turn(['Private stage'])
        def edit(*args, **kwargs):
            a.code_dirty = True
            return True

        with patch('devtonic_suite.desktop.sheets.decision', side_effect=edit):
            self.events.get(timeout=2)()
        self.assert_no_launch(chains)

    def test_model_chain_close_before_wx_dispatch_releases_turn(self):
        chains = self.chain_turn(['Private stage'])
        pending = self.events.get(timeout=2)
        self.addCleanup(pending)
        self.first.dispose()  # No more wx callbacks are guaranteed on quit.
        self.assert_no_launch(chains)

    def test_model_chain_reselected_confirmed_and_dispatched_once_on_owner(self):
        a = self.first
        steps = ['Private stage']
        chains = self.chain_turn(steps)
        self.events.get(timeout=2)()
        steps[0] = 'Changed'
        self.assertIn(a, self.tabs.waiting)
        chat = a.worker.studio.chat
        owners = []
        started = chat.worker_started
        def receipt(*args):
            owners.append(current_thread())
            started(*args)

        chains.spawn.side_effect = lambda *args, **kwargs: owners.append(current_thread())
        with (patch('devtonic_suite.desktop.sheets.decision', return_value=True) as decision,
              patch.object(chat, 'worker_started', side_effect=receipt)):
            self.tabs.select(a)
            self.events.get(timeout=2)()
            run = self.launch.result(timeout=2)
        decision.assert_called_once()
        self.assertIn('Private stage', decision.call_args.args[3])
        self.assertEqual(owners, [a.worker.thread, a.worker.thread])
        chains.spawn.assert_called_once_with(self.store, run, 'local', 'fixture', ['Private stage'],
                                             revision=home.revision(), desktop_commands=True, steerable=True)
        self.assertEqual(chat.pending_workers(), [run])
        self.assertEqual([row['id'] for row in self.store.rows()], [run])

    def test_replaced_plan_cannot_show_or_remember_a_parked_request(self):
        a, b = self.first, self.second
        ws = self.turn()
        ready, result = Event(), []
        b.send.side_effect = lambda *args: ready.set()
        with patch('devtonic_suite.desktop.sheets.decision', return_value='always') as decision:
            thread = Thread(target=lambda: result.append(ws.approve(ws.plan, 'read', 'Review', 'text')), daemon=True)
            thread.start()
            self.assertTrue(ready.wait(2))
            ws.plan = TurnPlan()  # Same chat, folder, model and busy flag.
            self.tabs.select(a)
            thread.join(2)
            self.assertEqual(result, [False])
            decision.assert_not_called()
            a.permissions.remember.assert_not_called()

    def test_stop_while_deciding_cannot_leave_an_always_allow_rule(self):
        ws = self.turn()
        self.tabs.select(self.first)
        with patch('devtonic_suite.desktop.sheets.decision', side_effect=lambda *a, **kw: ws.stop() or 'always') as decide:
            self.assertFalse(ws.approve(ws.plan, 'read', 'Review', 'text'))
            decide.assert_called_once()
        self.first.permissions.remember.assert_not_called()

    def test_destination_must_still_be_available_before_remembering_a_rule(self):
        ws = self.turn()
        a = self.first
        self.tabs.select(a)

        def changed(*args, **kwargs):
            a.worker.studio.chat.check_connection = Mock(side_effect=ProjectError('Connection changed.'))
            return 'always'

        with patch('devtonic_suite.desktop.sheets.decision', side_effect=changed), self.assertRaises(ProjectError):
            ws.approve(ws.plan, 'read', 'Review', 'text')
        a.permissions.remember.assert_not_called()

    def test_stop_dismisses_the_visible_native_sheet(self):
        ws = self.turn()
        a, events, answers = self.first, Queue(), []
        self.tabs.select(a)
        a.wx.CallAfter.side_effect = events.put
        self.frame._reviewing = False
        review = Mock()

        def nested_loop():
            ws.stop()
            events.get(timeout=2)()  # Process the cancellation in this sheet's event loop.
            return False

        review.run.side_effect = nested_loop
        with patch('devtonic_suite.sheets.sheet', return_value=nullcontext(review)):
            thread = Thread(target=lambda: answers.append(ws.approve(ws.plan, 'read', 'Review', 'text')), daemon=True)
            thread.start()
            events.get(timeout=2)()
            thread.join(2)
        review.finish.assert_called_once_with()
        self.assertIsNone(self.frame._cancel_decision)
        self.assertEqual(answers, [False])
        self.assertFalse(a.modal)

    def test_nested_event_loop_cannot_decline_the_next_parked_decision(self):
        a = self.first
        events, seen, answers = Queue(), [], {}
        a.wx.CallAfter.side_effect = events.put

        def ask(label):
            answers[label] = a._exclusive(lambda: a.decision(label, 'Details', 'Yes'))

        def decide(wx, frame, title, *args, **kwargs):
            seen.append(title)
            # wx dispatches pending CallAfter callbacks inside a native sheet.
            while not events.empty():
                events.get_nowait()()
            return True

        with patch('devtonic_suite.desktop.sheets.decision', side_effect=decide):
            threads = [Thread(target=ask, args=(label,), daemon=True) for label in ('chat', 'worker')]
            for thread in threads:
                thread.start()
                events.get(timeout=2)()
            self.tabs.select(a)
            while not events.empty():
                events.get_nowait()()
            for thread in threads:
                thread.join(2)
        self.assertEqual(seen, ['chat', 'worker'])
        self.assertEqual(answers, {'chat': True, 'worker': True})
        self.assertFalse(self.tabs.waiting)

    def test_a_new_prompt_waits_behind_an_existing_modal_sheet(self):
        a = self.second
        events, answers = Queue(), []
        a.wx.CallAfter.side_effect = events.put
        a.wx.CallLater.side_effect = lambda delay, run: events.put(run)
        a.modal = self.frame._reviewing = True
        with patch('devtonic_suite.desktop.sheets.decision', return_value=True) as decide:
            thread = Thread(target=lambda: answers.append(a._exclusive(lambda: a.decision('Review', 'text', 'Yes'))),
                            daemon=True)
            thread.start()
            events.get(timeout=2)()
            decide.assert_not_called()
            a.modal = self.frame._reviewing = False
            while not events.empty():
                events.get_nowait()()
            thread.join(2)
            self.assertEqual(answers, [True])
            decide.assert_called_once()

    def test_hidden_editor_refresh_is_only_for_the_exact_clean_open_revision(self):
        a = self.first
        studio = self.studio()
        root = studio.project.root
        (root / 'file.txt').write_text('old', encoding='utf-8')
        (root / 'other.txt').write_text('other', encoding='utf-8')
        opened = studio.handle(1, 'files.open', {'path': 'file.txt'})
        (root / 'file.txt').write_text('updated', encoding='utf-8')
        replies = Queue()
        a.send.side_effect = lambda name, data: replies.put(data) if name == 'receiveStudio' else None
        a.worker = Worker(studio, a.deliver, Mock())
        self.addCleanup(a.worker.close)

        def request(name='files.reload', **args):
            self.send(a, name, **args)
            return replies.get(timeout=2)

        scope = dict(path='file.txt', revision=opened['revision'])
        self.assertIn('error', request('files.open', path='file.txt'))
        self.assertIn('error', request(**dict(scope, path='other.txt')))
        self.assertIn('error', request(**dict(scope, revision='stale')))
        self.assertIn('error', request(**scope, extra=True))
        a.code_dirty = True
        self.assertIn('error', request(**scope))
        a.code_dirty, a.writing = False, True
        self.assertIn('error', request(**scope))
        self.assertEqual(studio.files.revision, opened['revision'])
        a.writing = False
        result = request(**scope)
        self.assertNotIn('error', result)
        self.assertEqual(result['data']['text'], 'updated')
        self.assertNotEqual(result['data']['revision'], opened['revision'])
        self.assertIn('error', request(**scope))
        self.assertEqual(studio.files.revision, result['data']['revision'])

    def test_closing_active_tab_selects_neighbor_and_ignores_late_callbacks(self):
        a, b = self.first, self.second
        self.send(b, 'tabs.close', id=b.tab_id)
        self.assertIs(self.tabs.active, a)
        self.assertTrue(b.closed)
        b.send.reset_mock()
        b.reply(state={'epoch': 10})
        b.send.assert_not_called()
        self.frame.SetTitle.assert_called_with(a.window_title())
        self.frame.Destroy.assert_not_called()

    def test_profile_changes_cannot_change_another_running_turn_or_replace_its_login(self):
        a, b = self.first, self.second
        a.state['chat']['busy'] = True
        self.send(b, 'setup.save', provider='custom', model='test', endpoint='', id=1, version=1)
        b.worker.jobs.put.assert_not_called()
        self.assertIn('tab', b.send.call_args.args[1]['error'])
        a.state['chat']['busy'] = False
        self.send(b, 'setup.key', provider='openai-api')
        b.worker.jobs.put.assert_not_called()
        self.assertIn('tab', b.send.call_args.args[1]['error'])

    def test_local_pin_actions_do_not_take_a_profile_lock_or_interrupt_a_busy_peer(self):
        a, b = self.first, self.second
        a.state['chat']['busy'] = True
        for name, args in [('chat.pinModel', {'provider': 'custom', 'model': 'new'}), ('chat.effort', {'effort': ''})]:
            self.send(a, name, id=1, version=1, **args)
            a.worker.jobs.put.assert_not_called()
            self.assertIn('error', a.send.call_args.args[1])
            self.send(b, name, id=1, version=1, **args)
            b.worker.jobs.put.assert_called_once()
            self.assertIsNone(self.tabs.saving)
            b.reply(id=5, state=b.state)
            b.worker.jobs.put.reset_mock()
        self.assertTrue(a.state['chat']['busy'])

    def test_profile_saves_refresh_idle_peers_but_never_override_workspace_pins(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        home.initialize()
        endpoint = 'http://localhost:1234/v1'
        home.save('custom', 'base', endpoint)
        a, b = self.first, self.second
        for tab in (a, b):
            studio = tab.worker.studio = Studio(setup=Setup(Mock(), Mock(), Mock()))
            self.addCleanup(studio.close)
            studio.setup._catalog = [{'id': 'custom', 'kind': 'local'}]
            folder = user / tab.token
            folder.mkdir()
            studio.choose(folder)
            tab.state = studio.state()
        a.worker.jobs.put.side_effect = lambda run: run()
        before = a.worker.studio.chat.active

        def request(tab, name, **kwargs):
            chat = tab.state['chat']
            args = dict(id=chat['id'], version=chat['version'], **kwargs)
            if tab is b:
                self.send(tab, name, **args)
            tab.worker.studio.handle(1, name, args)
            tab.reply(id=5, state=tab.worker.studio.state())

        request(a, 'chat.pinModel', provider='custom', model='only-a')
        request(a, 'chat.effort', effort='')
        request(b, 'setup.save', provider='custom', model='new-default', endpoint=endpoint)
        self.assertEqual(a.state['setup']['model'], 'new-default')
        self.assertEqual(a.state['chat']['model'], 'only-a')
        self.assertEqual(b.state['chat']['model'], 'new-default')
        b.worker.jobs.put.reset_mock()
        data = b.worker.studio.config.read()
        data['values']['agent.reasoning_effort'] = 'high'
        self.send(b, 'config.save', **data)
        b.worker.jobs.put.assert_called_once()
        b.worker.studio.handle(1, 'config.save', data)
        b.reply(id=5, state=b.worker.studio.state())
        self.assertEqual(a.worker.studio.config.read()['values']['agent.reasoning_effort'], 'high')
        self.assertEqual(a.worker.studio.chat.workspace.options['agent.reasoning_effort'], '')
        self.assertEqual(b.worker.studio.chat.workspace.options['agent.reasoning_effort'], 'high')
        self.assertEqual(a.worker.studio.chat.active, before)
        self.assertIsNot(a.worker.studio.config, b.worker.studio.config)
        self.assertIs(self.tabs.active, b)
        request(a, 'chat.resetModel')
        request(a, 'chat.effort', effort=None)
        request(b, 'setup.save', provider='custom', model='next', endpoint=endpoint)
        self.assertEqual(a.state['chat']['model'], 'next')
        self.assertEqual(a.state['chat']['effort'], 'high')
        self.assertEqual(a.state['chat']['pins'], {})
