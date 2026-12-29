import gc
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import weakref
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, call, patch

from devtonic_suite.project import review_writes_supported
from devtonic_suite.workspace import Workspace

if __package__:
    from .tk_events import interpreter, pump
else:  # unittest discover -s tests
    from tk_events import interpreter, pump

CATALOG = {'openai': {'models': {'demo': {'cost': {
    'input': 2, 'output': 10, 'cache_read': .5, 'cache_write': 3,
}}}}}
requires_gui = unittest.skipUnless(os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'),
                                   'requires a display')


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'):
            if os.environ.get('CI'):
                import faulthandler
                # Fail with the active Tk stack instead of silently hanging
                # until the runner kills the entire job and its diagnostics.
                faulthandler.dump_traceback_later(120, exit=True)
                cls.addClassCleanup(faulthandler.cancel_dump_traceback_later)
            cls.interpreter = interpreter()

    def window(self):
        import tkinter as tk
        root = tk.Toplevel(self.interpreter)
        root.withdraw()
        self.gui_error = Mock()
        self.enterContext(patch.object(self.interpreter, 'report_callback_exception', self.gui_error))
        self.addCleanup(self.gui_error.assert_not_called)
        self.addCleanup(root.destroy)
        return root

    def setUp(self):
        # Destroyed Tk variables can still be in cycles (e.g. a mocked dialog
        # retaining its UI). Finalize those here, not on the next agent thread.
        self.addCleanup(gc.collect)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # The system temp directory may itself sit inside a profile or be
        # symlinked (notably on macOS). Give each case its own resolved home.
        home = Path(temp.name).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.path = home / 'project'
        self.path.mkdir()
        self.agent = Mock()
        self.factory = Mock(return_value=self.agent)
        self.workspace = Workspace(self.factory)

    def result(self):
        for _ in range(400):
            event = self.workspace.receive()
            if event is not None:
                return event
            time.sleep(.01)
        self.fail('agent thread timed out')

    def test_uses_one_session_per_project_provider_and_model(self):
        self.agent.ask.return_value = 'hello'
        for prompt in ('one', 'two'):
            self.workspace.send(self.path, 'model', 'local', prompt)
            self.assertEqual(self.result(), ('answer', 'hello'))
        self.factory.assert_called_once_with(project_root=self.path.resolve(), model='model', provider='local')
        other = self.path / 'second'
        other.mkdir()
        self.workspace.send(other, 'model', 'local', 'new')
        self.result()
        self.assertEqual(self.factory.call_count, 2)
        self.workspace.reset()
        self.workspace.send(other, 'model', 'local', 'new')
        self.result()
        self.assertEqual(self.factory.call_count, 3)

    def review_request(self):
        from devtonic_suite.project import Project
        from devtonic_suite.review import Request
        project = Project(self.path)
        self.file = self.path / 'note.txt'
        self.file.write_bytes(b'one explicit file')
        return Request(project, 'test', 'demo', 'improve this', (project.read('note.txt'),))

    def test_review_is_one_shot_even_inside_existing_chat_and_pauses_followups(self):
        request = self.review_request()
        separate = Mock()
        separate.ask.return_value = json.dumps({'answer': 'check this', 'edits': [{'path': 'note.txt', 'text': 'edit'}]})
        self.factory.side_effect = [self.agent, separate]
        self.agent.ask.return_value = 'plain'
        ws = self.workspace
        ws.send(self.path, 'demo', 'test', 'before')
        self.assertEqual(self.result(), ('answer', 'plain'))
        ws.send_review(request)
        self.assertTrue(ws.reviewing)
        ws.enqueue('after')
        with self.assertRaises(RuntimeError):
            ws.send_review(request)
        kind, reply = self.result()
        self.assertEqual((kind, reply.answer), ('review', 'check this'))
        self.assertIn('+edit', reply.changes[0].diff)
        self.assertFalse(ws.reviewing or ws.can_retry)
        self.assertEqual(self.file.read_bytes(), b'one explicit file')
        self.assertTrue(ws.paused)
        self.assertIsNone(ws.start_next())
        with self.assertRaises(RuntimeError):
            ws.send_review(request)
        self.assertEqual(ws.start_next(resume=True), 'after')
        self.assertEqual(self.result(), ('answer', 'plain'))
        self.assertEqual(self.factory.call_args_list, [call(project_root=self.path, provider='test', model='demo')] * 2)
        separate.ask.assert_called_once_with(request.message)
        separate.close.assert_called_once_with()
        self.agent.close.assert_not_called()
        self.assertEqual(self.agent.ask.call_args_list, [call('before'), call('after')])

    def test_review_rechecks_disk_after_session_setup_without_asking_or_retry(self):
        request = self.review_request()
        def delayed(**kwargs):
            self.file.write_bytes(b'changed during setup')
            return self.agent
        self.factory.side_effect = delayed
        self.workspace.send_review(request)
        kind, detail = self.result()
        self.assertEqual(kind, 'error')
        self.assertIn('changed', detail)
        self.agent.close.assert_called_once()
        self.workspace.send_review(request)
        self.assertEqual(self.result()[0], 'error')
        self.factory.assert_called_once()
        self.agent.ask.assert_not_called()
        self.assertFalse(self.workspace.can_retry)

    def test_review_rejects_bad_output_without_returning_raw_data_or_enabling_retry(self):
        request = self.review_request()
        self.agent.ask.side_effect = [RuntimeError('sensitive details'), 'sensitive details', '', None]
        for _ in range(4):
            self.workspace.send_review(request)
            kind, text = self.result()
            self.assertEqual(kind, 'error')
            self.assertNotIn('sensitive', text)
            self.assertIsNone(self.workspace.retry(self.path, 'demo', 'test'))
        self.assertEqual(self.agent.close.call_count, 4)

    def test_review_stop_only_cancels_the_review_and_discards_late_changes(self):
        request = self.review_request()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def wait(_):
            entered.set()
            release.wait(4)
            return json.dumps({'answer': 'late', 'edits': [{'path': 'note.txt', 'text': 'edit'}]})
        separate = Mock()
        separate.ask.side_effect = wait
        self.agent.ask.return_value = 'regular'
        self.factory.side_effect = [self.agent, separate]
        ws = self.workspace
        ws.send(self.path, 'demo', 'test', 'before')
        self.result()
        ws.send_review(request)
        self.assertTrue(entered.wait(3))
        ws.stop()
        self.assertIsNone(ws.receive())
        self.assertTrue(ws.busy)
        separate.cancel.assert_called_once_with()
        self.agent.cancel.assert_not_called()
        release.set()
        self.assertEqual(self.result()[0], 'stopped')
        self.assertFalse(ws.can_retry)
        separate.close.assert_called_once_with()
        self.assertEqual(self.file.read_bytes(), b'one explicit file')

    def test_stop_never_delivers_a_late_answer_to_a_new_turn(self):
        entered, release = threading.Event(), threading.Event()
        def work(text):
            entered.set()
            release.wait(3)
            return 'late answer'
        self.agent.ask.side_effect = work
        self.agent.cancel.side_effect = release.set
        self.workspace.send(self.path, 'm', 'p', 'wait')
        self.assertTrue(entered.wait(3))
        with self.assertRaises(RuntimeError):
            self.workspace.send(self.path, 'm', 'p', 'overlap')
        self.workspace.stop()
        self.assertEqual(self.result()[0], 'stopped')
        self.agent.cancel.assert_called_once()
        self.assertFalse(self.workspace.busy)

    def test_invalid_path_raw_provider_errors_and_blank_results(self):
        with self.assertRaises(ValueError):
            self.workspace.send(self.path / 'missing', 'm', 'p', 'test')
        self.agent.ask.side_effect = [ValueError('private debug data'), '']
        for _ in range(2):
            self.workspace.send(self.path, 'm', 'p', 'test')
            kind, text = self.result()
            self.assertEqual(kind, 'error')
            self.assertNotIn('private debug data', text)

    @requires_gui
    def test_gui_rejects_unsafe_projects_without_scanning_or_resetting_chat(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        selected = self.path.resolve() / 'work'
        selected.mkdir()
        private = selected / '.hidden'
        private.mkdir()
        with patch('os.scandir') as scan, patch.object(Path, 'home', return_value=self.path.resolve()):
            for path in (self.path.resolve(), private, Path(selected.anchor), selected / 'missing'):
                ui.choose(path)
                self.assertIsNone(ui.project)
                self.assertIn('project', ui.status.get().lower())
            self.assertEqual(ui.files_button['state'], 'disabled')
            ui.choose(selected)
            self.assertEqual(ui.files_button['state'], 'normal')
            ui.input.insert('1.0', 'draft')
            ui.choose(private)
            self.assertEqual(ui.project, selected)
            self.assertEqual(ui.input.get('1.0', 'end-1c'), 'draft')
            scan.assert_not_called()
        self.factory.assert_not_called()

    @requires_gui
    def test_gui_first_run_uses_only_explicit_runtime_ids_and_allows_override(self):
        from devtonic_suite.app import App
        root = self.window()
        hints = {'DEVTONIC_SUITE_PROVIDER': 'local-test', 'DEVTONIC_SUITE_MODEL': 'org/model:small'}
        with patch('os.getenv', side_effect=hints.get) as read:
            ui = App(root, self.factory)
        self.assertEqual((ui.provider.get(), ui.model.get()), ('local-test', 'org/model:small'))
        self.assertEqual({args[0][0] for args in read.call_args_list}, hints.keys())
        self.assertIn('folder', ui.status.get().lower())
        self.factory.assert_not_called()
        ui.choose(self.path)
        ui.model.set('other-model')
        self.agent.ask.return_value = 'ok'
        ui.input.insert('1.0', 'hello')
        ui.submit.invoke()
        self.drain_gui(ui)
        self.factory.assert_called_once_with(project_root=self.path.resolve(), provider='local-test',
                                             model='other-model')

    @requires_gui
    def test_gui_rejects_partial_or_unsafe_defaults_and_preserves_draft(self):
        from devtonic_suite.app import App
        for value in (None, 'https://invalid.example', '${PRIVATE}', 'org/sk-' + 'example',
                      'model\nextra', 'x' * 300):
            with self.subTest(value=value):
                hints = {'DEVTONIC_SUITE_PROVIDER': 'test', 'DEVTONIC_SUITE_MODEL': value}
                with patch('os.getenv', side_effect=hints.get):
                    ui = App(self.window(), self.factory)
                self.assertEqual((ui.provider.get(), ui.model.get()), ('', ''))
                ui.choose(self.path)
                ui.input.insert('1.0', 'keep draft')
                ui.submit.invoke()
                self.assertIn('Agent setup', ui.status.get())
                self.assertEqual(ui.input.get('1.0', 'end-1c'), 'keep draft')
                ui.provider.set('local')
                ui.model.set('https://invalid.example')
                ui.submit.invoke()
                self.assertNotIn('invalid.example', ui.status.get())
                self.assertNotIn('keep draft', ui.transcript.get('1.0', 'end'))
                self.factory.assert_not_called()

    @requires_gui
    def test_gui_id_fields_reject_key_shaped_pastes(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        for field in ui.controls[1:3]:
            field.delete(0, 'end')
            field.insert(0, 'sk-' + 'example')
            self.assertEqual(field.get(), '')
            field.insert(0, 'valid-name')
            self.assertEqual(field.get(), 'valid-name')

    @requires_gui
    def test_gui_missing_adapter_and_keyboard_setup_handoff_need_no_session(self):
        from devtonic_suite.app import App
        root = self.window()
        with patch('importlib.util.find_spec', return_value=None) as probe:
            ui = App(root)
            ui.choose(self.path)
            ui.provider.set('test')
            ui.model.set('test-model')
        probe.assert_called_once_with('devtonic')
        self.assertIn('adapter', ui.status.get().lower())
        self.assertIn('Agent setup', ui.transcript.get('1.0', 'end'))
        ui.input.insert('1.0', 'private draft')
        self.assertTrue(root.bind('<F1>'))
        self.assertTrue(ui.input.bind('<Tab>'))
        self.assertTrue(ui.input.bind('<Shift-Tab>'))
        with patch('devtonic_suite.app.messagebox.showinfo') as guide:
            ui.setup_button.invoke()
        guide.assert_called_once()
        text = guide.call_args.args[1]
        self.assertIn('https://github.com/devtonic0/devtonic-agent', text)
        self.assertIn('profile', text)
        self.assertNotIn('private draft', text)
        self.assertFalse(ui.workspace.busy)
        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'private draft')

    @requires_gui
    def test_gui_route_observers_do_not_retain_a_closed_window(self):
        from devtonic_suite.app import App

        def check_retired():
            gc.collect()
            self.assertIsNone(reference())

        self.addCleanup(check_retired)  # Run after this case's Toplevel is destroyed.
        ui = App(self.window(), self.factory)
        reference = weakref.ref(ui)
        ui.choose(self.path)

    def test_setup_errors_distinguish_access_from_missing_adapter_without_details(self):
        self.factory.side_effect = [ImportError('private import'), PermissionError('private account'),
                                    ValueError('private config')]
        for hint in ('Install Devtonic Agent', 'access', 'provider'):
            self.workspace.send(self.path, 'model', 'provider', 'hello')
            kind, message = self.result()
            self.assertEqual(kind, 'error')
            self.assertIn(hint, message)
            self.assertIn('Agent setup', message)
            self.assertNotIn('private', message)
        self.agent.ask.assert_not_called()

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'), 'requires a display')
    def test_gui_roundtrip(self):
        from devtonic_suite.app import App
        root = self.window()
        self.agent.ask.return_value = 'GUI test response'
        ui = App(root, self.factory)
        ui.choose(self.path)
        ui.model.set('test')
        ui.provider.set('local')
        ui.input.insert('1.0', 'GUI test question')
        ui.send()
        for _ in range(250):
            pump(root)
            if not ui.workspace.busy:
                break
            time.sleep(.01)
        self.assertIn('GUI test response', ui.transcript.get('1.0','end'))
        ui.reset()
        self.assertNotIn('GUI test response', ui.transcript.get('1.0','end'))

    def test_queued_turns_wait_and_keep_their_route(self):
        ws = self.workspace
        self.agent.ask.return_value = 'ok'
        ws.send(self.path, 'm', 'p', 'one')
        ws.enqueue('  two  ')
        ws.enqueue('remove me')
        ws.enqueue('three')
        ws.remove(1)
        self.assertEqual(ws.pending, ('two', 'three'))
        self.assertIsNone(ws.start_next())
        self.assertEqual(self.result()[0], 'answer')
        with self.assertRaises(RuntimeError):
            ws.send(self.path, 'different', 'p', 'bypass queue')
        for text in ('two', 'three'):
            self.assertEqual(ws.start_next(), text)
            self.assertEqual(self.result()[0], 'answer')
        self.assertIsNone(ws.start_next())
        self.factory.assert_called_once()
        self.assertEqual([args[0][0] for args in self.agent.ask.call_args_list], ['one', 'two', 'three'])

    def test_priority_waits_for_cancellation_and_keeps_successful_history(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def work(prompt):
            if prompt == 'waiting':
                entered.set()
                release.wait(4)
                return 'late reply'
            return 'answer to ' + prompt
        self.agent.ask.side_effect = work
        ws = self.workspace
        ws.send(self.path, 'm', 'p', 'before')
        self.assertEqual(self.result()[0], 'answer')
        ws.send(self.path, 'm', 'p', 'waiting')
        self.assertTrue(entered.wait(3))
        ws.enqueue('later')
        ws.enqueue('urgent', interrupt=True)
        self.agent.cancel.assert_called_once()
        self.assertIsNone(ws.start_next())
        self.assertEqual(ws.pending, ('urgent', 'later'))
        self.assertIsNone(ws.receive())
        release.set()
        self.assertEqual(self.result()[0], 'stopped')
        for prompt in ('urgent', 'later'):
            self.assertEqual(ws.start_next(), prompt)
            self.assertEqual(self.result(), ('answer', 'answer to ' + prompt))
        self.factory.assert_called_once()

    def test_stop_and_failure_pause_until_resume_or_removal(self):
        ws = self.workspace
        self.agent.ask.return_value = 'ok'
        ws.send(self.path, 'm', 'p', 'one')
        ws.enqueue('two')
        ws.stop()
        self.assertEqual(self.result()[0], 'stopped')
        self.assertTrue(ws.paused)
        self.assertIsNone(ws.start_next())
        self.agent.ask.side_effect = RuntimeError('secret details')
        self.assertEqual(ws.start_next(resume=True), 'two')
        ws.enqueue('three')
        self.assertEqual(self.result()[0], 'error')
        self.assertTrue(ws.paused)
        self.assertIsNone(ws.start_next())
        ws.remove(0)
        self.assertFalse(ws.paused)
        self.assertFalse(ws.pending)
        ws.reset()
        self.agent.close.assert_called_once()

    def block_turn(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def work(prompt):
            if prompt == 'wait':
                entered.set()
                release.wait(4)
                return 'late reply'
            return 'done: ' + prompt

        self.agent.ask.side_effect = work
        return entered, release

    def test_failed_cancel_holds_priority_and_followups_until_explicit_resume(self):
        ws = self.workspace
        entered, release = self.block_turn()
        self.agent.cancel.side_effect = RuntimeError('private cancel data')
        ws.send(self.path, 'm', 'p', 'wait')
        self.assertTrue(entered.wait(3))
        ws.enqueue('later')
        ws.enqueue('urgent', interrupt=True)
        self.assertTrue(ws.stopping)
        self.assertTrue(ws.paused)
        self.assertIsNone(ws.start_next(resume=True))
        self.assertIsNone(ws.receive())
        with self.assertRaises(ValueError):
            ws.enqueue('urgent', interrupt=True)
        self.assertEqual(ws.pending, ('urgent', 'later'))
        release.set()
        self.assertEqual(self.result()[0], 'stopped')
        self.assertIsNone(ws.start_next())
        ws.remove(0)
        self.assertIsNone(ws.start_next())
        self.assertEqual(ws.start_next(resume=True), 'later')
        self.assertEqual(self.result(), ('answer', 'done: later'))
        self.assertEqual(self.agent.ask.call_args_list, [call('wait'), call('later')])

    def queued_gui(self):
        from devtonic_suite.app import App
        root = self.window()
        entered, release = self.block_turn()
        ui = App(root, self.factory)
        ui.choose(self.path)
        ui.model.set('m')
        ui.provider.set('p')
        ui.input.insert('1.0', 'wait')
        ui.send()
        self.assertTrue(entered.wait(3))
        ui.input.insert('1.0', 'later')
        ui.send()
        return ui, release

    @requires_gui
    def test_wait_yields_to_predicate_even_when_tk_never_becomes_idle(self):
        root = self.window()
        calls = 0
        timer = None

        def again():
            nonlocal calls, timer
            calls += 1
            if calls < 500:
                timer = root.after(0, again)

        again()
        try:
            self.wait_gui(Mock(root=root), lambda: calls > 1)
            self.assertLess(calls, 500)
        finally:
            root.after_cancel(timer)

    def wait_gui(self, ui, condition):
        for _ in range(400):
            pump(ui.root)
            self.gui_error.assert_not_called()
            if condition():
                return
            time.sleep(.01)
        self.fail('GUI did not reach the expected state')

    def drain_gui(self, ui):
        self.wait_gui(ui, lambda: not ui.workspace.busy)

    def map_for_events(self, ui, widget):
        # Aqua can drop generated events on withdrawn controls. Map just the
        # target panel off-screen and wait for Tk, not a fixed delay.
        window = widget.winfo_toplevel()
        window.overrideredirect(True)
        window.geometry('+12000+12000')
        window.deiconify()
        self.wait_gui(ui, widget.winfo_viewable)

    def usage_fixture(self, *, seed=True):
        profile = self.path.parent / '.devtonic'
        profile.mkdir()
        self.enterContext(patch.dict(os.environ, {'HERMES_HOME': str(profile)}))
        self.network = self.enterContext(patch('http.client.HTTPSConnection', side_effect=AssertionError))
        self.addCleanup(self.network.assert_not_called)
        path = profile / 'usage.db'
        if seed:
            # A test straddling midnight should not move today's charge.
            now = datetime(2025, 3, 9, 17, 45)
            self.enterContext(patch('devtonic_suite.usage.datetime', wraps=datetime)).now.return_value = now
            self.enterContext(patch('devtonic_suite.usage_view.date')).today.return_value = now.date()
            yesterday = now - timedelta(days=1)
            with closing(sqlite3.connect(path)) as db:
                db.execute('''CREATE TABLE sessions(id TEXT, started_at REAL, model TEXT, billing_provider TEXT,
                           input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER,
                           cache_write_tokens INTEGER, api_call_count INTEGER, actual_cost_usd REAL, title TEXT)''')
                db.executemany('INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?,?,?)', [
                    ('a', now.timestamp(), 'demo', ' OpenAI ', 1000000, 1000000, 1000000, 1000000, 2, 0, 'private'),
                    ('b', now.timestamp(), 'demo-900k', ' OpenAI-CoDeX ', 1000000, 0, 0, 0, 1, 0, 'private'),
                    ('c', yesterday.timestamp(), 'demo', 'openai', 5, 0, 0, 0, 1, 5, 'private')])
                db.commit()
        return path

    def open_usage(self, ui):
        self.assertTrue(ui.root.bind('<F4>'))
        ui.usage_button.invoke()
        panel = ui.usage
        panel.window.withdraw()
        self.assertEqual(panel.load_button['text'], 'Load usage')
        self.assertEqual(panel.find_button['state'], 'disabled')
        return panel

    @requires_gui
    def test_gui_usage_opt_in_profile_totals_ranges_manual_prices_and_alerts(self):
        from devtonic_suite.app import App
        path = self.usage_fixture()
        before = path.read_bytes()
        with patch('sqlite3.connect') as connect:
            ui = App(self.window(), self.factory)
            ui.choose(self.path)
            panel = self.open_usage(ui)
            self.assertEqual(panel.path, path)
            connect.assert_not_called()
        panel.load_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertIn('5,000,005 tokens', panel.summary.get())
        self.assertIn('$5.00 partial', panel.summary.get())
        self.assertIn('4 calls', panel.summary.get())
        self.assertEqual(len(panel.table.get_children()), 2)
        self.assertNotIn('private', panel.summary.get() + panel.detail.get())
        self.map_for_events(ui, panel.period)
        with patch('sqlite3.connect') as reload_db, patch('devtonic_suite.prices._catalog', return_value=CATALOG) as catalog:
            panel.find_button.invoke()
            self.wait_gui(ui, lambda: not panel.job.busy)
            self.assertIn('≈$20.50', panel.summary.get())
            panel.period.current(0)
            panel.period.event_generate('<<ComboboxSelected>>')
            self.assertIn('5,000,000 tokens', panel.summary.get())
            self.assertIn('≈$15.50', panel.summary.get())
            self.assertIn('API equivalent ≈$2.00', panel.summary.get())
            self.assertIn('Cache write 1,000,000', panel.detail.get())
            panel.warn.insert(0, '12')
            panel.limit.insert(0, '15')
            panel.alert_button.invoke()
            self.assertIn('Limit', panel.alert.get())
            panel.rates['input'].insert(0, '0')
            panel.rates['cache_write'].insert(0, '1')
            panel.apply_button.invoke()
            self.assertIn('≈$11.50', panel.summary.get())
            self.assertFalse(panel.alert.get())  # Do not add $2 of subscription equivalent.
            panel.rates['output'].insert(0, '2000000')
            panel.apply_button.invoke()
            self.assertIn('per million', panel.status.get())
            self.assertIn('≈$11.50', panel.summary.get())
            panel.rates['output'].delete(0, 'end')
            panel.rates['output'].insert(0, '-1')
            panel.apply_button.invoke()
            self.assertIn('non-negative', panel.status.get())
            self.assertIn('≈$11.50', panel.summary.get())
            panel.day_button.invoke()
            self.assertEqual(len(panel.table.get_children()), 1)
            self.assertEqual(panel.apply_button['state'], 'disabled')
            panel.period.current(3)
            panel.period.event_generate('<<ComboboxSelected>>')
            self.assertEqual(len(panel.table.get_children()), 30)
            self.assertIn('≈$16.50', panel.summary.get())
            catalog.assert_called_once_with()
            reload_db.assert_not_called()
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn('demo', ui.transcript.get('1.0', 'end'))
        self.factory.assert_not_called()

    @requires_gui
    def test_gui_usage_unavailable_not_zero_or_an_implicit_profile_switch(self):
        from devtonic_suite.app import App
        path = self.usage_fixture(seed=False)
        ui = App(self.window(), self.factory)
        panel = self.open_usage(ui)
        panel.load_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertIn('unavailable', panel.status.get())
        self.assertNotIn('$0', panel.summary.get())
        self.assertFalse(path.exists())
        with closing(sqlite3.connect(path)) as db:
            db.execute('CREATE TABLE sessions(id TEXT, started_at REAL, input_tokens INTEGER, output_tokens INTEGER)')
        with patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='other'):
            panel.load_button.invoke()
            self.wait_gui(ui, lambda: not panel.job.busy)
            self.assertIn('No recorded usage', panel.summary.get())
            self.assertEqual(panel.find_button['state'], 'disabled')
            ui.close_usage()
            self.assertEqual(self.open_usage(ui).path, path.parent / 'accounts/other/usage.db')
        self.assertFalse(list(self.path.iterdir()))

    @requires_gui
    def test_gui_closing_usage_during_read_does_not_fill_reopened_window(self):
        from devtonic_suite.app import App
        self.usage_fixture()
        ui = App(self.window(), self.factory)
        first = self.open_usage(ui)
        entered, release, done = threading.Event(), threading.Event(), threading.Event()
        connect = sqlite3.connect
        worker = []

        def slow(*args, **kwargs):
            worker.append(threading.current_thread())
            entered.set()
            release.wait(5)
            done.set()
            return connect(*args, **kwargs)

        try:
            with patch('sqlite3.connect', side_effect=slow):
                first.load_button.invoke()
                self.assertTrue(entered.wait(2))
                ui.close_usage()
                self.assertIsNone(first.job.poll)
                second = self.open_usage(ui)
                self.assertFalse(done.is_set())
        finally:
            release.set()
            self.assertTrue(done.wait(2))
            worker[0].join(2)
            self.assertFalse(worker[0].is_alive())
        pump(ui.root)
        self.assertIsNone(second.data)
        self.assertFalse(second.table.get_children())

    @requires_gui
    def test_gui_usage_keep_prices_and_overrides_on_bad_or_empty_catalog(self):
        from devtonic_suite.app import App
        self.usage_fixture()
        ui = App(self.window(), self.factory)
        panel = self.open_usage(ui)
        panel.load_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        panel.rates['input'].insert(0, '1')
        panel.apply_button.invoke()
        with patch('devtonic_suite.prices._catalog', side_effect=[CATALOG, OSError('private error'), {}]):
            for attempt in range(3):
                panel.find_button.invoke()
                self.wait_gui(ui, lambda: not panel.job.busy)
                self.assertIn('≈$19.50', panel.summary.get())
                self.assertEqual(panel.rates['input'].get(), '1')
                if attempt:
                    self.assertIn('kept', panel.status.get())
                    self.assertNotIn('private', panel.status.get())
        path = panel.path
        path.unlink()
        panel.load_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertIn('unavailable', panel.status.get())
        self.assertNotIn('19.50', panel.summary.get())
        self.assertFalse(panel.table.get_children())

    @requires_gui
    def test_gui_usage_refresh_or_reopen_retires_slow_catalog_without_stalling_chat(self):
        self.usage_fixture()
        ui, finish = self.queued_gui()
        panel = self.open_usage(ui)
        for reopen in (False, True):
            panel.load_button.invoke()
            self.wait_gui(ui, lambda: not panel.job.busy)
            entered, release, done = threading.Event(), threading.Event(), threading.Event()

            def slow():
                entered.set()
                release.wait(5)
                done.set()
                return {'openai': {'models': {'demo': {'cost': {'input': 999}}}}}

            try:
                with patch('devtonic_suite.prices._catalog', side_effect=slow) as request:
                    panel.find_button.invoke()
                    self.assertTrue(entered.wait(2))
                    panel.find_button.invoke()
                    request.assert_called_once()
                    if reopen:
                        ui.close_usage()
                        self.assertIsNone(panel.job.poll)
                        panel = self.open_usage(ui)
                    else:
                        ui.input.insert('1.0', 'draft')
                        ui.stop_button.invoke()
                        finish.set()
                        self.drain_gui(ui)
                        self.assertTrue(ui.workspace.paused)
                        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'draft')
                panel.load_button.invoke()
                self.wait_gui(ui, lambda: not panel.job.busy)
                with patch('devtonic_suite.prices._catalog', return_value=CATALOG):
                    panel.find_button.invoke()
                    self.wait_gui(ui, lambda: not panel.job.busy)
                self.assertFalse(done.is_set())
            finally:
                finish.set()
                release.set()
                self.assertTrue(done.wait(2))
            pump(ui.root)
            self.assertIn('≈$20.50', panel.summary.get())
            self.assertEqual(panel.find_button['state'], 'normal')

    def backlog_gui(self, ui=None):
        from devtonic_suite.app import App
        if ui is None:
            ui = App(self.window(), self.factory)
            self.assertTrue(ui.root.bind('<F5>'))
            self.assertEqual(ui.progress_button['state'], 'disabled')
            ui.choose(self.path)
        ui.progress_button.invoke()
        panel = ui.backlog
        panel.window.withdraw()
        self.wait_gui(ui, lambda: not panel.job.busy)
        return ui, panel

    @requires_gui
    def test_gui_progress_is_a_separate_stable_project_backlog(self):
        ui, panel = self.backlog_gui()
        self.map_for_events(ui, panel.order)
        path = self.path / 'devtonic-progress.json'
        self.assertTrue(panel.window.bind('<Control-s>'))
        self.assertTrue(panel.rows.bind('<space>'))
        self.assertTrue(panel.entry.bind('<Return>'))
        for title in ('alpha', 'beta', 'gamma'):
            panel.entry.insert(0, title)
            panel.add_button.invoke()
        panel.rows.selection_clear(0, 'end')
        panel.rows.selection_set(1)
        panel.toggle_button.invoke()
        panel.order.set('Completed first')
        panel.order.event_generate('<<ComboboxSelected>>')
        self.assertEqual(panel.rows.get(0, 'end'), ('[x]  beta', '[ ]  alpha', '[ ]  gamma'))
        panel.hide_button.invoke()
        self.assertEqual(panel.rows.get(0, 'end'), ('[ ]  alpha', '[ ]  gamma'))
        panel.toggle_button.invoke()
        self.assertEqual(panel.rows.get(0, 'end'), ('[ ]  gamma',))
        self.assertIn('2 of 3', panel.count.get())
        self.assertTrue(panel.dirty)
        ui.reset()
        self.assertIs(ui.backlog, panel)
        self.assertFalse(path.exists())
        panel.save_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertFalse(panel.dirty)
        self.assertEqual(json.loads(path.read_bytes())['items'], [
            {'title': 'alpha', 'done': True}, {'title': 'beta', 'done': True},
            {'title': 'gamma', 'done': False}])
        panel.entry.insert(0, 'third')
        panel.rename_button.invoke()
        self.assertEqual(panel.rows.get(0), '[ ]  third')
        with patch('tkinter.messagebox.askyesno', side_effect=[False, True, True]):
            panel.remove_button.invoke()
            self.assertEqual(panel.rows.size(), 1)
            panel.remove_button.invoke()
            self.assertEqual(panel.rows.size(), 0)
            panel.reload_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertEqual(panel.rows.get(0), '[ ]  gamma')
        self.assertNotIn('alpha', ui.transcript.get('1.0', 'end'))
        self.assertFalse(ui.workspace.pending)
        self.factory.assert_not_called()

    @requires_gui
    def test_gui_backlog_guards_pending_text_conflicts_both_windows_and_project_switch(self):
        ui, ed = self.editor_gui()
        self.open_item(ui, 'note.txt')
        ed.text.insert('end', 'editor draft')
        ui, panel = self.backlog_gui(ui)
        path = self.path / 'devtonic-progress.json'
        panel.entry.insert(0, 'local task')
        panel.save_button.invoke()
        self.assertTrue(panel.dirty)
        self.assertFalse(path.exists())
        with patch('tkinter.messagebox.askyesno', return_value=False):
            ui.close_backlog()
        self.assertIs(ui.backlog, panel)
        panel.add_button.invoke()
        path.write_bytes(b'outside')
        panel.save_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertIn('changed', panel.status.get())
        self.assertEqual(path.read_bytes(), b'outside')
        other = self.path / 'second'
        other.mkdir()
        with patch('tkinter.messagebox.askyesno', side_effect=[True, False, True, False]):
            panel.reload_button.invoke()
            self.wait_gui(ui, lambda: not panel.job.busy)
            self.assertIn('Unrecognized', panel.status.get())
            ui.close()
            ui.choose(other)
        self.assertFalse(ui.closing)
        self.assertEqual(ui.project, self.path)
        self.assertTrue(ed.dirty and panel.dirty)
        self.assertIn('local task', panel.rows.get(0))
        with patch('tkinter.messagebox.askyesno', return_value=True):
            ui.choose(other)
        self.assertFalse(panel.window.winfo_exists())
        ui, panel = self.backlog_gui(ui)
        self.assertFalse(panel.dirty)
        self.assertEqual(panel.rows.size(), 0)
        self.assertEqual(path.read_bytes(), b'outside')
        self.assertFalse(list(other.iterdir()))

    @requires_gui
    def test_gui_progress_does_not_block_chat_and_cannot_close_during_save(self):
        ui, finish = self.queued_gui()
        ui, panel = self.backlog_gui(ui)
        panel.entry.insert(0, 'local item')
        panel.add_button.invoke()
        entered, release = threading.Event(), threading.Event()

        def slow(_):
            entered.set()
            release.wait(5)

        with patch('os.fsync', side_effect=slow):
            try:
                panel.save_button.invoke()
                self.assertTrue(entered.wait(2))
                ui.close_backlog()
                self.assertIs(ui.backlog, panel)
                self.assertEqual(panel.toggle_button['state'], 'disabled')
                self.assertIn('wait', ui.current.get())
                ui.stop_button.invoke()
                finish.set()
                self.drain_gui(ui)
                self.assertTrue(ui.workspace.paused)
                ui.resume_button.invoke()
                self.drain_gui(ui)
                self.assertEqual(self.agent.ask.call_args_list, [call('wait'), call('later')])
                self.assertNotIn('local item', ui.transcript.get('1.0', 'end'))
                self.assertTrue(panel.job.busy)
            finally:
                release.set()
                finish.set()
                self.wait_gui(ui, lambda: not panel.job.busy and not ui.workspace.busy)
        self.assertFalse(panel.dirty)

    @requires_gui
    def test_gui_bad_project_backlog_disables_writing_until_valid_reload(self):
        path = self.path / 'devtonic-progress.json'
        path.write_bytes(b'not a backlog')
        ui, panel = self.backlog_gui()
        self.assertEqual(panel.save_button['state'], 'disabled')
        self.assertEqual(panel.add_button['state'], 'disabled')
        self.assertIn('Unrecognized', panel.status.get())
        path.write_bytes(b'{"version":1,"items":[{"title":"ok","done":false}]}')
        panel.reload_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertEqual(panel.rows.get(0), '[ ]  ok')
        self.assertEqual(panel.add_button['state'], 'normal')

    @requires_gui
    def test_desktop_panel_finder_and_docked_code_preserve_buffer(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        self.assertTrue(ui.root.bind('<Control-k>'))
        ui.show_palette()
        finder = ui.palette
        finder.query.set('project search')
        self.assertEqual(finder.rows.size(), 0)
        finder.close()
        ui.choose(self.path)
        (self.path / 'note.txt').write_text('line one\nmatch this\n')
        ui.show_palette()
        ui.palette.query.set('project search')
        self.assertEqual(ui.palette.rows.size(), 1)
        ui.palette.choose()
        self.assertIsNone(ui.palette)
        ed = ui.editor
        self.assertTrue(ed.docked)
        self.assertEqual(len(ui.panes.panes()), 2)
        self.assertTrue(ed.search.frame.winfo_manager())
        ed.search.query.set('match this')
        ed.search.go_button.invoke()
        self.wait_gui(ui, lambda: not ed.busy and not ed.search.job.busy)
        ed.search.open_button.invoke()
        self.wait_gui(ui, lambda: not ed.busy)
        self.assertEqual(ed.text.index('insert'), '2.0')
        ed.text.insert('end', 'pending')
        ui.focus_chat()
        self.assertEqual(len(ui.panes.panes()), 1)
        ui.files_button.invoke()
        self.assertIs(ui.editor, ed)
        self.assertTrue(ed.dirty)
        self.assertIn('pending', ed.text.get('1.0', 'end'))
        ui.show_search(names=True)
        self.assertTrue(ed.search.names)
        with patch('tkinter.messagebox.askyesno', return_value=False):
            self.assertFalse(ui.close_editor())
        self.assertIs(ui.editor, ed)
        self.factory.assert_not_called()

    @requires_gui
    def test_desktop_narrow_code_and_chat_close_do_not_drop_drafts(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        ui.input.insert('1.0', 'first draft')
        ui.new_button.invoke()
        ui.input.insert('1.0', 'next draft')
        ui.select_chat(0)
        with patch('tkinter.messagebox.askyesno', side_effect=[False, True]):
            ui.close_chat_button.invoke()
            self.assertEqual(len(ui.chats), 2)
            self.assertEqual(ui.input.get('1.0', 'end-1c'), 'first draft')
            ui.close_chat_button.invoke()
        self.assertEqual(ui.active_chat, 0)
        self.assertEqual(ui.chat_picker.get(), 'Chat 2')
        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'next draft')
        with patch.object(ui.panes, 'winfo_width', return_value=610):
            ui.code_button.invoke()
            self.assertFalse(ui.visible(ui.chat_pane))
            self.assertTrue(ui.visible(ui.editor.window))
        with patch.object(ui.panes, 'winfo_width', return_value=990):
            ui.resize()
            ui.resize()
        self.assertTrue(ui.visible(ui.chat_pane))
        self.assertEqual(len(ui.panes.panes()), 2)
        self.assertTrue(ui.editor.text.bind('<Control-s>'))
        self.assertTrue(ui.editor.find_entry.bind('<F3>'))
        self.assertTrue(ui.editor.text.bind('<Control-k>'))
        self.factory.assert_not_called()

    @requires_gui
    def test_desktop_keyboard_send_and_retry_stay_in_the_original_chat(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        ui.provider.set('local')
        ui.model.set('first')
        ui.new_chat()
        ui.model.set('second')
        ui.input.insert('1.0', 'private second draft')
        ui.select_chat(0)
        ui.input.insert('1.0', 'first prompt')
        self.agent.ask.side_effect = [RuntimeError(), 'ok']
        self.map_for_events(ui, ui.submit)
        for index, control in enumerate((ui.submit, ui.retry_button), 1):
            self.wait_gui(ui, control.winfo_viewable)
            control.focus_force()
            self.wait_gui(ui, lambda: ui.root.focus_get() is control)
            control.event_generate('<space>')
            ui.select_chat(1)  # Tk's default delayed invocation would run in the wrong chat.
            self.wait_gui(ui, lambda: self.agent.ask.call_count == index)
            self.drain_gui(ui)
            self.assertEqual(self.agent.ask.call_args_list, [call('first prompt')] * index)
            self.assertEqual(ui.active_chat, 0)
        ui.select_chat(1)
        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'private second draft')

    @requires_gui
    def test_desktop_narrow_code_takes_focus_and_hidden_draft_cannot_send(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        ui.provider.set('local')
        ui.model.set('demo')
        ui.root.geometry('800x600')
        self.map_for_events(ui, ui.input)
        ui.show_files()
        self.wait_gui(ui, lambda: not ui.editor.busy and ui.editor.items.winfo_viewable())
        ui.focus_chat()
        self.wait_gui(ui, ui.input.winfo_viewable)
        ui.input.focus_force()
        self.wait_gui(ui, lambda: ui.root.focus_get() is ui.input)
        ui.input.insert('1.0', 'visible only in chat')
        ui.input.event_generate('<F2>')
        self.wait_gui(ui, lambda: not ui.input.winfo_viewable() and ui.editor.items.winfo_viewable())
        # FocusIn can arrive after Map. Even during that gap Return must not submit.
        ui.send()
        ui.interrupt()
        self.assertFalse(ui.workspace.busy or ui.workspace.pending)
        self.wait_gui(ui, lambda: ui.root.focus_get() is ui.editor.items)
        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'visible only in chat')
        self.factory.assert_not_called()

    @requires_gui
    def test_desktop_late_file_callbacks_do_not_take_focus_from_chat(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        (self.path / 'note.txt').write_text('initial')
        self.map_for_events(ui, ui.input)
        ui.input.focus_force()
        self.wait_gui(ui, lambda: ui.root.focus_get() is ui.input)
        ui.show_files()
        ed = ui.editor
        for operation in ('list', 'read', 'save'):
            with self.subTest(operation=operation):
                if operation != 'list':
                    ui.show_files()
                    self.wait_gui(ui, ed.items.winfo_viewable)
                    ed.items.focus_set()
                    self.wait_gui(ui, lambda: ui.root.focus_get() is ed.items)
                    if operation == 'read':
                        ed.open_selected()
                    else:
                        ed.text.insert('end', ' saved')
                        ed.save()
                self.assertEqual(ed.busy, operation)
                if operation == 'read':
                    ui.input.focus_set()  # Still split, but focus moved while opening.
                else:
                    ui.focus_chat()
                self.wait_gui(ui, lambda: not ed.busy)
                self.assertIs(ui.root.focus_get(), ui.input)
        self.assertEqual((self.path / 'note.txt').read_text(), 'initial saved')

    @requires_gui
    def test_desktop_save_completes_while_tk_owns_the_chat_dropdown(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        path = self.path / 'note.txt'
        path.write_text('initial')
        self.map_for_events(ui, ui.chat_picker)
        ui.show_files()
        ed = ui.editor
        self.wait_gui(ui, lambda: not ed.busy and ed.items.winfo_viewable())
        self.open_item(ui, 'note.txt')
        ed.text.focus_force()
        self.wait_gui(ui, lambda: ui.root.focus_get() is ed.text)
        ed.text.insert('end', ' saved')
        tcl = ui.root.tk
        # Older supported tkinter releases resolve Tcl widget names without catching KeyError.
        def legacy_focus_get():
            name = tcl.call('focus')
            return ed.window.nametowidget(name) if name else None

        self.enterContext(patch.object(ed.window, 'focus_get', legacy_focus_get))
        release = threading.Event()
        self.addCleanup(release.set)
        save = ed.project.save

        def slow_save(*args):
            release.wait(5)
            return save(*args)

        with patch.object(ed.project, 'save', slow_save):
            ed.save()
        if tcl.call('tk', 'windowingsystem') == 'x11':
            tcl.call('ttk::combobox::Post', ui.chat_picker)
            self.addCleanup(tcl.call, 'ttk::combobox::Unpost', ui.chat_picker)
            popup = str(tcl.call('ttk::combobox::PopdownWindow', ui.chat_picker))
        else:
            # Native menu implementations need not expose a Tcl popdown.
            popup = str(ui.root) + '.native_list'
            tcl.call('listbox', popup)
            tcl.call('place', popup, '-x', 0, '-y', 0)
            ui.root.update_idletasks()
            tcl.call('focus', '-force', popup)
        self.wait_gui(ui, lambda: str(tcl.call('focus')).startswith(popup))
        release.set()
        self.wait_gui(ui, lambda: not ed.busy)
        self.assertEqual(ed.document.text, 'initial saved')
        self.assertEqual(ed.text['state'], 'normal')
        self.assertFalse(ed.dirty)
        self.assertEqual(path.read_text(), 'initial saved')
        ed.browse(ed.directory)  # Starting another operation must work too.
        self.wait_gui(ui, lambda: not ed.busy)
        self.assertTrue(str(tcl.call('focus')).startswith(popup))

    @requires_gui
    def test_desktop_file_and_search_rows_share_only_their_editors_shortcuts(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        path = self.path / 'note.txt'
        path.write_text('initial')
        self.map_for_events(ui, ui.input)
        ui.show_files()
        ed = ui.editor
        self.wait_gui(ui, lambda: not ed.busy and ed.items.winfo_viewable())
        self.open_item(ui, 'note.txt')
        ed.text.insert('end', ' saved')
        ed.items.focus_force()
        self.wait_gui(ui, lambda: ui.root.focus_get() is ed.items)
        ed.items.event_generate('<Control-s>')
        self.wait_gui(ui, lambda: not ed.busy)
        self.assertEqual(path.read_text(), 'initial saved')
        ed.find_entry.insert(0, 'initial')
        ui.show_search()
        self.wait_gui(ui, ed.search.rows.winfo_viewable)
        ed.search.rows.focus_force()
        self.wait_gui(ui, lambda: ui.root.focus_get() is ed.search.rows)
        ed.search.rows.event_generate('<F3>')
        self.assertEqual(ed.text.get(*ed.text.tag_ranges('match')), 'initial')
        ed.text.insert('end', ' draft')
        ui.input.focus_force()
        self.wait_gui(ui, lambda: ui.root.focus_get() is ui.input)
        ui.input.event_generate('<Control-s>')
        self.assertFalse(ed.busy)
        self.assertTrue(ed.dirty)

    @requires_gui
    def test_desktop_chat_tabs_keep_history_drafts_and_routes_separate(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        ui.provider.set('local')
        ui.model.set('demo')
        first, second = Mock(), Mock()
        first.ask.return_value, second.ask.return_value = 'first answer', 'second answer'
        self.factory.side_effect = [first, second]
        ui.input.insert('1.0', 'first question')
        ui.submit.invoke()
        self.drain_gui(ui)
        ui.input.insert('1.0', 'first draft')
        original = ui.workspace
        ui.new_chat()
        self.assertIsNot(ui.workspace, original)
        self.assertNotIn('first answer', ui.transcript.get('1.0', 'end'))
        self.assertEqual(ui.input.get('1.0', 'end-1c'), '')
        ui.model.set('other')
        ui.input.insert('1.0', 'second question')
        ui.submit.invoke()
        self.drain_gui(ui)
        ui.select_chat(0)
        self.assertIs(ui.workspace, original)
        self.assertEqual(ui.model.get(), 'demo')
        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'first draft')
        self.assertNotIn('second answer', ui.transcript.get('1.0', 'end'))
        self.assertIn('first answer', ui.transcript.get('1.0', 'end'))
        ui.submit.invoke()
        self.drain_gui(ui)
        self.assertEqual(first.ask.call_count, 2)
        self.assertEqual(second.ask.call_count, 1)
        ui.select_chat(1)
        self.assertIn('second answer', ui.transcript.get('1.0', 'end'))
        other = self.path / 'another'
        other.mkdir()
        ui.choose(other)
        self.assertEqual(len(ui.chats), 1)
        first.close.assert_called_once()
        second.close.assert_called_once()
        self.assertNotIn('second answer', ui.transcript.get('1.0', 'end'))

    @requires_gui
    def test_desktop_activity_queue_blocks_switch_and_retires_on_project_change(self):
        ui, release = self.queued_gui()
        ui.show_activity()
        panel = ui.activity
        self.assertIn('Turn 1', panel.state.get())
        original = ui.workspace
        self.assertEqual(panel.queued.size(), 1)
        ui.new_chat()
        self.assertIs(ui.workspace, original)
        panel.stop_button.invoke()
        release.set()
        self.drain_gui(ui)
        self.assertIn('Paused', panel.queue_label.get())
        ui.new_chat()
        self.assertIs(ui.workspace, original)
        ui.remove()
        ui.new_chat()
        self.assertIsNot(ui.workspace, original)
        self.assertIsNone(ui.activity)
        ui.show_activity()
        ui.choose(self.path)
        self.assertIsNone(ui.activity)

    @requires_gui
    def test_desktop_active_draft_survives_declining_project_change_and_exit(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        ui.input.insert('1.0', 'only active draft')
        other = self.path / 'other'
        other.mkdir()
        with patch('tkinter.messagebox.askyesno', return_value=False) as confirm:
            ui.choose(other)
            self.assertEqual(ui.project, self.path)
            ui.close()
            self.assertFalse(ui.closing)
            self.assertEqual(confirm.call_count, 2)
        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'only active draft')

    @requires_gui
    def test_desktop_unsent_drafts_in_background_chats_have_a_discard_guard(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        ui.input.insert('1.0', 'do not lose this')
        ui.new_chat()
        other = self.path / 'other'
        other.mkdir()
        with patch('tkinter.messagebox.askyesno', return_value=False) as confirm:
            ui.choose(other)
            self.assertEqual(ui.project, self.path)
            ui.close()
            self.assertFalse(ui.closing)
            self.assertEqual(confirm.call_count, 2)
        ui.select_chat(0)
        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'do not lose this')
        ui.new_chat()
        with patch('tkinter.messagebox.askyesno', return_value=True):
            ui.choose(other)
        self.assertEqual(ui.project, other)
        self.assertEqual(len(ui.chats), 1)
        self.assertEqual(ui.input.get('1.0', 'end-1c'), '')

    @requires_gui
    def test_desktop_sidebar_indicator_and_stale_command_during_review(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        self.assertTrue(ui.root.bind('<Control-b>'))
        ui.toggle_rail()
        self.assertFalse(ui.rail.winfo_manager())
        ui.toggle_rail()
        self.assertTrue(ui.rail.winfo_manager())
        ui.show_palette()
        ui.palette.query.set('new chat')
        ui.show_review()
        ui.review.documents = (object(),)
        ui.review.controls()
        self.assertEqual(ui.new_button['state'], 'disabled')
        ui.palette.choose()
        self.assertEqual(len(ui.chats), 1)
        self.assertEqual(ui.palette.rows.size(), 0)
        ui.palette.close()
        ui.review.cancel()
        self.assertEqual(ui.new_button['state'], 'normal')
        ui.files_button.invoke()
        self.assertNotEqual(ui.chat_button['background'], ui.files_button['background'])
        self.assertEqual(ui.files_button['background'], ui.chat_button.cget('activebackground'))
        ui.focus_chat()
        self.assertEqual(ui.chat_button['background'], ui.files_button.cget('activebackground'))

    @requires_gui
    def test_desktop_review_credential_guards_apply_to_chat_without_review_size_limits(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        ui.model.set('demo')
        ui.provider.set('local')
        for text in ('Basic ' + 'A' * 16, 'eyJ' + 'x' * 16 + '.payload.signature',
                     'glpat-' + 'x' * 24, r'pass\u0077ord: fixture', 'Ｃｏｏｋｉｅ: fixture'):
            ui.input.delete('1.0', 'end')
            ui.input.insert('1.0', text)
            ui.send()
            self.assertFalse(ui.workspace.busy)
            self.assertIn('not sent', ui.status.get())
            self.assertNotIn(text, ui.transcript.get('1.0', 'end'))
        self.factory.assert_not_called()
        self.agent.ask.return_value = 'ok'
        ui.input.delete('1.0', 'end')
        ui.input.insert('1.0', 'a' * 9000)
        ui.send()
        self.drain_gui(ui)
        self.agent.ask.assert_called_once_with('a' * 9000)

    @requires_gui
    def test_desktop_sensitive_composer_text_never_queues_or_interrupts(self):
        ui, release = self.queued_gui()
        ui.input.insert('1.0', 'Authorization: Bearer ' + 'fixture-only')
        ui.interrupt()
        self.assertFalse(ui.workspace.stopping)
        self.assertEqual(ui.workspace.pending, ('later',))
        self.assertNotIn('fixture-only', ui.transcript.get('1.0', 'end'))
        self.assertIn('not sent', ui.status.get().lower())
        ui.remove()
        release.set()
        self.drain_gui(ui)
        ui.send()
        self.assertFalse(ui.workspace.busy)
        self.assertNotIn('fixture-only', ui.transcript.get('1.0', 'end'))

    def editor_gui(self, ui=None):
        from devtonic_suite.app import App
        if ui is None:
            ui = App(self.window(), self.factory)
            ui.choose(self.path)
        (self.path / 'note.txt').write_bytes(b'one.* two.*\r\n')
        (self.path / 'other.txt').write_bytes(b'new file')
        (self.path / '.env').write_bytes(b'fixture')
        ui.show_files(separate=True)
        editor = ui.editor
        editor.window.withdraw()
        self.wait_gui(ui, lambda: not editor.busy)
        return ui, editor

    def open_item(self, ui, name):
        editor = ui.editor
        index = editor.items.get(0, 'end').index(name)
        editor.items.selection_clear(0, 'end')
        editor.items.selection_set(index)
        editor.open_button.invoke()
        self.wait_gui(ui, lambda: not editor.busy)

    def file_review(self):
        ui, ed = self.editor_gui()
        ui.provider.set('local')
        ui.model.set('demo/one')
        ui.input.insert('1.0', 'revise')
        self.open_item(ui, 'note.txt')
        self.assertTrue(ui.root.bind('<F6>'), 'review must be reachable from chat')
        self.assertTrue(ed.window.bind('<F6>'))
        ui.review_button.invoke()
        panel = ui.review
        panel.window.withdraw()
        self.assertFalse(panel.documents)
        self.assertEqual(panel.send_button['state'], 'disabled')
        self.agent.ask.return_value = json.dumps({'answer': 'my suggestion', 'edits': [
            {'path': 'note.txt', 'text': 'reviewed α\n'}]})
        return ui, ed, panel

    def preview_file(self, panel):
        panel.add_button.invoke()
        panel.preview_button.invoke()
        self.assertEqual(panel.send_button['state'], 'disabled')
        panel.confirm_button.invoke()
        self.assertEqual(panel.send_button['state'], 'normal')
        return panel.body.get('1.0', 'end-1c')

    def propose(self, ui, panel):
        wire = self.preview_file(panel)
        panel.send_button.invoke()
        self.drain_gui(ui)
        self.assertEqual(self.agent.ask.call_args.args[0], wire)
        self.assertEqual(panel.accept_button['state'], 'disabled')
        self.assertIn('my suggestion', panel.body.get('1.0', 'end'))
        panel.diff_button.invoke()
        self.assertIn('+reviewed α', panel.body.get('1.0', 'end'))

    @requires_gui
    def test_desktop_completed_review_answer_stays_with_its_chat_without_replaying_edits(self):
        ui, _, panel = self.file_review()
        self.agent.ask.return_value = json.dumps({'answer': 'looks correct', 'edits': []})
        self.preview_file(panel)
        panel.send_button.invoke()
        self.drain_gui(ui)
        self.assertIn('looks correct', panel.body.get('1.0', 'end'))
        ui.new_chat()
        ui.show_review()
        self.assertNotIn('looks correct', ui.review.body.get('1.0', 'end'))
        ui.select_chat(0)
        ui.show_review()
        self.assertIn('looks correct', ui.review.body.get('1.0', 'end'))
        self.assertNotIn('looks correct', ui.transcript.get('1.0', 'end'))
        self.assertFalse(ui.review.documents or ui.review.changes or ui.review.request)
        self.assertEqual(ui.review.accept_button['state'], 'disabled')
        ui.reset()
        ui.show_review()
        self.assertNotIn('looks correct', ui.review.body.get('1.0', 'end'))
        self.agent.ask.assert_called_once()

    @requires_gui
    def test_gui_review_exact_confirmation_cancel_and_ordinary_send_never_attach_implicitly(self):
        ui, ed, panel = self.file_review()
        panel.add_button.invoke()
        self.open_item(ui, 'other.txt')
        panel.add_button.invoke()
        self.assertEqual(len(panel.documents), 2)
        panel.files.current(1)
        panel.remove_button.invoke()
        panel.preview_button.invoke()
        self.assertEqual(panel.body['state'], 'disabled')
        self.assertIn('local', panel.destination.get())
        self.assertIn('demo/one', panel.destination.get())
        wire = panel.body.get('1.0', 'end-1c')
        self.assertIn('one.* two.*\n', wire)
        self.assertNotIn('new file', wire)
        self.assertNotIn(str(self.path), wire)
        panel.send_button.invoke()
        ui.submit.invoke()
        self.factory.assert_not_called()
        panel.cancel_button.invoke()
        self.assertFalse(panel.documents)
        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'revise')
        self.assertNotIn('one.*', panel.body.get('1.0', 'end'))
        self.agent.ask.return_value = 'plain response'
        ui.submit.invoke()
        self.drain_gui(ui)
        self.agent.ask.assert_called_once_with('revise')
        self.assertEqual(ed.document.path, Path('other.txt'))

    @requires_gui
    def test_gui_review_failed_add_invalidates_previous_confirmation(self):
        ui, ed, panel = self.file_review()
        self.preview_file(panel)
        panel.add_button.invoke()  # Even a failed duplicate selection retires consent.
        self.assertFalse(panel.confirmed.get())
        self.assertEqual(panel.send_button['state'], 'disabled')
        panel.send_button.invoke()
        self.factory.assert_not_called()

    @requires_gui
    def test_gui_review_consent_invalidated_by_draft_route_dirty_buffer_and_disk_change(self):
        ui, ed, panel = self.file_review()
        self.preview_file(panel)
        ui.input.insert('end', ' differently')
        panel.send_button.invoke()
        self.assertEqual(panel.send_button['state'], 'disabled')
        panel.cancel_button.invoke()
        self.preview_file(panel)
        ui.model.set('different')
        ui.model.set('demo/one')
        panel.send_button.invoke()
        self.assertFalse(panel.documents)
        self.preview_file(panel)
        ed.text.insert('end', 'unsaved')
        panel.send_button.invoke()
        self.assertIn('editor', panel.status.get().lower())
        self.factory.assert_not_called()
        panel.cancel_button.invoke()
        panel.add_button.invoke()
        self.assertFalse(panel.documents)
        with patch('tkinter.messagebox.askyesno', return_value=True):
            ed.reload_button.invoke()
        self.wait_gui(ui, lambda: not ed.busy)
        self.preview_file(panel)
        (self.path / 'note.txt').write_bytes(b'external')
        panel.send_button.invoke()
        self.drain_gui(ui)
        self.assertFalse(ui.workspace.can_retry)
        self.assertIn('changed', ui.transcript.get('1.0', 'end'))
        self.factory.assert_not_called()

    @requires_gui
    def test_gui_review_sensitive_draft_bad_reply_and_nonselected_target_never_surface(self):
        ui, ed, panel = self.file_review()
        ui.input.insert('end', ' pass' + 'word: fixture')
        panel.add_button.invoke()
        panel.preview_button.invoke()
        self.assertEqual(panel.send_button['state'], 'disabled')
        self.assertNotIn('fixture', panel.body.get('1.0', 'end') + panel.status.get())
        self.factory.assert_not_called()
        panel.cancel_button.invoke()
        ui.input.delete('1.0', 'end')
        for target, text in (('other.txt', 'unapproved'), ('note.txt', 'api_' + 'key: fixture')):
            ui.input.insert('1.0', 'revise')
            self.agent.ask.return_value = json.dumps({'answer': 'raw answer', 'edits': [{'path': target, 'text': text}]})
            self.preview_file(panel)
            panel.send_button.invoke()
            self.drain_gui(ui)
            self.assertFalse(ui.workspace.can_retry)
            self.assertEqual(panel.accept_button['state'], 'disabled')
            visible = panel.body.get('1.0', 'end') + ui.transcript.get('1.0', 'end') + panel.status.get()
            for hidden in ('fixture', 'raw answer', 'unapproved', 'one.* two.*'):
                self.assertNotIn(hidden, visible)
        self.assertEqual((self.path / 'other.txt').read_bytes(), b'new file')

    @requires_gui
    def test_gui_review_reject_one_cancel_remaining_and_expire_old_turn(self):
        ui, ed, panel = self.file_review()
        original = self.agent.ask.return_value
        self.agent.ask.return_value = json.dumps({'answer': 'two suggestions', 'edits': [
            {'path': 'note.txt', 'text': 'edit one'}, {'path': 'other.txt', 'text': 'edit two'}]})
        panel.add_button.invoke()
        self.open_item(ui, 'other.txt')
        self.preview_file(panel)
        panel.send_button.invoke()
        self.drain_gui(ui)
        self.assertEqual(len(panel.changes), 2)
        panel.diff_button.invoke()
        panel.reject_button.invoke()
        self.assertEqual(len(panel.changes), 1)
        self.assertEqual(panel.accept_button['state'], 'disabled')
        panel.diff_button.invoke()
        self.assertIn('+edit two', panel.body.get('1.0', 'end'))
        panel.cancel_button.invoke()
        self.assertFalse(panel.changes)
        self.open_item(ui, 'note.txt')
        ui.input.insert('1.0', 'second request')
        self.agent.ask.return_value = original
        self.propose(ui, panel)
        ui.provider.set('elsewhere')
        panel.accept_button.invoke()
        self.assertFalse(panel.changes)
        self.assertFalse(ui.saved_reviews)
        self.assertEqual((self.path / 'note.txt').read_bytes(), b'one.* two.*\r\n')
        self.assertEqual((self.path / 'other.txt').read_bytes(), b'new file')

    @requires_gui
    def test_gui_review_stop_discard_and_no_replay_into_queue(self):
        ui, ed, panel = self.file_review()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def wait(text):
            if text == 'later':
                return 'plain reply'
            entered.set()
            release.wait(4)
            return self.agent.ask.return_value
        self.agent.ask.side_effect = wait
        wire = self.preview_file(panel)
        panel.send_button.invoke()
        self.assertTrue(entered.wait(2))
        ui.input.insert('1.0', 'later')
        ui.submit.invoke()
        panel.cancel_button.invoke()
        self.agent.cancel.assert_called_once_with()
        self.assertTrue(ui.workspace.stopping)
        self.assertFalse(panel.changes)
        release.set()
        self.drain_gui(ui)
        self.assertTrue(ui.workspace.paused)
        self.assertFalse(ui.workspace.can_retry)
        ui.resume_button.invoke()
        self.drain_gui(ui)
        self.assertEqual(self.agent.ask.call_args_list, [call(wire), call('later')])
        self.assertNotIn('my suggestion', ui.transcript.get('1.0', 'end'))
        self.assertFalse(panel.changes or ui.saved_reviews)

    @requires_gui
    def test_gui_review_no_accept_on_unsupported_platform(self):
        ui, ed, panel = self.file_review()
        with patch('devtonic_suite.review_view.review_writes_supported', return_value=False):
            self.propose(ui, panel)
            self.assertIn('unavailable', panel.status.get())
            self.assertEqual(panel.accept_button['state'], 'disabled')
            panel.reject_button.invoke()
        self.assertFalse(panel.changes or ui.saved_reviews)

    @requires_gui
    @unittest.skipUnless(review_writes_supported(), 'review writes need POSIX metadata support')
    def test_gui_review_keyboard_approval_cannot_drift_to_a_later_selection(self):
        ui, ed, panel = self.file_review()
        panel.add_button.invoke()
        self.open_item(ui, 'other.txt')
        self.preview_file(panel)
        self.agent.ask.return_value = json.dumps({'answer': 'two', 'edits': [
            {'path': 'note.txt', 'text': 'first'}, {'path': 'other.txt', 'text': 'second'}]})
        panel.send_button.invoke()
        self.drain_gui(ui)
        panel.diff_button.invoke()
        self.assertIn('+first', panel.body.get('1.0', 'end'))
        self.map_for_events(ui, panel.accept_button)
        # Tk can delay the class binding's command until after the selection changes.
        panel.accept_button.event_generate('<<Invoke>>')
        panel.files.current(1)
        panel.files.event_generate('<<ComboboxSelected>>')
        panel.diff_button.invoke()
        self.wait_gui(ui, lambda: bool(ui.saved_reviews))
        self.assertEqual((self.path / 'note.txt').read_bytes(), b'first')
        self.assertEqual((self.path / 'other.txt').read_bytes(), b'new file')
        self.assertEqual(len(panel.changes), 1)

    @requires_gui
    @unittest.skipUnless(review_writes_supported(), 'review writes need POSIX metadata support')
    def test_gui_review_accept_verified_changes_and_compare_without_reconstructing_history(self):
        ui, ed, panel = self.file_review()
        self.propose(ui, panel)
        path = self.path / 'note.txt'
        self.assertEqual(path.read_bytes(), b'one.* two.*\r\n')
        panel.accept_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertEqual(path.read_bytes(), 'reviewed α\r\n'.encode())
        self.assertEqual(ed.text.get('1.0', 'end-1c'), 'reviewed α\n')
        self.assertFalse(ed.dirty or panel.changes)
        receipt, = ui.saved_reviews
        self.assertEqual(receipt.turn, 1)
        self.assertIn('Verified', ui.transcript.get('1.0', 'end'))
        self.assertNotIn('reviewed α', ui.transcript.get('1.0', 'end'))
        ui.close_review()
        path.write_bytes(b'later work\n')
        ui.review_button.invoke()
        panel = ui.review
        panel.window.withdraw()
        with patch.object(ui.files, 'read', side_effect=AssertionError):
            panel.saved_button.invoke()
            self.assertIn('Saved', panel.heading.get())
            self.assertEqual(panel.body.get('1.0', 'end-1c'), receipt.diff)
        panel.compare_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertIn('working tree', panel.heading.get())
        self.assertIn('+later work', panel.body.get('1.0', 'end'))
        self.assertNotIn('later work', receipt.diff)
        path.unlink()
        panel.compare_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertNotIn('later work', panel.body.get('1.0', 'end'))
        self.assertNotIn('reviewed α', panel.body.get('1.0', 'end'))
        panel.saved_button.invoke()
        self.assertEqual(panel.body.get('1.0', 'end-1c'), receipt.diff)
        ui.reset()
        self.assertFalse(ui.saved_reviews or ui.review)
        self.assertIs(ui.editor, ed)

    @requires_gui
    @unittest.skipUnless(review_writes_supported(), 'review writes need POSIX metadata support')
    def test_gui_review_history_selects_exact_turn_and_retires_old_project_comparison(self):
        ui, ed, panel = self.file_review()
        self.propose(ui, panel)
        panel.accept_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        ui.input.insert('1.0', 'again')
        self.agent.ask.return_value = json.dumps({'answer': 'second', 'edits': [
            {'path': 'note.txt', 'text': 'final\n'}]})
        self.preview_file(panel)
        panel.send_button.invoke()
        self.drain_gui(ui)
        panel.diff_button.invoke()
        panel.accept_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertEqual([r.turn for r in ui.saved_reviews], [2, 1])
        self.assertIn('-reviewed α', panel.body.get('1.0', 'end'))
        self.map_for_events(ui, panel.history)
        panel.history.current(1)
        panel.history.event_generate('<<ComboboxSelected>>')
        self.assertIn('Turn 1', panel.heading.get())
        self.assertNotIn('final', panel.body.get('1.0', 'end'))
        other = self.path / 'second'
        other.mkdir()
        entered, release, done = threading.Event(), threading.Event(), threading.Event()
        read = ui.files.read

        def slow(*args):
            entered.set()
            release.wait(4)
            try:
                return read(*args)
            finally:
                done.set()

        with patch.object(ui.files, 'read', side_effect=slow):
            try:
                panel.compare_button.invoke()
                self.assertTrue(entered.wait(2))
                ui.choose(other)
                self.assertIsNone(panel.job.poll)
                ui.review_button.invoke()
                ui.review.window.withdraw()
            finally:
                release.set()
                self.assertTrue(done.wait(2))
        pump(ui.root)
        self.assertFalse(ui.saved_reviews)
        self.assertEqual(ui.review.compare_button['state'], 'disabled')
        self.assertNotIn('final', ui.review.body.get('1.0', 'end'))

    @requires_gui
    @unittest.skipUnless(review_writes_supported(), 'review writes need POSIX metadata support')
    def test_gui_review_dirty_and_external_edits_block_accept_and_project_switch_invalidates(self):
        ui, ed, panel = self.file_review()
        self.propose(ui, panel)
        ed.text.insert('end', 'my unsaved change')
        panel.accept_button.invoke()
        self.assertFalse(panel.job.busy)
        self.assertIn('editor', panel.status.get().lower())
        other = self.path / 'second'
        other.mkdir()
        with patch('tkinter.messagebox.askyesno', return_value=False):
            ui.choose(other)
        self.assertIs(ui.review, panel)
        self.assertTrue(ed.dirty)
        with patch('tkinter.messagebox.askyesno', return_value=True):
            ui.close_editor()
        path = self.path / 'note.txt'
        path.write_bytes(b'external edit')
        panel.accept_button.invoke()
        self.wait_gui(ui, lambda: not panel.job.busy)
        self.assertIn('changed', panel.status.get().lower())
        self.assertFalse(ui.saved_reviews)
        self.assertEqual(path.read_bytes(), b'external edit')
        ui.choose(other)
        self.assertFalse(panel.window.winfo_exists())
        self.assertFalse(ui.saved_reviews or ui.review)
        self.assertFalse(list(other.iterdir()))

    @requires_gui
    @unittest.skipUnless(review_writes_supported(), 'review writes need POSIX metadata support')
    def test_gui_review_apply_serializes_editor_and_retains_close_guards(self):
        ui, ed, panel = self.file_review()
        self.propose(ui, panel)
        self.map_for_events(ui, panel.files)
        entered, release = threading.Event(), threading.Event()
        other = self.path / 'other'
        other.mkdir()
        def slow(_):
            entered.set()
            release.wait(5)
        with patch('os.fsync', side_effect=slow) as sync:
            try:
                panel.accept_button.invoke()
                self.assertTrue(entered.wait(2))
                self.assertEqual(ed.text['state'], 'disabled')
                self.assertEqual(panel.cancel_button['state'], 'disabled')
                panel.accept_button.invoke()
                # A deferred selection event must not detach the accepted proposal.
                panel.files.event_generate('<<ComboboxSelected>>')
                ui.choose(other)
                ui.close_editor()
                ui.close_review()
                ui.reset()
                ui.close()
                pump(ui.root)
                self.assertFalse(ui.closing)
                self.assertIs(ui.editor, ed)
                self.assertIs(ui.review, panel)
                self.assertEqual(ui.project, self.path)
                self.assertFalse(ui.saved_reviews)
            finally:
                release.set()
                self.wait_gui(ui, lambda: not panel.job.busy)
            sync.assert_called_once()
        self.assertEqual(len(ui.saved_reviews), 1)
        self.assertEqual(ed.text['state'], 'normal')
        ui.choose(other)
        self.assertFalse(ui.saved_reviews or ui.review)

    @requires_gui
    def test_gui_browse_find_save_and_reload_without_a_session(self):
        src = self.path / 'src'
        src.mkdir()
        (src / 'empty.txt').touch()
        ui, ed = self.editor_gui()
        self.assertTrue(ui.root.bind('<F2>'))
        self.assertTrue(ed.items.bind('<Return>'))
        self.assertTrue(ed.text.bind('<Tab>'))
        self.assertTrue(ed.text.bind('<Control-f>'))
        self.assertTrue(ed.window.bind('<Control-s>'))
        self.assertEqual(ed.items.get(0, 'end'), ('src/', 'note.txt', 'other.txt'))
        self.open_item(ui, 'src/')
        self.open_item(ui, 'empty.txt')
        self.assertEqual(ed.document.path, Path('src/empty.txt'))
        self.assertEqual(ed.text.get('1.0', 'end-1c'), '')
        ed.up_button.invoke()
        self.wait_gui(ui, lambda: not ed.busy)
        self.open_item(ui, 'note.txt')
        self.assertEqual(ed.text.get('1.0', 'end-1c'), 'one.* two.*\n')
        ed.find_entry.insert(0, '.*')
        for expected in ('1.3', '1.9', '1.3'):
            ed.next_button.invoke()
            start, end = ed.text.tag_ranges('match')
            self.assertEqual(str(start), expected)
            self.assertEqual(ed.text.get(start, end), '.*')
        ed.find_entry.insert('end', 'missing')
        ed.next_button.invoke()
        self.assertNotIn('missing', ed.status.get())
        self.assertIn('No match', ed.status.get())
        self.assertFalse(ed.text.tag_ranges('match'))
        ed.text.insert('end', 'local only')
        pump(ui.root)
        self.assertTrue(ed.dirty)
        self.assertIn('*', ed.window.title())
        path = self.path / 'note.txt'
        self.assertEqual(path.read_bytes(), b'one.* two.*\r\n')
        ed.save_button.invoke()
        self.wait_gui(ui, lambda: not ed.busy)
        self.assertFalse(ed.dirty)
        self.assertEqual(path.read_bytes(), b'one.* two.*\r\nlocal only')
        path.write_bytes(b'edited elsewhere')
        ed.save_button.invoke()  # Even a clean buffer must not imply the disk is current.
        self.wait_gui(ui, lambda: not ed.busy)
        self.assertIn('changed', ed.status.get())
        ed.reload_button.invoke()
        self.wait_gui(ui, lambda: not ed.busy)
        self.assertEqual(ed.text.get('1.0', 'end-1c'), 'edited elsewhere')
        self.assertNotIn('local only', ui.transcript.get('1.0', 'end'))
        self.factory.assert_not_called()

    @requires_gui
    def test_gui_declined_discards_preserve_file_project_and_chat(self):
        ui, ed = self.editor_gui()
        self.open_item(ui, 'note.txt')
        ed.text.insert('end', 'do not lose')
        ui.reset()  # New conversation is independent of the project buffer.
        ui.input.insert('1.0', 'prompt draft')
        other = self.path / 'second'
        other.mkdir()
        with patch('tkinter.messagebox.askyesno', return_value=False) as discard:
            self.open_item(ui, 'other.txt')
            ed.reload_button.invoke()
            ui.choose(other)
            ui.close_editor()
            ui.close()
        self.assertEqual(discard.call_count, 5)
        self.assertFalse(ui.closing)
        self.assertIs(ui.editor, ed)
        self.assertEqual(ui.project, self.path)
        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'prompt draft')
        self.assertEqual(ed.document.path, Path('note.txt'))
        self.assertTrue(ed.text.get('1.0', 'end-1c').endswith('do not lose'))
        with patch('tkinter.messagebox.askyesno', return_value=True):
            self.open_item(ui, 'other.txt')
            self.assertFalse(ed.dirty)
            self.assertEqual(ed.text.get('1.0', 'end-1c'), 'new file')
            ed.text.insert('end', 'unsaved')
            ui.choose(other)
        self.assertIsNone(ui.editor)
        self.assertFalse(ed.window.winfo_exists())
        self.assertEqual(ui.project, other)
        self.assertEqual((self.path / 'other.txt').read_bytes(), b'new file')
        self.assertEqual((self.path / 'note.txt').read_bytes(), b'one.* two.*\r\n')

    @requires_gui
    def test_gui_external_change_and_failed_open_leave_edits_recoverable(self):
        (self.path / 'binary').write_bytes(b'\x00')
        ui, ed = self.editor_gui()
        self.open_item(ui, 'note.txt')
        ed.text.insert('end', 'mine')
        path = self.path / 'note.txt'
        path.write_bytes(b'outside')
        ed.save_button.invoke()
        self.wait_gui(ui, lambda: not ed.busy)
        self.assertIn('changed', ed.status.get())
        self.assertIn('Reload', ed.status.get())
        self.assertEqual(path.read_bytes(), b'outside')
        with patch('tkinter.messagebox.askyesno', return_value=True):
            self.open_item(ui, 'binary')
            self.assertIn('binary', ed.status.get().lower())
            self.assertTrue(ed.dirty)
            self.assertTrue(ed.text.get('1.0', 'end-1c').endswith('mine'))
            ed.reload_button.invoke()
            self.wait_gui(ui, lambda: not ed.busy)
        self.assertEqual(ed.text.get('1.0', 'end-1c'), 'outside')
        self.assertFalse(ed.dirty)
        self.assertNotIn('mine', ui.transcript.get('1.0', 'end'))

    @requires_gui
    def test_gui_slow_read_is_retired_on_project_switch(self):
        ui, ed = self.editor_gui()
        other = self.path / 'second'
        other.mkdir()
        (other / 'second.txt').write_bytes(b'new project')
        entered, release, done = threading.Event(), threading.Event(), threading.Event()
        read = ed.project.read

        def delayed(name):
            entered.set()
            release.wait(4)
            try:
                return read(name)
            finally:
                done.set()

        with patch.object(ed.project, 'read', side_effect=delayed):
            try:
                ed.open_button.invoke()
                self.assertTrue(entered.wait(2))
                self.assertTrue(ed.busy)
                ui.choose(other)
                self.assertIsNone(ed.poll)
                ui.show_files(separate=True)
                ui.editor.window.withdraw()
                self.wait_gui(ui, lambda: not ui.editor.busy)
                self.open_item(ui, 'second.txt')
            finally:
                release.set()
                self.assertTrue(done.wait(2))
        pump(ui.root)
        self.assertFalse(ed.window.winfo_exists())
        self.assertEqual(ui.editor.text.get('1.0', 'end-1c'), 'new project')
        self.factory.assert_not_called()

    @requires_gui
    def test_gui_slow_save_allows_progress_stop_queue_and_no_file_prompt(self):
        ui, finish = self.queued_gui()
        ui, ed = self.editor_gui(ui)
        self.open_item(ui, 'note.txt')
        ed.text.insert('end', 'local only')
        entered, release = threading.Event(), threading.Event()

        def slow_sync(_):
            entered.set()
            release.wait(4)

        ui.input.insert('1.0', 'draft')
        with patch('os.fsync', side_effect=slow_sync):
            try:
                ed.save_button.invoke()
                self.assertTrue(entered.wait(2))
                self.assertTrue(ed.busy)
                self.assertEqual(ed.text['state'], 'disabled')
                ui.close_editor()
                self.assertIs(ui.editor, ed)
                ui.started_at -= 65
                self.wait_gui(ui, lambda: '01:' in ui.elapsed.get())
                ui.stop_button.invoke()
                finish.set()
                self.drain_gui(ui)
                self.assertTrue(ui.workspace.paused)
                ui.resume_button.invoke()
                self.drain_gui(ui)
                self.assertTrue(ed.busy)
                self.assertEqual(self.agent.ask.call_args_list, [call('wait'), call('later')])
                self.assertNotIn('local only', ui.transcript.get('1.0', 'end'))
                self.assertEqual(ui.input.get('1.0', 'end-1c'), 'draft')
            finally:
                release.set()
                finish.set()
                self.wait_gui(ui, lambda: not ed.busy and not ui.workspace.busy)
        self.assertFalse(ed.dirty)
        self.assertTrue((self.path / 'note.txt').read_bytes().endswith(b'local only'))

    @requires_gui
    def test_gui_progress_waits_for_session_and_discards_a_stopped_turn(self):
        from devtonic_suite.app import App
        entered, release = threading.Event(), threading.Event()

        def open_delayed(**route):
            entered.set()
            release.wait(5)
            return self.agent

        ui = App(self.window(), open_delayed)
        ui.choose(self.path)
        ui.model.set('m')
        ui.provider.set('p')
        ui.input.insert('1.0', 'first\nline')
        ui.submit.invoke()
        try:
            self.assertTrue(entered.wait(2))
            self.assertIn('Opening session', ui.status.get())
            self.assertIn('first line', ui.current.get())
            self.assertTrue(ui.root.bind('<Escape>'))
            ui.stop_button.invoke()
            self.assertIn('Stopping', ui.status.get())
            self.assertTrue(ui.workspace.busy)
            self.assertEqual(ui.stop_button.cget('state'), 'disabled')
        finally:
            release.set()
            self.drain_gui(ui)
        self.agent.ask.assert_not_called()
        self.assertIn('Stopped', ui.status.get())
        self.assertTrue(ui.retry_button.winfo_manager())

    @requires_gui
    def test_gui_live_clock_queue_selection_and_per_prompt_reset(self):
        with patch('devtonic_suite.app.monotonic', return_value=100) as clock:
            ui, release = self.queued_gui()
            try:
                ui.input.insert('1.0', 'third')
                ui.submit.invoke()
                ui.queued.selection_clear(0, 'end')
                ui.queued.selection_set(1)
                self.assertIn('Waiting for reply', ui.status.get())
                self.assertIn('wait', ui.current.get())
                self.assertNotIn('later', ui.current.get())
                self.assertEqual(ui.queue_label.cget('text'), '2 queued')
                self.assertIn('00:00', ui.elapsed.get())
                clock.return_value = 165
                self.wait_gui(ui, lambda: '01:05' in ui.elapsed.get())
                self.assertEqual(ui.queued.curselection(), (1,))
                self.assertNotIn('%', ui.elapsed.get())
                self.assertNotIn('01:05', ui.transcript.get('1.0', 'end'))
            finally:
                release.set()
                self.drain_gui(ui)
        self.assertIn('00:00', ui.elapsed.get())
        self.assertEqual(ui.current.get(), '')
        self.assertEqual(ui.status.get(), 'Reply received')
        self.assertEqual(ui.transcript.get('1.0', 'end').count('done: third'), 1)
        ui.reset()
        self.assertEqual(ui.elapsed.get(), '')

    @requires_gui
    def test_gui_explicit_retry_preserves_draft_and_paused_queue(self):
        ui, release = self.queued_gui()
        ui.stop_button.invoke()
        release.set()
        self.drain_gui(ui)
        ui.input.insert('1.0', 'unsent')
        self.assertIn('Stopped', ui.status.get())
        self.assertNotIn('late reply', ui.transcript.get('1.0', 'end'))
        self.agent.ask.side_effect = [PermissionError('private account'), 'retried', 'next reply']
        ui.retry_button.invoke()
        ui.retry_button.invoke()  # A second click must not start overlapping work.
        self.drain_gui(ui)
        self.assertIn('failed', ui.status.get())
        self.assertIn('wait', ui.current.get())
        self.assertNotIn('private account', ui.transcript.get('1.0', 'end'))
        self.assertIn('Agent setup', ui.transcript.get('1.0', 'end'))
        self.assertEqual(ui.workspace.pending, ('later',))
        self.assertTrue(ui.workspace.paused)
        ui.retry_button.invoke()
        self.drain_gui(ui)
        self.assertFalse(ui.retry_button.winfo_manager())
        self.assertIn('retried', ui.transcript.get('1.0', 'end'))
        self.assertTrue(ui.workspace.paused)
        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'unsent')
        ui.resume_button.invoke()
        self.drain_gui(ui)
        self.assertEqual(self.agent.ask.call_args_list, [call('wait')] * 3 + [call('later')])
        self.factory.assert_called_once()

    @requires_gui
    def test_gui_retry_cannot_cross_route_or_conversation(self):
        from devtonic_suite.app import App
        ui = App(self.window(), self.factory)
        ui.choose(self.path)
        ui.model.set('m')
        ui.provider.set('p')
        self.agent.ask.side_effect = RuntimeError('private details')
        other = self.path / 'other'
        other.mkdir()
        for change in (lambda: ui.provider.set('p2'), lambda: ui.model.set('m2'),
                       ui.reset, lambda: ui.choose(other)):
            ui.input.insert('1.0', 'again')
            ui.submit.invoke()
            self.drain_gui(ui)
            self.assertTrue(ui.retry_button.winfo_manager())
            change()
            self.assertFalse(ui.retry_button.winfo_manager())
            self.assertEqual(ui.current.get(), '')
            ui.retry_button.invoke()
            self.assertFalse(ui.workspace.busy)
        self.assertEqual(self.agent.ask.call_count, 4)
        self.assertNotIn('again', ui.transcript.get('1.0', 'end'))

    def test_retry_rechecks_route_and_preserves_priority_over_paused_queue(self):
        ws = self.workspace
        project = self.path / 'project'
        project.mkdir()
        self.agent.ask.side_effect = ValueError('private')
        ws.send(project, 'm', 'p', 'wait')
        ws.enqueue('later')
        self.assertEqual(self.result()[0], 'error')
        for route in ((self.path, 'm', 'p'), (project, 'other', 'p'), (project, 'm', 'other')):
            with self.assertRaises(ValueError):
                ws.retry(*route)
        project.rmdir()
        with self.assertRaises(ValueError):
            ws.retry(project, 'm', 'p')
        project.mkdir()
        entered, release = self.block_turn()
        self.assertEqual(ws.retry(project, 'm', 'p'), 'wait')
        self.assertTrue(entered.wait(3))
        ws.enqueue('urgent', interrupt=True)
        self.assertIsNone(ws.start_next())
        release.set()
        self.assertEqual(self.result()[0], 'stopped')
        self.assertEqual(ws.start_next(), 'urgent')
        self.assertEqual(self.result()[0], 'answer')
        self.assertTrue(ws.paused)
        self.assertIsNone(ws.start_next())
        self.assertEqual(ws.pending, ('later',))

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'), 'requires a display')
    def test_gui_failed_interrupt_clears_accepted_draft_and_holds_queue(self):
        ui, release = self.queued_gui()
        self.agent.cancel.side_effect = ValueError('private cancel data')
        ui.input.insert('1.0', 'urgent')
        ui.interrupt_button.invoke()
        self.assertEqual(ui.status.get(), 'Could not cancel. Waiting for the turn to finish…')
        self.assertEqual(ui.input.get('1.0', 'end-1c'), '')
        self.assertEqual(ui.workspace.pending, ('urgent', 'later'))
        release.set()
        self.drain_gui(ui)
        self.agent.ask.assert_called_once_with('wait')
        log = ui.transcript.get('1.0', 'end')
        self.assertNotIn('private cancel data', log)
        self.assertNotIn('late reply', log)
        ui.resume_button.invoke()
        self.drain_gui(ui)
        self.assertEqual(self.agent.ask.call_args_list, [call('wait'), call('urgent'), call('later')])

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'), 'requires a display')
    def test_gui_failed_stop_waits_without_callback_error(self):
        ui, release = self.queued_gui()
        self.agent.cancel.side_effect = RuntimeError('private cancel data')
        ui.stop_button.invoke()
        self.gui_error.assert_not_called()
        self.assertEqual(ui.status.get(), 'Could not cancel. Waiting for the turn to finish…')
        self.assertTrue(ui.workspace.busy)
        release.set()
        self.drain_gui(ui)
        self.agent.ask.assert_called_once_with('wait')
        self.assertTrue(ui.workspace.paused)
        ui.remove()
        self.assertFalse(ui.workspace.pending)

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'), 'requires a display')
    def test_gui_close_waits_even_if_cancel_raises(self):
        ui, release = self.queued_gui()
        self.agent.cancel.side_effect = RuntimeError('private cancel data')
        with patch('devtonic_suite.app.messagebox.askyesno', return_value=True), patch.object(ui.root, 'destroy') as destroy:
            ui.close()
            destroy.assert_not_called()
            self.agent.close.assert_not_called()
            self.assertEqual(ui.status.get(), 'Could not cancel. Waiting for the turn to finish…')
            release.set()
            self.drain_gui(ui)
            destroy.assert_called_once()
        self.agent.close.assert_called_once()
        self.agent.ask.assert_called_once_with('wait')
        self.assertFalse(ui.workspace.pending)

    def exercise_close_dialog(self, discard):
        ui, release = self.queued_gui()

        def confirm(*args, **kwargs):
            release.set()
            # Simulate a modal dialog while Tk dispatches the scheduled check.
            # An unbounded tkwait can hang indefinitely on a hidden Aqua window.
            done = threading.Event()
            ui.root.after(150, done.set)
            deadline = time.monotonic() + 4
            while not done.is_set() and time.monotonic() < deadline:
                pump(ui.root)
                time.sleep(.01)
            self.assertTrue(done.is_set(), 'Tk did not dispatch the dialog timer')
            self.agent.ask.assert_called_once_with('wait')
            self.assertEqual(ui.workspace.pending, ('later',))
            return discard

        with patch('devtonic_suite.app.messagebox.askyesno', side_effect=confirm), patch.object(ui.root, 'destroy') as destroy:
            ui.close()
            self.drain_gui(ui)
            if discard:
                destroy.assert_called_once()
                self.agent.ask.assert_called_once_with('wait')
            else:
                destroy.assert_not_called()
                self.assertEqual(self.agent.ask.call_args_list, [call('wait'), call('later')])
                self.assertIn('done: later', ui.transcript.get('1.0', 'end'))
            self.assertFalse(ui.workspace.pending)

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'), 'requires a display')
    def test_gui_confirmed_close_never_dispatches_during_dialog(self):
        self.exercise_close_dialog(discard=True)

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'), 'requires a display')
    def test_gui_declined_close_resumes_after_dialog(self):
        self.exercise_close_dialog(discard=False)

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'), 'requires a display')
    def test_gui_interrupt_queue_stop_and_resume(self):
        from devtonic_suite.app import App
        root = self.window()
        ui = App(root, self.factory)
        ui.choose(self.path)
        ui.model.set('m')
        ui.provider.set('p')
        release, started = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def work(text):
            if text == 'wait':
                started.set()
                release.wait(4)
                return 'discard this reply'
            return 'done: ' + text
        self.agent.ask.side_effect = work
        self.agent.cancel.side_effect = release.set
        def submit(text, button):
            ui.input.insert('1.0', text)
            button.invoke()
        def drain():
            for _ in range(400):
                pump(root)
                if not ui.workspace.busy:
                    return
                time.sleep(.01)
            self.fail('queue did not settle')
        submit('wait', ui.submit)
        self.assertTrue(started.wait(3))
        self.assertEqual(ui.submit.cget('text'), 'Queue')
        self.assertEqual(ui.input.cget('state'), 'normal')
        submit('later', ui.submit)
        self.assertNotIn('later', ui.transcript.get('1.0', 'end'))
        submit('first', ui.interrupt_button)
        ui.input.insert('1.0', 'unsent')
        drain()
        log = ui.transcript.get('1.0', 'end')
        self.assertNotIn('discard this reply', log)
        self.assertLess(log.index('done: first'), log.index('done: later'))
        self.assertEqual(ui.input.get('1.0', 'end-1c'), 'unsent')
        ui.input.delete('1.0', 'end')
        started.clear()
        release.clear()
        submit('wait', ui.submit)
        self.assertTrue(started.wait(3))
        submit('resume me', ui.submit)
        ui.stop_button.invoke()
        drain()
        self.assertTrue(ui.workspace.paused)
        self.assertEqual(ui.controls[0].cget('state'), 'disabled')
        ui.resume_button.invoke()
        drain()
        self.assertIn('done: resume me', ui.transcript.get('1.0', 'end'))
        self.assertEqual(ui.controls[0].cget('state'), 'normal')
