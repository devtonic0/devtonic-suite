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

    def push_file(self, path):
        file = self.peer / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b'upstream\n')
        self.git(self.peer, 'add', '--', path)
        self.git(self.peer, 'commit', '-qm', 'Incoming addition')
        self.git(self.peer, 'push', 'origin', 'main')

    def test_panel_pull_does_not_need_to_preview_every_incoming_path(self):
        # The transport checks directory boundaries, not editor visibility.
        self.push_file('.github/CONTRIBUTING.md')
        self.push_file('src/session.ts')
        self.action('pull')
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), self.git(self.peer, 'rev-parse', 'HEAD'))
        self.assertEqual((self.repo / '.github/CONTRIBUTING.md').read_text(), 'upstream\n')
        self.assertEqual((self.repo / 'src/session.ts').read_text(), 'upstream\n')

    def test_panel_pull_checks_hidden_parents(self):
        self.check_nested_pull('.github/CONTRIBUTING.md')

    def test_panel_pull_does_not_replace_the_worktree_root_itself(self):
        self.check_nested_pull('sibling')

    def test_pull_does_not_write_into_an_ignored_nested_worktree(self):
        self.check_nested_pull('other/added.txt')

    def check_nested_pull(self, target):
        other = self.repo / Path(target).parts[0]
        (self.repo / '.git/info').mkdir(exist_ok=True)
        (self.repo / '.git/info/exclude').write_bytes((other.name + '/\n').encode())
        self.git(self.repo, 'worktree', 'add', '--detach', str(other), 'HEAD')
        self.assertFalse(self.git(self.repo, 'status', '--porcelain'))
        before = self.git(self.repo, 'rev-parse', 'HEAD')
        index = (self.repo / '.git/index').read_bytes()
        self.push_file(target)
        with self.subTest('refused'), self.assertRaisesRegex(ProjectError, 'nested|worktree'):
            self.action('pull')
        self.host.confirm_git.assert_called_once()
        self.assertFalse((self.repo / target).is_file())
        self.assertEqual(self.git(other, 'rev-parse', 'HEAD'), before)
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), before)
        self.assertEqual((self.repo / '.git/index').read_bytes(), index)
        self.assertFalse(self.git(other, 'status', '--porcelain'))

    def test_assisted_pull_checks_the_source_of_a_rename_out_of_a_sibling(self):
        from devtonic_suite import git_workflow

        other = self.repo / 'other'
        (self.peer / 'other').mkdir()
        self.git(self.peer, 'mv', 'note.txt', 'other/note.txt')
        self.git(self.peer, 'commit', '-qm', 'Move into other')
        self.git(self.peer, 'push', 'origin', 'main')
        self.git(self.repo, 'pull', '--ff-only')
        before = self.git(self.repo, 'rev-parse', 'HEAD')
        (self.repo / '.git/info').mkdir(exist_ok=True)
        (self.repo / '.git/info/exclude').write_bytes(b'other/\n')
        (other / 'note.txt').unlink()
        self.git(self.repo, 'worktree', 'add', '--detach', str(other), 'HEAD^')
        self.assertFalse(self.git(self.repo, 'status', '--porcelain'))
        self.git(self.peer, 'mv', 'other/note.txt', 'renamed.txt')
        self.git(self.peer, 'commit', '-qm', 'Rename out of other')
        self.git(self.peer, 'push', 'origin', 'main')
        confirm = Mock(return_value=True)
        with self.subTest('refused'), self.assertRaisesRegex(ProjectError, 'nested|worktree'):
            git_workflow.perform(self.studio.project.for_tools(git_setup=True), 'git_pull',
                                 dict(branch='main', head=before), confirm, None, Mock())
        confirm.assert_called_once()
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), before)
        self.assertEqual((other / 'note.txt').read_text(), 'first\n')
        self.assertFalse((self.repo / 'renamed.txt').exists())

    def test_sync_rechecks_ancestors_after_the_last_transport_guard(self):
        from devtonic_suite import git_sync

        before = self.git(self.repo, 'rev-parse', 'HEAD')
        self.push_file('other/missing/added.txt')
        marker = self.repo / 'other/.git'
        call = git_sync._Remote.call

        def late_checkout(remote, *args, **kwargs):
            if 'merge' in args:
                self.host.git_guard.side_effect = lambda _: marker.mkdir(parents=True, exist_ok=True)
            return call(remote, *args, **kwargs)

        with patch.object(git_sync._Remote, 'call', late_checkout), self.assertRaises(ProjectError):
            self.action('sync')
        self.assertTrue(marker.is_dir())
        self.assertFalse((self.repo / 'other/missing').exists())
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), before)

    def test_pull_rejects_a_branch_switch_at_the_same_tip_during_the_path_scan(self):
        before = self.git(self.repo, 'rev-parse', 'HEAD')
        self.check_pull_scan_race(lambda: self.git(self.repo, 'switch', '-c', 'other'))
        self.assertEqual(self.git(self.repo, 'symbolic-ref', 'HEAD'), 'refs/heads/other')
        self.assertEqual(self.git(self.repo, 'rev-parse', 'main'), before)
        self.assertEqual(self.git(self.repo, 'rev-parse', 'other'), before)

    def test_pull_rejects_a_moved_tip_on_the_same_branch_during_the_path_scan(self):
        # A competing update to this intermediate commit still permits a fast-forward.
        self.git(self.peer, 'commit', '--allow-empty', '-qm', 'Intermediate')
        moved = self.git(self.peer, 'rev-parse', 'HEAD')
        self.check_pull_scan_race(lambda: self.git(self.repo, 'update-ref', 'refs/heads/main', moved))
        self.assertEqual(self.git(self.repo, 'rev-parse', 'main'), moved)

    def check_pull_scan_race(self, change):
        from devtonic_suite import git_sync

        self.commit(self.peer, 'upstream')
        self.git(self.peer, 'push', 'origin', 'main')
        parents = git_sync._checkout_parents

        def race(project, path):
            parents(project, path)
            change()

        with patch.object(git_sync, '_checkout_parents', side_effect=race) as scan:
            self.check_pull_stopped_before_merge()
        scan.assert_called_once()

    def test_pull_rechecks_metadata_even_for_an_empty_delta(self):
        from devtonic_suite import git_sync

        before = self.git(self.repo, 'rev-parse', 'HEAD')
        self.git(self.peer, 'commit', '--allow-empty', '-qm', 'No file changes')
        self.git(self.peer, 'push', 'origin', 'main')
        saved = self.user / 'original-metadata'
        call = git_sync._Remote.call

        def race(remote, *args, **kwargs):
            if 'merge' not in args:
                return call(remote, *args, **kwargs)
            self.assertEqual(kwargs['checkout'], ())
            verify = remote.verify

            def replace():
                verify()
                (self.repo / '.git').rename(saved)
                shutil.copytree(saved, self.repo / '.git')

            with patch.object(remote, 'verify', replace):
                return call(remote, *args, **kwargs)

        with patch.object(git_sync._Remote, 'call', race):
            self.check_pull_stopped_before_merge()
        self.assertTrue(saved.is_dir())
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), before)

    def check_pull_stopped_before_merge(self):
        # The fixture uses native line endings. Even a newline-only rewrite is a change.
        note = self.repo / 'note.txt'
        before = note.read_bytes()
        with patch('subprocess.Popen', wraps=subprocess.Popen) as launches:
            with self.subTest('refused'), self.assertRaisesRegex(ProjectError, 'Repository changed'):
                self.action('pull')
        self.host.confirm_git.assert_called_once()
        with self.subTest('no merge'):
            self.assertFalse(any('merge' in call.args[0] for call in launches.call_args_list))
            self.assertFalse((self.repo / '.git/ORIG_HEAD').exists())
        with self.subTest('working copy and index preserved'):
            self.assertEqual(note.read_bytes(), before)
            self.assertEqual(self.git(self.repo, 'show', ':note.txt'), 'first')

    def test_pull_requires_a_complete_isolated_delta_and_allows_missing_parents(self):
        from devtonic_suite import studio_git

        before = self.git(self.repo, 'rev-parse', 'HEAD')
        self.push_file('new/folder/added.txt')
        run = studio_git._Reader.run

        def incomplete(reader, *args, **kwargs):
            raw = run(reader, *args, **kwargs)
            if args[0] == 'diff-tree':
                self.assertNotEqual(reader.work, self.repo)
                self.assertEqual(reader.env['GIT_ALLOW_PROTOCOL'], '')
                self.assertEqual(raw, b'new/folder/added.txt\0')
                return malformed
            return raw

        for malformed in (b'new/folder/added.txt', b'../peer/note.txt\0', b'new/../note.txt\0', b'new//note.txt\0',
                          b'new/.GiT/HEAD\0', b'C:/outside\0', b'new\\other\0', b'new/./note.txt\0', b'/absolute\0'):
            with self.subTest(malformed=malformed), patch.object(studio_git._Reader, 'run', incomplete):
                with self.assertRaises(ProjectError):
                    self.action('pull')
        self.assertEqual(self.git(self.repo, 'rev-parse', 'HEAD'), before)
        self.assertFalse((self.repo / 'new').exists())
        self.git(self.repo, 'worktree', 'add', '--detach', str(self.user / 'sibling'), 'HEAD')
        self.action('pull')
        self.assertEqual((self.repo / 'new/folder/added.txt').read_text(), 'upstream\n')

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
