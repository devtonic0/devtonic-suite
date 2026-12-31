"""Read-only Git panel and inspections against disposable local repositories."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from devtonic_suite.project import Project, ProjectError


class StudioGitTests(unittest.TestCase):
    def setUp(self):
        from devtonic_suite.studio_git import GitController

        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.root = self.home / 'work'
        self.root.mkdir()
        self.panel = GitController(Project(self.root))

    def git(self, *args):
        executable = shutil.which('git')
        if not executable:
            self.skipTest('Local Git required for repository fixture')
        env = {'HOME': str(self.home), 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
               'GIT_ALLOW_PROTOCOL': '', 'GIT_TERMINAL_PROMPT': '0', 'PATH': os.defpath}
        if os.name == 'nt':
            env['SYSTEMROOT'] = os.environ['SYSTEMROOT']
        return subprocess.check_output([executable, '-c', 'user.name=Fixture', '-c', 'user.email=a@example.org',
                                        *args], cwd=self.root, env=env, stderr=subprocess.PIPE, timeout=8)

    def init(self):
        self.git('init', '-q', '-b', 'topic/test', '--template=')

    def status(self):
        data = self.panel.handle('git.status', {})
        self.assertNotIn(str(self.home), json.dumps(data))
        return data

    def diff(self, data, group, path):
        return self.panel.handle('git.diff', {'snapshot': data['snapshot'], 'group': group, 'path': path})

    def inspect(self, command):
        from devtonic_suite import project_command

        def approve(kind, summary, detail):
            self.assertEqual(kind, 'terminal')
            self.assertTrue(project_command.routine_command(self.panel.project, detail))

        code, output = project_command.run(self.panel.project, command, approve, Event(), consent_read=self.fail)
        self.assertEqual(code, 0)
        return output

    def test_inspections_detect_same_size_edit_at_the_index_timestamp(self):
        self.init()
        note = self.root / 'note'
        note.write_bytes(b'first\n')
        original = bytes.fromhex(self.git('hash-object', '-w', note.name).decode())
        note.write_bytes(b'later\n')
        stamp = 1_600_000_000_123_456_700
        os.utime(note, ns=(stamp, stamp))
        self.git('add', note.name)
        edited = bytes.fromhex(self.git('hash-object', note.name).decode())
        # Model a stat cache collision without racing the clock: retain all
        # the edited file's stat fields, but put the original blob in the index.
        index = self.root / '.git/index'
        body = index.read_bytes()[:-20].replace(edited, original)
        index.write_bytes(body + hashlib.sha1(body, usedforsecurity=False).digest())
        os.utime(index, ns=(stamp, stamp))
        before = index.read_bytes(), index.stat().st_mtime_ns
        self.assertEqual(self.git('--no-optional-locks', 'diff', '--name-only').splitlines(), [b'note'])
        for command, expected in [('git diff --name-only', 'note\n'), ('git status --short', 'AM note\n')]:
            with self.subTest(command=command):
                self.assertEqual(self.inspect(command), expected)
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)

    def test_index_timestamp_is_copied_exactly_and_rechecked_even_if_bytes_match(self):
        from devtonic_suite.studio_git import _GitView

        self.init()
        (self.root / 'note').touch()
        self.git('add', 'note')
        index = self.root / '.git/index'
        stamp = 1_600_000_000_123_456_700
        os.utime(index, ns=(stamp, stamp))
        view = _GitView(self.panel.project, self.home / 'view')
        view.check()
        with self.subTest('copy'):
            self.assertEqual((view.work / '.git/index').stat().st_mtime_ns, index.stat().st_mtime_ns)
        os.utime(index, (1, 1))
        with self.assertRaises(ProjectError):
            view.check()

    def test_unstable_or_unrepresentable_index_timestamp_refuses_inspection(self):
        from devtonic_suite.studio_git import _GitView

        self.init()
        (self.root / 'note').touch()
        self.git('add', 'note')
        index = self.root / '.git/index'
        # Sample both versions up front: Windows can deny utime while the
        # index is open. Change only the handle's observation after the read.
        previous = index.stat()
        os.utime(index, (1, 1))
        observations = iter((index.stat(), previous))
        fstat = os.fstat

        def changed_during_read(fd):
            info = fstat(fd)
            return next(observations, previous) if os.path.samestat(info, previous) else info

        with self.subTest('source changed'), patch('os.fstat', changed_during_read), self.assertRaises(ProjectError):
            _GitView(self.panel.project, self.home / 'view')
        with self.subTest('scratch lost timestamp'), patch('os.utime'), self.assertRaises(ProjectError):
            _GitView(self.panel.project, self.home / 'other')

    def test_windows_inspections_ignore_only_the_missing_execute_bit_without_loading_config(self):
        self.init()
        tool = self.root / 'tool'
        tool.write_bytes(b'plain\n')
        self.git('add', '--chmod=+x', tool.name)
        self.assertTrue(self.git('ls-files', '--stage').startswith(b'100755 '))
        # Any attempt to load project or ambient config would make Git fail.
        config = self.root / '.git/config'
        config.write_bytes(b'[invalid\n')
        with patch.dict(os.environ, GIT_CONFIG_COUNT='invalid'):
            self.assertEqual(self.inspect('git diff --name-only'), '' if os.name == 'nt' else 'tool\n')
            # Exercise the NTFS policy through the real command runner on POSIX too.
            with patch('devtonic_suite.studio_git._TRUST_FILEMODE', False):
                self.assertEqual(self.inspect('git diff --name-only'), '')
                self.assertEqual(self.inspect('git status --short'), 'A  tool\n')
                self.assertEqual([f['group'] for f in self.status()['files']], ['staged'])
                tool.write_bytes(b'edited\n')
                self.assertEqual(self.inspect('git diff --name-only'), 'tool\n')
                self.assertEqual(self.inspect('git status --short'), 'AM tool\n')
                self.assertEqual([f['group'] for f in self.status()['files']], ['staged', 'unstaged'])
        self.assertEqual(config.read_bytes(), b'[invalid\n')

    def test_separate_index_worktree_and_untracked_diffs(self):
        self.init()
        file = self.root / 'one file.txt'
        file.write_bytes(b'original\n')
        (self.root / 'gone').write_bytes(b'removed\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'baseline')
        file.write_bytes(b'in index\n')
        self.git('add', '.')
        file.write_bytes(b'on disk\n')
        (self.root / 'gone').unlink()
        (self.root / '--help').write_bytes(b'new')
        (self.root / '.gitignore').write_bytes(b'ignored\n')
        (self.root / 'ignored').write_bytes(b'not visible')
        index = self.root / '.git' / 'index'
        before = index.read_bytes(), index.stat().st_mtime_ns
        data = self.status()
        self.assertEqual(data['state'], 'ready')
        self.assertEqual(data['branch'], 'topic/test')
        self.assertFalse(data['initial'])
        self.assertCountEqual([(f['group'], f['path'], f['status']) for f in data['files']], [
            ('staged', file.name, 'M'), ('unstaged', file.name, 'M'), ('unstaged', 'gone', 'D'),
            ('untracked', '--help', '?'), ('untracked', '.gitignore', '?')])
        self.assertIn('-original\n+in index\n', self.diff(data, 'staged', file.name)['diff'])
        self.assertIn('-in index\n+on disk\n', self.diff(data, 'unstaged', file.name)['diff'])
        self.assertIn('-removed', self.diff(data, 'unstaged', 'gone')['diff'])
        self.assertIn('+new\n\\ No newline', self.diff(data, 'untracked', '--help')['diff'])
        self.assertEqual(before, (index.read_bytes(), index.stat().st_mtime_ns))
        self.assertFalse((self.root / '.git' / 'index.lock').exists())

    def test_no_project_no_git_no_parent_discovery_or_gitfile(self):
        from devtonic_suite.studio_git import GitController

        with self.assertRaises(ProjectError):
            GitController(None).handle('git.status', {})
        self.assertEqual(self.status()['state'], 'no-repo')
        self.init()
        child = self.root / 'child'
        child.mkdir()
        other = GitController(Project(child))
        with patch('subprocess.Popen') as run:
            self.assertEqual(other.handle('git.status', {})['state'], 'no-repo')
            (child / '.git').write_text('gitdir: ../.git\n')
            self.assertNotEqual(other.handle('git.status', {})['state'], 'ready')
            run.assert_not_called()
        with patch('shutil.which', return_value=None):
            self.assertEqual(self.status()['state'], 'missing-git')

    def test_initial_branch_and_strict_snapshot_actions(self):
        self.init()
        data = self.status()
        self.assertTrue(data['initial'])
        self.assertEqual(data['files'], [])
        (self.root / 'new').write_bytes(b'added\n')
        self.git('add', 'new')
        data = self.status()
        self.assertEqual(data['files'], [{'group': 'staged', 'status': 'A', 'path': 'new'}])
        self.assertIn('+added', self.diff(data, 'staged', 'new')['diff'])
        for path in ('../new', './new', 'new/', 'new\0', '/new', 'C:new', ':(glob)*', '--output=x',
                     '.git/config', 'private.key', 'unknown', False, None, [], {}):
            with self.subTest(path=path), self.assertRaises(ProjectError):
                self.diff(data, 'staged', path)
        for name, args in [('git.commit', {}), ('git.status', {'root': '.'}), ('git.diff', {}),
                           ('git.diff', None), ('git.status', []), ('git.diff', {'path': 'new'})]:
            with self.assertRaises(ProjectError):
                self.panel.handle(name, args)
        self.status()
        with self.assertRaises(ProjectError):
            self.diff(data, 'staged', 'new')

    def test_private_paths_and_content_in_all_three_versions_are_omitted(self):
        self.init()
        for name in ('credentials.json', '.env', 'past.txt', 'middle.txt', 'working.txt'):
            (self.root / name).write_bytes(b'password=fixture' if name == 'past.txt' else b'plain')
        self.git('add', '.')
        self.git('commit', '-qm', 'baseline')
        (self.root / 'past.txt').unlink()
        (self.root / 'middle.txt').write_bytes(b'token=fixture')
        self.git('add', '-A')
        for name in ('credentials.json', '.env', 'middle.txt'):
            (self.root / name).write_bytes(b'changed')
        (self.root / 'working.txt').write_bytes(b'api_key=fixture')
        (self.root / 'new.txt').write_bytes(b'Bearer fixture')
        (self.root / 'binary').write_bytes(b'\x00')
        (self.root / 'ok').write_bytes(b'visible')
        data = self.status()
        self.assertEqual(data['files'], [{'group': 'untracked', 'status': '?', 'path': 'ok'}])
        self.assertTrue(data['skipped'])
        self.assertNotIn('fixture', json.dumps(data))

    def test_review_private_paths_never_enter_snapshot_even_after_deletion(self):
        self.init()
        fixture = b'machine example.org login demo password fixture\n'
        for name in ('_netrc', 'old.NPMRC'):
            (self.root / name).write_bytes(fixture)
        self.git('add', '.')
        self.git('commit', '-qm', 'baseline')
        self.git('rm', '-q', '_netrc')
        (self.root / 'old.NPMRC').unlink()
        deleted = self.status()
        self.assertEqual(deleted['files'], [])
        self.assertTrue(deleted['skipped'])
        (self.root / 'dotenv.txt').write_bytes(fixture)
        self.git('add', 'dotenv.txt')
        (self.root / 'KubeConfig').mkdir()
        (self.root / 'KubeConfig' / 'note').write_bytes(fixture)
        (self.root / 'public').write_bytes(b'visible')
        data = self.status()
        self.assertEqual(data['files'], [{'group': 'untracked', 'status': '?', 'path': 'public'}])
        for group, path in (('staged', '_netrc'), ('unstaged', 'old.NPMRC'),
                            ('staged', 'dotenv.txt'), ('untracked', 'KubeConfig/note')):
            with self.subTest(path=path), self.assertRaises(ProjectError):
                self.diff(data, group, path)

    def test_temp_override_inside_project_is_never_probed_or_used(self):
        self.init()
        sibling = self.home / 'other'
        sibling.mkdir()
        inside = str(sibling / '..' / self.root.name / '.git')
        with patch.dict(os.environ, {'TMPDIR': inside, 'TMP': inside, 'TEMP': inside}), \
                patch.object(tempfile, 'gettempdir', side_effect=AssertionError('unsafe probe')), \
                patch.object(tempfile, 'TemporaryDirectory', side_effect=AssertionError('unsafe scratch')):
            for cached in (None, inside):
                with self.subTest(cached=cached), patch.object(tempfile, 'tempdir', cached):
                    self.assertEqual(self.status(), {'state': 'unavailable'})
        with patch.dict(os.environ, {'TMPDIR': inside, 'TEMP': str(sibling / '..'), 'TMP': inside}), \
                patch.object(tempfile, 'tempdir', None), \
                patch.object(tempfile, 'gettempdir', side_effect=AssertionError('unsafe probe')), \
                patch.object(tempfile, 'TemporaryDirectory', wraps=tempfile.TemporaryDirectory) as scratch:
            self.assertEqual(self.status()['state'], 'ready')
            self.assertEqual(Path(scratch.call_args.kwargs['dir']), self.home)

    def test_autocrlf_checkout_is_clean_but_real_edits_are_visible(self):
        self.init()
        self.git('config', 'core.autocrlf', 'true')
        note = self.root / 'note.txt'
        note.write_bytes(b'first\nsecond\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'baseline')
        note.unlink()
        self.git('checkout', '--', note.name)
        self.assertEqual(note.read_bytes(), b'first\r\nsecond\r\n')
        self.assertEqual(self.git('status', '--porcelain'), b'')
        self.assertEqual(self.status()['files'], [])
        note.write_bytes(b'first\r\nstaged\r\n')
        self.git('add', note.name)
        self.assertEqual(self.status()['files'], [{'group': 'staged', 'path': note.name, 'status': 'M'}])
        note.write_bytes(b'first\r\nstaged')
        self.assertIn('No newline at end of file', self.diff(self.status(), 'unstaged', note.name)['diff'])
        note.write_bytes(b'first\r\nworking\r\n')
        data = self.status()
        self.assertIn('-staged\n+working\n', self.diff(data, 'unstaged', note.name)['diff'])

    def test_missing_skip_worktree_entries_keep_only_real_staged_edits(self):
        self.init()
        for name in ('clean', 'edited', 'deleted'):
            (self.root / name).write_bytes(b'baseline\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'baseline')
        (self.root / 'edited').write_bytes(b'staged\n')
        self.git('add', 'edited')
        self.git('update-index', '--skip-worktree', 'clean', 'edited')
        for name in ('clean', 'edited', 'deleted'):
            (self.root / name).unlink()
        data = self.status()
        self.assertCountEqual(data['files'], [
            {'group': 'staged', 'path': 'edited', 'status': 'M'},
            {'group': 'unstaged', 'path': 'deleted', 'status': 'D'}])
        self.assertIn('-baseline\n+staged\n', self.diff(data, 'staged', 'edited')['diff'])

    def test_snapshot_rejected_if_head_ref_or_index_changed_during_build(self):
        from devtonic_suite.studio_git import _Reader

        self.init()
        (self.root / 'note').write_bytes(b'baseline\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'baseline')
        self.git('commit', '--allow-empty', '-qm', 'second')
        self.git('branch', 'other')
        (self.root / 'note').write_bytes(b'working\n')
        changes = _Reader.changes

        def race(reader, commit):
            yield from changes(reader, commit)
            self.git(*command)

        for command in (('symbolic-ref', 'HEAD', 'refs/heads/other'),
                        ('update-ref', 'refs/heads/other', 'HEAD^'), ('add', 'note')):
            with self.subTest(command=command):
                previous = self.status()
                self.assertIn('+working', self.diff(previous, 'unstaged', 'note')['diff'])
                with patch.object(_Reader, 'changes', race):
                    self.assertEqual(self.status(), {'state': 'unavailable'})
                with self.assertRaises(ProjectError):
                    self.diff(previous, 'unstaged', 'note')

    def test_no_repo_commands_config_or_ambient_environment(self):
        self.init()
        (self.root / 'note').write_bytes(b'old\n')
        self.git('add', 'note')
        self.git('commit', '-qm', 'baseline')
        (self.root / 'note').write_bytes(b'new\n')
        (self.root / '.gitattributes').write_bytes(b'* filter=fixture diff=fixture\n')
        for key in ('core.fsmonitor', 'diff.external', 'filter.fixture.clean', 'diff.fixture.textconv'):
            self.git('config', key, 'invalid-fixture-command')
        with patch.dict(os.environ, {'GIT_DIR': '/wrong', 'GIT_TRACE': '1', 'GIT_ASKPASS': 'bad',
                                     'OPENAI_API_KEY': 'dummy', 'GIT_INDEX_FILE': 'bad'}), \
                patch('subprocess.Popen', wraps=subprocess.Popen) as popen:
            data = self.status()
            self.assertIn('+new', self.diff(data, 'unstaged', 'note')['diff'])
        self.assertTrue(popen.called)
        for invocation in popen.call_args_list:
            args, options = invocation.args[0], invocation.kwargs
            self.assertNotIn('note', args)
            self.assertNotIn('status', args)
            self.assertNotIn('diff', args)
            self.assertFalse(options.get('shell'))
            self.assertEqual(options['env']['GIT_ALLOW_PROTOCOL'], '')
            for key in ('OPENAI_API_KEY', 'GIT_TRACE', 'GIT_ASKPASS', 'GIT_INDEX_FILE'):
                self.assertNotIn(key, options['env'])

    @unittest.skipUnless(os.name == 'posix', 'requires unprivileged symlinks')
    def test_no_links_submodules_or_external_objects(self):
        self.init()
        (self.root / 'file').write_bytes(b'original')
        (self.root / 'link').symlink_to(self.home / 'elsewhere')
        self.git('add', '.')
        self.git('commit', '-qm', 'baseline')
        commit = self.git('rev-parse', 'HEAD').strip().decode()
        self.git('update-index', '--add', '--cacheinfo', f'160000,{commit},module')
        (self.root / 'module').mkdir()
        (self.root / 'module' / 'child').write_bytes(b'not visible')
        (self.root / 'file').unlink()
        (self.root / 'file').symlink_to(self.home / 'elsewhere')
        (self.root / 'link').unlink()
        (self.root / 'link').write_bytes(b'replaced')
        self.assertEqual(self.status()['files'], [])
        info = self.root / '.git' / 'objects' / 'info'
        (info / 'alternates').write_bytes(b'../other\n')
        self.assertNotEqual(self.status()['state'], 'ready')
        (info / 'alternates').unlink()
        (info / 'bad').symlink_to(self.home)
        self.assertNotEqual(self.status()['state'], 'ready')

    def test_diff_is_bounded(self):
        self.init()
        (self.root / 'large').write_bytes(b'line\n' * 1500)
        result = self.diff(self.status(), 'untracked', 'large')
        self.assertTrue(result['limited'])
        self.assertLess(len(result['diff'].splitlines()), 1000)

    def test_packed_branch_detached_and_clean_status(self):
        self.init()
        (self.root / 'note').write_bytes(b'plain')
        self.git('add', 'note')
        self.git('commit', '-qm', 'baseline')
        self.git('pack-refs', '--all')
        self.assertEqual(self.status()['files'], [])
        self.git('checkout', '--detach', '-q')
        (self.root / 'note').write_bytes(b'changed')
        data = self.status()
        self.assertIn('Detached', data['branch'])
        self.assertIn('+changed', self.diff(data, 'unstaged', 'note')['diff'])

    def test_output_and_deadline_fail_closed(self):
        self.init()
        (self.root / 'new').write_bytes(b'added\n')
        self.git('add', 'new')
        with patch('devtonic_suite.studio_git._OUTPUT', 1):
            self.assertEqual(self.status(), {'state': 'unavailable'})
        with patch('devtonic_suite.studio_git.monotonic', side_effect=[0, 10]):
            self.assertEqual(self.status(), {'state': 'unavailable'})

    def test_private_git_metadata_and_nested_repos_do_not_escape(self):
        self.init()
        nested = self.root / 'nested'
        nested.mkdir()
        (nested / '.git').write_text('gitdir: ../../other\n')
        (nested / 'child').write_bytes(b'not visible')
        self.assertEqual(self.status()['files'], [])
        (self.root / '.git' / 'HEAD').write_bytes(b'ref: refs/heads/../../outside\n')
        self.assertEqual(self.status(), {'state': 'unavailable'})
