import gc
import os
import tempfile
import threading
import time
import unittest
import weakref
from pathlib import Path
from unittest.mock import Mock, call, patch

from devtonic_suite.workspace import Workspace


requires_gui = unittest.skipUnless(os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'),
                                   'requires a display')


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'):
            if os.environ.get('CI'):
                import faulthandler
                faulthandler.dump_traceback_later(60)
                cls.addClassCleanup(faulthandler.cancel_dump_traceback_later)
            import tkinter as tk
            # Cocoa owns one application per process. Keep one interpreter for
            # the test run; each case still owns an independent native window.
            cls.interpreter = tk.Tk()
            cls.interpreter.withdraw()
            cls.addClassCleanup(cls.interpreter.destroy)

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
            root.update()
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

    def wait_gui(self, ui, condition):
        for _ in range(400):
            ui.root.update()
            self.gui_error.assert_not_called()
            if condition():
                return
            time.sleep(.01)
        self.fail('GUI did not reach the expected state')

    def drain_gui(self, ui):
        self.wait_gui(ui, lambda: not ui.workspace.busy)

    def editor_gui(self, ui=None):
        from devtonic_suite.app import App
        if ui is None:
            ui = App(self.window(), self.factory)
            ui.choose(self.path)
        (self.path / 'note.txt').write_bytes(b'one.* two.*\r\n')
        (self.path / 'other.txt').write_bytes(b'new file')
        (self.path / '.env').write_bytes(b'fixture')
        ui.files_button.invoke()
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
        ui.root.update()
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
                ui.files_button.invoke()
                ui.editor.window.withdraw()
                self.wait_gui(ui, lambda: not ui.editor.busy)
                self.open_item(ui, 'second.txt')
            finally:
                release.set()
                self.assertTrue(done.wait(2))
        ui.root.update()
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
                ui.root.update()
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
                root.update()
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
