"""New project through the native picker and serialized worker, in a disposable home."""
from contextlib import closing
import json
import os
from pathlib import Path
from queue import Queue
import stat
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, call, patch

from devtonic_suite import home, mission
from devtonic_suite.desktop import Desktop, Worker
from devtonic_suite.project import MISSION_FILE, Project, ProjectError, _Folder
from devtonic_suite.studio import Studio
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.workspace_store import WorkspaceStore


class NewProjectTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.object(home, '_bound', None))
        self.enterContext(patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='default', HERMES_HOME=str(self.home / 'runtime'),
                                     DEVTONIC_SUITE_EXCLUDE=str(self.home / 'inherited')))
        self.parent = self.home / 'Work'
        self.old = self.home / 'Original'
        self.old.mkdir()
        self.parent.mkdir()
        self.studio = Studio(ChatController(Mock()))
        self.studio.pick(self.old)
        self.epoch = self.studio.epoch
        self.replies = Queue()
        self.launch = Mock()
        worker = Worker(self.studio, lambda **reply: self.replies.put(reply), Mock(), launch_window=self.launch)
        self.addCleanup(worker.close)
        self.host = h = Desktop.__new__(Desktop)
        h.__dict__.update(ready=True, closed=False, modal=False, pending=set(), entry=Path(__file__).resolve(),
                          switching=None, signing_in=None, dirty=False, code_dirty=False, writing=False,
                          restarting=False, state=self.studio.state(), wx=MagicMock(), frame=Mock(), browser=Mock(),
                          token='ui', view=Mock(), send=Mock(), worker=worker, confirm=Mock(return_value=True),
                          leave_project=Mock(), restore_phone=Mock())
        h.view.GetCurrentURL.return_value = h.entry.as_uri()
        self.picker = h.wx.DirDialog.return_value.__enter__.return_value
        self.picker.ShowModal.return_value = h.wx.ID_OK
        self.picker.GetPath.return_value = str(self.parent)
        self.number = 0

    def send(self, args, *, epoch=None):
        self.number += 1
        raw = json.dumps(dict(token='ui', id=self.number, epoch=self.epoch if epoch is None else epoch,
                              name='project.create', args=args))
        self.host.send.reset_mock()
        self.host.message(SimpleNamespace(GetString=lambda: raw))

    def guard(self, *, stale=False, **changes):
        args = {'dirty': False, 'codeDirty': False, 'writing': False, **changes}
        raw = json.dumps(dict(token='ui', id=999, epoch=self.epoch, name='ui.guard', args=args))
        self.host.message(SimpleNamespace(GetString=lambda: raw))
        expected = {'id': 999}
        if stale:
            expected['error'] = 'The workspace changed. Please try again.'
        self.host.send.assert_called_once_with('receiveStudio', expected)
        self.host.send.reset_mock()

    def finish(self):
        h = self.host
        if self.number in h.pending:
            reply = self.replies.get(timeout=3)
            self.assertEqual(reply['id'], self.number)
            h.reply(**reply)
        h.send.assert_called_once()
        callback, reply = h.send.call_args.args
        self.assertEqual((callback, reply['id']), ('receiveStudio', self.number))
        self.assertNotIn(str(self.home), json.dumps(reply))
        self.assertNotIn(self.number, h.pending)
        self.assertNotEqual(h.switching, self.number)
        return reply

    def refused(self, name='Sample'):
        self.send({'name': name})
        reply = self.finish()
        self.assertTrue(reply.get('error'))
        self.assertEqual(self.studio.project.root, self.old)
        self.assertEqual(self.studio.epoch, self.epoch)
        return reply

    def test_creates_config_and_switches_the_same_window_on_matching_reply(self):
        h = self.host
        name = 'Café 東京'
        h.dirty = True
        self.send({'name': name})
        self.assertEqual(h.switching, self.number)
        self.assertEqual(h.pending, {self.number})
        h.confirm.assert_called_once()
        dialog = h.wx.DirDialog.call_args
        self.assertIn(name, dialog.args[1])
        self.assertIn('parent', dialog.args[1].lower())
        self.assertEqual(dialog.kwargs['style'], h.wx.DD_DIR_MUST_EXIST)
        h.reply(id=999, data=True)
        h.view.Enable.assert_called_once_with(False)
        h.send.reset_mock()
        reply = self.finish()
        self.assertIs(reply['data'], True)
        self.assertEqual((reply['state']['project'], h.state['epoch']), (name, self.epoch + 1))
        self.assertEqual(h.view.Enable.call_args_list, [call(False), call(True)])
        self.assertFalse(h.dirty)
        h.leave_project.assert_called_once()
        self.launch.assert_not_called()
        root = self.parent / name
        self.assertEqual(self.studio.project.root, root)
        self.assertEqual(list(root.iterdir()), [root / MISSION_FILE])
        self.assertEqual((root / MISSION_FILE).read_bytes(), mission._encode(mission.starter()).encode())
        self.assertEqual(self.studio.handle(h.state['epoch'], 'mission.load', {})['source'], MISSION_FILE)
        self.assertEqual(list(self.old.iterdir()), [])
        only, = self.parent.iterdir()
        self.assertTrue(only.samefile(root))  # Some volumes decompose Unicode names.

    def test_explicit_home_is_only_a_parent_and_temporary_open_is_not_consent(self):
        self.studio.store = Mock(slot=1, recent=Mock(return_value=[]))
        self.studio.confirm_history = Mock(return_value=False)
        self.picker.GetPath.return_value = str(self.home)
        with patch('os.scandir', side_effect=AssertionError('Do not scan the parent')):
            self.send({'name': 'New project'})
            self.assertIs(self.finish().get('data'), True)
        self.assertEqual(self.studio.project.root, self.home / 'New project')
        self.assertFalse((self.home / MISSION_FILE).exists())
        self.studio.confirm_history.assert_called_once()
        self.studio.store.open.assert_not_called()
        with self.assertRaises(ProjectError):
            Project(self.home)

    def test_invalid_args_get_a_reply_without_a_picker(self):
        bad_names = (None, False, 1, [], {}, '', ' ', '.', '..', '.git', '.devtonic', 'profiles', 'credentials',
                     'ENV', 'devtonic.config.json', 'NUL.txt', 'COM¹', 'a:b', '/abs', 'C:drive', r'\\host\share',
                     '../up', 'a/b', 'a\\b', 'a／b', 'end/', 'start\\', ' dot', 'dot.', 'end ', 'x\x00', 'x\n',
                     'x\u202ey', '\ud800', 'a' * 256, '猫' * 86)
        for args in (None, [], 'name', {}, {'name': 'Fine', 'parent': str(self.parent)}, {'path': str(self.parent)},
                     *({'name': name} for name in bad_names)):
            with self.subTest(args=args):
                self.send(args)
                self.assertTrue(self.finish().get('error'))
        self.host.wx.DirDialog.assert_not_called()
        self.host.view.Enable.assert_not_called()
        self.assertEqual(list(self.parent.iterdir()), [])
        with self.assertRaises(ProjectError):
            self.studio.handle(self.epoch, 'project.create', {'name': 'Fine', 'path': str(self.parent)})

    def test_cancel_decline_and_dialog_error_leave_workspace_untouched(self):
        h = self.host
        h.dirty = True
        h.confirm.return_value = False
        self.send({'name': 'Sample'})
        self.assertIs(self.finish().get('data'), False)
        h.wx.DirDialog.assert_not_called()
        h.confirm.return_value = True
        self.picker.ShowModal.return_value = h.wx.ID_CANCEL
        self.send({'name': 'Sample'})
        self.assertIs(self.finish().get('data'), False)
        self.picker.GetPath.assert_not_called()
        self.picker.ShowModal.side_effect = OSError(str(self.home))
        self.refused()
        self.assertFalse(h.modal)
        self.assertTrue(h.dirty)
        h.view.Enable.assert_not_called()
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_busy_stopping_queued_review_pending_writing_and_old_views_cannot_pick(self):
        h = self.host
        for obj, field, value in ((h, 'writing', True), (h, 'pending', {999}), (h, 'switching', 999),
                                  (h, 'signing_in', 999), (h, 'modal', True), (h, 'restarting', True)):
            with self.subTest(field=field), patch.object(obj, field, value):
                self.refused()
        for fields in ({'busy': True}, {'busy': True, 'stopping': True}, {'pending': ['Later']}):
            with self.subTest(fields=fields), patch.dict(h.state['chat'], fields):
                self.refused()
        with patch.dict(h.state['review'], locked=True):
            self.refused()
        self.send({'name': 'Sample'}, epoch=self.epoch - 1)
        self.assertTrue(self.finish().get('error'))
        h.wx.DirDialog.assert_not_called()
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_guard_changes_while_native_dialog_is_open_block_creation(self):
        h = self.host
        for key, value in (('writing', True), ('dirty', True), ('pending', {999})):
            with self.subTest(key=key), patch.object(h, key, getattr(h, key)):
                self.picker.ShowModal.side_effect = lambda: setattr(h, key, value) or h.wx.ID_OK
                self.refused()
        self.assertEqual(list(self.parent.iterdir()), [])

    def create_with_late_guards(self, *updates, remember=True):
        self.studio.store = Mock(slot=1, recent=Mock(return_value=[]))
        waiting, resume = Event(), Event()
        def consent(_):
            waiting.set()
            return resume.wait(4) and remember
        self.studio.confirm_history = consent
        try:
            self.send({'name': 'Sample'})
            self.assertTrue(waiting.wait(2))
            self.assertEqual(self.host.switching, self.number)
            for update in updates:
                self.guard(**update)
        finally:
            resume.set()
        self.assertTrue(self.finish().get('error'))
        self.assertEqual(self.studio.project.root, self.old)
        self.assertEqual(self.studio.epoch, self.epoch)
        self.host.leave_project.assert_not_called()
        self.studio.store.open.assert_not_called()
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_late_guard_during_remember_keeps_the_edit_and_current_workspace(self):
        self.create_with_late_guards({'dirty': True})
        self.assertTrue(self.host.dirty)

    def test_clearing_a_late_guard_does_not_reinstate_discard_consent(self):
        for field in ('dirty', 'codeDirty', 'writing'):
            with self.subTest(field=field):
                self.host.dirty = before = field != 'dirty'
                with patch.object(Project, 'save_mission', side_effect=ProjectError('Unexpected save.')) as save:
                    self.create_with_late_guards({'dirty': before, field: True}, {'dirty': before}, remember=False)
                    save.assert_not_called()

    def test_guard_during_initial_save_blocks_publication_and_switch(self):
        original = _Folder.check_stage
        def late_guard(*args, **kwargs):
            staged = original(*args, **kwargs)
            self.guard(writing=True)
            return staged
        with patch.object(_Folder, 'check_stage', late_guard):
            self.refused()
        self.assertTrue(self.host.writing)
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_guard_after_publication_blocks_switch_without_deleting_config(self):
        original = Project.save_mission
        def late_guard(*args, **kwargs):
            saved = original(*args, **kwargs)
            self.guard(codeDirty=True)
            return saved
        with patch.object(Project, 'save_mission', late_guard):
            self.refused()
        self.assertTrue(self.host.code_dirty)
        self.assertTrue((self.parent / 'Sample' / MISSION_FILE).is_file())

    def remember_original(self):
        home.initialize()
        self.studio.store = WorkspaceStore()
        self.studio.confirm_history = Mock(return_value=True)
        self.studio.choose(self.old)
        self.epoch = self.studio.epoch
        drafts = {str(self.studio.chat.active): 'Original draft'}
        self.studio.handle(self.epoch, 'workspace.view', {'drafts': drafts})
        self.host.state = self.studio.state()
        return self.studio.window_key()

    def test_guard_during_store_open_preserves_original_lease_edits_and_resume_target(self):
        key = self.remember_original()
        file = self.old / 'work.txt'
        file.write_text('original')
        doc = self.studio.handle(self.epoch, 'files.open', {'path': file.name})
        previous = self.host.state
        waiting, resume = Event(), Event()
        original = WorkspaceStore.open
        def hold(store, project, **kwargs):
            snapshot = original(store, project, **kwargs)
            waiting.set()
            resume.wait(4)
            return snapshot
        with patch.object(WorkspaceStore, 'open', hold):
            try:
                self.send({'name': 'Sample'})
                self.assertTrue(waiting.wait(2))
                self.guard(dirty=True, codeDirty=True)
            finally:
                resume.set()
            reply = self.finish()
        self.assertTrue(reply.get('error'))
        self.assertEqual(reply['state'], previous)
        self.assertTrue(self.host.dirty and self.host.code_dirty)
        self.host.leave_project.assert_not_called()
        self.assertEqual(self.studio.window_key(), key)
        self.studio.handle(self.epoch, 'files.save', {'path': file.name, 'revision': doc['revision'], 'text': 'edited'})
        self.assertEqual(file.read_text(), 'edited')
        drafts = {str(self.studio.chat.active): 'Edited after cancellation'}
        self.studio.handle(self.epoch, 'workspace.view', {'drafts': drafts})
        self.studio.choose(None)
        self.studio.reopen()
        self.assertEqual(self.studio.project.root, self.old)
        self.assertEqual(self.studio.view['drafts'], drafts)
        root = self.parent / 'Sample'
        self.assertEqual((root / MISSION_FILE).read_bytes(), mission._encode(mission.starter()).encode())
        with closing(WorkspaceStore()) as other:
            self.assertEqual(other.open(Project(root), slot=1), {})

    def test_guard_during_failed_store_open_also_blocks_temporary_fallback(self):
        store = self.studio.store = Mock(slot=1, recent=Mock(return_value=[]))
        self.studio.confirm_history = Mock(return_value=True)
        def fail(*args, **kwargs):
            self.guard(writing=True)
            raise OSError('Cannot lock the new workspace')
        store.open.side_effect = fail
        self.refused()
        self.assertTrue(self.host.writing)
        self.assertFalse(self.studio.saving)
        self.assertFalse(self.studio.warning)
        store.close.assert_called_once()
        store.save.assert_not_called()

    def test_guard_for_committed_switch_is_stale_even_before_gui_reply(self):
        self.remember_original()
        self.send({'name': 'Sample'})
        reply = self.replies.get(timeout=3)
        self.assertIs(reply.get('data'), True)
        self.replies.put(reply)
        self.guard(stale=True, dirty=True)
        self.assertFalse(self.host.dirty)
        self.assertEqual(self.finish()['state']['workspace'], {'slot': 1, 'view': {}, 'warning': ''})
        self.assertEqual(self.studio.project.root, self.parent / 'Sample')
        with closing(WorkspaceStore()) as other:
            old = other.open(Project(self.old), slot=1)
            self.assertEqual(list(old['view']['drafts'].values()), ['Original draft'])

    def test_worker_checks_epoch_chat_review_and_outgoing_save_before_mkdir(self):
        with patch('os.mkdir', wraps=os.mkdir) as mkdir:
            with patch.dict(self.host.state, epoch=self.epoch + 1):
                self.send({'name': 'Sample'}, epoch=self.epoch + 1)
                stale = self.finish()
                self.assertTrue(stale.get('error'))
                self.assertEqual(stale['state']['epoch'], self.epoch)
            with patch.object(self.studio.chat.workspace, '_pending', ['Later']):
                self.assertEqual(self.refused()['state']['chat']['pending'], ['Later'])
            self.host.reply(state=self.studio.state())
            with patch.object(self.studio.review, 'state', return_value={'locked': True}):
                self.assertTrue(self.refused()['state']['review']['locked'])
            self.host.reply(state=self.studio.state())
            store = Mock(slot=1)
            store.save.side_effect = PermissionError(str(self.home))
            with patch.object(self.studio, 'store', store), patch.object(self.studio, 'saving', True):
                self.refused()
                store.save.assert_called_once()
                store.close.assert_not_called()
            mkdir.assert_not_called()
        self.assertEqual(self.studio.project.root, self.old)

    def test_never_adopts_or_writes_into_an_existing_child(self):
        (self.parent / 'Empty').mkdir()
        empty = (self.parent / 'Empty').stat()
        (self.parent / 'Taken').mkdir()
        file = self.parent / 'File'
        config = self.parent / 'Taken' / MISSION_FILE
        file.write_bytes(b'keep')
        config.write_bytes(b'original')
        with patch.object(Project, 'save_mission') as save:
            for name in ('Empty', 'Taken', 'File'):
                with self.subTest(name=name):
                    self.refused(name)
            save.assert_not_called()
        self.assertEqual(file.read_bytes(), b'keep')
        self.assertEqual(config.read_bytes(), b'original')
        self.assertTrue(os.path.samestat(empty, (self.parent / 'Empty').stat()))
        self.assertEqual(list((self.parent / 'Empty').iterdir()), [])
        self.assertEqual({p.name for p in self.parent.iterdir()}, {'Empty', 'Taken', 'File'})

    @unittest.skipUnless(sys.platform == 'linux', 'Linux directory setgid inheritance')
    def test_setgid_parent_allows_private_creation_and_cleans_up_on_collision(self):
        self.parent.chmod(0o2700)
        taken = self.parent / 'Taken'
        taken.mkdir(0o700)
        self.assertEqual(stat.S_IMODE(taken.stat().st_mode), 0o2700)
        with self.subTest(action='collision'):
            self.refused('Taken')
            self.assertEqual(list(self.parent.iterdir()), [taken])
        with self.subTest(action='create'):
            self.send({'name': 'Sample'})
            self.assertIs(self.finish().get('data'), True)
            root = self.parent / 'Sample'
            self.assertEqual(self.studio.project.root, root)
            self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o2700)
            self.assertEqual((root / MISSION_FILE).read_bytes(), mission._encode(mission.starter()).encode())
            self.assertCountEqual(self.parent.iterdir(), [taken, root])

    def test_swap_before_first_final_name_stat_cannot_be_adopted_or_cleaned_up(self):
        root, moved = self.parent / 'Sample', self.parent / 'Moved'
        original = _Folder.stat
        def swap(folder, name):
            if folder.path == self.parent and name == root.name and not moved.exists():
                root.rename(moved)
                root.mkdir(0o700)  # Even a private, empty replacement is not ours.
            return original(folder, name)
        with patch.object(_Folder, 'stat', swap), patch.object(Project, 'save_mission') as save:
            self.refused()
            save.assert_not_called()
        self.assertEqual(list(root.iterdir()), [])
        self.assertEqual(list(moved.iterdir()), [])

    def test_swap_during_remember_is_refused_before_attempting_save(self):
        root = self.parent / 'Sample'
        self.studio.store = Mock(slot=1, recent=Mock(return_value=[]))
        def swap(_):
            root.rename(self.parent / 'Moved')
            root.mkdir(0o700)
            return True
        self.studio.confirm_history = swap
        with patch.object(Project, 'save_mission', side_effect=ProjectError('Unexpected save.')) as save:
            self.refused()
            save.assert_not_called()
        self.assertEqual(list(root.iterdir()), [])
        self.studio.store.open.assert_not_called()

    @unittest.skipUnless(os.name == 'posix', 'POSIX directory descriptors')
    def test_nonempty_staging_directory_is_never_published_or_recursively_removed(self):
        original = os.mkdir
        def populate(name, mode, *, dir_fd):
            original(name, mode, dir_fd=dir_fd)
            (self.parent / name / 'note').write_bytes(b'keep')
        with patch('os.mkdir', side_effect=populate):
            self.refused()
        self.assertFalse((self.parent / 'Sample').exists())
        stage, = self.parent.iterdir()
        self.assertEqual((stage / 'note').read_bytes(), b'keep')

    @unittest.skipUnless(os.name == 'posix', 'POSIX exclusive rename')
    def test_missing_exclusive_rename_fails_closed_and_removes_our_stage(self):
        with patch('ctypes.CDLL', return_value=object()), patch('os.rename') as rename:
            self.refused()
            rename.assert_not_called()
        self.assertEqual(list(self.parent.iterdir()), [])

    @unittest.skipUnless(os.name == 'posix', 'POSIX directory descriptors')
    def test_replaced_stage_is_not_published_after_checking_for_contents(self):
        moved = self.parent / 'Moved'
        original = os.listdir
        def swap(path):
            items = original(path)
            if isinstance(path, int) and not moved.exists():
                name, = original(self.parent)
                stage = self.parent / name
                stage.rename(moved)
                stage.mkdir(0o700)
            return items
        with patch('os.listdir', side_effect=swap):
            self.refused()
        self.assertEqual(list(moved.iterdir()), [])
        self.assertFalse((self.parent / 'Sample').exists())
        self.assertEqual(len(list(self.parent.iterdir())), 2)

    @unittest.skipUnless(os.name == 'posix', 'POSIX directory ownership')
    def test_unverified_stage_owner_blocks_publication(self):
        with patch('os.geteuid', return_value=-1), patch.object(Project, 'save_mission') as save:
            self.refused()
            save.assert_not_called()
        self.assertFalse((self.parent / 'Sample').exists())

    def test_untrusted_and_excluded_parents_or_targets_fail_before_mkdir(self):
        for folder in ('.devtonic', 'runtime', 'inherited'):
            (self.home / folder).mkdir()
        with patch('os.mkdir', wraps=os.mkdir) as mkdir:
            for parent in (Path('relative'), self.home.parent, self.home / '.devtonic', self.home / 'runtime',
                           self.home / 'inherited', self.parent / '..' / 'Work', self.home / 'missing'):
                with self.subTest(parent=parent):
                    self.picker.GetPath.return_value = str(parent)
                    self.refused()
            self.picker.GetPath.return_value = str(self.parent)
            for key in ('HERMES_HOME', 'DEVTONIC_SUITE_EXCLUDE'):
                with patch.dict(os.environ, {key: str(self.parent / 'Sample')}):
                    self.refused()
            mkdir.assert_not_called()

    def test_linked_parent_ancestor_and_existing_child_are_not_followed(self):
        link = self.home / 'Alias'
        try:
            link.symlink_to(self.parent, target_is_directory=True)
        except OSError as error:
            self.skipTest(f'Symlink creation unavailable: {error.errno}')
        (self.parent / 'Nested').mkdir()
        (self.parent / 'Sample').symlink_to(self.old, target_is_directory=True)
        (self.parent / 'Broken').symlink_to(self.home / 'missing', target_is_directory=True)
        for parent in (link, link / 'Nested', self.parent):
            self.picker.GetPath.return_value = str(parent)
            self.refused()
        self.refused('Broken')
        self.assertEqual(list((self.parent / 'Nested').iterdir()), [])
        self.assertEqual(list(self.old.iterdir()), [])
        self.assertTrue((self.parent / 'Broken').is_symlink())

    def test_windows_reparse_and_hidden_parent_attributes_are_refused_before_creation(self):
        original = Path.lstat
        for flag in (stat.FILE_ATTRIBUTE_REPARSE_POINT, stat.FILE_ATTRIBUTE_HIDDEN, stat.FILE_ATTRIBUTE_SYSTEM):
            def attributes(path):
                if path == self.parent:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=flag, st_dev=1, st_ino=2)
                return original(path)
            with self.subTest(flag=flag), patch.object(Path, 'lstat', attributes), patch('os.mkdir') as mkdir:
                self.refused()
                mkdir.assert_not_called()

    def test_picker_identity_cannot_follow_a_replaced_parent_while_waiting_for_worker(self):
        self.studio.store = Mock(slot=1)
        self.studio.saving = True
        release = Event()
        self.host.worker.jobs.put(lambda: release.wait(4))
        moved = self.home / 'Moved'
        try:
            self.send({'name': 'Sample'})
            self.assertIn(self.number, self.host.pending)
            self.parent.rename(moved)
            self.parent.mkdir()
        finally:
            release.set()
        self.assertTrue(self.finish().get('error'))
        self.assertEqual(list(self.parent.iterdir()), [])
        self.assertEqual(list(moved.iterdir()), [])
        self.studio.store.save.assert_not_called()

    def test_queued_work_during_workspace_consent_prevents_publication(self):
        self.studio.store = Mock(slot=1, recent=Mock(return_value=[]))
        def queued(_):
            self.studio.chat.workspace._pending.append('Later')
            return True
        self.studio.confirm_history = queued
        self.refused()
        self.assertEqual(self.studio.chat.workspace.pending, ('Later',))
        self.assertEqual(list(self.parent.iterdir()), [])
        self.studio.store.open.assert_not_called()

    def test_stale_consent_cannot_replace_a_newer_workspace(self):
        self.studio.store = Mock(slot=1, recent=Mock(return_value=[]))
        def changed(_):
            self.studio.choose(None)
            return False
        self.studio.confirm_history = changed
        self.send({'name': 'Sample'})
        self.assertTrue(self.finish().get('error'))
        self.assertIsNone(self.studio.project)
        self.assertEqual(list(self.parent.iterdir()), [])

    @unittest.skipUnless(os.name == 'posix', 'POSIX directory descriptors')
    def test_mkdir_uses_pinned_parent_and_does_not_follow_a_late_replacement(self):
        original = os.mkdir
        moved = self.home / 'Moved'
        def replace(name, mode, *, dir_fd):
            self.parent.rename(moved)
            original(self.parent)
            original(name, mode, dir_fd=dir_fd)
        with patch('os.mkdir', side_effect=replace) as mkdir:
            self.refused()
        self.assertNotEqual(mkdir.call_args.args[0], 'Sample')
        self.assertEqual(mkdir.call_args.args[1], 0o700)
        self.assertIsInstance(mkdir.call_args.kwargs['dir_fd'], int)
        self.assertEqual(list(self.parent.iterdir()), [])
        self.assertFalse((moved / 'Sample' / MISSION_FILE).exists())

    def test_permission_and_save_errors_only_remove_our_still_empty_folder(self):
        mkdir = 'devtonic_suite.workspace_store._windows_mkdir' if os.name == 'nt' else 'os.mkdir'
        with patch(mkdir, side_effect=PermissionError(str(self.parent))):
            self.refused()
        root = self.parent / 'Sample'
        with patch.object(Project, 'save_mission', side_effect=PermissionError(str(root))) as save:
            self.refused()
            save.assert_called_once()
        self.assertFalse(root.exists())
        def competing_writer(*_, **kwargs):
            (root / MISSION_FILE).write_bytes(b'keep')
            raise ProjectError('Changed.')
        with patch.object(Project, 'save_mission', side_effect=competing_writer):
            self.refused()
        self.assertEqual((root / MISSION_FILE).read_bytes(), b'keep')

    def test_failure_does_not_remove_replacement_even_if_empty(self):
        root = self.parent / 'Sample'
        def replace(*_, **kwargs):
            root.rename(self.parent / 'Moved')
            root.mkdir()
            raise ProjectError('Changed.')
        with patch.object(Project, 'save_mission', side_effect=replace):
            self.refused()
        self.assertTrue(root.is_dir())
        self.assertTrue((self.parent / 'Moved').is_dir())
