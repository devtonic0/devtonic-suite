"""Native workspace state uses disposable profiles and real project directories only."""
from contextlib import contextmanager
import errno
import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from devtonic_suite import home, workspace_store
from devtonic_suite.project import Project, ProjectError, valid_root
from devtonic_suite.studio import Studio


def _child(user, root, pipe):
    # Spawn even on POSIX: no inherited lease descriptors or in-memory state.
    open_fd = workspace_store._open_fd

    def checked_open(folder, name, *, writable, new):
        try:
            return open_fd(folder, name, writable=writable, new=new)
        except FileExistsError:
            raise  # A competing creator is expected; the store checks the winner.
        except OSError as error:
            # Identify native failures before the public boundary strips them.
            raise AssertionError(f'workspace open: new={new}, errno={error.errno}, '
                                 f'winerror={getattr(error, "winerror", None)}') from None

    with pipe, patch.object(Path, 'home', return_value=user), patch.object(workspace_store, '_open_fd', checked_open):
        home.initialize()
        store = workspace_store.WorkspaceStore()
        pipe.send('ready')
        pipe.recv()
        previous = store.open(Project(root))
        store.save({'view': {'number': store.slot}})
        pipe.send((store.slot, previous))
        pipe.recv()
        store.close()


class WorkspaceStoreTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        required = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, required, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.profile = home.initialize()
        self.folder = self.profile / 'workspaces'
        self.project = self.make_project('First')
        self.snapshot = {'chat': {'draft': 'Résumé\n🧩', 'turns': [1, True, None]}, 'view': {'x': 0.5}}

    def make_project(self, name):
        root = self.user / name
        root.mkdir(parents=True)
        return Project(root)

    def store(self):
        instance = workspace_store.WorkspaceStore()
        self.addCleanup(instance.close)
        return instance

    def studio(self):
        studio = Studio(store=self.store())
        self.addCleanup(studio.close)
        return studio

    def test_new_window_key_is_bound_to_the_lease_not_the_first_matching_path(self):
        original, replacement = self.studio(), self.studio()
        original.choose(self.project)
        key = original.window_key()
        moved = self.project.root.rename(self.user / 'Moved')
        self.project.root.mkdir()
        replacement.choose(self.project.root)
        self.assertNotEqual(replacement.window_key(), key)
        with self.assertRaises(ProjectError):
            original.window_key()
        replacement.close()
        self.project.root.rmdir()
        moved.rename(self.project.root)
        self.assertEqual(original.window_key(), key)

    def test_restart_prefers_last_saved_slot_but_new_window_and_busy_fallback_use_first_free(self):
        first, second = self.studio(), self.studio()
        first.choose(self.project)
        key = first.window_key()
        second.reopen(key)
        self.assertEqual(second.store.slot, 2)
        first.close()
        drafts = {str(second.chat.active): 'still working here'}
        second.handle(second.epoch, 'workspace.view', {'drafts': drafts})
        second.close()

        resumed, concurrent = self.studio(), self.studio()
        resumed.reopen('')  # Normal desktop startup.
        self.assertEqual(resumed.store.slot, 2)
        self.assertEqual(resumed.view['drafts'], drafts)
        concurrent.reopen()
        self.assertEqual(concurrent.store.slot, 1)
        self.assertNotIn('drafts', concurrent.view)
        concurrent.close()
        resumed.close()
        explicit = self.studio()
        explicit.reopen(key)
        self.assertEqual(explicit.store.slot, 1)

    def test_restart_claims_the_selected_slot_before_another_project_can_save(self):
        first, second, other, resumed = self.studio(), self.studio(), self.studio(), self.studio()
        first.choose(self.project)
        second.reopen(first.window_key())
        other.choose(self.make_project('Other'))
        first.close()
        second.close()  # First, window 2 is the last save. Both slots are free.
        access = resumed.store._access
        claimed = []

        @contextmanager
        def save_at_unlock():
            with access() as folder:
                yield folder
            claimed.append(resumed.store.slot)
            other.flush()  # Earliest possible competing save, without timing a thread.

        with patch.object(resumed.store, '_access', save_at_unlock):
            resumed.reopen()
        self.assertEqual((resumed.project.root, resumed.store.slot), (self.project.root, 2))
        self.assertEqual(claimed, [2])

    def test_failed_reopen_keeps_the_current_project_and_lease(self):
        first, other = self.studio(), self.store()
        first.choose(self.project)
        key = first.window_key()
        target = self.make_project('Other')
        other.open(target)
        other.save({'invalid': True})  # Valid storage envelope, invalid workspace state.
        bad = other.window_key()
        other.close()
        first.reopen(bad)
        self.assertTrue(first.warning)
        self.assertEqual(first.window_key(), key)
        self.assertIs(first.project, self.project)
        with self.assertRaises(ProjectError):
            other.open(self.project, slot=1)
        self.assertEqual(other.open(target, slot=1), {'invalid': True})

    def test_restart_uses_last_successful_save_across_projects_not_a_later_open_or_failed_save(self):
        first, other = self.studio(), self.studio()
        second = self.make_project('Second')
        first.choose(self.project)
        other.choose(second)
        other.close()
        first.close()
        attempted = self.store()
        attempted.open(second)
        with patch.object(os, 'replace', side_effect=OSError), self.assertRaises(ProjectError):
            attempted.save({'view': {'new': True}})
        attempted.close()
        resumed = self.studio()
        resumed.reopen()
        self.assertEqual(resumed.project.root, self.project.root)

    def test_save_after_live_project_leaves_recent_restores_the_same_project_and_lease(self):
        with patch.object(workspace_store, '_MAX_RECENT', 1):
            first, other = self.studio(), self.studio()
            first.choose(self.project)
            key = first.window_key()
            other.choose(self.make_project('Other'))
            other.close()
            with self.assertRaises(ProjectError):
                first.store.resolve(key)
            first.flush()
            self.assertEqual(first.window_key(), key)
            first.close()
            resumed = self.studio()
            resumed.reopen()
            self.assertEqual(resumed.project.root, self.project.root)

    def test_live_window_adopts_readded_project_id_before_or_after_saving(self):
        first, other = self.studio(), self.studio()
        away = self.make_project('Other')
        with patch.object(workspace_store, '_MAX_RECENT', 1):
            first.choose(self.project)
            key = first.window_key()
            for save in (False, True):
                with self.subTest(save=save):
                    other.choose(away)
                    other.choose(self.project)
                    old, key = key, other.window_key()
                    self.assertNotEqual(key, old)
                    if save:
                        first.flush()
                    self.assertEqual(first.window_key(), key)
                    child = self.studio()
                    child.reopen(first.window_key())
                    self.assertEqual(child.store.slot, 3)
                    child.close()
            other.close()
            first.handle(first.epoch, 'workspace.open', {'id': key, 'slot': 2})
            self.assertEqual(first.store.slot, 2)

    def test_numbered_switch_saves_evicted_project_even_without_a_recent_row(self):
        first, other = self.studio(), self.studio()
        target = self.make_project('Other')
        with patch.object(workspace_store, '_MAX_RECENT', 1):
            first.choose(self.project)
            other.choose(target)
            key = other.window_key()
            other.close()
            first.handle(first.epoch, 'workspace.open', {'id': key, 'slot': 1})
            self.assertEqual(first.project.root, target.root)
            self.assertIn('chat', self.store().open(self.project, slot=1))

    def test_evicted_window_rejects_replacement_at_same_path(self):
        first, replacement = self.studio(), self.studio()
        with patch.object(workspace_store, '_MAX_RECENT', 1):
            first.choose(self.project)
            self.project.root.rename(self.user / 'Moved')
            self.project.root.mkdir()
            replacement.choose(self.project.root)
            key = replacement.window_key()
            replacement.close()
            with self.assertRaises(ProjectError):
                first.window_key()
            with self.assertRaises(ProjectError):
                first.handle(first.epoch, 'workspace.open', {'id': key, 'slot': 1})
            self.assertIs(first.project, self.project)

    def test_legacy_catalog_without_resume_slot_still_opens_and_forget_removes_the_hint(self):
        first, second = self.studio(), self.studio()
        first.choose(self.project)
        key = first.window_key()
        second.reopen(key)
        first.close()
        second.close()
        index = self.folder / 'recent.json'
        catalog = json.loads(index.read_bytes())
        self.assertEqual(catalog['recent'][0].pop('resume', None), 2)
        index.write_text(json.dumps(catalog))
        legacy = self.studio()
        legacy.reopen()
        self.assertEqual(legacy.store.slot, 1)
        legacy.close()
        self.store().forget(key)
        clean = self.studio()
        clean.reopen()
        self.assertIsNone(clean.project)
        self.assertFalse(clean.warning)
        clean.reopen(key)
        self.assertTrue(clean.warning)
        self.assertIsNone(clean.store.slot)
        self.assertNotIn(key, index.read_text())

    def test_numbered_recovery_from_unavailable_or_corrupt_workspace_preserves_bad_snapshot(self):
        first, second = self.studio(), self.studio()
        first.choose(self.project)
        key = first.window_key()
        second.reopen(key)
        drafts = {str(second.chat.active): 'recover this'}
        second.handle(second.epoch, 'workspace.view', {'drafts': drafts})
        second.close()
        first.close()
        damaged = next(self.folder.glob('*.1.json'))
        damaged.write_bytes(b'{')
        target = {'id': key, 'slot': 2}
        for startup in (None, '0' * 32):
            with self.subTest(startup=startup):
                studio = self.studio()
                studio.reopen(startup)
                self.assertFalse(studio.saving)
                self.assertTrue(studio.warning)
                with patch.object(studio.chat.workspace, 'busy', True), self.assertRaises(ProjectError):
                    studio.handle(studio.epoch, 'workspace.open', target)
                with patch.object(studio.review, 'state', return_value={'locked': True}), self.assertRaises(ProjectError):
                    studio.handle(studio.epoch, 'workspace.open', target)
                studio.handle(studio.epoch, 'workspace.open', target)
                self.assertEqual(studio.store.slot, 2)
                self.assertEqual(studio.view['drafts'], drafts)
                self.assertFalse(studio.warning)
                studio.close()
                self.assertEqual(damaged.read_bytes(), b'{')

    def test_numbered_switch_refuses_an_actual_outgoing_save_failure(self):
        first, second = self.studio(), self.studio()
        first.choose(self.project)
        key = first.window_key()
        second.reopen(key)
        second.close()
        with patch.object(first.store, 'save', side_effect=OSError), self.assertRaises(ProjectError):
            first.handle(first.epoch, 'workspace.open', {'id': key, 'slot': 2})
        self.assertTrue(first.warning)
        self.assertEqual(first.store.slot, 1)

    def test_restart_resolves_only_recent_ids_and_returns_no_chat_or_view_in_listing(self):
        store = self.store()
        self.assertEqual(store.recent(), [])
        self.assertEqual(store.open(self.project), {})
        self.assertEqual(store.slot, 1)
        store.save(self.snapshot)
        store.close()
        store.close()
        restarted = self.store()
        item, = restarted.recent()
        self.assertRegex(item['id'], '^[a-f0-9]{32}$')
        self.assertEqual(item, {'id': item['id'], 'name': 'First', 'path': str(self.project.root), 'slots': [1]})
        for invalid in (item['path'], 'First', '../outside', '0' * 32, 1, None, []):
            with self.subTest(invalid=invalid), self.assertRaises(ProjectError):
                restarted.resolve(invalid)
        with self.assertRaises(ProjectError):
            restarted.open(item['path'])
        resolved = restarted.resolve(item['id'])
        self.assertIsInstance(resolved, Project)
        self.assertEqual(resolved.identity, self.project.identity)
        self.assertEqual(restarted.open(resolved), self.snapshot)
        self.assertEqual(list(self.project.root.iterdir()), [])
        self.assertNotIn('Résumé', (self.folder / 'recent.json').read_text('utf-8'))
        if os.name == 'posix':
            self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
            for file in self.folder.iterdir():
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)

    def test_package_like_public_roots_keep_the_catalog_and_saved_windows_usable(self):
        store = self.store()
        store.open(self.project)
        store.save(self.snapshot)
        first = store.window_key()
        store.close()
        for prefix in ('pypi-', 'npm_'):
            with self.subTest(prefix=prefix):
                name = prefix + 'a' * 16
                self.assertTrue(valid_root(self.user / name, self.user))
                project = self.make_project(name)
                store.open(project)
                store.save(self.snapshot)
                store.close()
                restarted = self.store()
                row = restarted.recent()[0]
                self.assertEqual(row['name'], name)
                self.assertEqual(restarted.open(restarted.resolve(row['id'])), self.snapshot)
                restarted.close()
                self.assertEqual(restarted.open(restarted.resolve(first)), self.snapshot)
                restarted.close()

    def test_profiles_do_not_share_snapshots_or_open_handles(self):
        default = self.store()
        default.open(self.project)
        default.save(self.snapshot)
        original = default.recent()[0]['id']
        (self.profile / 'accounts' / 'studio').mkdir(parents=True)
        with patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='studio'):
            home.initialize()
            other = self.store()
            self.assertEqual(other.recent(), [])
            with self.assertRaises(ProjectError):
                other.resolve(original)
            self.assertEqual(other.open(self.project), {})
            self.assertEqual(other.slot, 1)
            other.save({'view': {'tab': 4}})
            other.close()
            for action in (default.recent, lambda: default.save({}), lambda: default.resolve(original)):
                with self.assertRaises(ProjectError):
                    action()
        home.initialize()
        default.close()
        self.assertEqual(default.open(self.project), self.snapshot)

    def test_stale_project_cannot_resolve_load_or_save_previous_contents(self):
        store = self.store()
        store.open(self.project)
        store.save(self.snapshot)
        item = store.recent()[0]
        old = self.project.root.rename(self.user / 'Moved')
        self.project.root.mkdir()
        with self.assertRaises(ProjectError):
            store.resolve(item['id'])
        with self.assertRaises(ProjectError):
            store.save({})
        store.close()
        with self.assertRaises(ProjectError):
            store.open(self.project)
        self.assertEqual(store.open(Project(self.project.root)), {})
        self.assertNotEqual(store.recent()[0]['id'], item['id'])
        store.close()
        self.project.root.rmdir()
        old.rename(self.project.root)
        self.assertEqual(store.open(self.project), self.snapshot)

    def test_invalid_json_values_and_large_utf8_snapshot_do_not_destroy_last_save(self):
        store = self.store()
        store.open(self.project)
        store.save(self.snapshot)
        cycle = {}
        cycle['child'] = cycle
        for bad in ([], None, {1: 2}, {'n': float('inf')}, {'x': float('nan')}, cycle, {'a': (1, 2)},
                    {'text': '\ud800'}, {'object': object()}, {'text': '🧩' * (1024 * 1024)}):
            with self.assertRaises(ProjectError):
                store.save(bad)
        store.close()
        self.assertEqual(store.open(self.project), self.snapshot)

    def test_malformed_index_never_reveals_unknown_fields_or_authorizes_arbitrary_paths(self):
        store = self.store()
        store.open(self.project)
        store.close()
        index = self.folder / 'recent.json'
        original = json.loads(index.read_bytes())
        for key, value in (('path', str(self.user)), ('path', 'relative'), ('id', '../../../target'),
                           ('chat', 'not public'), ('identity', [True, False]),
                           ('resume', True), ('resume', 0), ('resume', 2), ('resume', '1'), ('resume', None)):
            with self.subTest(key=key):
                changed = json.loads(json.dumps(original))
                changed['recent'][0][key] = value
                index.write_text(json.dumps(changed))
                with self.assertRaises(ProjectError) as error:
                    store.recent()
                self.assertNotIn('not public', str(error.exception))
        for changed in ({**original, 'version': True},
                        {**original, 'scope': [float(i) for i in original['scope']]},
                        {**original, 'recent': [*original['recent'], dict(original['recent'][0], id='e' * 32)]}):
            index.write_text(json.dumps(changed))
            with self.assertRaises(ProjectError):
                store.recent()
        index.write_bytes(b'{"recent":[],"recent":[]}')
        with self.assertRaises(ProjectError):
            store.open(self.project)
        self.assertEqual(index.read_bytes(), b'{"recent":[],"recent":[]}')

    def test_same_named_folders_have_independent_snapshots_and_most_recent_first(self):
        other = self.make_project('Second/First')
        store = self.store()
        store.open(self.project)
        store.save(self.snapshot)
        original, = store.recent()
        store.close()
        self.assertEqual(store.open(other), {})
        store.save({'chat': {'sample': 'other'}})
        store.close()
        second, first = store.recent()
        self.assertNotEqual(second['id'], first['id'])
        self.assertEqual(first, original)
        self.assertEqual(store.open(store.resolve(first['id'])), self.snapshot)
        self.assertEqual(store.recent(), [first, second])
        store.close()
        with self.assertRaises(ProjectError):
            store.save({})

    def test_windows_lease_independent_numbered_slots_and_never_fall_back_on_explicit_open(self):
        primary, secondary, third = self.store(), self.store(), self.store()
        primary.open(self.project)
        primary.save(self.snapshot)
        self.assertEqual(secondary.open(self.project), {})
        self.assertEqual((primary.slot, secondary.slot), (1, 2))
        secondary.save({'view': {'tab': 2}})
        self.assertEqual(third.recent()[0]['slots'], [1, 2])
        for invalid in (True, 0, -1, '2', 1, 2, 9999):
            with self.subTest(slot=invalid), self.assertRaises(ProjectError):
                third.open(self.project, slot=invalid)
        primary.close()
        self.assertEqual(third.open(self.project), self.snapshot)
        self.assertEqual(third.slot, 1)
        secondary.save({'view': {'tab': 3}})
        secondary.close()
        third.close()
        self.assertEqual(primary.open(self.project, slot=2), {'view': {'tab': 3}})
        self.assertEqual(primary.slot, 2)
        self.assertEqual(secondary.open(self.project), self.snapshot)

    def test_forget_requires_all_slots_free_and_only_deletes_owned_state(self):
        file = self.project.root / 'example.txt'
        file.write_text('do not delete')
        first, second, manager = self.store(), self.store(), self.store()
        for window in (first, second):
            window.open(self.project)
            window.save({'view': {'window': window.slot}})
        target = manager.recent()[0]['id']
        first.close()
        with self.assertRaises(ProjectError):
            manager.forget(target)
        self.assertEqual(first.open(self.project), {'view': {'window': 1}})
        first.close()
        second.close()
        other = self.make_project('Other')
        manager.open(other)
        manager.save(self.snapshot)
        with self.assertRaises(ProjectError):
            manager.forget(str(file))
        manager.forget(target)
        with self.assertRaises(ProjectError):
            manager.resolve(target)
        self.assertEqual([item['path'] for item in manager.recent()], [str(other.root)])
        self.assertEqual(file.read_text(), 'do not delete')
        manager.close()
        self.assertEqual(manager.open(other), self.snapshot)
        for window in (first, second):
            self.assertEqual(window.open(self.project), {})
        self.assertNotEqual(manager.recent()[0]['id'], target)

    def test_mru_is_bounded_without_discarding_drafts_when_a_project_falls_off_the_list(self):
        store = self.store()
        with patch.object(workspace_store, '_MAX_RECENT', 2):
            store.open(self.project)
            store.save(self.snapshot)
            oldest = store.recent()[0]['id']
            store.close()
            for name in ('Second', 'Third'):
                store.open(self.make_project(name))
                store.close()
            self.assertEqual([item['name'] for item in store.recent()], ['Third', 'Second'])
            with self.assertRaises(ProjectError):
                store.resolve(oldest)
            self.assertEqual(store.open(self.project), self.snapshot)

    def start_workers(self, *projects):
        ctx = multiprocessing.get_context('spawn')
        workers = []

        def cleanup(child):
            if child.is_alive():
                child.kill()
            child.join(10)
            child.close()

        for project in projects:
            parent, pipe = ctx.Pipe()
            self.addCleanup(parent.close)
            child = ctx.Process(target=_child, args=(self.user, project.root, pipe))
            child.start()
            self.addCleanup(cleanup, child)
            pipe.close()
            workers.append((child, parent))
        for _, pipe in workers:
            self.assertTrue(pipe.poll(15))
            self.assertEqual(pipe.recv(), 'ready')
        for _, pipe in workers:
            pipe.send('open')
        for _, pipe in workers:
            self.assertTrue(pipe.poll(15))
        return workers

    def test_real_processes_do_not_share_slots_and_a_crash_releases_only_its_own(self):
        live = {}
        for child, pipe in self.start_workers(self.project, self.project):
            slot, previous = pipe.recv()
            self.assertEqual(previous, {})
            live[slot] = child, pipe
        self.assertEqual(set(live), {1, 2})
        store = self.store()
        target = store.recent()[0]['id']
        first, _ = live[1]
        first.kill()
        first.join(10)
        self.assertFalse(first.is_alive())
        with self.assertRaises(ProjectError):
            store.forget(target)
        self.assertEqual(store.open(store.resolve(target)), {'view': {'number': 1}})
        self.assertEqual(store.slot, 1)
        second, pipe = live[2]
        pipe.send('close')
        second.join(10)
        self.assertEqual(second.exitcode, 0)
        self.assertEqual(self.store().open(self.project), {'view': {'number': 2}})

    def test_simultaneous_first_opens_in_real_processes_preserve_both_mru_entries(self):
        for child, pipe in self.start_workers(self.project, self.make_project('Second')):
            self.assertEqual(pipe.recv(), (1, {}))
            pipe.send('close')
            child.join(10)
            self.assertEqual(child.exitcode, 0)
        self.assertCountEqual([e['name'] for e in self.store().recent()], ['First', 'Second'])

    @unittest.skipUnless(os.name == 'posix', 'Requires descriptor-relative open')
    def test_first_catalog_open_uses_the_winning_lock_on_darwin_create_race(self):
        real_open = os.open
        winner = []

        def competing_open(name, flags, mode=0o777, *, dir_fd=None):
            if name == 'recent.lock' and flags & os.O_CREAT and not winner:
                fd = real_open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dir_fd)
                with os.fdopen(fd, 'r+b'):
                    winner.append(os.fstat(fd))
                # Darwin openat can return ENOENT here instead of opening the winner.
                if not flags & os.O_EXCL:
                    raise FileNotFoundError(errno.ENOENT, 'concurrent create')
            return real_open(name, flags, mode, dir_fd=dir_fd)

        store = self.store()
        with patch.object(os, 'open', competing_open):
            self.assertEqual(store.open(self.project), {})
        self.assertTrue(os.path.samestat(winner[0], (self.folder / 'recent.lock').stat()))
        self.assertEqual(self.store().open(self.project), {})
        self.assertEqual(store.recent()[0]['slots'], [1, 2])

    @unittest.skipUnless(os.name == 'posix', 'Requires flock')
    def test_unexpected_flock_error_is_not_a_busy_slot_or_public_diagnostic(self):
        import fcntl
        store = self.store()
        held = self.store()
        held.open(self.project)
        flock = fcntl.flock
        gate = (self.folder / 'recent.lock').stat()

        def fail_slot(fd, flags):
            if os.path.samestat(gate, os.fstat(fd)):
                return flock(fd, flags)
            raise OSError(errno.EIO, 'private diagnostic')

        with patch.object(fcntl, 'flock', fail_slot), self.assertRaises(ProjectError) as error:
            store.open(self.project)
        self.assertEqual(str(error.exception), workspace_store._BAD)
        self.assertIsNone(error.exception.__context__)
        self.assertEqual(held.recent()[0]['slots'], [1])

    def saved(self):
        store = self.store()
        store.open(self.project)
        store.save(self.snapshot)
        return store, next(self.folder.glob('*.1.json'))

    def test_normal_project_edits_are_not_an_identity_change_but_recreation_is(self):
        store, _ = self.saved()
        item = store.recent()[0]
        file = self.project.root / 'notes.txt'
        file.write_text('example')
        self.assertEqual(store.resolve(item['id']).root, self.project.root)
        file.unlink()
        self.project.root.rmdir()
        self.project.root.mkdir()
        with self.assertRaises(ProjectError):
            store.resolve(item['id'])
        with self.assertRaises(ProjectError):
            store.save({})
        store.close()
        self.assertEqual(store.open(Project(self.project.root)), {})

    def test_store_refuses_profile_replacement_even_with_the_same_config_and_storage(self):
        store, _ = self.saved()
        store.close()  # Windows refuses to move directories with active handles.
        old = self.profile.rename(self.user / 'Old')
        self.profile.mkdir(mode=0o700)
        for file in old.iterdir():
            file.rename(self.profile / file.name)
        with self.assertRaises(ProjectError):
            store.recent()
        with self.assertRaises(ProjectError):
            self.store().recent()

    def test_catalog_entry_cannot_redirect_an_existing_id_to_another_valid_directory(self):
        store, _ = self.saved()
        store.close()
        index = self.folder / 'recent.json'
        data = json.loads(index.read_bytes())
        other = self.make_project('Never selected')
        entry = data['recent'][0]
        entry.update(path=str(other.root), identity=workspace_store._root(other))
        index.write_text(json.dumps(data))
        with self.assertRaises(ProjectError):
            store.resolve(entry['id'])

    @unittest.skipUnless(os.name == 'posix', 'Requires POSIX permissions and symlinks')
    def test_linked_project_ancestors_and_storage_are_never_followed(self):
        store, saved = self.saved()
        target = store.recent()[0]['id']
        old = self.project.root.rename(self.user / 'Elsewhere')
        self.project.root.symlink_to(old, target_is_directory=True)
        with self.assertRaises(ProjectError):
            store.resolve(target)
        with self.assertRaises(ProjectError):
            store.save({})
        store.close()
        self.project.root.unlink()
        old.rename(self.project.root)
        for path in (saved, saved.with_suffix('.lock'), self.folder / 'recent.json', self.folder / 'recent.lock',
                     self.folder, self.profile):
            with self.subTest(path=path.name):
                moved = path.rename(self.user / 'unrelated')
                path.symlink_to(moved, target_is_directory=moved.is_dir())
                with self.assertRaises(ProjectError):
                    self.store().open(self.project)
                with self.assertRaises(ProjectError):
                    store.forget(target)
                path.unlink()
                moved.rename(path)
        self.assertEqual(store.open(self.project), self.snapshot)

    @unittest.skipUnless(os.name == 'posix', 'Requires POSIX permissions')
    def test_world_readable_or_hardlinked_records_and_insecure_directories_are_refused(self):
        store, saved = self.saved()
        store.close()
        for path in (saved, saved.with_suffix('.lock'), self.folder / 'recent.json', self.folder / 'recent.lock'):
            with self.subTest(path=path.name):
                path.chmod(0o644)
                with self.assertRaises(ProjectError):
                    store.open(self.project)
                path.chmod(0o600)
                alias = self.user / 'alias'
                alias.hardlink_to(path)
                with self.assertRaises(ProjectError):
                    store.open(self.project)
                alias.unlink()
        for directory in (self.folder, self.profile):
            directory.chmod(0o755)
            with self.assertRaises(ProjectError):
                store.open(self.project)
            directory.chmod(0o700)

    def test_failed_save_preserves_previous_bytes_and_exposes_no_diagnostics(self):
        import traceback
        store, saved = self.saved()
        before = saved.read_bytes()
        for call in ('fsync', 'replace'):
            with patch.object(os, call, side_effect=OSError('private diagnostic')), self.assertRaises(ProjectError) as err:
                store.save({'chat': {'draft': 'new'}})
            self.assertNotIn('private', str(err.exception))
            self.assertNotIn('private diagnostic', ''.join(traceback.format_exception(err.exception)))
            self.assertEqual(saved.read_bytes(), before)
            self.assertEqual(list(self.folder.glob('.suite-*')), [])
        store.save({'view': {'done': True}})
        store.close()
        self.assertEqual(store.open(self.project), {'view': {'done': True}})

    def test_competing_stage_is_never_opened_for_writing_or_removed(self):
        store, saved = self.saved()
        before = saved.read_bytes()
        open_fd = workspace_store._open_fd
        stages = []

        def collide(folder, name, *, writable, new):
            if name.startswith('.suite-') and new:
                with os.fdopen(open_fd(folder, name, writable=True, new=True), 'wb') as stream:
                    stream.write(b'competing stage')
                stages.append(self.folder / name)
            return open_fd(folder, name, writable=writable, new=new)

        with patch.object(workspace_store, '_open_fd', collide), self.assertRaises(ProjectError):
            store.save({'view': {'new': True}})
        self.assertEqual([path.read_bytes() for path in stages], [b'competing stage'])
        self.assertEqual(saved.read_bytes(), before)
        store.save(self.snapshot)

    def test_failed_catalog_commit_during_forget_does_not_destroy_conversations(self):
        store, saved = self.saved()
        store.close()
        target = store.recent()[0]['id']
        with patch.object(os, 'replace', side_effect=OSError), self.assertRaises(ProjectError):
            store.forget(target)
        self.assertTrue(saved.exists())
        self.assertEqual(store.open(store.resolve(target)), self.snapshot)

    def test_corrupt_snapshot_never_becomes_an_empty_overwriting_window(self):
        store, saved = self.saved()
        store.close()
        original = saved.read_bytes()
        for raw in (b'{', b'', b'{}', b'\xff', b'x' * (4 * 1024 * 1024 + 1),
                    original.replace(b'0.5', b'1e500'), original.replace(b'0.5', b'NaN'),
                    original.replace(b'"view":', b'"view": {}, "view":')):
            saved.write_bytes(raw)
            with self.assertRaises(ProjectError):
                store.open(self.project)
            with self.assertRaises(ProjectError):
                store.save({})
            self.assertEqual(saved.read_bytes(), raw)
        saved.write_bytes(original)
        self.assertEqual(store.open(self.project), self.snapshot)

    def test_stale_snapshot_is_not_clobbered_even_if_it_changed_while_staging(self):
        store, saved = self.saved()
        fsync = os.fsync

        def intervening_write(fd):
            fsync(fd)
            saved.write_bytes(b'other writer')

        with patch.object(os, 'fsync', intervening_write), self.assertRaises(ProjectError):
            store.save({})
        self.assertEqual(saved.read_bytes(), b'other writer')

    def test_open_does_not_release_chats_if_project_changes_during_catalog_commit(self):
        store, _ = self.saved()
        store.close()
        replace = os.replace

        def replace_project(*args, **kwargs):
            replace(*args, **kwargs)
            self.project.root.rename(self.user / 'old')
            self.project.root.mkdir()

        with patch.object(os, 'replace', replace_project), self.assertRaises(ProjectError):
            store.open(self.project)
        self.assertIsNone(store.slot)
        self.assertEqual(store.open(Project(self.project.root)), {})

    def test_recent_checks_profile_is_still_current_after_read(self):
        store, _ = self.saved()
        read = workspace_store._read

        def switch(*args):
            result = read(*args)
            os.environ['DEVTONIC_SUITE_PROFILE'] = 'other'
            return result

        with patch.object(workspace_store, '_read', switch), self.assertRaises(ProjectError):
            store.recent()

    @unittest.skipUnless(os.name == 'posix', 'Windows locks prevent rename')
    def test_lock_replacement_while_staging_is_a_conflict_not_an_unlocked_save(self):
        store, saved = self.saved()
        original = saved.read_bytes()
        fsync = os.fsync
        for lock in (self.folder / 'recent.lock', saved.with_suffix('.lock')):
            def replace_lock(fd):
                fsync(fd)
                lock.rename(self.user / 'moved')
                lock.touch(mode=0o600)

            with self.subTest(lock=lock.name), patch.object(os, 'fsync', replace_lock), self.assertRaises(ProjectError):
                store.save({})
            self.assertEqual(saved.read_bytes(), original)
            (self.user / 'moved').replace(lock)

    @unittest.skipUnless(os.name == 'posix', 'Requires directory handles')
    def test_first_directory_creation_cannot_be_redirected_into_the_project(self):
        store = self.store()
        mkdir = os.mkdir

        def swap(*args, **kwargs):
            self.profile.rename(self.user / 'old')
            self.profile.symlink_to(self.project.root, target_is_directory=True)
            return mkdir(*args, **kwargs)

        with patch.object(os, 'mkdir', swap), self.assertRaises(ProjectError):
            store.open(self.project)
        self.assertEqual(list(self.project.root.iterdir()), [])

    def test_stale_configuration_does_not_authorize_profile_operations(self):
        store, saved = self.saved()
        old = saved.read_bytes()
        config = self.profile / 'config.yaml'
        config.write_bytes(config.read_bytes() + b'\n')
        for action in (store.recent, lambda: store.save({}), lambda: self.store().open(self.project)):
            with self.assertRaises(ProjectError):
                action()
        self.assertEqual(saved.read_bytes(), old)

    def test_private_snapshot_from_another_slot_cannot_be_swapped_in(self):
        first, saved = self.saved()
        second = self.store()
        second.open(self.project)
        second.save({'view': {'other': 2}})
        first.close()
        second.close()
        saved.write_bytes(next(self.folder.glob('*.2.json')).read_bytes())
        with self.assertRaises(ProjectError):
            first.open(self.project)

    def test_save_checks_exact_readback_and_will_not_overwrite_tampering(self):
        store, saved = self.saved()
        replace = os.replace

        def alter_after_replace(*args, **kwargs):
            replace(*args, **kwargs)
            saved.write_bytes(saved.read_bytes() + b'\n')

        with patch.object(os, 'replace', alter_after_replace), self.assertRaises(ProjectError):
            store.save({'view': {'tab': 5}})
        with self.assertRaises(ProjectError):
            store.save({'view': {'tab': 6}})

    @unittest.skipUnless(sys.platform == 'linux', 'Descriptor ACL check')
    def test_unverifiable_staging_permissions_fail_before_any_snapshot_bytes_are_written(self):
        store, saved = self.saved()
        sizes = []

        def inherited_acl(fd):
            if Path(os.readlink(f'/proc/self/fd/{fd}')).name.startswith('.suite-'):
                sizes.append(os.fstat(fd).st_size)
                return ['system.posix_acl_access']
            return []

        with patch.object(os, 'listxattr', inherited_acl), self.assertRaises(ProjectError):
            store.save({})
        self.assertEqual(sizes, [0])
        self.assertEqual(list(self.folder.glob('.suite-*')), [])
        self.assertTrue(saved.exists())

    def test_windows_descriptor_policy_accepts_only_owner_and_system_access(self):
        owner = 'S-1-5-21-1-2-3-1001'
        descriptor = f'O:{owner}D:AI(A;ID;FA;;;SY)(A;ID;FA;;;BA)(A;ID;FA;;;{owner})'
        self.assertTrue(workspace_store._private_dacl(descriptor))
        self.assertTrue(workspace_store._private_dacl(f'O:{owner}D:P(A;;FA;;;OW)'))
        for other in ('WD', 'BU', 'AU', 'S-1-5-21-1-2-3-1002'):
            self.assertFalse(workspace_store._private_dacl(descriptor + f'(A;ID;FR;;;{other})'))
        for invalid in ('', 'D:NO_ACCESS_CONTROL', f'O:{owner}D:', f'O:{owner}D:NO_ACCESS_CONTROL'):
            self.assertFalse(workspace_store._private_dacl(invalid))

    @unittest.skipUnless(os.name == 'nt', 'Requires Windows security descriptors')
    def test_windows_created_files_have_protected_owner_acl_and_never_repair_existing_grants(self):
        import re
        import subprocess
        icacls = Path(os.environ['SYSTEMROOT']) / 'System32' / 'icacls.exe'
        self.folder.mkdir(mode=0o700)
        # Deliberately give this disposable parent an inheritable Everyone grant.
        subprocess.run([icacls, self.folder, '/grant', '*S-1-1-0:(OI)(CI)R'], check=True, capture_output=True)
        with patch.object(workspace_store, '_private_dacl', wraps=workspace_store._private_dacl) as check:
            store, saved = self.saved()
            store.close()
            self.assertEqual(store.open(self.project), self.snapshot)
            self.assertTrue(check.called)
            for call in check.call_args_list:
                self.assertTrue(re.fullmatch(r'O:([^()]+)D:P[AIR]*\(A;;FA;;;\1\)', call.args[0]))
        store.close()
        before = saved.read_bytes()
        subprocess.run([icacls, saved, '/grant', '*S-1-1-0:R'], check=True, capture_output=True)
        for _ in range(2):
            with self.assertRaises(ProjectError):
                store.open(self.project)
        self.assertEqual(saved.read_bytes(), before)

    def test_mac_permissions_refuse_extended_acls_and_unknown_errors(self):
        with patch.object(sys, 'platform', 'darwin'), patch('ctypes.CDLL') as library, \
                patch('ctypes.get_errno', return_value=errno.ENOENT) as error:
            api = library.return_value
            api.acl_get_fd_np.return_value = None
            workspace_store._check_acl(12)
            api.acl_get_fd_np.assert_called_once_with(12, 0x100)
            error.return_value = errno.EACCES
            with self.assertRaises(ProjectError):
                workspace_store._check_acl(12)
            api.acl_get_fd_np.return_value = 1234
            with self.assertRaises(ProjectError):
                workspace_store._check_acl(12)
            api.acl_free.assert_called_once()
