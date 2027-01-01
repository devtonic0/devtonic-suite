"""Only disposable native projects and Suite profiles, including in spawned windows."""
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtonic_suite import home, workspace_store
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.tool_permissions import ToolPermissions


_ROUTE = ('example-provider', 'example-org/model-one')
_ARGV = ['/example/bin/python3', '-m', 'pytest', '-q']


def _other_window(user, root, pipe):
    with pipe, patch.object(Path, 'home', return_value=user):
        home.initialize()
        project, rules = Project(root), ToolPermissions()
        pipe.send(rules.count(project))
        rules.remember(project, *_ROUTE, pipe.recv())
        pipe.send(True)
        if pipe.recv() == 'clear':
            rules.clear(project)


class ToolPermissionsTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        required = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, required, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.profile = home.initialize()
        self.folder = self.profile / 'tool-permissions'
        self.project = self.make_project('First project')
        self.rules = ToolPermissions()

    def make_project(self, name):
        root = self.user / name
        root.mkdir()
        return Project(root)

    def test_nonterminal_grants_are_independent_and_exact_except_for_preview_text(self):
        p = self.project
        for kind in ('read', 'worker_status', 'edit', 'output', 'context'):
            self.assertFalse(self.rules.allows(p, *_ROUTE, kind))
            self.rules.remember(p, *_ROUTE, kind, 'sensitive preview')
            self.rules.remember(p, *_ROUTE, kind, 'different preview')
            self.assertTrue(ToolPermissions().allows(Project(p.root), *_ROUTE, kind))
            self.assertFalse(self.rules.allows(p, _ROUTE[0].upper(), _ROUTE[1], kind))
            self.assertFalse(self.rules.allows(p, _ROUTE[0], _ROUTE[1] + '-other', kind))
        self.assertEqual(self.rules.count(p), 5)
        self.assertFalse(self.rules.allows(p, *_ROUTE, 'terminal', json.dumps(_ARGV)))
        self.assertFalse((self.profile / 'workspaces').exists())
        self.assertEqual(list(p.root.iterdir()), [])
        for file in self.folder.iterdir():
            self.assertNotIn(b'sensitive preview', file.read_bytes())

    def test_terminal_only_matches_exact_argv_and_never_writes_command_destination_or_root(self):
        p, detail = self.project, json.dumps(_ARGV)
        self.rules.remember(p, *_ROUTE, 'terminal', detail)
        self.assertTrue(ToolPermissions().allows(p, *_ROUTE, 'terminal', detail))
        for argv in (_ARGV[:-1], _ARGV + ['tests'], ['/other/python3', *_ARGV[1:]],
                     [_ARGV[0], '-m pytest', '-q'], [*_ARGV[:-1], '-v']):
            self.assertFalse(self.rules.allows(p, *_ROUTE, 'terminal', json.dumps(argv)))
        self.assertFalse(self.rules.allows(p, *_ROUTE, 'output', detail))
        self.assertFalse(self.rules.allows(p, 'another', _ROUTE[1], 'terminal', detail))
        for file in self.folder.iterdir():
            for text in (p.root.name, str(self.user), *_ROUTE, 'pytest', 'python3'):
                self.assertNotIn(text.encode(), file.name.encode() + file.read_bytes())

    def test_no_wildcard_empty_or_malformed_grants_even_in_full_access(self):
        p = self.project
        self.rules.set_full_access(p, True)
        for detail in ('', '*', 'pytest -q', '[]', '["*"]', '["git", false]', '["git", "\\u0000"]',
                       '["git", "*"]', '[["git"]]', '{}', None, _ARGV):
            with self.subTest(detail=detail):
                self.assertFalse(self.rules.allows(p, *_ROUTE, 'terminal', detail))
                with self.assertRaises(ProjectError):
                    self.rules.remember(p, *_ROUTE, 'terminal', detail)
        for args in ((*_ROUTE, '*'), (*_ROUTE, 'new-tool'), (*_ROUTE, []), ('', 'model', 'read'),
                     ('provider', '', 'edit'), ('*', '*', 'context'), ('provider', None, 'output')):
            self.assertFalse(self.rules.allows(p, *args))
            with self.assertRaises(ProjectError):
                self.rules.remember(p, *args)
        with self.assertRaises(ProjectError):
            self.rules.set_full_access(p, 1)
        self.assertEqual(self.rules.count(p), 0)

    def test_full_access_is_only_for_this_window_and_project_never_an_always_grant(self):
        p, other = self.project, self.make_project('Other')
        self.rules.remember(p, *_ROUTE, 'read')
        self.rules.set_full_access(p, True)
        self.assertTrue(self.rules.full_access(Project(p.root)))
        self.assertFalse(self.rules.full_access(other))
        self.assertFalse(ToolPermissions().full_access(p))
        for kind in ('read', 'worker_status', 'edit', 'terminal', 'output', 'context'):
            request = ('another', 'model', kind, json.dumps(_ARGV))
            self.assertTrue(self.rules.allows(p, *request))
            self.assertFalse(self.rules.allows(other, *request))
            self.assertFalse(ToolPermissions().allows(p, *request))
        self.rules.set_full_access(None, False)
        self.assertFalse(self.rules.full_access(p))
        self.assertFalse(self.rules.allows(p, *_ROUTE, 'edit'))
        self.assertTrue(self.rules.allows(p, *_ROUTE, 'read'))
        self.assertEqual(self.rules.count(p), 1)

    def test_clear_is_project_scoped_and_other_windows_see_revocation(self):
        p, other = self.project, self.make_project('Other')
        self.rules.remember(p, *_ROUTE, 'read')
        self.rules.remember(p, 'second', 'model', 'edit')
        self.rules.remember(other, *_ROUTE, 'read')
        window = ToolPermissions()
        self.assertEqual(window.count(p), 2)
        window.clear(p)
        self.assertFalse(self.rules.allows(p, *_ROUTE, 'read'))
        self.assertEqual(self.rules.count(p), 0)
        self.rules.clear(p)
        self.assertTrue(window.allows(other, *_ROUTE, 'read'))

    def test_root_path_identity_and_birth_must_match_even_for_full_access(self):
        p = self.project
        self.rules.remember(p, *_ROUTE, 'read')
        self.rules.set_full_access(p, True)
        (p.root / 'ordinary.txt').touch()
        self.assertTrue(ToolPermissions().allows(p, *_ROUTE, 'read'))
        with patch.object(workspace_store, '_birth', return_value=123):
            self.assertFalse(self.rules.full_access(p))
            self.assertFalse(self.rules.allows(p, *_ROUTE, 'read'))
        moved = Project(p.root.rename(self.user / 'Moved'))
        replacement = self.make_project(p.root.name)
        for other in (moved, replacement):
            self.assertFalse(self.rules.full_access(other))
            self.assertFalse(self.rules.allows(other, *_ROUTE, 'read'))
        for action in (self.rules.full_access, self.rules.clear, self.rules.count):
            with self.assertRaises(ProjectError):
                action(p)
        with self.assertRaises(ProjectError):
            self.rules.allows(p, *_ROUTE, 'read')
        self.rules.set_full_access(None, False)

    def test_profile_switch_and_stale_configuration_fail_closed_but_can_always_drop_full_access(self):
        p = self.project
        self.rules.remember(p, *_ROUTE, 'edit')
        self.rules.set_full_access(p, True)
        (self.profile / 'accounts' / 'second').mkdir(parents=True)
        with patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='second'):
            home.initialize()
            self.assertFalse(ToolPermissions().allows(p, *_ROUTE, 'edit'))
            with self.assertRaises(ProjectError):
                self.rules.allows(p, *_ROUTE, 'edit')
            with self.assertRaises(ProjectError):
                self.rules.full_access(p)
            self.rules.set_full_access(None, False)
        home.initialize()
        self.assertFalse(self.rules.full_access(p))
        self.assertTrue(self.rules.allows(p, *_ROUTE, 'edit'))
        self.rules.set_full_access(p, True)
        config = self.profile / 'config.yaml'
        config.write_bytes(config.read_bytes() + b'\n')
        with self.assertRaises(ProjectError):
            self.rules.allows(p, *_ROUTE, 'edit')
        self.rules.set_full_access(None, False)

    def test_runtime_home_must_still_be_bound_to_the_same_profile(self):
        p = self.project
        self.rules.set_full_access(p, True)
        with patch.dict(os.environ, HERMES_HOME=str(self.user / 'other')):
            with self.assertRaises(ProjectError):
                self.rules.allows(p, *_ROUTE, 'read')
            with self.assertRaises(ProjectError):
                self.rules.remember(p, *_ROUTE, 'edit')
        self.assertEqual(self.rules.count(p), 0)

    def test_disable_wins_even_while_enabling_or_checking_full_access(self):
        read = workspace_store._read

        def disable(*args):
            self.rules.set_full_access(None, False)
            return read(*args)

        with patch.object(workspace_store, '_read', disable):
            self.rules.set_full_access(self.project, True)
        self.assertFalse(self.rules.full_access(self.project))
        self.rules.set_full_access(self.project, True)
        with patch.object(workspace_store, '_read', disable):
            self.assertFalse(self.rules.allows(self.project, *_ROUTE, 'edit'))

    def test_missing_root_birth_is_not_a_stable_permission_identity(self):
        with patch.object(workspace_store, '_birth', return_value=0):
            with self.assertRaises(ProjectError):
                self.rules.remember(self.project, *_ROUTE, 'read')
            with self.assertRaises(ProjectError):
                self.rules.set_full_access(self.project, True)

    def test_concurrent_process_grants_merge_and_clear_is_seen_without_restart(self):
        ctx = multiprocessing.get_context('spawn')
        windows = []
        for _ in range(2):
            pipe, end = ctx.Pipe()
            self.addCleanup(pipe.close)
            child = ctx.Process(target=_other_window, args=(self.user, self.project.root, end))
            child.start()
            self.addCleanup(child.join, 10)
            self.addCleanup(lambda process=child: process.kill() if process.is_alive() else None)
            end.close()
            windows.append((pipe, child))
        for pipe, _ in windows:
            self.assertTrue(pipe.poll(15))
            self.assertEqual(pipe.recv(), 0)
        for (pipe, _), kind in zip(windows, ('read', 'edit')):
            pipe.send(kind)
        for pipe, _ in windows:
            self.assertTrue(pipe.poll(15))
            self.assertIs(pipe.recv(), True)
        self.assertEqual(self.rules.count(self.project), 2)
        for (pipe, child), action in zip(windows, ('clear', 'close')):
            pipe.send(action)
            child.join(10)
            self.assertEqual(child.exitcode, 0)
        self.assertEqual(self.rules.count(self.project), 0)

    def test_invalid_storage_cannot_authorize_or_be_silently_replaced(self):
        p = self.project
        self.rules.remember(p, *_ROUTE, 'read')
        self.rules.set_full_access(p, True)
        path, = self.folder.glob('*.json')
        original = path.read_bytes()
        data = json.loads(original)
        forged = dict(data, grants=[*data['grants'], 'a' * 64])
        for bad in (b'', b'{', b'{}', b'\xff', b'x' * (1024 * 1024), original + b' ',
                    b'{"grants":[],' + original[1:], json.dumps(forged, separators=(',', ':')).encode()):
            path.write_bytes(bad)
            with self.assertRaises(ProjectError):
                self.rules.allows(p, *_ROUTE, 'read')
            with self.assertRaises(ProjectError):
                ToolPermissions().remember(p, *_ROUTE, 'output')
            with self.assertRaises(ProjectError):
                self.rules.clear(p)
            self.assertEqual(path.read_bytes(), bad)

    def test_grants_cannot_be_moved_to_a_different_project_or_replayed_after_clear(self):
        p, other = self.project, self.make_project('Other')
        self.rules.remember(p, *_ROUTE, 'edit')
        path, = self.folder.glob('*.json')
        original = path.read_bytes()
        self.rules.remember(other, *_ROUTE, 'read')
        second, = set(self.folder.glob('*.json')) - {path}
        second.write_bytes(original)
        with self.assertRaises(ProjectError):
            ToolPermissions().allows(other, *_ROUTE, 'edit')
        self.rules.clear(p)
        self.rules.remember(p, *_ROUTE, 'context')
        path.write_bytes(original)
        with self.assertRaises(ProjectError):
            self.rules.allows(p, *_ROUTE, 'edit')

    def test_replaced_key_file_is_not_trusted_even_with_identical_bytes(self):
        p = self.project
        self.rules.remember(p, *_ROUTE, 'edit')
        key, = self.folder.glob('*.key')
        original = key.rename(self.user / 'previous')
        key.touch(mode=0o600)
        key.write_bytes(original.read_bytes())
        with self.assertRaises(ProjectError):
            ToolPermissions().allows(p, *_ROUTE, 'edit')

    @unittest.skipUnless(os.name == 'posix', 'POSIX modes, symlinks and hard links')
    def test_links_and_insecure_permissions_are_refused_including_gate_and_parents(self):
        p = self.project
        self.rules.remember(p, *_ROUTE, 'read')
        for path in (*self.folder.iterdir(), self.folder, self.profile, p.root):
            with self.subTest(name=path.name):
                moved = path.rename(self.user / 'unrelated')
                path.symlink_to(moved, target_is_directory=moved.is_dir())
                with self.assertRaises(ProjectError):
                    ToolPermissions().allows(p, *_ROUTE, 'read')
                path.unlink()
                moved.rename(path)
                if path == p.root:
                    continue
                mode = 0o700 if path.is_dir() else 0o600
                self.assertEqual(path.stat().st_mode & 0o777, mode)
                path.chmod(mode | 0o044)
                with self.assertRaises(ProjectError):
                    self.rules.clear(p)
                path.chmod(mode)
                if path.is_file():
                    moved.hardlink_to(path)
                    with self.assertRaises(ProjectError):
                        self.rules.count(p)
                    moved.unlink()
        self.assertTrue(self.rules.allows(p, *_ROUTE, 'read'))

    def test_failed_publish_preserves_grants_and_does_not_leak_system_diagnostics(self):
        p = self.project
        self.rules.remember(p, *_ROUTE, 'read')
        for operation in ('replace', 'fsync'):
            with patch.object(os, operation, side_effect=OSError('sensitive text')), self.assertRaises(ProjectError) as err:
                self.rules.remember(p, *_ROUTE, 'edit')
            self.assertNotIn('sensitive text', str(err.exception))
            self.assertTrue(self.rules.allows(p, *_ROUTE, 'read'))
            self.assertFalse(self.rules.allows(p, *_ROUTE, 'edit'))
            self.assertEqual(list(self.folder.glob('.suite-*')), [])

    def test_project_change_while_staging_prevents_publication(self):
        p = self.project
        self.rules.remember(p, *_ROUTE, 'read')
        path, = self.folder.glob('*.json')
        before = path.read_bytes()
        fsync = os.fsync

        def swap(fd):
            fsync(fd)
            p.root.rename(self.user / 'Moved')
            p.root.mkdir()

        with patch.object(os, 'fsync', swap), self.assertRaises(ProjectError):
            self.rules.remember(p, *_ROUTE, 'edit')
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(self.rules.allows(Project(p.root), *_ROUTE, 'edit'))
