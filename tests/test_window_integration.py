"""Host integration, using only disposable state and native callback stand-ins."""
import json
import os
from pathlib import Path
from queue import Queue
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from devtonic_suite.desktop import Desktop, Worker
from devtonic_suite import home, project
from devtonic_suite.workspace_store import WorkspaceStore
from devtonic_suite.studio import Request, Studio, decode


class WindowTests(unittest.TestCase):
    def test_reopen_numbered_window_without_stealing_a_live_slot_or_drafts(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=root))
        self.enterContext(patch.dict(os.environ, {'DEVTONIC_SUITE_PROFILE': 'default'}))
        self.enterContext(patch.object(home, '_bound', None))
        home.initialize()
        folder = root / 'sample'
        folder.mkdir()
        first, second = Studio(store=WorkspaceStore()), Studio(store=WorkspaceStore())
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        first.choose(folder)
        second.reopen()
        for expected, studio in enumerate((first, second), 1):
            self.assertEqual(studio.store.slot, expected)
            studio.handle(studio.epoch, 'workspace.view', {'drafts': {str(studio.chat.active): f'draft {expected}'}})
        target = {'id': first.window_key(), 'slot': 2}
        with self.assertRaisesRegex(project.ProjectError, 'window'):
            first.handle(first.epoch, 'workspace.open', target)
        self.assertEqual(first.store.slot, 1)
        second.close()
        first.handle(first.epoch, 'workspace.open', target)
        self.assertEqual(first.store.slot, 2)
        self.assertEqual(list(first.view['drafts'].values()), ['draft 2'])
        first.handle(first.epoch, 'workspace.open', {**target, 'slot': 1})
        self.assertEqual(list(first.view['drafts'].values()), ['draft 1'])
        for invalid in (0, -1, 3, 17, '1', True):
            with self.assertRaises(project.ProjectError):
                first.handle(first.epoch, 'workspace.open', {**target, 'slot': invalid})

    def test_windows_save_lease_is_exclusive_and_released_on_error(self):
        from types import SimpleNamespace
        folder = Mock(fd=None)
        folder.stat.return_value = SimpleNamespace(st_ino=5, st_dev=12)
        kernel = Mock()
        kernel.CreateMutexW.return_value = 321
        with patch('ctypes.WinDLL', create=True, return_value=kernel), patch('ctypes.get_last_error', create=True) as code:
            code.return_value = 183  # ERROR_ALREADY_EXISTS
            with self.assertRaises(project.ProjectError):
                with project._write_guard(folder):
                    self.fail('second writer entered')
            kernel.CloseHandle.assert_called_once_with(321)
            code.return_value = 0
            with self.assertRaises(ValueError):
                with project._write_guard(folder):
                    raise ValueError('interrupted')
            self.assertEqual(kernel.CloseHandle.call_count, 2)

    def test_new_window_uses_same_profile_not_renderer_arguments(self):
        launch = Mock(return_value=True)
        replies = Queue()
        studio = Studio()
        worker = Worker(studio, lambda **reply: replies.put(reply), Mock(), launch_window=launch)
        try:
            worker.jobs.put((Request(1, 0, 'workspace.new', {}), None))
            self.assertTrue(replies.get(timeout=3)['data'])
            launch.assert_called_once_with('blank')
            worker.jobs.put((Request(2, 42, 'workspace.new', {}), None))
            self.assertIn('error', replies.get(timeout=3))
            self.assertEqual(launch.call_count, 1)
        finally:
            worker.jobs.put(None)
            worker.thread.join(timeout=3)

    def test_desktop_never_forwards_arbitrary_google_urls_to_the_system_browser(self):
        window = Desktop.__new__(Desktop)
        window.wx = Mock()
        window.modal = window.closed = False
        window.signing_in = None
        window._native = lambda f: f()
        origin = 'https://accounts.google.com/o/oauth2/v2/auth'
        for url in (origin, origin + '?a=1#fragment', origin.replace('com', 'com.example') + '?ok',
                    'file:///home/other', 'https://example.org/?next=' + origin):
            self.assertFalse(window.open_google(url))
        window.wx.LaunchDefaultBrowser.assert_not_called()
        self.assertTrue(window.open_google(origin + '?response_type=code'))
        window.wx.LaunchDefaultBrowser.assert_called_once()

    def test_google_request_does_not_block_chat_actions_and_close_cancels_sign_in(self):
        started, release = threading.Event(), threading.Event()
        google = Mock()
        def handle(*args):
            started.set()
            release.wait(3)
            return {'connected': False}
        google.handle.side_effect = handle
        google.cancel.side_effect = release.set
        replies = Queue()
        studio = Studio()
        worker = Worker(studio, lambda **reply: replies.put(reply), Mock(), google=google)
        try:
            worker.jobs.put((Request(1, 0, 'google.status', {}), None))
            self.assertTrue(started.wait(1))
            worker.jobs.put((Request(2, 0, 'chat.stop', {}), None))
            self.assertEqual(replies.get(timeout=1)['id'], 2)
        finally:
            worker.jobs.put(None)
            worker.thread.join(timeout=2)
            release.set()
        google.cancel.assert_called()
        self.assertFalse(worker.thread.is_alive())

    def test_temporary_project_reset_leaves_no_saved_snapshot(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=root))
        project = root / 'folder'
        project.mkdir()
        store = Mock()
        studio = Studio(store=store)
        studio.choose(project, remember=False)
        self.assertEqual(studio.state()['workspace']['slot'], 0)
        studio.close()
        store.save.assert_not_called()
        store.open.assert_not_called()

    def test_google_and_workspace_envelopes_not_generic_commands(self):
        def decode_action(action, args):
            return decode(json.dumps(dict(token='t', epoch=0, id=1, name=action, args=args)), 't')
        self.assertIsNotNone(decode_action('google.status', {}))
        for action in ('google.status', 'google.connect', 'google.cancel', 'google.send', 'google.open',
                       'workspace.new', 'workspace.open', 'workspace.close', 'workspace.forget'):
            self.assertIsNone(decode_action(action, {'path': '/untrusted', 'url': 'https://example.org'}))
