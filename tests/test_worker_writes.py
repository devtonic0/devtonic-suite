"""Publication races in disposable projects. No worker, provider or selector is started."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from devtonic_suite import home, preferences, project, worker_runner, workspace_store
from devtonic_suite.worker_store import WorkerStore
from devtonic_suite.workspace import _WorkerStop


class WorkerWriteTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.user), 'USERPROFILE': str(self.user)}, clear=True))
        self.root = self.user / 'Fixture'
        self.root.mkdir()
        self.files = project.Project(self.root)

    def write(self, existing, stopped, *, reviewed=False):
        self.folder = Path(self.enterContext(TemporaryDirectory(dir=self.root)))
        self.target = self.folder / 'report.md'
        path = self.target.relative_to(self.root)
        if existing:
            self.target.write_bytes(b'original')
            return self.files.save(self.files.read(path), 'worker', reviewed=reviewed, stopped=stopped)
        return self.files.create(path, 'worker', parent=self.folder.stat(), reviewed=reviewed, stopped=stopped)

    @unittest.skipUnless(project.review_writes_supported(), 'Linux reviewed writes and catalog lock')
    def test_save_preserves_external_edit_during_final_journal_wait(self):
        import fcntl
        self.enterContext(patch.object(home, '_bound', None))
        profile = home.initialize()
        store = WorkerStore(self.files)
        route = ['custom', 'demo']
        run = store.reserve(*route, ['Fixture'])
        config = preferences.Preferences()
        with store.claim(run), (profile / 'workers/recent.lock').open('rb') as other:
            def check():
                if list(self.folder.glob('.suite-*')):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                worker_runner._current(store, run, route, config)

            def edit(_):
                self.target.write_bytes(b'external')
                fcntl.flock(other, fcntl.LOCK_UN)

            with patch.object(workspace_store, 'sleep', side_effect=edit) as wait:
                with self.assertRaisesRegex(project.ProjectError, 'changed'):
                    self.write(True, _WorkerStop(check), reviewed=True)
            wait.assert_called_once()
        self.assertEqual(self.target.read_bytes(), b'external')
        self.assertEqual(list(self.folder.iterdir()), [self.target])

    def refuse_during_poll(self, existing, change, *, reviewed=False, expected=None):
        seen = []

        def check():
            if staged := list(self.folder.glob('.suite-*')):
                tmp, = staged
                self.assertFalse(seen, 'another journal poll after staging')
                change(tmp)
                seen.append(tmp)

        with self.assertRaises(project.ProjectError):
            self.write(existing, _WorkerStop(check), reviewed=reviewed)
        self.assertTrue(seen)
        self.assertEqual(self.target.read_bytes() if self.target.exists() else None, b'original' if existing else expected)
        return seen[0]

    def test_create_preserves_a_competing_file_after_the_poll(self):
        with patch('os.link', wraps=os.link) as publish:
            tmp = self.refuse_during_poll(False, lambda _: self.target.write_bytes(b'external'), expected=b'external')
        publish.assert_not_called()
        self.assertFalse(tmp.exists())

    def test_same_size_staged_edit_is_not_published(self):
        def rewrite(tmp):
            before = tmp.stat()
            tmp.write_bytes(b'edited')
            os.utime(tmp, ns=(before.st_atime_ns, before.st_mtime_ns))

        # Model a filesystem where the rewrite falls within one ctime tick.
        version = project._version
        with patch.object(project, '_version', lambda info: (*version(info)[:-2], 0, info.st_mode)):
            for existing in (False, True):
                for reviewed in (False, True) if project.review_writes_supported() else (False,):
                    with self.subTest(existing=existing, reviewed=reviewed):
                        tmp = self.refuse_during_poll(existing, rewrite, reviewed=reviewed)
                        self.assertFalse(tmp.exists())

    @unittest.skipUnless(os.name == 'posix', 'rename while open')
    def test_same_bytes_on_a_substituted_inode_are_not_published_or_cleaned_up(self):
        def replace(tmp):
            other = self.folder / 'other'
            other.write_bytes(b'worker')
            other.replace(tmp)

        for existing in (False, True):
            with self.subTest(existing=existing):
                tmp = self.refuse_during_poll(existing, replace)
                self.assertEqual(tmp.read_bytes(), b'worker')

    @unittest.skipUnless(os.name == 'posix', 'pinned directory descriptors')
    def test_create_never_links_into_a_detached_parent(self):
        moved = self.user / 'detached'

        def detach(_):
            self.folder.rename(moved)
            self.folder.mkdir()

        self.refuse_during_poll(False, detach)
        self.assertEqual(list(moved.iterdir()), [])

    @unittest.skipUnless(os.name == 'posix', 'pinned directory descriptors')
    def test_save_never_replaces_inside_a_detached_root(self):
        moved = self.user / 'detached'

        def detach(_):
            self.root.rename(moved)
            self.folder.mkdir(parents=True)
            self.target.write_bytes(b'original')

        self.refuse_during_poll(True, detach)
        self.assertEqual((moved / self.target.relative_to(self.root)).read_bytes(), b'original')

    def test_worker_stop_recorded_during_sync_prevents_both_writes(self):
        def check():
            if synced.is_set():
                raise project.ProjectError('Worker stopped.')

        for existing in (False, True):
            synced = Event()
            with self.subTest(existing=existing), patch('os.fsync', side_effect=lambda _: synced.set()):
                with self.assertRaisesRegex(project.ProjectError, 'Worker stopped'):
                    self.write(existing, _WorkerStop(check))
                self.assertEqual(self.target.read_bytes() if self.target.exists() else None,
                                 b'original' if existing else None)
                self.assertFalse(list(self.folder.glob('.suite-*')))

    def test_local_stop_during_final_validation_does_not_require_another_journal_poll(self):
        class PollingStop(Event):
            def is_set_now(event):
                if list(self.folder.glob('.suite-*')):
                    self.assertFalse(polled.is_set())
                    polled.set()
                return super().is_set()

            def is_set(event):
                raise AssertionError('Even an ordinary queue poll may block on the journal')

        stat = project._Folder.stat

        def check(folder, name):
            info = stat(folder, name)
            if polled.is_set() and name.startswith('.suite-') and cancel:
                stopped.set()
            return info

        for existing in (False, True):
            for cancel in (False, True):
                stopped, polled = PollingStop(), Event()
                with self.subTest(existing=existing, cancel=cancel), patch.object(project._Folder, 'stat', check):
                    if cancel:
                        with self.assertRaisesRegex(project.ProjectError, 'stopped'):
                            self.write(existing, stopped)
                        self.assertEqual(self.target.read_bytes() if self.target.exists() else None,
                                         b'original' if existing else None)
                    else:
                        saved = self.write(existing, stopped, reviewed=project.review_writes_supported())
                        self.assertEqual(saved.text, 'worker')
                        self.assertEqual(self.target.read_bytes(), b'worker')
                    self.assertTrue(polled.is_set())
                    self.assertFalse(list(self.folder.glob('.suite-*')))