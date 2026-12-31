"""Git integration against disposable worktrees and a real local bare origin only."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from devtonic_suite.project import ProjectError
from devtonic_suite.studio import Studio


@unittest.skipUnless(shutil.which('git'), 'needs local Git')
class SyncTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        env = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'WINDIR', 'TMP', 'TEMP', 'TMPDIR') if k in os.environ}
        env.update(HOME=str(self.user), USERPROFILE=str(self.user), HERMES_HOME=str(self.user / 'profile'),
                   GIT_ALLOW_PROTOCOL='file', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT='0')
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        self.repo = self.user / 'working copy'
        self.peer = self.user / 'peer'
        self.origin = self.user / 'origin.git'
        self.git(self.user, 'init', '--bare', '--initial-branch=main', str(self.origin))
        self.repo.mkdir()
        self.git(self.repo, 'init', '--initial-branch=main', '--template=')
        self.git(self.repo, 'config', 'user.name', 'Fixture')
        self.git(self.repo, 'config', 'user.email', 'fixture@example.invalid')
        self.git(self.repo, 'remote', 'add', 'origin', str(self.origin))
        self.commit(self.repo, 'first')
        self.git(self.repo, 'push', '-u', 'origin', 'main')
        self.git(self.user, 'clone', '--no-local', str(self.origin), str(self.peer))
        self.host = Mock()
        self.host.confirm_git.return_value = True
        self.studio = Studio()
        self.studio.git_host = self.host
        self.addCleanup(self.studio.close)
        self.studio.choose(self.repo)

    def git(self, folder, *args):
        return subprocess.check_output(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                                        *args], cwd=folder, stderr=subprocess.PIPE, timeout=15).decode().strip()

    def commit(self, folder, text):
        (folder / 'note.txt').write_text(text + '\n', encoding='utf-8')
        self.git(folder, 'add', '--', 'note.txt')
        self.git(folder, 'commit', '-qm', text)
        return self.git(folder, 'rev-parse', 'HEAD')

    def status(self):
        data = self.studio.handle(self.studio.epoch, 'git.status', {})
        self.assertEqual(data['state'], 'ready')
        return data

    def action(self, action, snapshot=None, **kwargs):
        return self.studio.handle(self.studio.epoch, 'git.action', dict(
            action=action, snapshot=snapshot or self.status()['snapshot'], **kwargs))

    def test_fetch_then_ff_pull_sync_and_initial_publish(self):
        version = self.studio.git_version
        before = self.git(self.repo, 'rev-parse', 'HEAD')
        remote = self.commit(self.peer, 'upstream')
        self.git(self.peer, 'push', 'origin', 'main')
        self.assertIn('message', self.action('fetch'))
        self.assertEqual(self.studio.git_version, version, 'fetch should not reload an unchanged editor')
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), before)
        self.assertEqual(self.status()['behind'], 1)
        self.assertIn('message', self.action('pull'))
        self.assertGreater(self.studio.git_version, version)
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), remote)
        self.assertEqual((self.repo / 'note.txt').read_text(), 'upstream\n')
        local = self.commit(self.repo, 'local')
        self.assertEqual(self.status()['ahead'], 1)
        self.assertIn('message', self.action('sync'))
        self.assertEqual(self.git(self.origin, 'rev-parse', 'refs/heads/main'), local)
        self.git(self.repo, 'switch', '-c', 'topic/next')
        topic = self.commit(self.repo, 'next')
        self.assertIn('message', self.action('push'))
        self.assertEqual(self.git(self.origin, 'rev-parse', 'refs/heads/topic/next'), topic)
        self.assertEqual(self.status()['upstream'], 'origin/topic/next')
        self.assertEqual(self.host.confirm_git.call_count, 4)

    def test_fetch_also_works_from_detached_head_without_switching_or_publishing(self):
        before = self.git(self.repo, 'rev-parse', 'HEAD')
        self.git(self.repo, 'switch', '--detach', '--quiet')
        remote = self.commit(self.peer, 'remote')
        self.git(self.peer, 'push', 'origin', 'main')
        self.assertTrue(self.status()['detached'])
        self.action('fetch')
        self.assertEqual(self.git(self.repo, 'rev-parse', 'origin/main'), remote)
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), before)
        with self.assertRaises(ProjectError):
            self.action('push')
        self.host.confirm_git.assert_called_once()

    def test_sync_fast_forwards_a_behind_branch_and_verifies_both_tips(self):
        remote = self.commit(self.peer, 'upstream')
        self.git(self.peer, 'push', 'origin', 'main')
        self.action('sync')
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), remote)
        self.assertEqual(self.git(self.origin, 'rev-parse', 'main'), remote)

    def test_sync_refuses_divergence_and_never_discards_local_modifications(self):
        upstream = self.commit(self.peer, 'peer')
        self.git(self.peer, 'push', 'origin', 'main')
        path = self.repo / 'note.txt'
        path.write_text('uncommitted')
        with self.assertRaisesRegex(ProjectError, 'clean|changes'):
            self.action('sync')
        self.assertEqual(path.read_text(), 'uncommitted')
        local = self.commit(self.repo, 'mine')
        with self.assertRaisesRegex(ProjectError, 'diverged|fast-forward'):
            self.action('sync')
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), local)
        self.assertEqual(self.git(self.origin, 'rev-parse', 'main'), upstream)
        self.assertFalse((self.repo / '.git/MERGE_HEAD').exists())

    def test_decline_and_stale_remote_cannot_publish(self):
        before = self.git(self.origin, 'rev-parse', 'main')
        self.commit(self.repo, 'not published')
        self.host.confirm_git.return_value = False
        self.assertIs(self.action('push'), False)
        self.host.confirm_git.assert_called_once()
        self.assertIn('main', self.host.confirm_git.call_args.args[0])
        self.assertEqual(self.git(self.origin, 'rev-parse', 'main'), before)
        other = self.user / 'different.git'
        self.git(self.user, 'init', '--bare', str(other))

        def replace(_text):
            self.git(self.repo, 'remote', 'set-url', 'origin', str(other))
            return True

        self.host.confirm_git.side_effect = replace
        with self.assertRaises(ProjectError):
            self.action('push')
        self.assertEqual(self.git(self.origin, 'rev-parse', 'main'), before)
        self.assertFalse(self.git(other, 'branch', '--list'))

    def test_separate_push_url_and_ambient_git_overrides_cannot_redirect(self):
        other = self.user / 'different.git'
        self.git(self.user, 'init', '--bare', str(other))
        self.git(self.repo, 'remote', 'set-url', '--push', 'origin', str(other))
        self.commit(self.repo, 'not published')
        with self.assertRaises(ProjectError):
            self.action('push')
        self.assertFalse(self.git(other, 'branch', '--list'))
        self.git(self.repo, 'config', '--unset', 'remote.origin.pushurl')
        with patch.dict(os.environ, {'GIT_DIR': str(other), 'GIT_SSH_COMMAND': 'bad', 'GH_TOKEN': 'fixture'}):
            with patch('subprocess.Popen', wraps=subprocess.Popen) as launches:
                self.assertIn('message', self.action('push'))
        for call in launches.call_args_list:
            env = call.kwargs['env']
            self.assertNotIn('GH_TOKEN', env)
            self.assertNotEqual(env.get('GIT_DIR'), str(other))
            self.assertNotEqual(env.get('GIT_SSH_COMMAND'), 'bad')
        self.assertFalse(self.git(other, 'branch', '--list'))
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), self.git(self.origin, 'rev-parse', 'main'))

    def test_scoped_staging_committing_and_stale_snapshot_read_back(self):
        (self.repo / 'hello world.txt').write_text('hello')
        (self.repo / 'other').write_text('not selected')
        snapshot = self.status()['snapshot']
        self.action('stage', snapshot, group='untracked', path='hello world.txt')
        self.assertEqual(self.git(self.repo, 'diff', '--name-only', '--cached'), 'hello world.txt')
        with self.assertRaises(ProjectError):
            self.action('commit', snapshot, message='stale')
        self.action('commit', message='only the selected path')
        self.assertEqual(self.git(self.repo, 'log', '-1', '--format=%s'), 'only the selected path')
        self.assertEqual(self.git(self.repo, 'status', '--porcelain'), '?? other')
        snapshot = self.status()['snapshot']
        (self.repo / 'other').write_text('changed since review')
        with self.assertRaises(ProjectError):
            self.action('stage', snapshot, group='untracked', path='other')
        self.assertFalse(self.git(self.repo, 'diff', '--name-only', '--cached'))

    def test_staging_a_deleted_folder_preserves_sibling_index_entries(self):
        folder = self.repo / 'archive'
        folder.mkdir()
        for name in ('first', 'second'):
            (folder / name).write_text('saved')
        self.git(self.repo, 'add', '--', 'archive')
        self.git(self.repo, 'commit', '-qm', 'Add a directory')
        shutil.rmtree(folder)
        self.action('stage', group='unstaged', path='archive/first')
        self.assertEqual(self.git(self.repo, 'diff', '--cached', '--name-only'), 'archive/first')
        self.assertEqual(self.git(self.repo, 'diff', '--name-only'), 'archive/second')

    def test_batch_stages_only_listed_rows_as_one_change_or_none(self):
        path = self.repo / 'note.txt'
        path.write_text('new contents')
        (self.repo / 'other.txt').write_text('also new')
        (self.repo / 'ignored.txt').write_text('not to be staged')
        (self.repo / '.gitignore').write_text('ignored.txt\n')
        snapshot = self.status()['snapshot']
        self.host.confirm_git.side_effect = lambda _: path.write_text('changed later') > 0
        with self.assertRaises(ProjectError):
            self.action('stageAll', snapshot)
        self.assertFalse(self.git(self.repo, 'diff', '--cached', '--name-only'))
        self.host.confirm_git.side_effect = None
        self.host.confirm_git.reset_mock()
        snapshot = self.status()['snapshot']
        (self.repo / 'post-snapshot.txt').write_text('not part of this review')
        self.action('stageAll', snapshot)
        self.host.confirm_git.assert_called_once()
        details = self.host.confirm_git.call_args.args[0]
        for name in ('.gitignore', 'note.txt', 'other.txt'):
            self.assertIn(name, details)
        self.assertNotIn('ignored.txt', details)
        self.assertEqual(self.git(self.repo, 'diff', '--cached', '--name-only').splitlines(),
                         ['.gitignore', 'note.txt', 'other.txt'])
        self.action('unstageAll')
        self.assertFalse(self.git(self.repo, 'diff', '--cached', '--name-only'))
        self.assertEqual(path.read_text(), 'changed later')
        self.assertEqual((self.repo / 'other.txt').read_text(), 'also new')

    def test_staging_never_accepts_a_replacement_while_the_dialog_is_open(self):
        path = self.repo / 'note.txt'
        path.write_text('reviewed')

        def replace(_):
            path.write_text('replaced')
            return True

        self.host.confirm_git.side_effect = replace
        with self.assertRaises(ProjectError):
            self.action('stage', group='unstaged', path='note.txt')
        self.host.confirm_git.assert_called_once()
        self.assertEqual(self.git(self.repo, 'show', ':note.txt'), 'first')
        self.assertEqual(path.read_text(), 'replaced')
