"""Exercise the native panel with a private Tk root and injected sessions only."""
import gc
import importlib.util
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, call, patch

from devtonic_suite.profile import route_version

if __package__:
    from .tk_events import interpreter, pump
else:
    from tk_events import interpreter, pump


GUI = os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI')


@unittest.skipUnless(GUI, 'requires a display')
class ActivityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.interpreter = interpreter()

    def release_ui(self):
        # unittest still owns the case during cleanup. Drop our references after
        # destroy so Tk variables are collected here, not by a later worker.
        self.panel = self.ui = None
        gc.collect()

    def setUp(self):
        import tkinter as tk
        from devtonic_suite.app import App
        self.addCleanup(self.release_ui)
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.profile = home / '.devtonic'
        self.profile.mkdir()
        (self.profile / 'config.yaml').write_text('model: {provider: local, default: demo}\n')
        self.project = home / 'work'
        self.project.mkdir()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.enterContext(patch.dict(os.environ, {'HERMES_HOME': str(self.profile),
                                                'DEVTONIC_SUITE_PROVIDER': '', 'DEVTONIC_SUITE_MODEL': ''}))
        self.errors = self.enterContext(patch.object(self.interpreter, 'report_callback_exception'))
        self.addCleanup(self.errors.assert_not_called)
        root = tk.Toplevel(self.interpreter)
        root.withdraw()
        self.addCleanup(root.destroy)
        self.agent = Mock()
        self.agent.ask.return_value = 'reply'
        self.factory = Mock(return_value=self.agent)
        self.ui = App(root, self.factory)
        self.ui.choose(self.project)
        self.assertEqual(self.ui.project, self.project)
        self.ui.provider.set('local')
        self.ui.model.set('demo')
        self.ws = self.ui.workspace

    def open_panel(self):
        self.ui.show_activity()
        self.panel = self.ui.activity
        self.panel.window.withdraw()
        return self.panel

    def wait(self, condition):
        for _ in range(400):
            pump(self.ui.root)
            self.errors.assert_not_called()
            if condition():
                return
            time.sleep(.01)
        self.fail('native window did not reach the expected state')

    def drain(self):
        self.wait(lambda: not self.ws.busy)
        self.panel.refresh()

    def send(self, text):
        self.ui.input.insert('1.0', text)
        self.ui.send()
        self.panel.refresh()

    def block(self, target):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def wait(*args, **kwargs):
            entered.set()
            release.wait(5)
            return self.agent if target is self.factory else 'reply'

        target.side_effect = wait
        return entered, release

    def route(self):
        return self.ui.provider.get(), self.ui.model.get()

    def visible(self, widget):
        if widget.winfo_class() == 'Entry':
            return widget.get()
        text = str(widget.cget('text')) if 'text' in widget.keys() else ''
        return ' '.join([text, *(self.visible(c) for c in widget.winfo_children())])

    def test_nonmodal_idle_adapter_revision_and_limits_without_profile_or_session(self):
        from devtonic_suite import profile
        self.ui.agent_missing = True
        with patch.object(profile, 'read_route') as read, patch.object(profile, 'agent_revision', return_value=None) as build:
            panel = self.open_panel()
            panel.refresh()
            self.assertIsNone(panel.window.grab_current())
            self.assertTrue(panel.window.protocol('WM_DELETE_WINDOW'))
            text = self.visible(panel.window).lower()
            for word in ('adapter', 'not found', 'source', 'unknown', 'idle', 'one turn', 'tools'):
                self.assertIn(word, text)
            self.assertEqual(panel.stop_button['state'], 'disabled')
            self.assertEqual(panel.load_button['text'], 'Use profile model')
            build.assert_called_once_with(None)
            read.assert_not_called()
            self.factory.assert_not_called()
        panel.close_button.invoke()
        self.assertIsNone(self.ui.activity)
        self.ui.agent_missing = False
        revision = 'a' * 40
        with patch.object(profile, 'agent_revision', return_value=revision):
            panel = self.open_panel()
            self.assertIn(revision, self.visible(panel.window))
            self.assertIn('local', self.visible(panel.window))
            self.assertIn('demo', self.visible(panel.window))
            self.ui.model.set('sk-' + 'fixture')
            panel.refresh()
            self.assertNotIn('fixture', self.visible(panel.window))

    def test_long_public_ids_stay_readable_without_hiding_queue(self):
        panel = self.open_panel()
        self.ui.provider.set('x' * 192)
        self.ui.model.set('org/' + 'y' * 188)
        panel.refresh()
        panel.window.overrideredirect(True)
        panel.window.geometry('+12000+12000')
        panel.window.deiconify()
        self.wait(panel.queued.winfo_viewable)
        for field, value in ((panel.provider, self.ui.provider), (panel.model, self.ui.model)):
            self.assertEqual(field.get(), value.get())
            self.assertEqual(field['state'], 'readonly')
            self.assertLess(field.xview()[1], 1)
        self.assertGreater(panel.queued.winfo_height(), 30)

    def test_open_wait_stop_retry_resume_and_selected_index_not_chat_selection(self):
        panel = self.open_panel()
        opening, opened = self.block(self.factory)
        asking, answered = self.block(self.agent.ask)
        self.send('first')
        self.assertTrue(opening.wait(2))
        panel.refresh()
        self.assertIn('Opening session', panel.state.get())
        self.assertIn('Turn 1', panel.state.get())
        self.assertEqual(panel.load_button['state'], 'disabled')
        opened.set()
        self.assertTrue(asking.wait(2))
        self.send('second')
        self.send('remove this')
        self.send('fourth')
        self.assertIn('Waiting for reply', panel.state.get())
        self.assertEqual(panel.queued.size(), 3)
        panel.queued.selection_clear(0, 'end')
        panel.queued.selection_set(1)
        with patch.object(panel.queued, 'delete') as delete, patch.object(panel.state, 'set') as state:
            self.ui.started_at -= 65
            self.ui.progress()
            for _ in range(5):
                panel.refresh()
            self.assertIn('01:', self.visible(panel.window))
            delete.assert_not_called()
            state.assert_not_called()
        self.assertEqual(self.ui.queued.curselection(), (0,))
        self.assertEqual(panel.queued.curselection(), (1,))
        panel.remove_button.invoke()
        panel.refresh()
        self.assertEqual(self.ws.pending, ('second', 'fourth'))
        self.assertEqual(self.ui.queued.size(), 2)
        panel.stop_button.invoke()
        panel.refresh()
        self.agent.cancel.assert_called_once_with()
        self.assertIn('Stopping', panel.state.get())
        self.assertEqual(panel.resume_button['state'], 'disabled')
        answered.set()
        self.drain()
        self.assertIn('Paused', panel.queue_label.get())
        self.assertIn('Retry', panel.state.get())
        self.assertEqual(panel.resume_button['state'], 'normal')
        with patch('devtonic_suite.profile.read_route') as read:
            panel.load_route()
            read.assert_not_called()
        self.ui.input.insert('1.0', 'draft')
        panel.resume_button.invoke()
        self.drain()
        self.assertEqual(self.agent.ask.call_args_list, [call('first'), call('second'), call('fourth')])
        self.assertEqual(self.ui.input.get('1.0', 'end-1c'), 'draft')
        self.assertFalse(self.ws.pending)
        self.assertEqual(panel.queued.size(), 0)
        self.assertEqual(panel.load_button['state'], 'disabled')  # Retain conversation history.

    def test_stale_selection_and_confirmation_cannot_remove_another_prompt(self):
        panel = self.open_panel()
        waiting, finish = self.block(self.agent.ask)
        self.send('chat')
        self.assertTrue(waiting.wait(2))
        self.send('one')
        self.send('two')
        panel.queued.selection_set(0)
        self.ui.confirming_close = True
        panel.remove_button.invoke()
        panel.stop_button.invoke()
        self.assertEqual(self.ws.pending, ('one', 'two'))
        self.agent.cancel.assert_not_called()
        self.ui.confirming_close = False
        self.ws.remove(0)
        panel.remove_button.invoke()
        self.assertEqual(self.ws.pending, ('two',))
        finish.set()
        self.drain()

    def test_review_and_cancel_failure_do_not_expose_private_text(self):
        from devtonic_suite.review import Request
        panel = self.open_panel()
        (self.project / 'private-note.txt').write_bytes(b'private file contents')
        doc = self.ui.files.read('private-note.txt')
        request = Request(self.ui.files, 'local', 'demo', 'private draft', (doc,))
        waiting, finish = self.block(self.agent.ask)
        self.agent.cancel.side_effect = RuntimeError('private details')
        self.ws.send_review(request)
        self.ui.started(request.prompt)
        self.assertTrue(waiting.wait(2))
        self.send('sk-' + 'private')
        self.assertIn('File review', panel.state.get())
        panel.stop_button.invoke()
        panel.refresh()
        self.assertIn('Could not cancel', panel.state.get())
        self.assertNotIn('private', self.visible(panel.window) + str(panel.queued.get(0, 'end')))
        finish.set()
        self.drain()
        self.assertNotIn('Retry', panel.state.get())
        self.assertTrue(self.ws.paused)
        self.assertFalse(self.ws.can_retry)

    def test_explicit_worker_pair_only_once_and_no_session_or_draft_change(self):
        panel = self.open_panel()
        self.ui.input.insert('1.0', 'keep this draft')
        before = self.ui.transcript.get('1.0', 'end')
        threads = []

        def read(path):
            threads.append(threading.current_thread())
            return ('test-provider', 'org/model:small'), route_version(path)

        with patch('devtonic_suite.profile.read_route', side_effect=read) as load:
            panel.load_button.invoke()
            panel.load_route()
            self.wait(lambda: not panel.job.busy)
            load.assert_called_once_with(self.profile / 'config.yaml')
        self.assertIsNot(threads[0], threading.current_thread())
        self.assertEqual(self.route(), ('test-provider', 'org/model:small'))
        self.assertIn('org/model:small', self.visible(panel.window))
        self.assertEqual(self.ui.input.get('1.0', 'end-1c'), 'keep this draft')
        self.assertEqual(self.ui.transcript.get('1.0', 'end'), before)
        self.assertEqual(list(self.project.iterdir()), [])
        self.factory.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec('ruamel'), 'requires Agent’s ruamel.yaml')
    def test_actual_selected_profile_through_window_job(self):
        panel = self.open_panel()
        path = self.profile / 'config.yaml'
        data = b'model: {provider: test, default: org/fixture}\nother: private\n'
        path.write_bytes(data)
        panel.load_route()
        self.wait(lambda: not panel.job.busy)
        self.assertEqual(self.route(), ('test', 'org/fixture'))
        self.assertNotIn('private', self.visible(panel.window))
        self.assertEqual(path.read_bytes(), data)
        self.factory.assert_not_called()

    def test_missing_or_invalid_profile_and_worker_errors_leave_both_fields_unchanged(self):
        panel = self.open_panel()
        invalid = ('new', 'sk-' + 'private'), route_version(self.profile / 'config.yaml')
        with patch('devtonic_suite.profile.read_route', side_effect=[None, invalid, OSError('private details')]):
            for _ in range(3):
                panel.load_route()
                self.wait(lambda: not panel.job.busy)
                self.assertEqual(self.route(), ('local', 'demo'))
                self.assertNotIn('private', self.visible(panel.window))
                self.assertIn('unavailable', panel.status.get().lower())
        self.factory.assert_not_called()

    def slow_read(self):
        entered, release = threading.Event(), threading.Event()
        worker = []

        def read(path):
            worker.append(threading.current_thread())
            version = route_version(path)
            entered.set()
            release.wait(5)
            return ('new', 'new-model'), version

        self.addCleanup(release.set)
        with patch('devtonic_suite.profile.read_route', side_effect=read):
            self.panel.load_route()
            self.assertTrue(entered.wait(2))
        return release, worker[0]

    def test_profile_request_is_scoped_to_one_conversation(self):
        panel = self.open_panel()
        for replace in (False, True):
            with self.subTest(replace=replace):
                release, _ = self.slow_read()
                if replace:
                    self.ui.workspace = type(self.ws)(self.factory)
                else:
                    self.ui.reset()
                release.set()
                self.wait(lambda: not panel.job.busy)
                self.assertEqual(self.route(), ('local', 'demo'))
                self.assertIn('not applied', panel.status.get())

    def test_manual_edit_even_if_reverted_and_changed_profile_retire_delayed_result(self):
        panel = self.open_panel()
        release, _ = self.slow_read()
        self.ui.model.set('edit')
        self.ui.model.set('demo')
        release.set()
        self.wait(lambda: not panel.job.busy)
        self.assertEqual(self.route(), ('local', 'demo'))
        release, _ = self.slow_read()
        os.environ['DEVTONIC_SUITE_PROFILE'] = 'other'
        release.set()
        self.wait(lambda: not panel.job.busy)
        self.assertEqual(self.route(), ('local', 'demo'))

    def test_no_project_config_and_no_late_read_after_turn_and_reset(self):
        panel = self.open_panel()
        with patch('devtonic_suite.profile.config_path', return_value=self.project / 'config.yaml'), \
                patch('devtonic_suite.profile.read_route') as read:
            panel.load_route()
            read.assert_not_called()
        release, _ = self.slow_read()
        self.send('first')
        self.drain()
        self.ui.reset()
        panel.refresh()
        release.set()
        self.wait(lambda: not panel.job.busy)
        self.assertEqual(self.route(), ('local', 'demo'))
        self.assertEqual(panel.load_button['state'], 'normal')

    def test_review_decisions_block_resume_and_profile_action_not_queue_removal(self):
        panel = self.open_panel()
        waiting, finish = self.block(self.agent.ask)
        self.send('first')
        self.assertTrue(waiting.wait(2))
        self.send('queued')
        self.ui.stop()
        finish.set()
        self.drain()
        self.ui.show_review()
        self.ui.review.window.withdraw()
        self.ui.review.changes = (object(),)
        panel.refresh()
        self.assertEqual(panel.resume_button['state'], 'disabled')
        panel.resume()
        self.assertTrue(self.ws.can_retry)
        self.assertEqual(self.ws.pending, ('queued',))
        panel.queued.selection_set(0)
        panel.remove_button.invoke()
        self.assertFalse(self.ws.pending)
        self.assertEqual(panel.load_button['state'], 'disabled')
        self.assertTrue(self.ui.review.changes)
        self.assertTrue(self.ws.can_retry)

    def test_delayed_result_cannot_retire_review_or_send_to_previous_route(self):
        panel = self.open_panel()
        release, _ = self.slow_read()
        self.ui.show_review()
        self.ui.review.window.withdraw()
        self.ui.review.status.set('unchanged')
        release.set()
        self.wait(lambda: not panel.job.busy)
        with patch('devtonic_suite.profile.read_route') as read:
            panel.load_route()
            read.assert_not_called()
        self.assertEqual(self.ui.review.status.get(), 'unchanged')
        self.assertEqual(self.route(), ('local', 'demo'))
        self.ui.close_review()
        release, _ = self.slow_read()
        self.send('first')
        self.ui.interrupt()
        self.ui.submit.invoke()
        self.assertFalse(self.ws.busy or self.ws.pending)
        self.assertEqual(self.ui.input.get('1.0', 'end-1c'), 'first')
        self.factory.assert_not_called()
        release.set()
        self.wait(lambda: not panel.job.busy)
        self.assertEqual(self.route(), ('new', 'new-model'))
        self.ui.submit.invoke()
        self.drain()
        self.factory.assert_called_once_with(project_root=self.project, provider='new', model='new-model')
        self.agent.close.assert_not_called()
        self.agent.ask.assert_called_once_with('first')

    def test_closing_profile_loader_unblocks_explicit_send_without_applying_late_ids(self):
        self.open_panel()
        release, worker = self.slow_read()
        self.assertEqual(self.ui.submit['state'], 'disabled')
        self.ui.close_activity()
        release.set()
        worker.join(2)
        self.ui.input.insert('1.0', 'manual')
        self.ui.submit.invoke()
        self.wait(lambda: not self.ws.busy)
        self.factory.assert_called_once_with(project_root=self.project, provider='local', model='demo')

    @unittest.skipUnless(importlib.util.find_spec('ruamel'), 'requires Agent’s ruamel.yaml')
    def test_profile_replaced_after_read_is_not_delivered_at_the_same_path(self):
        from devtonic_suite import profile
        panel = self.open_panel()
        path = self.profile / 'config.yaml'
        path.write_text('model: {provider: old, default: example}\n')
        parsed = threading.Event()
        read = profile.read_route

        def completed(path):
            pair = read(path)
            parsed.set()
            return pair

        with patch.object(profile, 'read_route', side_effect=completed):
            panel.load_route()
            self.assertTrue(parsed.wait(3))  # Hold Tk delivery until the replacement is complete.
            replacement = self.profile / 'next.yaml'
            replacement.write_text('model: {provider: new, default: example}\n')
            replacement.replace(path)
            self.wait(lambda: not panel.job.busy)
        self.assertEqual(self.route(), ('local', 'demo'))
        self.assertIn('not applied', panel.status.get())
        self.assertEqual(self.ui.submit['state'], 'normal')

    @unittest.skipUnless(importlib.util.find_spec('ruamel'), 'requires Agent’s ruamel.yaml')
    def test_profile_snapshot_is_bound_to_the_file_actually_read(self):
        from devtonic_suite import profile
        panel = self.open_panel()
        saved = self.profile.with_name('saved')
        alternate = self.profile.with_name('alternate')
        alternate.mkdir()
        (alternate / 'config.yaml').write_text('model: {provider: different, default: changed}\n')
        original = profile._read

        def read_alternate(path, limit):
            self.profile.rename(saved)
            alternate.rename(self.profile)
            try:
                return original(path, limit)
            finally:
                self.profile.rename(alternate)
                saved.rename(self.profile)

        with patch.object(profile, '_read', side_effect=read_alternate) as reader:
            panel.load_route()
            self.wait(lambda: not panel.job.busy)
            reader.assert_called_once()
        self.assertEqual(self.route(), ('local', 'demo'))
        self.assertIn('not applied', panel.status.get())
        self.assertEqual(self.ui.submit['state'], 'normal')
        self.factory.assert_not_called()

    def test_switch_or_destroy_cannot_apply_to_new_window_or_leak_traces(self):
        traces = self.ui.provider.trace_info(), self.ui.model.trace_info()
        first = self.open_panel()
        release, worker = self.slow_read()
        other = self.project.parent / 'second'
        other.mkdir()
        self.ui.choose(other)
        release.set()
        worker.join(2)
        self.wait(lambda: not first.job.busy)
        self.assertEqual(self.route(), ('local', 'demo'))
        self.assertIsNone(self.ui.activity)
        self.open_panel()
        release, worker = self.slow_read()
        self.ui.close_activity()
        self.assertIsNone(self.panel.job.poll)
        self.assertEqual((self.ui.provider.trace_info(), self.ui.model.trace_info()), traces)
        self.open_panel()
        release.set()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        pump(self.ui.root)
        self.assertEqual(self.route(), ('local', 'demo'))
        self.factory.assert_not_called()
