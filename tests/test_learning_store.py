"""The learning library uses only disposable Suite profiles and empty project roots."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import tempfile
from threading import Barrier
from time import time
import unittest
from unittest.mock import patch

from devtonic_suite import home, project, workspace_store
from devtonic_suite.learning_store import Library, valid_request
from devtonic_suite.project import Project, ProjectError


_DEFAULTS = dict(enabled=False, globalEnabled=False, autoReview=True)
_ENTRY = dict(scope='project', kind='skill', name='test-1_a', description='Run checks',
              content='First line\n\tSecond line 🧪\n', enabled=True)
_KEY = {key: _ENTRY[key] for key in ('scope', 'kind', 'name')}


class LearningStoreTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        required = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, required, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.profile = home.initialize()
        self.folder = self.profile / 'learning'
        self.project = self.make_project('First')
        self.library = Library(self.project)
        self.initial = self.library.read()

    def make_project(self, name):
        root = self.user / name
        root.mkdir()
        return Project(root)

    def save(self, state, *, origin='user', check=None, **fields):
        args = dict(_ENTRY, revision=state['revision'], **fields)
        return self.library.apply('library.save', args, origin=origin, check=check)

    def configure(self, state, **settings):
        args = dict(_DEFAULTS, revision=state['revision'], **settings)
        return self.library.apply('library.configure', args)

    def test_bridge_accepts_only_exact_field_shapes_but_leaves_semantics_to_host(self):
        for action, fields in (('read', {}), ('save', _ENTRY), ('remove', _KEY), ('configure', _DEFAULTS)):
            name = 'library.' + action
            args = dict(fields, revision=self.initial['revision']) if fields else {}
            self.assertTrue(valid_request(name, args))
            malformed = [None, [], dict(args, origin='user')]
            for key in args:
                malformed.extend(({k: v for k, v in args.items() if k != key}, args | {key: 1}))
            for bad in malformed:
                self.assertFalse(valid_request(name, bad))
                with self.assertRaises(ProjectError):
                    self.library.apply(name, bad)
        self.assertFalse(valid_request('library.clear', {}))
        self.assertFalse(valid_request([], {}))
        self.assertEqual(self.library.apply('library.read', {}), self.initial)
        self.assertIsInstance(self.initial['revision'], str)
        self.assertTrue(self.initial['revision'])
        self.assertEqual(self.initial, dict(_DEFAULTS, revision=self.initial['revision'], entries=[]))

    def test_settings_round_trip_in_any_request_field_order(self):
        args = dict(revision=self.initial['revision'], enabled=True, autoReview=False, globalEnabled=True)
        state = self.library.apply('library.configure', args)
        self.assertEqual(Library(self.project).read(), state)

    def test_user_can_manage_both_scopes_while_off_and_reopen_exact_text(self):
        start = int(time())
        state = self.save(self.initial, enabled=False)
        row, = state['entries']
        self.assertEqual(row, dict(_ENTRY, enabled=False, updated=row['updated'], origin='user'))
        self.assertIs(type(row['updated']), int)
        self.assertLessEqual(start, row['updated'])
        self.assertLessEqual(row['updated'], int(time()))
        state = self.save(state, kind='memory')
        state = self.save(state, scope='global')
        command = '  python -m unittest\t-v  '
        state = self.save(state, kind='tool', content=command)
        state = self.save(state, content='Updated')
        self.assertEqual(Library(Project(self.project.root)).read(), state)
        self.assertEqual(len(state['entries']), 4)
        state = self.library.apply('library.remove', dict(_KEY, revision=state['revision']))
        self.assertEqual({(r['scope'], r['kind']): r['content'] for r in state['entries']},
                         {('project', 'tool'): command, ('project', 'memory'): _ENTRY['content'],
                          ('global', 'skill'): _ENTRY['content']})
        state['entries'].clear()
        self.assertEqual(len(self.library.read()['entries']), 3)
        self.assertEqual(list(self.project.root.iterdir()), [])
        self.assertEqual(set(self.profile.iterdir()), {self.folder, self.profile / 'config.yaml'})
        self.assertEqual(len(list(self.folder.glob('*.json'))), 2)

    def test_project_settings_are_local_and_either_scope_invalidates_old_snapshots(self):
        other = Library(self.make_project('Second'))
        blank = other.read()
        self.assertNotEqual(blank['revision'], self.initial['revision'])
        with self.assertRaises(ProjectError):
            self.save(blank)
        state = self.configure(self.initial, enabled=True, globalEnabled=True, autoReview=False)
        state = self.save(state)
        with self.assertRaises(ProjectError):
            self.save(self.initial, scope='global')
        self.assertEqual(other.read(), blank)
        shared = other.apply('library.save', dict(_ENTRY, revision=blank['revision'], scope='global'))
        self.assertEqual(shared, dict(_DEFAULTS, revision=shared['revision'], entries=shared['entries']))
        self.assertEqual(len(shared['entries']), 1)
        with self.assertRaises(ProjectError):
            self.configure(state)
        loaded = self.library.read()
        self.assertEqual(loaded, dict(enabled=True, globalEnabled=True, autoReview=False,
                                      revision=loaded['revision'], entries=state['entries'] + shared['entries']))
        with self.assertRaises(ProjectError):
            self.library.apply('library.remove', dict(_KEY, revision=state['revision']))

    def test_agent_and_review_can_only_save_enabled_entries_in_allowed_scopes(self):
        for origin in ('agent', 'review', 'unknown'):
            with self.assertRaises(ProjectError):
                self.save(self.initial, origin=origin)
        state = self.configure(self.initial, enabled=True, autoReview=False)
        with self.assertRaises(ProjectError):
            self.save(state, origin='review')
        with self.assertRaises(ProjectError):
            self.save(state, scope='global', origin='agent')
        state = self.configure(state, enabled=True, globalEnabled=True)
        with self.assertRaises(ProjectError):
            self.save(state, scope='global', origin='review')
        state = self.save(state, scope='global', origin='agent')
        self.assertEqual(state['entries'][0]['origin'], 'agent')
        for origin in ('agent', 'review'):
            state = self.save(state, origin=origin)
            self.assertEqual(state['entries'][0]['origin'], origin)
            for action, fields in (('read', {}), ('configure', _DEFAULTS), ('remove', _KEY),
                                   ('save', dict(_ENTRY, enabled=False))):
                args = dict(fields, revision=state['revision']) if fields else {}
                with self.assertRaises(ProjectError):
                    self.library.apply('library.' + action, args, origin=origin)
        state = self.save(state, enabled=False)
        for origin in ('agent', 'review', 'unknown'):
            with self.assertRaises(ProjectError):
                self.save(state, origin=origin, content='Cannot restore')
        self.assertEqual(self.library.read(), state)

    def test_user_maintenance_survives_agent_saves_and_reopens(self):
        state = self.configure(self.initial, enabled=True, globalEnabled=True)
        for scope in ('project', 'global'):
            state = self.save(state, scope=scope, origin='agent')
            state = self.save(state, scope=scope, content='Manual edit')
            for content in ('First approved change', 'Second approved change'):
                state = self.save(state, scope=scope, origin='agent', content=content)
                reopened = Library(Project(self.project.root)).read()
                self.assertEqual(reopened, state)
                row, = [entry for entry in reopened['entries'] if entry['scope'] == scope]
                self.assertEqual((row['content'], row['origin']), (content, 'user'))

    def test_review_cannot_directly_replace_a_user_entry(self):
        state = self.save(self.configure(self.initial, enabled=True))
        with self.assertRaises(ProjectError):
            self.save(state, origin='review', content='Automatic replacement')
        self.assertEqual(self.library.read(), state)

    def test_invalid_content_reaches_host_but_never_storage_or_errors(self):
        state = self.save(self.initial, name='9' * 64, description='d' * 160)
        for kind, limit in (('memory', 1000), ('skill', 16000), ('tool', 4096)):
            state = self.save(state, kind=kind, content='x' * limit)
            with self.assertRaises(ProjectError):
                self.save(state, kind=kind, content='x' * (limit + 1))
        private = 'npm_' + 'a' * 20
        for change in (dict(kind='script'), dict(scope='other'), dict(name=''), dict(name='NAME'),
                       dict(name='-name'), dict(name='a' * 65), dict(name='../x'), dict(description='  '),
                       dict(description='d' * 161), dict(description='x\ny'), dict(content=' \t\n'),
                       dict(content='x\ry'), dict(content='a\u202eb'), dict(content='\ud800'),
                       dict(kind='tool', content='*'), dict(kind='tool', content='cat .env'),
                       dict(name=private), dict(description=private), dict(content=private),
                       dict(content=r'password\u003dfixture'), dict(description='password:', content='fixture')):
            args = dict(_ENTRY, revision=state['revision'], **change)
            self.assertTrue(valid_request('library.save', args))
            with self.assertRaises(ProjectError) as error:
                self.library.apply('library.save', args)
            self.assertNotIn(private, str(error.exception))
            self.assertNotIn('fixture', str(error.exception))
        self.assertEqual(self.library.read(), state)

    def test_count_and_utf8_limits_are_independent_per_scope_and_do_not_evict(self):
        state = self.initial
        for i in range(64):
            state = self.save(state, name=str(i))
        with self.assertRaises(ProjectError):
            self.save(state)
        state = self.save(state, name='0', content='update at capacity')
        for i in range(4):
            state = self.save(state, name=str(i), scope='global', content='🧪' * 16000)
        with self.assertRaises(ProjectError):
            self.save(state, scope='global', content='🧪' * 16000)
        self.assertEqual(self.library.read(), state)

    def test_private_data_policy_is_reapplied_to_existing_entries_even_when_disabled(self):
        state = self.save(self.initial, enabled=False, content='now-filtered')
        with patch.object(project, '_PACKAGE_TOKEN', re.compile('now-filtered')):
            with self.assertRaises(ProjectError):
                self.library.read()
            with self.assertRaises(ProjectError):
                self.save(state, scope='global')
        self.assertEqual(self.library.read(), state)

    def test_corrupt_or_misfiled_data_is_never_returned_or_overwritten(self):
        state = self.save(self.initial)
        path, = self.folder.glob('*.json')
        raw = path.read_bytes()
        data = json.loads(raw)
        row, = data['entries']
        for corrupt in (b'', b'{', b'\xff', b'x' * (256 * 1024 + 1), b'{"entries":[],' + raw[1:],
                        dict(data, version=True), dict(data, enabled=1), dict(data, extra='x'),
                        dict(data, entries=[row, row]), dict(data, entries=[dict(row, updated=True)]),
                        dict(data, entries=[dict(row, origin='bot')]), dict(data, entries=[dict(row, extra='x')]),
                        dict(data, entries=[dict(row, content='password=fixture')])):
            bad = (corrupt if isinstance(corrupt, bytes) else
                   json.dumps(corrupt, ensure_ascii=False, separators=(',', ':')).encode())
            path.write_bytes(bad)
            with self.assertRaises(ProjectError):
                self.library.read()
            with self.assertRaises(ProjectError):
                self.save(state)
            self.assertEqual(path.read_bytes(), bad)
        path.write_bytes(raw)
        other = Library(self.make_project('Second'))
        other.apply('library.save', dict(_ENTRY, revision=other.read()['revision']))
        second, = set(self.folder.glob('*.json')) - {path}
        second.write_bytes(raw)
        with self.assertRaises(ProjectError):
            other.read()

    def test_stale_project_birth_replacement_profile_or_config_refuse_reads_and_writes(self):
        state = self.save(self.initial, scope='global')
        for birth in (0, 123):
            with patch.object(workspace_store, '_birth', return_value=birth):
                with self.assertRaises(ProjectError):
                    self.library.read()
                with self.assertRaises(ProjectError):
                    self.save(state)
                if not birth:
                    with self.assertRaises(ProjectError):
                        Library(self.project).read()
        with patch.dict(os.environ, HERMES_HOME=str(self.user / 'other')):
            with self.assertRaises(ProjectError):
                self.library.read()
        (self.profile / 'accounts' / 'second').mkdir(parents=True)
        with patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='second'):
            home.initialize()
            other = Library(self.project)
            self.assertEqual(other.read()['entries'], [])
            with self.assertRaises(ProjectError):
                other.apply('library.save', dict(_ENTRY, revision=self.initial['revision']))
            with self.assertRaises(ProjectError):
                self.library.read()
        home.initialize()
        self.assertEqual(self.library.read(), state)
        config = self.profile / 'config.yaml'
        config.write_bytes(config.read_bytes() + b'\n')
        with self.assertRaises(ProjectError):
            self.library.read()
        with self.assertRaises(ProjectError):
            self.save(state)

    def test_cancellation_rechecked_after_staging_and_before_publication(self):
        state = self.save(self.initial)
        calls = []

        def stop():
            calls.append(any(self.folder.glob('.suite-*')))
            if calls[-1]:
                raise ProjectError('Turn stopped.')

        with self.assertRaises(ProjectError):
            self.save(state, check=stop, content='Too late')
        self.assertEqual(calls, [False, True])
        self.assertEqual(self.library.read(), state)
        self.assertEqual(list(self.folder.glob('.suite-*')), [])

    def test_root_swap_during_final_check_or_read_does_not_publish_or_disclose(self):
        state = self.save(self.initial)
        path, = self.folder.glob('*.json')
        original = path.read_bytes()

        def swap():
            self.project.root.rename(self.user / 'old')
            self.project.root.mkdir()

        def guard():
            if any(self.folder.glob('.suite-*')):
                swap()

        with self.assertRaises(ProjectError):
            self.save(state, check=guard, content='changed')
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(Library(Project(self.project.root)).read()['entries'], [])
        self.project.root.rmdir()
        (self.user / 'old').rename(self.project.root)
        read = workspace_store._read

        def swap_after_read(*args):
            result = read(*args)
            if result[0] is not None:
                swap()
            return result

        with patch.object(workspace_store, '_read', swap_after_read), self.assertRaises(ProjectError):
            self.library.read()

    def test_other_scope_change_during_publication_is_a_conflict(self):
        state = self.save(self.initial, scope='global')
        path, = self.folder.glob('*.json')

        def change():
            if any(self.folder.glob('.suite-*')):
                path.write_bytes(b'changed')

        with self.assertRaises(ProjectError):
            self.save(state, check=change)
        self.assertEqual(list(self.folder.glob('*.json')), [path])
        self.assertEqual(path.read_bytes(), b'changed')

    def test_only_one_competing_window_can_publish_the_same_revision(self):
        ready = Barrier(2)

        def write(scope):
            other = Library(self.project)
            args = dict(_ENTRY, scope=scope, revision=other.read()['revision'])
            ready.wait(timeout=5)
            try:
                return other.apply('library.save', args)
            except ProjectError:
                return None

        with ThreadPoolExecutor(max_workers=2) as windows:
            saved, = filter(None, windows.map(write, ('global', 'project')))
        self.assertEqual(self.library.read(), saved)
        self.assertEqual(len(saved['entries']), 1)

    def test_failed_publish_does_not_leak_diagnostics_or_damage_prior_save(self):
        state = self.save(self.initial)
        for operation in ('replace', 'fsync'):
            with patch.object(os, operation, side_effect=OSError('fixture')), self.assertRaises(ProjectError) as err:
                self.save(state, content='new')
            self.assertNotIn('fixture', str(err.exception))
            self.assertEqual(self.library.read(), state)
            self.assertEqual(list(self.folder.glob('.suite-*')), [])

    def test_unverified_staging_acl_fails_before_writing_any_bytes(self):
        check = workspace_store._check_acl
        sizes = []

        def reject_stage(fd):
            info = os.fstat(fd)
            if any(os.path.samestat(info, p.lstat()) for p in self.folder.glob('.suite-*')):
                sizes.append(info.st_size)
                raise OSError('fixture')
            check(fd)

        with patch.object(workspace_store, '_check_acl', reject_stage), self.assertRaises(ProjectError):
            self.save(self.initial)
        self.assertEqual(sizes, [0])
        self.assertEqual(list(self.folder.glob('.suite-*')), [])
        self.assertEqual(self.library.read(), self.initial)

    @unittest.skipUnless(os.name == 'posix', 'POSIX permissions and links')
    def test_insecure_permissions_or_links_are_never_followed_or_repaired(self):
        state = self.save(self.initial)
        for path in (*self.folder.iterdir(), self.folder):
            mode = 0o700 if path.is_dir() else 0o600
            self.assertEqual(path.stat().st_mode & 0o777, mode)
            path.chmod(mode | 0o044)
            with self.assertRaises(ProjectError):
                self.save(state)
            path.chmod(mode)
            moved = path.rename(self.user / 'old')
            path.symlink_to(moved, target_is_directory=moved.is_dir())
            with self.assertRaises(ProjectError):
                self.library.read()
            path.unlink()
            moved.rename(path)
            if path.is_file():
                moved.hardlink_to(path)
                with self.assertRaises(ProjectError):
                    self.library.read()
                moved.unlink()
        self.assertEqual(self.library.read()['entries'], state['entries'])
