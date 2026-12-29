"""High-impact operations require an exact, visible local consent scope."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import project_command as commands
from devtonic_suite.project import Project
from devtonic_suite.project_tools import ProjectTools


class RiskPromptTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        root = user / 'fixture'
        root.mkdir()
        (root / 'src').mkdir()
        (root / 'src/main.py').write_text('local draft\n', encoding='utf-8')
        self.calls = []
        self.tools = ProjectTools(Project(root), lambda *args: self.calls.append(args) or False, Event())

    def test_risky_requests_show_the_effect_and_exact_arguments_before_any_execution(self):
        tools = ProjectTools(self.tools.project, lambda *args: self.calls.append(args) or args[0] == 'read', Event())
        with patch('devtonic_suite.project_command._run') as run, \
                patch('devtonic_suite.project_command._versions', return_value=()), \
                patch('devtonic_suite.project_command._WINDOWS', False), \
                patch('devtonic_suite.project_command._waitid', return_value=True), \
                patch('devtonic_suite.project_command.shutil.which', return_value=shutil.which('git')):
            if os.name != 'posix' or not shutil.which('git'):
                self.skipTest('POSIX resolver')
            for command, warning, last in [('npm ci', 'node_modules', 'ci'),
                                           ('git restore -- src/main.py', 'discard', 'src/main.py')]:
                with self.subTest(command=command):
                    self.calls.clear()
                    self.assertFalse(tools.call('terminal', {'command': command})['ok'])
                    kinds = ['terminal'] if command == 'npm ci' else ['read', 'terminal']
                    self.assertEqual([call[0] for call in self.calls], kinds)
                    kind, summary, detail = self.calls[-1]
                    self.assertEqual(kind, 'terminal')
                    self.assertIn(warning, summary.lower())
                    self.assertEqual(json.loads(detail)[-1], last)
                    self.assertIn(command, summary)
            run.assert_not_called()

    def test_restore_rejects_invalid_or_private_paths_before_consent(self):
        for path in ('.', '../file', './file', 'src//file', 'src/../file', 'src/*', ':(glob)src', '.env',
                     '-n', 'one two', 'x\ny', 'file;ls', 'src/', '.git/config', '/tmp/file', 'src\\file'):
            result = self.tools.call('terminal', {'command': 'git restore -- ' + path})
            self.assertFalse(result['ok'])
        self.assertFalse(self.calls)

    @unittest.skipUnless(os.name == 'posix' and shutil.which('git'), 'requires Git')
    def test_restore_cannot_probe_files_after_declining_read_for_the_turn(self):
        project = self.tools.project
        (project.root / 'src/data.txt').write_text('password=fixture', encoding='utf-8')
        with patch.object(project, 'read', wraps=project.read) as read, \
                patch('devtonic_suite.project_command._run') as run:
            denied = self.tools.call('read_file', {'path': 'src/main.py'})
            self.assertIn('Permission denied', denied['error'])
            for path in ('src/main.py', 'src/missing', 'src/data.txt', 'src', 'src/main.py'):
                with self.subTest(path=path):
                    self.assertEqual(self.tools.call('terminal', {'command': 'git restore -- ' + path}), denied)
            self.assertEqual([call[0] for call in self.calls], ['read'])
            read.assert_not_called()
            run.assert_not_called()

    @unittest.skipUnless(os.name == 'posix' and shutil.which('git'), 'requires Git')
    def test_restore_asks_once_before_checking_a_directory_or_missing_file(self):
        tools = ProjectTools(self.tools.project, lambda *args: self.calls.append(args) or args[0] == 'read', Event())
        for path in ('src', 'src/missing'):
            self.assertFalse(tools.call('terminal', {'command': 'git restore -- ' + path})['ok'])
            self.assertEqual([call[0] for call in self.calls], ['read'])

    @unittest.skipUnless(os.name == 'posix' and shutil.which('git'), 'requires Git')
    def test_restore_rejects_a_changed_target_before_launch(self):
        def change(kind, *_):
            if kind == 'terminal':
                (self.tools.project.root / 'src/main.py').write_text('newer draft', encoding='utf-8')
            return True

        tools = ProjectTools(self.tools.project, change, Event())
        with patch('devtonic_suite.project_command._run') as run:
            result = tools.call('terminal', {'command': 'git restore -- src/main.py'})
            self.assertIn('changed', result['error'].lower())
            run.assert_not_called()


@unittest.skipUnless(os.name == 'posix' and shutil.which('git', path=commands._PATH), 'requires local Git')
class RestoreIndexTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.root = self.home / 'repo'
        (self.root / 'src').mkdir(parents=True)
        self.project = Project(self.root)
        self.path = 'src/main.py'
        self.file = self.root / self.path
        self.file.write_bytes(b'local draft\n')
        self.git('init', '-q', '--template=')
        self.oid = self.git('hash-object', '-w', '--stdin', data=b'staged\n').strip().decode()
        self.requests = []
        self.stopped = Event()
        self.posix = commands._posix
        self.launch = self.enterContext(patch.object(commands, '_posix', wraps=self.posix))

    def git(self, *args, data=b''):
        return subprocess.check_output([shutil.which('git', path=commands._PATH), *args], input=data,
            cwd=self.root, env=commands._environment(str(self.home), False), stderr=subprocess.PIPE, timeout=5)

    def stage(self, mode='100644', path=None, oid=None):
        self.git('update-index', '--add', '--cacheinfo', f'{mode},{oid or self.oid},{path or self.path}')

    def restore(self, decide=lambda kind: True):
        def approve(kind, summary, detail):
            self.requests.append((kind, detail, self.launch.call_count))
            return decide(kind)

        tools = ProjectTools(self.project, approve, self.stopped)
        return tools.call('terminal', {'command': 'git restore -- ' + self.path})

    def assert_blocked(self, result):
        self.assertTrue(self.file.is_file() and not self.file.is_symlink(), result)
        self.assertEqual(self.file.read_bytes(), b'local draft\n')
        self.assertFalse(any('restore' in call.args[0] for call in self.launch.call_args_list))
        self.assertFalse(result['ok'])
        self.assertEqual([r[0] for r in self.requests], ['read', 'terminal'])
        self.assertNotIn(self.oid, str(result))

    def test_indexed_subtree_cannot_replace_a_local_file(self):
        self.stage(path=self.path + '/one')
        self.stage(path=self.path + '/two')
        self.assert_blocked(self.restore())

    def test_one_descendant_still_is_not_the_requested_path(self):
        self.stage(path=self.path + '/only')
        self.assert_blocked(self.restore())

    def test_symlink_in_index_cannot_replace_a_local_file(self):
        self.stage('120000')
        self.assert_blocked(self.restore())

    def test_gitlink_in_index_is_not_a_regular_file(self):
        self.stage('160000')
        self.assert_blocked(self.restore())

    def test_unmerged_index_is_not_a_regular_file(self):
        self.git('update-index', '--index-info', data=''.join(
            f'100644 {self.oid} {stage}\t{self.path}\n' for stage in (2, 3)).encode())
        self.assert_blocked(self.restore())

    def test_changed_oid_during_permission_cannot_replace_the_draft(self):
        self.stage()
        other = self.git('hash-object', '-w', '--stdin', data=b'new staged content\n').strip().decode()

        def restage(kind):
            if kind == 'terminal':
                self.stage(oid=other)
            return True

        self.assert_blocked(self.restore(restage))
        self.launch.assert_not_called()

    def test_changes_or_stop_during_index_inspection_abort_before_restore(self):
        self.stage()
        for change in ('file', 'index', 'stop'):
            with self.subTest(change=change):
                self.launch.reset_mock()
                self.requests.clear()
                self.file.write_bytes(b'local draft\n')

                def race(argv, *args):
                    result = self.posix(argv, *args)
                    if 'ls-files' in argv:
                        if change == 'file':
                            self.file.write_bytes(b'new draft\n')
                        elif change == 'index':
                            self.stage('100755')
                        else:
                            self.stopped.set()
                    return result

                self.launch.side_effect = race
                result = self.restore()
                self.assertFalse(result['ok'], result)
                self.assertEqual(self.file.read_bytes(), b'new draft\n' if change == 'file' else b'local draft\n')
                self.assertFalse(any('restore' in call.args[0] for call in self.launch.call_args_list))

    def test_index_output_must_be_exact_complete_and_stable_including_oid(self):
        self.stage()
        entry = self.git('ls-files', '--stage', '-z', '--', self.path)
        other = self.git('hash-object', '--stdin', data=b'different').strip()
        for status, bad in [(1, entry), (0, b''), (0, entry[:-1]), (0, entry * 2),
                            (0, entry.replace(b'main', b'Main')), (0, entry.replace(b' 0\t', b' 2\t')),
                            (0, entry.replace(self.oid.encode(), other))]:
            with self.subTest(status=status, bad=bad):
                self.launch.reset_mock()
                self.requests.clear()
                self.launch.side_effect = [(0, entry), (status, bad)]
                self.assert_blocked(self.restore())
                self.assertEqual(self.launch.call_count, 2)

    def test_late_index_swap_cannot_redirect_the_already_verified_restore(self):
        self.stage()

        def swap(argv, *args):
            if 'restore' in argv:
                self.git('update-index', '--force-remove', self.path)
                self.stage(path=self.path + '/unapproved')
            return self.posix(argv, *args)

        self.launch.side_effect = swap
        result = self.restore()
        self.assertTrue(self.file.is_file(), result)
        self.assertEqual(self.file.read_bytes(), b'staged\n')
        self.assertEqual(self.git('ls-files'), b'src/main.py/unapproved\n')

    def test_windows_uses_a_separate_one_shot_job_for_each_probe_and_restore(self):
        self.stage()
        entry = self.git('ls-files', '--stage', '-z', '--', self.path)
        jobs = [Mock() for _ in range(3)]
        for job in jobs:
            job.environment.return_value = {}
            job.run.side_effect = lambda args, *_: (0, entry if 'ls-files' in args else b'')
        with patch.object(commands, '_WINDOWS', True), \
                patch('devtonic_suite.windows_command.resolve', return_value=[shutil.which('git')]), \
                patch('devtonic_suite.windows_command.WindowsJob', side_effect=jobs):
            result = self.restore()
        self.assertTrue(result['ok'], result)
        for job in jobs:
            job.run.assert_called_once()
            job.close.assert_called_once()
        self.launch.assert_not_called()

    def test_real_restore_only_after_consent_and_only_restore_output_is_shared(self):
        for mode in ('100644', '100755'):
            with self.subTest(mode=mode):
                self.stage(mode)
                self.file.write_bytes(b'local draft\n')
                self.launch.reset_mock()
                self.requests.clear()
                result = self.restore()
                self.assertTrue(result['ok'], result)
                self.assertEqual(self.file.read_bytes(), b'staged\n')
                self.assertEqual([r[0] for r in self.requests], ['read', 'terminal', 'output'])
                self.assertEqual(self.requests[1][2], 0)
                approved = json.loads(self.requests[1][1])
                self.assertEqual(approved[-4:], ['restore', '--worktree', '--', self.path])
                self.assertEqual(self.launch.call_args.args[0], approved)
                self.assertEqual(self.requests[2][1], result['output'])
                self.assertNotIn(self.oid, str((self.requests, result)))
                self.assertEqual([c.args[0] for c in self.launch.call_args_list[:-1]],
                                 [[*approved[:-4], 'ls-files', '--stage', '-z', '--', self.path]] * 2)
