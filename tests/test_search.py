"""Project search on disposable files and the standalone native editor."""
import gc
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from devtonic_suite.project import MAX_BYTES, Project, ProjectError
from devtonic_suite.search import search

if __package__:
    from .tk_events import interpreter, pump
else:
    from tk_events import interpreter, pump


class ProjectCase(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.root = home / 'work'
        self.root.mkdir()
        self.project = Project(self.root)

    def write(self, path, data):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return target


class SearchTests(ProjectCase):
    def test_literals_are_case_sensitive_one_result_per_editor_line(self):
        self.write('src/a.txt', ('Not AX\r\na.*\r\nα\u2028A.* A.*\r\n' + 'x' * 5000 + 'A.*').encode())
        result = search(self.project, 'A.*')
        self.assertEqual([(h.path, h.line) for h in result.hits], [(Path('src/a.txt'), 3), (Path('src/a.txt'), 4)])
        self.assertFalse(result.limit)
        self.assertTrue(all(h.preview.isprintable() for h in result.hits))
        self.assertLess(len(result.hits[-1].preview), 200)
        self.assertIn('A.*', result.hits[-1].preview)
        self.assertFalse(search(self.project, 'not ax').hits)

    def test_quick_open_uses_relative_paths_and_reads_only_matching_candidates(self):
        self.write('src/Demo.py', b'hello')
        self.write('demo.py', b'src/Demo')
        with patch.object(self.project, 'read', wraps=self.project.read) as read:
            hit, = search(self.project, 'SRC/dem', names=True).hits
            self.assertEqual(hit.path, Path('src/Demo.py'))
            self.assertIsNone(hit.line)
            read.assert_called_once_with(hit.path)
        self.assertFalse(search(self.project, 'work/src', names=True).hits)

    def test_both_modes_exclude_private_unsafe_generated_and_unreadable_files(self):
        for folder in ('Build', 'dist', 'target', 'coverage', 'out', 'vendor', '.hidden', 'node_modules'):
            self.write(folder + '/sample.txt', b'sample')
        self.write('sample.env', b'sample')
        self.write('sample-binary', b'sample\0')
        self.write('sample-big', b'sample' + b'x' * MAX_BYTES)
        self.write('sample-bad.txt', b'sample\npass' + b'word: fixture')
        self.write('sample-basic.txt', b'sample Basic ' + b'A' * 16)
        self.write('sample-jwt.txt', b'sample eyJ' + b'x' * 16 + b'.example.signature')
        self.write('sample-gitlab.txt', b'sample glpat-' + b'x' * 24)
        self.write('sample-escaped.txt', b'sample pass\\u0077ord: fixture')
        self.write('sample-good.txt', b'sample')
        with patch.object(self.project, 'listing', wraps=self.project.listing) as listing:
            for names in (True, False):
                result = search(self.project, 'sample', names=names)
                self.assertEqual([h.path for h in result.hits], [Path('sample-good.txt')])
                self.assertNotIn('fixture', repr(result))
                self.assertTrue(result.skipped)
            self.assertEqual(listing.call_count, 2)

    def test_links_are_not_searched(self):
        other = self.root.parent / 'elsewhere'
        other.mkdir()
        (other / 'sample').write_bytes(b'sample')
        try:
            (self.root / 'sample').symlink_to(other / 'sample')
            (self.root / 'sample-dir').symlink_to(other, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f'Symlinks unavailable: {exc.errno}')
        for names in (True, False):
            self.assertFalse(search(self.project, 'sample', names=names).hits)

    def test_empty_invalid_and_cancelled_queries_do_not_scan(self):
        with patch.object(self.project, 'listing') as listing:
            for query in ('', '  ', 'two\nlines', 'x' * 1000, 'pass' + 'word: fixture'):
                with self.assertRaises(ProjectError):
                    search(self.project, query)
            cancel = threading.Event()
            cancel.set()
            self.assertFalse(search(self.project, 'word', cancel=cancel).hits)
            listing.assert_not_called()

    def test_caps_bound_misses_and_failed_reads_as_well_as_hits(self):
        for name in ('a', 'b', 'c'):
            self.write(name, b'hit\nhit\nhit')
        with patch('devtonic_suite.search.MAX_RESULTS', 2):
            result = search(self.project, 'hit')
            self.assertEqual(len(result.hits), 2)
            self.assertTrue(result.limit)
        with patch('devtonic_suite.search.MAX_FILES', 1), \
                patch.object(self.project, 'read', side_effect=ProjectError) as read:
            result = search(self.project, 'absent')
            self.assertTrue(result.limit)
            self.assertEqual(read.call_count, 1)
            self.assertTrue(search(self.project, 'absent', names=True).limit)
        with patch('devtonic_suite.search.MAX_TEXT_BYTES', 10):
            self.assertTrue(search(self.project, 'absent').limit)
        with patch('devtonic_suite.project.MAX_ENTRIES', 1):
            self.assertTrue(search(self.project, 'absent').limit)

    def test_depth_and_folder_caps_include_empty_folders(self):
        self.write('one/two/deep', b'hit')
        (self.root / 'empty').mkdir()
        for key, value in (('MAX_DEPTH', 1), ('MAX_FOLDERS', 2)):
            with self.subTest(key=key), patch('devtonic_suite.search.' + key, value), \
                    patch.object(self.project, 'listing', wraps=self.project.listing) as listing:
                result = search(self.project, 'hit')
                self.assertFalse(result.hits)
                self.assertTrue(result.limit)
                if key == 'MAX_FOLDERS':
                    self.assertLessEqual(listing.call_count, value)


@unittest.skipUnless(os.environ.get('DISPLAY') or os.environ.get('SUITE_TEST_GUI'), 'requires a display')
class SearchGuiTests(ProjectCase):
    @classmethod
    def setUpClass(cls):
        cls.root_window = interpreter()

    def setUp(self):
        self.addCleanup(gc.collect)
        super().setUp()
        self.error = self.enterContext(patch.object(self.root_window, 'report_callback_exception'))
        self.addCleanup(self.error.assert_not_called)
        self.file = self.write('src/note.txt', b'one\r\nsecond .* here\r\nlast .*')
        self.write('other.txt', b'other')

    def editor(self, project=None):
        from devtonic_suite.editor import Editor
        ed = Editor(self.root_window, project or self.project)
        ed.window.withdraw()
        self.addCleanup(ed.window.destroy)
        return ed

    def wait(self, condition):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            pump(self.root_window)
            self.error.assert_not_called()
            if condition():
                return
            time.sleep(.01)
        self.fail('editor did not reach the expected state')

    def run_search(self, ed, query, *, names=False):
        self.assertEqual(ed.focus_search(names=names), 'break')
        pane = ed.search
        pane.entry.delete(0, 'end')
        pane.entry.insert(0, query)
        pane.go_button.invoke()
        self.wait(lambda: not pane.job.busy and not ed.busy)
        return pane

    def test_buttons_shortcuts_no_indexing_and_return_to_files(self):
        with patch.object(self.project, 'read') as read, \
                patch.object(self.project, 'listing', wraps=self.project.listing) as listing:
            ed = self.editor()
            ed.search_button.invoke()  # Before the initial folder poll finishes.
            self.wait(lambda: not ed.busy)
            self.assertTrue(ed.search.frame.winfo_manager())
            self.assertFalse(ed.browser.winfo_manager())
            ed.quick_button.invoke()
            self.assertTrue(ed.search.names)
            self.assertTrue(ed.window.bind('<Control-Shift-F>'))
            self.assertTrue(ed.text.bind('<Control-p>'))
            ed.search.entry.insert(0, 'src')
            pump(self.root_window)
            ed.files_button.invoke()
            self.assertTrue(ed.browser.winfo_manager())
            self.assertFalse(ed.search.frame.winfo_manager())
            self.assertEqual(ed.items.get(0, 'end'), ('src/', 'other.txt'))
            listing.assert_called_once()
            read.assert_not_called()

    def test_enter_and_double_click_open_and_jump_without_overwriting_find(self):
        ed = self.editor()
        ed.window.overrideredirect(True)
        ed.window.geometry('+12000+12000')
        ed.window.deiconify()
        ed.find_entry.insert(0, 'other')
        pane = self.run_search(ed, '.*')
        self.assertEqual(pane.rows.size(), 2)
        self.wait(pane.rows.winfo_viewable)
        pane.rows.focus_force()
        self.wait(lambda: ed.window.focus_get() is pane.rows)
        pane.rows.event_generate('<Return>')
        self.wait(lambda: not ed.busy and ed.document is not None)
        self.assertEqual(ed.document.path, Path('src/note.txt'))
        self.assertEqual(ed.text.index('insert').split('.')[0], '2')
        self.assertEqual(ed.text.get(*ed.text.tag_ranges('match')), '.*')
        self.assertEqual(ed.find_entry.get(), 'other')
        self.assertFalse(ed.dirty)
        x, y, _, _ = pane.rows.bbox(1)
        for when in (1000, 1100):
            pane.rows.event_generate('<ButtonPress-1>', x=x + 1, y=y + 1, time=when)
            pane.rows.event_generate('<ButtonRelease-1>', x=x + 1, y=y + 1, time=when + 10)
        self.wait(lambda: not ed.busy and ed.text.index('insert').startswith('3.'))

    def test_open_honors_review_and_discard_and_rechecks_private_content(self):
        ed = self.editor()
        pane = self.run_search(ed, 'other', names=True)
        pane.open_button.invoke()
        self.wait(lambda: not ed.busy)
        self.assertEqual(ed.document.path, Path('other.txt'))
        pane = self.run_search(ed, 'src/note', names=True)
        self.assertTrue(ed.lock_for_review())
        pane.open_button.invoke()
        self.assertEqual(ed.busy, 'review')
        ed.finish_review(ed.document, None)
        ed.text.insert('end', ' unsaved')
        with patch('tkinter.messagebox.askyesno', return_value=False) as discard:
            pane.open_button.invoke()
            discard.assert_called_once()
        self.file.write_bytes(b'pass' + b'word: fixture')
        with patch('tkinter.messagebox.askyesno', return_value=True):
            pane.open_button.invoke()
            self.wait(lambda: not ed.busy)
        self.assertTrue(ed.dirty)
        self.assertEqual(ed.text.get('1.0', 'end-1c'), 'other unsaved')
        self.assertIn('private', ed.status.get())
        self.assertNotIn('fixture', ed.status.get())

    def test_changed_match_rejected_and_limits_and_errors_are_visible(self):
        ed = self.editor()
        with patch('devtonic_suite.search.MAX_RESULTS', 1):
            pane = self.run_search(ed, '.*')
        self.assertIn('limit', pane.status.get().lower())
        self.file.write_bytes(b'changed')
        pane.open_button.invoke()
        self.wait(lambda: not ed.busy)
        self.assertIsNone(ed.document)
        self.assertIn('changed', ed.status.get().lower())
        self.run_search(ed, '.*')
        self.assertIn('No results', pane.status.get())
        self.assertEqual(pane.rows.size(), 0)
        with patch.object(self.project, 'listing', side_effect=OSError('private details')):
            self.run_search(ed, 'text')
        self.assertNotIn('private details', pane.status.get())
        self.assertNotIn('No results', pane.status.get())

    def test_changing_query_while_opening_a_hit_keeps_the_current_buffer(self):
        ed = self.editor()
        pane = self.run_search(ed, 'other', names=True)
        pane.open_button.invoke()
        self.wait(lambda: not ed.busy)
        pane = self.run_search(ed, '.*')
        entered, release = threading.Event(), threading.Event()
        read = self.project.read

        def delayed(path):
            entered.set()
            release.wait(4)
            return read(path)

        with patch.object(self.project, 'read', side_effect=delayed):
            try:
                pane.open_button.invoke()
                self.assertTrue(entered.wait(2))
                pane.entry.insert('end', 'new')
                self.assertFalse(pane.rows.size())
            finally:
                release.set()
                self.wait(lambda: not ed.busy)
        self.assertEqual(ed.text.get('1.0', 'end-1c'), 'other')

    def test_new_query_and_project_close_retire_slow_reads_off_tk(self):
        ed = self.editor()
        self.wait(lambda: not ed.busy)
        for close in (False, True):
            entered, release = threading.Event(), threading.Event()
            workers = []
            read = self.project.read

            def delayed(path):
                workers.append(threading.current_thread())
                entered.set()
                release.wait(4)
                return read(path)

            ed.focus_search()
            pane = ed.search
            pane.entry.delete(0, 'end')
            pane.entry.insert(0, 'other')
            with patch.object(self.project, 'read', side_effect=delayed):
                pane.go_button.invoke()
                self.assertTrue(entered.wait(2))
            try:
                self.assertIsNot(workers[0], threading.current_thread())
                self.assertFalse(ed.busy)
                cancel = pane.cancel
                if close:
                    self.assertTrue(ed.close())
                    self.assertIsNone(pane.job.poll)
                    other = self.root.parent / 'second'
                    other.mkdir()
                    ed = self.editor(Project(other))
                else:
                    pane.entry.delete(0, 'end')
                    self.assertIsNone(pane.job.poll)
                self.assertTrue(cancel.is_set())
                current = self.run_search(ed, 'note', names=True)
            finally:
                release.set()
                workers[0].join(2)
                self.assertFalse(workers[0].is_alive())
            pump(self.root_window)
            self.assertEqual(current.rows.get(0, 'end'), () if close else ('src/note.txt',))
