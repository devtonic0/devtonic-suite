"""Native Git operations. Only local throwaway repositories and identities."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from devtonic_suite import studio_git
from devtonic_suite.project import Project, ProjectError


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.git_bin = shutil.which('git')
        if not self.git_bin:
            self.skipTest('Local Git required for repository fixture')
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), TMPDIR=str(self.home),
                                     HERMES_HOME=str(self.home / 'runtime'), DEVTONIC_SUITE_EXCLUDE='',
                                     XDG_CONFIG_HOME=str(self.home / '.config')))
        self.root = self.home / 'work'
        self.root.mkdir()
        self.project = Project(self.root)
        self.file = self.root / 'file.txt'
        self.events = []

    def git(self, *args):
        env = {'HOME': str(self.home), 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull,
               'GIT_ALLOW_PROTOCOL': '', 'GIT_TERMINAL_PROMPT': '0', 'PATH': os.defpath}
        if os.name == 'nt':
            env['SYSTEMROOT'] = os.environ['SYSTEMROOT']
        return subprocess.check_output([self.git_bin, '-c', 'user.name=Fixture', '-c', 'user.email=a@example.org',
                                        *args], cwd=self.root, env=env, stderr=subprocess.PIPE, timeout=8)

    def init(self, *, commit=True):
        self.git('init', '-q', '--template=', '-b', 'main')
        self.git('config', 'user.name', 'Local Fixture')
        self.git('config', 'user.email', 'local@example.org')
        if commit:
            self.file.write_bytes(b'baseline\n')
            self.git('add', self.file.name)
            self.git('commit', '-qm', 'First')

    def repo(self):
        from devtonic_suite.git_repository import Repository

        with tempfile.TemporaryDirectory(dir=self.home) as work:
            reader = studio_git._Reader(self.project, self.git_bin, Path(work))
            changes = {(g, p): (a, b) for g, p, _, a, b in reader.changes(reader.commit)}
            repo = Repository(reader, changes)
            reader.check()
        self.assertFalse(Path(work).exists())
        self.assertNotIn(str(self.home), json.dumps(repo.info))
        return repo

    def confirm(self, prompt):
        self.assertIn('?\n\n', prompt)
        self.events.append(prompt)
        return True

    def check(self):
        self.assertTrue(self.events)
        self.events.append('checked')

    def action(self, action, **args):
        from devtonic_suite.git_repository import perform

        self.events.clear()
        result = perform(self.repo(), action, args, self.confirm, self.check)
        self.assertTrue(result['message'])
        self.assertEqual(self.events[-1], 'checked')
        self.assertNotIn(str(self.home), result['message'])

    def test_metadata_is_local_and_survives_scratch_cleanup(self):
        self.init()
        self.git('remote', 'add', 'origin', 'git@github.com:Example/project.git')
        self.git('update-ref', 'refs/remotes/origin/trunk', 'HEAD')
        self.git('symbolic-ref', 'refs/remotes/origin/HEAD', 'refs/remotes/origin/trunk')
        self.git('branch', '--set-upstream-to=origin/trunk')
        self.git('branch', 'topic/a')
        self.git('pack-refs', '--all')
        self.git('commit', '-qm', 'Second', '--allow-empty')
        repo = self.repo()
        repo.check()
        self.assertEqual(repo.head, self.git('rev-parse', 'HEAD').strip().decode())
        self.assertEqual(repo.branch, 'main')
        self.assertEqual(repo.project, self.project)
        self.assertTrue(Path(repo.git).is_absolute())
        self.assertEqual(repo.origin, 'git@github.com:Example/project.git')
        self.assertEqual(repo.info['head'], repo.head)
        self.assertEqual(repo.info['github'], 'Example/project')
        self.assertIn('github.com', repo.info['remote'])
        self.assertCountEqual(repo.info['branches'], ['main', 'topic/a'])
        self.assertFalse(repo.info['detached'])
        self.assertEqual(repo.info['base'], 'trunk')
        self.assertEqual(repo.info['upstream'], 'origin/trunk')
        self.assertEqual((repo.info['ahead'], repo.info['behind']), (1, 0))
        self.assertEqual(repo.info['log'][0], {'oid': repo.head, 'subject': 'Second'})
        self.git('checkout', '-q', '--detach', 'HEAD^')
        with self.assertRaises(ProjectError):
            repo.check()
        detached = self.repo()
        self.assertTrue(detached.info['detached'])
        self.assertEqual(detached.branch, '')
        self.assertIsNone(detached.info['ahead'])
        self.assertIsNone(detached.info['behind'])

    def test_origin_and_log_never_disclose_local_paths_or_credentials(self):
        self.init()
        self.git('commit', '-qm', 'password=withheld', '--allow-empty')
        self.git('commit', '-qm', 'Change credentials.json', '--allow-empty')
        self.git('commit', '-qm', 'Remove _netrc', '--allow-empty')
        self.git('remote', 'add', 'origin', str(self.home / 'withheld'))
        repo = self.repo()
        self.assertEqual(repo.origin, str(self.home / 'withheld'))
        self.assertNotIn('withheld', json.dumps(repo.info))
        self.assertNotIn('credentials.json', json.dumps(repo.info))
        self.assertNotIn('_netrc', json.dumps(repo.info))
        for url in ('https://withheld@github.com/foo/bar.git', 'https://github.com/foo/bar?x=withheld',
                    'https://github.com/foo/bar#withheld', 'ext::withheld', 'ssh://withheld@github.com/foo/bar'):
            self.git('remote', 'set-url', 'origin', url)
            with self.subTest(url=url):
                repo = self.repo()
                self.assertEqual((repo.origin, repo.info['github']), ('', ''))
                self.assertNotIn('withheld', json.dumps(repo.info))
        self.git('remote', 'set-url', 'origin', 'https://github.com.example.org/foo/bar.git')
        self.assertEqual(self.repo().info['github'], '')
        for url in ('https://github.com/foo/bar.git', 'ssh://git@github.com/foo/bar.git'):
            self.git('remote', 'set-url', 'origin', url)
            self.assertEqual(self.repo().info['github'], 'foo/bar')

    def test_draft_scope_is_opaque_and_tracks_metadata_and_origin_not_display_names(self):
        self.init()
        panel = studio_git.GitController(self.project)

        def scope():
            status = panel.handle('git.status', {})
            self.assertEqual(status['state'], 'ready')
            self.assertNotIn(str(self.home), json.dumps(status))
            self.assertNotIn('private-project', json.dumps(status))
            self.assertRegex(status.get('draftScope', ''), '^[a-f0-9]{32}$')
            self.assertNotEqual(status['draftScope'], status['snapshot'])
            return status['draftScope'], status['remote']

        self.git('remote', 'add', 'origin', str(self.home / 'one'))
        original, display = scope()
        self.file.write_bytes(b'local change\n')
        self.git('add', 'file.txt')
        self.git('config', 'branch.main.remote', 'origin')
        self.assertEqual(scope(), (original, display))
        with patch.object(studio_git, '_objects', side_effect=ProjectError('read unavailable')):
            self.assertEqual(panel.handle('git.status', {}), {'state': 'unavailable'})
        self.assertEqual(scope(), (original, display))
        self.git('remote', 'set-url', 'origin', str(self.home / 'two'))
        second, same_label = scope()
        self.assertEqual(display, same_label)
        self.assertNotEqual(original, second)
        self.git('remote', 'set-url', 'origin', 'https://code.example.org/a/private-project')
        online, host = scope()
        self.git('remote', 'set-url', 'origin', 'https://code.example.org/b/private-project')
        replaced, same_host = scope()
        self.assertEqual(host, same_host)
        self.assertNotEqual(online, replaced)
        self.git('remote', 'set-url', '--push', 'origin', 'https://code.example.org/c/private-project')
        changed_push, _ = scope()
        self.assertNotEqual(replaced, changed_push)
        saved = self.home / 'previous'
        (self.root / '.git').rename(saved)
        shutil.copytree(saved, self.root / '.git')
        copied, label = scope()
        self.assertEqual(label, same_host)
        self.assertNotEqual(changed_push, copied)
        self.assertEqual(scope(), (copied, label))
        other = studio_git.GitController(self.project).handle('git.status', {})
        self.assertNotEqual(other['draftScope'], copied)

    def test_branch_syntax_for_native_and_bridge_actions(self):
        from devtonic_suite.git_repository import valid_branch

        for branch in ('main', 'feature/Git-UI_v2', 'release/1.2.3'):
            self.assertTrue(valid_branch(branch))
        for branch in ('', '.', '../outside', 'a/../b', 'a//b', '.bad', 'a.', 'a.lock', 'a.lock/x', 'a b', 'a\n',
                       'HEAD', 'refs/heads/main', 'foo@{1}', '@{-1}', '-old', '--help', 'a^', 'x~', 'a:b', 'x[0]',
                       'abc\\def', '@', 'token=withheld', False, None, [], {}):
            with self.subTest(branch=branch):
                self.assertIs(valid_branch(branch), False)

    def test_initialize_requires_a_verified_absent_target_and_strict_consent(self):
        from devtonic_suite.git_repository import initialize

        for no in (False, None, 1):
            self.assertIs(initialize(self.project, lambda prompt: no, self.fail), False)
            self.assertFalse((self.root / '.git').exists())
        with self.assertRaises(ProjectError):
            initialize(self.project, self.confirm, lambda: (self.root / '.git').write_bytes(b'other'))
        self.assertEqual((self.root / '.git').read_bytes(), b'other')
        (self.root / '.git').unlink()
        self.file.write_bytes(b'unchanged')
        self.assertTrue(initialize(self.project, self.confirm, self.check)['message'])
        self.assertEqual(self.git('symbolic-ref', 'HEAD'), b'refs/heads/main\n')
        self.assertEqual(self.git('ls-files'), b'')
        self.assertEqual(self.file.read_bytes(), b'unchanged')
        with self.assertRaises(ProjectError):
            initialize(self.project, self.fail, self.fail)

    def test_literal_stage_unstage_and_first_commit_with_global_identity(self):
        from devtonic_suite.git_repository import initialize

        initialize(self.project, self.confirm, self.check)
        (self.home / '.gitconfig').write_text('[user]\nname = Global Fixture\nemail = fixture@example.org\n')
        self.assertEqual(self.repo().head, '')
        for name in ('--help', 'a[1]', 'a1', 'not added', '.env'):
            (self.root / name).write_bytes(b'text\n')
        self.action('stage', group='untracked', path='a[1]')
        self.assertEqual(self.git('ls-files'), b'a[1]\n')
        self.assertTrue(self.repo().info['stagedSafe'])
        self.action('unstage', group='staged', path='a[1]')
        self.assertEqual(self.git('ls-files'), b'')
        self.action('stage', group='untracked', path='--help')
        self.action('commit', message='First message\n\nDetails')
        self.assertEqual(self.git('ls-tree', '-r', '--name-only', 'HEAD'), b'--help\n')
        self.assertEqual(self.git('log', '-1', '--format=%an <%ae>'), b'Global Fixture <fixture@example.org>\n')
        self.assertEqual(self.git('log', '-1', '--format=%B').strip(), b'First message\n\nDetails')
        self.assertEqual(self.repo().info['upstream'], '')

    def test_stage_unstage_deletion_and_commit_only_index(self):
        self.init()
        self.file.unlink()
        self.action('stage', group='unstaged', path=self.file.name)
        self.assertEqual(self.git('ls-files'), b'')
        self.action('unstage', group='staged', path=self.file.name)
        self.assertEqual(self.git('show', ':file.txt'), b'baseline\n')
        self.assertFalse(self.file.exists())
        self.file.write_bytes(b'staged\n')
        self.action('stage', group='unstaged', path=self.file.name)
        self.file.write_bytes(b'working\n')
        self.action('commit', message='Keep the working copy')
        self.assertEqual(self.git('show', 'HEAD:file.txt'), b'staged\n')
        self.assertEqual(self.git('show', 'HEAD^:file.txt'), b'baseline\n')
        self.assertEqual(self.file.read_bytes(), b'working\n')
        self.assertEqual(self.git('log', '-1', '--format=%an'), b'Local Fixture\n')

    def test_builtin_autocrlf_normalizes_only_the_staged_copy(self):
        self.init()
        self.git('config', 'core.autocrlf', 'true')
        self.file.write_bytes(b'windows\r\n')
        self.action('stage', group='unstaged', path=self.file.name)
        self.assertEqual(self.git('show', ':file.txt'), b'windows\n')
        self.assertEqual(self.file.read_bytes(), b'windows\r\n')
        self.assertEqual(self.git('status', '--porcelain'), b'M  file.txt\n')

    def test_attributes_override_autocrlf_for_status_staging_and_commit(self):
        self.init()
        self.git('config', 'core.autocrlf', 'true')
        (self.root / '.gitattributes').write_bytes(b'*.txt -text\n')
        self.file.write_bytes(b'windows\r\n')
        self.action('stage', group='unstaged', path='file.txt')
        self.assertEqual(self.git('show', ':file.txt'), b'windows\r\n')
        self.action('commit', message='Keep raw bytes')
        self.assertEqual(self.git('show', 'HEAD:file.txt'), self.file.read_bytes())

    def test_crlf_only_changes_remain_visible_unless_git_would_normalize(self):
        self.init()
        self.file.write_bytes(b'baseline\r\n')
        self.git('config', 'core.autocrlf', 'true')
        self.assertEqual(self.repo()._visible, set())
        (self.root / '.gitattributes').write_bytes(b'*.txt -text\n')
        self.assertIn(('unstaged', 'file.txt'), self.repo()._visible)
        self.action('stageAll')
        self.assertEqual(self.git('show', ':file.txt'), b'baseline\r\n')

    def test_autocrlf_respects_existing_crlf_blob_like_git_add(self):
        self.init()
        self.git('config', 'core.autocrlf', 'false')
        self.file.write_bytes(b'windows\r\n')
        self.git('commit', '-qam', 'Keep CRLF')
        self.git('config', 'core.autocrlf', 'true')
        self.file.write_bytes(b'edited\r\n')
        self.git('add', 'file.txt')
        expected = self.git('show', ':file.txt')
        self.git('reset', '-q', '--', 'file.txt')
        self.action('stageAll')
        self.assertEqual(self.git('show', ':file.txt'), expected)

    def test_nested_and_info_attributes_use_native_conversions_for_a_batch(self):
        self.init()
        self.git('config', 'core.autocrlf', 'false')
        folder = self.root / 'sub'
        folder.mkdir()
        (folder / '.gitattributes').write_bytes(b'*.txt text eol=lf\n')
        info = self.root / '.git/info'
        info.mkdir(exist_ok=True)
        (info / 'attributes').write_bytes(b'sub/raw.txt -text\nfile.txt text\n')
        for file in (self.file, folder / 'new.txt', folder / 'raw.txt'):
            file.write_bytes(b'line\r\n')
        self.action('stageAll')
        self.assertEqual(self.git('show', ':sub/raw.txt'), b'line\r\n')
        self.assertEqual(self.git('show', ':sub/new.txt'), b'line\n')
        self.assertEqual(self.git('show', ':file.txt'), b'line\n')
        self.assertEqual(self.file.read_bytes(), b'line\r\n')

    def test_filter_or_encoding_refuses_entire_batch_before_writing(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.file.write_bytes(b'edited\n')
        (self.root / 'extra').write_bytes(b'another\n')
        for rule in ('filter=lfs', 'working-tree-encoding=UTF-16', 'ident'):
            with self.subTest(rule=rule):
                (self.root / '.gitattributes').write_text('file.txt ' + rule + '\n')
                with self.assertRaisesRegex(ProjectError, 'attributes'):
                    perform(self.repo(), 'stageAll', {}, self.confirm, self.check)
                self.assertEqual(self.git('diff', '--cached', '--name-only'), b'')

    def test_approval_and_index_publication_are_bound_to_attribute_rules(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.file.write_bytes(b'edited\r\n')
        attrs = self.root / '.gitattributes'
        attrs.write_bytes(b'*.txt text\n')
        repo = self.repo()
        with self.assertRaises(ProjectError):
            perform(repo, 'stageAll', {}, self.confirm, lambda: attrs.write_bytes(b'*.txt -text\n'))
        self.assertEqual(self.git('show', ':file.txt'), b'baseline\n')
        repo = self.repo()
        run = studio_git._Reader.run

        def late_change(reader, *args, **kwargs):
            result = run(reader, *args, **kwargs)
            if 'update-index' in args:
                attrs.write_bytes(b'*.txt text\n')
            return result

        with patch.object(studio_git._Reader, 'run', late_change), self.assertRaises(ProjectError):
            perform(repo, 'stageAll', {}, self.confirm, self.check)
        self.assertEqual(self.git('show', ':file.txt'), b'baseline\n')

    def test_late_edit_between_index_preparation_and_publication_does_not_stage(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.file.write_bytes(b'approved\n')
        repo = self.repo()
        run = studio_git._Reader.run

        def concurrent_edit(reader, *args, **kwargs):
            result = run(reader, *args, **kwargs)
            if 'update-index' in args:
                self.file.write_bytes(b'new content\n')
            return result

        with patch.object(studio_git._Reader, 'run', concurrent_edit), self.assertRaises(ProjectError):
            perform(repo, 'stage', dict(group='unstaged', path=self.file.name), self.confirm, self.check)
        self.assertEqual(self.file.read_bytes(), b'new content\n')
        self.assertEqual(self.git('show', ':file.txt'), b'baseline\n')
        self.assertFalse((self.root / '.git/index.lock').exists())

    def test_an_untracked_row_that_becomes_ignored_is_not_force_added(self):
        from devtonic_suite.git_repository import perform

        self.init()
        folder = self.root / 'sub'
        folder.mkdir()
        (folder / 'file').write_bytes(b'not ignored yet')
        row = {'group': 'untracked', 'path': 'sub/file'}
        with self.assertRaises(ProjectError):
            perform(self.repo(), 'stage', row, self.confirm, lambda: (folder / '.gitignore').write_bytes(b'file\n'))
        self.assertEqual(self.git('ls-files'), b'file.txt\n')

    def test_commit_rejects_new_staged_content_and_foreign_lock(self):
        from devtonic_suite.git_repository import perform

        self.init()
        previous = self.git('rev-parse', 'HEAD')
        self.file.write_bytes(b'approved\n')
        self.git('add', self.file.name)
        args = {'message': 'Approved'}
        repo = self.repo()
        lock = self.root / '.git/index.lock'
        lock.write_bytes(b'other writer')
        with self.assertRaises(ProjectError):
            perform(repo, 'commit', args, self.confirm, self.check)
        self.assertEqual(lock.read_bytes(), b'other writer')
        lock.unlink()
        (self.root / '.env').write_bytes(b'private')
        with self.assertRaises(ProjectError):
            perform(repo, 'commit', args, self.confirm, lambda: self.git('add', '.env'))
        self.assertEqual(self.git('rev-parse', 'HEAD'), previous)
        self.assertIn(b'.env', self.git('ls-files'))

    def test_workspace_remapping_disables_mutation_not_the_read_only_diff(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.file.write_bytes(b'edit\n')
        self.git('config', 'core.worktree', str(self.home / 'other'))
        panel = studio_git.GitController(self.project)
        status = panel.handle('git.status', {})
        self.assertEqual(status['state'], 'ready')
        self.assertEqual(status['files'][0]['path'], self.file.name)
        before = (self.root / '.git/index').read_bytes()
        with self.assertRaises(ProjectError):
            perform(self.repo(), 'stage', dict(group='unstaged', path=self.file.name), self.confirm, self.check)
        self.assertEqual((self.root / '.git/index').read_bytes(), before)

    def test_partial_or_hidden_staged_changes_prevent_commit(self):
        from devtonic_suite.git_repository import perform

        self.init()
        previous = self.git('rev-parse', 'HEAD')
        self.file.write_bytes(b'public\n')
        self.git('add', self.file.name)
        self.assertTrue(self.repo().info['stagedSafe'])
        # Limit the actual staged preview, not just the working-tree inventory.
        (self.root / 'second.txt').write_bytes(b'also staged\n')
        self.git('add', 'second.txt')
        with patch.object(studio_git, '_MAX_CHANGES', 1):
            self.assertFalse(self.repo().info['stagedSafe'])
        self.assertTrue(self.repo().info['stagedSafe'])
        for name, data in (('.env', b'private'), ('other', b'password=withheld'), ('binary', b'\0'),
                           ('too-long', b'line\n' * 3100)):
            with self.subTest(name=name):
                (self.root / name).write_bytes(data)
                self.git('add', name)
                repo = self.repo()
                self.assertFalse(repo.info['stagedSafe'])
                with self.assertRaises(ProjectError) as refused:
                    perform(repo, 'commit', {'message': 'Do not publish'}, self.fail, self.fail)
                self.assertNotIn(name, str(refused.exception))
                self.assertEqual(self.git('rev-parse', 'HEAD'), previous)
                self.git('reset', '-q', '--', name)

    def test_reject_unlisted_requests_and_revalidate_approved_row(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.file.write_bytes(b'approved')
        repo = self.repo()
        row = {'group': 'unstaged', 'path': self.file.name}
        for args in (dict(row, path='../file.txt'), dict(row, path='.env'), dict(row, group='untracked'),
                     dict(row, path=[]), dict(row, force=True), {}, None):
            with self.assertRaises(ProjectError):
                perform(repo, 'stage', args, self.fail, self.fail)
        with self.assertRaises(ProjectError):
            perform(repo, 'unstage', row, self.fail, self.fail)
        self.assertIs(perform(repo, 'stage', row, lambda prompt: False, self.fail), False)
        with self.assertRaises(ProjectError):
            perform(repo, 'stage', row, self.confirm, lambda: self.file.write_bytes(b'replaced'))
        self.assertEqual(self.git('show', ':file.txt'), b'baseline\n')
        self.assertEqual(self.file.read_bytes(), b'replaced')

    def test_no_success_receipt_for_a_missing_blob_or_unpublished_index(self):
        from devtonic_suite import git_repository

        self.init()
        self.file.write_bytes(b'new content\n')
        row = {'group': 'unstaged', 'path': self.file.name}
        real_write = git_repository._write

        def lose_object(root, git, env, *args, **kwargs):
            result = real_write(root, git, env, *args, **kwargs)
            if args[0] == 'hash-object':
                oid = result.decode().strip()
                blob = self.root / '.git/objects' / oid[:2] / oid[2:]
                blob.chmod(0o600)
                blob.unlink()
            return result

        with patch.object(git_repository, '_write', lose_object), self.assertRaises(ProjectError):
            git_repository.perform(self.repo(), 'stage', row, self.confirm, self.check)
        self.assertEqual(self.git('show', ':file.txt'), b'baseline\n')
        with patch.object(os, 'replace'), self.assertRaises(ProjectError):
            git_repository.perform(self.repo(), 'stage', row, self.confirm, self.check)
        self.assertEqual(self.git('show', ':file.txt'), b'baseline\n')

    def test_config_refs_index_and_project_swaps_invalidate_the_snapshot(self):
        self.init()
        repo = self.repo()
        self.git('remote', 'add', 'origin', 'https://github.com/foo/bar.git')
        with self.assertRaises(ProjectError):
            repo.check()
        repo = self.repo()
        self.git('branch', 'another')
        with self.assertRaises(ProjectError):
            repo.check()
        repo = self.repo()
        os.utime(self.root / '.git/index', (1, 1))
        with self.assertRaises(ProjectError):
            repo.check()
        repo = self.repo()
        (self.root / '.git').rename(self.home / 'old')
        shutil.copytree(self.home / 'old', self.root / '.git')
        with self.assertRaises(ProjectError):
            repo.check()
        repo = self.repo()
        self.root.rename(self.home / 'original')
        self.root.mkdir()
        with self.assertRaises(ProjectError):
            repo.check()

    def test_create_switch_clean_disallow_unseen_changes_and_moved_target(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.action('createBranch', branch='topic/test')
        self.assertEqual(self.git('branch', '--show-current'), b'topic/test\n')
        self.file.write_bytes(b'changed\n')
        self.git('add', self.file.name)
        self.git('commit', '-qm', 'On topic')
        args = {'branch': 'main'}
        hidden = self.root / '.env'
        hidden.write_bytes(b'withheld')
        with self.assertRaises(ProjectError):
            perform(self.repo(), 'switchBranch', args, self.confirm, self.check)
        hidden.unlink()
        self.assertEqual(self.git('branch', '--show-current'), b'topic/test\n')
        self.action('switchBranch', **args)
        self.assertEqual(self.file.read_bytes(), b'baseline\n')
        self.assertEqual(self.git('status', '--porcelain'), b'')
        with self.assertRaises(ProjectError):
            perform(self.repo(), 'switchBranch', {'branch': 'topic/test'}, self.confirm,
                    lambda: self.git('branch', '-f', 'topic/test', 'HEAD'))
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')

    def test_detached_only_commits_require_a_branch_before_switching(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.git('switch', '--detach', '-q')
        self.git('commit', '--allow-empty', '-qm', 'Detached work')
        detached = self.git('rev-parse', 'HEAD')
        with self.assertRaisesRegex(ProjectError, 'Create from HEAD'):
            perform(self.repo(), 'switchBranch', {'branch': 'main'}, self.fail, self.fail)
        self.assertEqual(self.git('rev-parse', 'HEAD'), detached)
        self.action('createBranch', branch='saved/work')
        self.action('switchBranch', branch='main')
        self.assertEqual(self.git('rev-parse', 'saved/work'), detached)
        self.assertEqual(self.git('rev-parse', 'HEAD@{1}'), detached)
        self.assertEqual(self.git('rev-parse', '--symbolic-full-name', '@{-1}'), b'refs/heads/saved/work\n')

    def test_reachable_detached_commit_can_switch_and_reflog_records_both_tips(self):
        self.init()
        base = self.git('rev-parse', 'HEAD')
        self.git('commit', '-qm', 'Later', '--allow-empty')
        tip = self.git('rev-parse', 'HEAD')
        self.git('switch', '--detach', '-q', 'HEAD^')
        self.git('pack-refs', '--all')
        self.action('switchBranch', branch='main')
        self.assertEqual(self.git('rev-parse', 'HEAD@{0}'), tip)
        self.assertEqual(self.git('rev-parse', 'HEAD@{1}'), base)
        self.assertEqual(self.git('rev-parse', 'HEAD@{2}'), tip)

    def test_branch_and_commit_history_matches_published_refs(self):
        self.init()
        base = self.git('rev-parse', 'HEAD')
        self.action('createBranch', branch='feature/topic')
        self.file.write_bytes(b'next\n')
        self.action('stageAll')
        self.action('commit', message='Second')
        tip = self.git('rev-parse', 'HEAD')
        self.assertNotEqual(tip, base)
        for ref in ('HEAD', 'feature/topic'):
            self.assertEqual(self.git('rev-parse', ref + '@{0}'), tip)
            self.assertEqual(self.git('rev-parse', ref + '@{1}'), base)
        self.assertEqual(self.git('rev-parse', '--symbolic-full-name', '@{-1}'), b'refs/heads/main\n')
        self.git('fsck', '--strict')

    def test_failed_switch_restores_files_and_index_but_keeps_concurrent_work(self):
        from devtonic_suite import git_repository as local

        self.init()
        self.git('checkout', '-qb', 'other')
        self.file.write_bytes(b'other branch\n')
        new = self.root / 'added.txt'
        new.write_bytes(b'new file\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Other')
        self.git('checkout', '-q', 'main')
        late = self.root / 'late.txt'
        clean = local._clean

        def late_change(reader):
            if new.exists():
                late.write_bytes(b'keep this\n')
            clean(reader)

        with patch.object(local, '_clean', late_change), self.assertRaises(ProjectError):
            local.perform(self.repo(), 'switchBranch', {'branch': 'other'}, self.confirm, self.check)
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')
        self.assertEqual(self.git('show', ':file.txt'), b'baseline\n')
        self.assertEqual(late.read_bytes(), b'keep this\n')
        self.assertEqual(self.file.read_bytes(), b'baseline\n')
        self.assertFalse(new.exists())
        self.assertEqual(self.git('status', '--porcelain'), b'?? late.txt\n')

    def test_switch_index_replacement_failure_preserves_worktree_head_and_reflog(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.git('switch', '-qc', 'topic')
        self.file.write_bytes(b'topic contents\n')
        self.git('commit', '-qam', 'Changed on topic')
        self.git('switch', '-q', 'main')
        git_dir = self.root / '.git'
        files = [self.file, git_dir / 'HEAD', git_dir / 'index', git_dir / 'logs/HEAD', git_dir / 'logs/refs/heads/main']
        before = [file.read_bytes() for file in files]
        replace = os.replace
        attempted = []

        def reject_index(src, dst, **kwargs):
            if Path(dst).name == 'index':
                attempted.append(self.file.read_bytes())
                raise OSError('cannot publish index')
            return replace(src, dst, **kwargs)

        with patch.object(os, 'replace', reject_index), self.assertRaises(ProjectError):
            perform(self.repo(), 'switchBranch', {'branch': 'topic'}, self.confirm, self.check)
        self.assertEqual(attempted, [b'topic contents\n'])
        self.assertEqual([file.read_bytes() for file in files], before)
        self.assertEqual(list(git_dir.rglob('*.lock')), [])
        self.assertEqual(self.git('status', '--porcelain'), b'')

    def test_head_write_failure_restores_index_and_deleted_paths_without_reverting_a_late_edit(self):
        from devtonic_suite.git_repository import perform

        self.init()
        deleted = self.root / 'docs' / 'old.txt'
        deleted.parent.mkdir()
        deleted.write_bytes(b'keep me\r\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'Before')
        self.git('checkout', '-qb', 'other')
        self.file.write_bytes(b'other branch\n')
        deleted.unlink()
        self.git('commit', '-qam', 'After')
        self.git('checkout', '-q', 'main')
        old_index = (self.root / '.git/index').read_bytes()
        old_log = (self.root / '.git/logs/HEAD').read_bytes()
        replace = os.replace
        attempted = []

        def reject_head(src, dst, **kwargs):
            fd = kwargs.get('dst_dir_fd')
            parent = os.fstat(fd) if fd is not None else Path(dst).parent.stat()
            if Path(dst).name == 'HEAD' and os.path.samestat(parent, (self.root / '.git').stat()):
                attempted.append(True)
                self.file.write_bytes(b'edited during publication\n')
                raise OSError('cannot publish HEAD')
            return replace(src, dst, **kwargs)

        with patch.object(os, 'replace', reject_head), self.assertRaises(ProjectError):
            perform(self.repo(), 'switchBranch', {'branch': 'other'}, self.confirm, self.check)
        self.assertEqual(attempted, [True])
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')
        self.assertEqual((self.root / '.git/index').read_bytes(), old_index)
        self.assertEqual((self.root / '.git/logs/HEAD').read_bytes(), old_log)
        self.assertEqual(self.file.read_bytes(), b'edited during publication\n')
        self.assertEqual(deleted.read_bytes(), b'keep me\r\n')
        self.assertEqual(self.git('status', '--porcelain'), b' M file.txt\n')
        self.assertEqual(list((self.root / '.git').rglob('*.lock')), [])

    def test_nested_addition_and_deletion_switch_both_ways_with_checkout_attributes(self):
        self.init()
        (self.root / '.gitattributes').write_bytes(b'*.txt text eol=crlf\n')
        self.git('add', '.gitattributes')
        self.git('commit', '-qm', 'Use CRLF on checkout')
        self.git('switch', '-qc', 'topic')
        self.file.unlink()
        nested = self.root / 'docs' / 'nested' / 'other.txt'
        nested.parent.mkdir(parents=True)
        nested.write_bytes(b'branch contents\r\n')
        self.git('add', '-A')
        self.git('commit', '-qm', 'Restructure')
        self.git('switch', '-q', 'main')
        self.assertFalse(nested.parent.exists())
        self.action('switchBranch', branch='topic')
        self.assertEqual(nested.read_bytes(), b'branch contents\r\n')
        self.assertFalse(self.file.exists())
        self.assertEqual(self.git('status', '--porcelain'), b'')
        self.action('switchBranch', branch='main')
        self.assertFalse(nested.exists())
        self.assertEqual(self.file.read_bytes(), b'baseline\r\n')
        self.assertEqual(self.git('status', '--porcelain'), b'')
        self.git('fsck', '--strict')

    def nested_change(self):
        self.init(commit=False)
        (self.root / 'note.txt').write_bytes(b'original\n')
        self.git('add', 'note.txt')
        self.git('commit', '-qm', 'Sibling baseline')
        note = self.root / 'other/note.txt'
        note.parent.mkdir()
        self.git('mv', 'note.txt', 'other/note.txt')
        self.git('commit', '-qm', 'Track the same bytes one level down')
        self.git('switch', '-qc', 'topic')
        note.write_bytes(b'topic\n')
        self.git('commit', '-qam', 'Change the nested file')
        self.git('switch', '-q', 'main')
        return note

    def test_switch_does_not_read_or_replace_a_tracked_path_in_a_nested_worktree(self):
        note = self.nested_change()
        note.unlink()
        self.git('worktree', 'add', '--detach', str(note.parent), 'HEAD^')
        self.assertEqual(self.git('status', '--porcelain'), b'')
        index = (self.root / '.git/index').read_bytes()
        with patch.object(studio_git, '_metadata', wraps=studio_git._metadata) as reads:
            with self.subTest('refused'), self.assertRaisesRegex(ProjectError, 'nested|worktree'):
                self.action('switchBranch', branch='topic')
        self.assertEqual(note.read_bytes(), b'original\n')
        self.assertNotIn(note.relative_to(self.root), [call.args[1] for call in reads.call_args_list])
        self.assertEqual(self.git('-C', str(note.parent), 'status', '--porcelain'), b'')
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')
        self.assertEqual((self.root / '.git/index').read_bytes(), index)

    def test_switch_rechecks_nested_metadata_after_staging_a_replacement(self):
        from devtonic_suite.project import _Folder

        note = self.nested_change()
        check_stage = _Folder.check_stage

        def occupy(folder, *args, **kwargs):
            result = check_stage(folder, *args, **kwargs)
            if folder.path == note.parent:
                (folder.path / '.git').mkdir(exist_ok=True)
            return result

        with patch.object(_Folder, 'check_stage', occupy), self.assertRaises(ProjectError):
            self.action('switchBranch', branch='topic')
        self.assertTrue((note.parent / '.git').is_dir())
        self.assertEqual(note.read_bytes(), b'original\n')
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')

    @unittest.skipUnless(os.name == 'posix', 'pinned directory descriptors')
    def test_switch_cannot_publish_through_a_folder_moved_into_a_sibling(self):
        from devtonic_suite.project import _Folder

        self.init()
        sibling = self.root / 'other'
        (self.root / '.git/info').mkdir(exist_ok=True)
        (self.root / '.git/info/exclude').write_bytes(b'other/\n')
        self.git('worktree', 'add', '--detach', str(sibling), 'HEAD')
        self.git('switch', '-qc', 'topic')
        docs = self.root / 'docs'
        docs.mkdir()
        (docs / 'added.txt').write_bytes(b'topic\n')
        self.git('add', 'docs')
        self.git('commit', '-qm', 'Add docs')
        self.git('switch', '-q', 'main')
        check_stage = _Folder.check_stage

        def move(folder, *args, **kwargs):
            result = check_stage(folder, *args, **kwargs)
            if folder.path == docs:
                docs.rename(sibling / 'docs')
                docs.mkdir()
            return result

        with patch.object(_Folder, 'check_stage', move), self.assertRaises(ProjectError):
            self.action('switchBranch', branch='topic')
        self.assertEqual(list((sibling / 'docs').iterdir()), [])
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')

    def test_failed_switch_does_not_undo_a_file_now_in_a_nested_checkout(self):
        note = self.nested_change()
        replace = os.replace

        def reject_index(src, dst, **kwargs):
            if Path(dst).name == 'index':
                self.assertEqual(note.read_bytes(), b'topic\n')
                (note.parent / '.git').mkdir()
                raise OSError('cannot publish index')
            return replace(src, dst, **kwargs)

        with patch.object(os, 'replace', reject_index), self.assertRaises(ProjectError):
            self.action('switchBranch', branch='topic')
        self.assertTrue((note.parent / '.git').is_dir())
        self.assertEqual(note.read_bytes(), b'topic\n')
        self.assertEqual(self.git('show', ':other/note.txt'), b'original\n')
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')

    def test_unavailable_reflog_does_not_leave_files_or_refs_half_switched(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.git('switch', '-qc', 'topic')
        self.file.write_bytes(b'topic\n')
        self.git('commit', '-qam', 'On topic')
        other = self.root / '.git/logs/HEAD.lock'
        other.write_bytes(b'other process')
        with self.assertRaises(ProjectError):
            perform(self.repo(), 'switchBranch', {'branch': 'main'}, self.confirm, self.check)
        self.assertEqual(other.read_bytes(), b'other process')
        self.assertEqual(self.file.read_bytes(), b'topic\n')
        self.assertEqual(self.git('branch', '--show-current'), b'topic\n')
        self.assertEqual(self.git('status', '--porcelain'), b'')

    def test_creation_rejects_directory_conflicts_in_packed_refs(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.git('branch', 'feature')
        self.git('branch', 'release/one')
        self.git('pack-refs', '--all')
        for name in ('feature/one', 'release'):
            with self.subTest(name=name), self.assertRaises(ProjectError):
                perform(self.repo(), 'createBranch', {'branch': name}, self.confirm, self.check)
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')
        self.assertCountEqual(self.git('branch', '--format=%(refname:short)').splitlines(),
                              [b'main', b'feature', b'release/one'])

    def test_primary_checkout_respects_sibling_branches_including_unborn_and_detached(self):
        from devtonic_suite.git_repository import perform

        self.init()
        other = self.home / 'other checkout'
        self.git('worktree', 'add', '-b', 'topic', str(other), 'HEAD')
        self.git('worktree', 'add', '--detach', str(self.home / 'detached'), 'HEAD')
        self.assertEqual(studio_git.GitController(Project(other)).handle('git.status', {}), {'state': 'unavailable'})
        with self.assertRaisesRegex(ProjectError, 'another worktree'):
            perform(self.repo(), 'switchBranch', {'branch': 'topic'}, self.fail, self.fail)
        self.git('-C', str(other), 'symbolic-ref', 'HEAD', 'refs/heads/unborn')
        for branch in ('unborn', 'Unborn', 'unborn/nested'):
            with self.subTest(branch=branch), self.assertRaisesRegex(ProjectError, 'another worktree'):
                perform(self.repo(), 'createBranch', {'branch': branch}, self.fail, self.fail)
        self.assertFalse(self.git('branch', '--list', 'unborn'))
        self.action('switchBranch', branch='topic')
        self.assertEqual(self.git('branch', '--show-current'), b'topic\n')
        self.assertEqual(self.git('-C', str(other), 'symbolic-ref', 'HEAD'), b'refs/heads/unborn\n')

    def test_sibling_head_changes_invalidate_approval_even_without_new_refs(self):
        from devtonic_suite.git_repository import perform

        self.init()
        other = self.home / 'other'
        self.git('worktree', 'add', '--detach', str(other), 'HEAD')
        self.file.write_bytes(b'keep me\n')

        def occupy(prompt):
            self.git('-C', str(other), 'symbolic-ref', 'HEAD', 'refs/heads/reserved')
            return self.confirm(prompt)

        with self.assertRaisesRegex(ProjectError, 'changed'):
            perform(self.repo(), 'createBranch', {'branch': 'reserved'}, occupy, self.check)
        self.assertTrue(self.events)
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')
        self.assertFalse(self.git('branch', '--list', 'reserved'))
        self.assertEqual(self.file.read_bytes(), b'keep me\n')
        self.git('-C', str(other), 'symbolic-ref', 'HEAD', 'refs/heads/main')
        self.assertIn('unavailableReason', self.repo().info)

    def test_unsafe_or_ambiguous_linked_metadata_is_never_followed(self):
        self.init()
        self.git('worktree', 'add', '--detach', str(self.home / 'sibling'), 'HEAD')
        linked = next((self.root / '.git/worktrees').iterdir())
        self.assertNotIn('unavailableReason', self.repo().info)
        for marker in ('rebase-merge', 'BISECT_START', 'HEAD.lock'):
            path = linked / marker
            path.touch()
            self.assertIn('unavailableReason', self.repo().info)
            path.unlink()
        head = linked / 'HEAD'
        head.write_bytes(b'ref: refs/heads/elsewhere\ninvalid\n')
        self.assertIn('unavailableReason', self.repo().info)
        if os.name == 'posix':
            head.unlink()
            head.symlink_to(self.root / '.git/HEAD')
            self.assertIn('unavailableReason', self.repo().info)

    def test_create_from_head_preserves_the_index_and_every_kind_of_local_change(self):
        from devtonic_suite.git_repository import perform

        self.init()
        removed = self.root / 'removed.txt'
        removed.write_bytes(b'remove\n')
        self.git('add', removed.name)
        self.git('commit', '-qm', 'Before recovery')
        base = self.git('rev-parse', 'HEAD')
        removed.unlink()
        self.file.write_bytes(b'staged\n')
        self.git('add', self.file.name)
        self.file.write_bytes(b'also unstaged\n')
        (self.root / '.git/info').mkdir(exist_ok=True)
        (self.root / '.git/info/exclude').write_bytes(b'ignored.txt\n')
        pending = [self.file, self.root / 'new.txt', self.root / 'image.bin', self.root / 'ignored.txt',
                   self.root / '.git/index']
        pending[1].write_bytes(b'new\r\n')
        pending[2].write_bytes(b'\0binary')
        pending[3].write_bytes(b'ignored\n')
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in pending]
        self.action('createBranch', branch='recovery/work')
        self.assertIn('staged, unstaged and untracked', self.events[0])
        self.assertEqual([(p.read_bytes(), p.stat().st_mtime_ns) for p in pending], before)
        self.assertFalse(removed.exists())
        self.assertEqual(self.git('show', ':file.txt'), b'staged\n')
        self.assertEqual(self.git('branch', '--show-current'), b'recovery/work\n')
        self.assertEqual(self.git('rev-parse', 'main', 'HEAD', 'HEAD@{1}'), base * 3)
        self.assertEqual(self.git('rev-parse', '--symbolic-full-name', '@{-1}'), b'refs/heads/main\n')
        self.assertEqual(self.git('stash', 'list'), b'')
        with self.assertRaisesRegex(ProjectError, 'clean'):
            perform(self.repo(), 'switchBranch', {'branch': 'main'}, self.fail, self.fail)
        self.assertEqual(self.git('branch', '--show-current'), b'recovery/work\n')
        self.git('fsck', '--strict')

    def test_dirty_branch_creation_rechecks_index_and_preserves_concurrent_edits(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.file.write_bytes(b'uncommitted\n')
        args = {'branch': 'other'}
        self.assertIs(perform(self.repo(), 'createBranch', args, lambda _: False, self.fail), False)

        def stage_during_review(prompt):
            self.git('add', self.file.name)
            return self.confirm(prompt)

        with self.assertRaisesRegex(ProjectError, 'changed'):
            perform(self.repo(), 'createBranch', args, stage_during_review, self.check)
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')
        self.assertEqual(self.git('branch', '--list', 'other'), b'')
        self.assertEqual(self.git('show', ':file.txt'), b'uncommitted\n')
        before = (self.root / '.git/index').read_bytes()

        def edit_during_review(prompt):
            self.file.write_bytes(b'newer\n')
            return self.confirm(prompt)

        perform(self.repo(), 'createBranch', args, edit_during_review, self.check)
        self.assertEqual(self.file.read_bytes(), b'newer\n')
        self.assertEqual((self.root / '.git/index').read_bytes(), before)
        self.assertEqual(self.git('branch', '--show-current'), b'other\n')

    def test_stop_after_creating_ref_rolls_back_branch_and_logs_not_user_changes(self):
        from threading import Event
        from devtonic_suite.git_repository import perform

        self.init()
        self.file.write_bytes(b'keep this\n')
        self.git('add', self.file.name)
        meta = self.root / '.git'
        original = {name: (meta / name).read_bytes() for name in ('index', 'HEAD', 'logs/HEAD')}
        stop, replace = Event(), os.replace

        def stop_after_ref(src, dst, **kwargs):
            replace(src, dst, **kwargs)
            if (meta / 'refs/heads/recover').is_file() and not stop.is_set():
                self.file.write_bytes(b'late edit\n')
                stop.set()

        with patch.object(os, 'replace', stop_after_ref), self.assertRaisesRegex(ProjectError, 'stopped'):
            perform(self.repo(), 'createBranch', {'branch': 'recover'}, self.confirm, self.check, stopped=stop)
        self.assertTrue(stop.is_set())
        self.assertEqual(self.file.read_bytes(), b'late edit\n')
        self.assertEqual({name: (meta / name).read_bytes() for name in original}, original)
        self.assertFalse((meta / 'refs/heads/recover').exists())
        self.assertFalse((meta / 'logs/refs/heads/recover').exists())
        self.assertEqual(list(meta.rglob('*.lock')), [])

    def test_sibling_adopts_new_branch_between_ref_and_head_publication(self):
        self.check_adoption(at_ref=True)

    def test_sibling_adopts_branch_after_the_final_check_before_writing_head(self):
        self.check_adoption(at_ref=False)

    def test_create_keeps_checkout_when_sibling_takes_source_after_head_publication(self):
        self.check_source_reservation('createBranch', 'published')

    def test_switch_detects_sibling_taking_source_during_final_ref_walk(self):
        self.check_source_reservation('switchBranch', 'verify')

    def test_switch_rechecks_source_after_preparing_the_head_restore(self):
        self.check_source_reservation('switchBranch', 'restore')

    def test_create_keeps_checkout_when_source_ownership_becomes_uncertain(self):
        self.check_source_reservation('createBranch', 'busy')

    def test_switch_keeps_checkout_if_source_tip_changed_while_vacant(self):
        self.check_source_reservation('switchBranch', 'moved')

    def test_switch_does_not_unwind_files_if_a_writer_holds_the_new_head_lock(self):
        self.check_source_reservation('switchBranch', 'locked')

    def check_source_reservation(self, action, when):
        self.init()
        sibling = self.home / 'sibling'
        self.git('worktree', 'add', '--detach', str(sibling), 'HEAD')
        if action == 'switchBranch':
            self.git('switch', '-qc', 'recover')
            self.file.write_bytes(b'topic contents\n')
            self.git('commit', '-qam', 'Topic')
            self.git('switch', '-q', 'main')
        else:
            self.file.write_bytes(b'staged\n')
            self.git('add', self.file.name)
            self.file.write_bytes(b'also unstaged\n')
        meta = self.root / '.git'
        lock = (meta if when == 'locked' else next((meta / 'worktrees').iterdir())) / 'HEAD.lock'
        files = [self.file, meta / 'index', meta / 'HEAD', meta / 'logs/HEAD',
                 meta / 'refs/heads/recover', meta / 'logs/refs/heads/recover']
        claim_at = {'published': Path('.git/HEAD'), 'verify': Path('.git/refs/heads/main'),
                    'restore': Path('.git/HEAD.lock')}
        published, claimed, metadata = {}, [], studio_git._metadata

        def claim(project, path, *args, **kwargs):
            data = metadata(project, path, *args, **kwargs)
            if path == Path('.git/HEAD') and data == b'ref: refs/heads/recover\n' and not published:
                published.update((file, file.read_bytes()) for file in files)
                if when in ('restore', 'locked', 'moved'):
                    self.git('branch', 'unrelated')  # Fail verification while main is still free.
                if when in ('busy', 'locked'):
                    lock.write_bytes(b'other writer')
            if published and when == 'moved' and path == Path('.git/HEAD.lock'):
                self.git('branch', '-f', 'main', 'recover')
            if published and not claimed and path == claim_at.get(when):
                if when == 'restore':
                    self.assertEqual(data, b'ref: refs/heads/main\n')
                self.git('-C', str(sibling), 'switch', '-q', 'main')
                claimed.append(True)
            return data

        with patch.object(studio_git, '_metadata', claim), self.assertRaises(ProjectError) as failure:
            self.action(action, branch='recover')
        self.assertTrue(published)
        if when in ('busy', 'locked'):
            self.assertEqual(lock.read_bytes(), b'other writer')
        elif when == 'moved':
            self.assertEqual(self.git('rev-parse', 'main'), self.git('rev-parse', 'recover'))
        else:
            self.assertTrue(claimed)
            self.assertEqual(self.git('-C', str(sibling), 'branch', '--show-current'), b'main\n')
            self.assertEqual(self.git('-C', str(sibling), 'status', '--porcelain'), b'')
        self.assertEqual(self.git('branch', '--show-current'), b'recover\n')
        self.assertEqual({file: file.read_bytes() for file in files}, published)
        self.assertEqual(self.git('rev-parse', '--symbolic-full-name', '@{-1}'), b'refs/heads/main\n')
        self.assertEqual(self.git('status', '--porcelain'), b'' if action == 'switchBranch' else b'MM file.txt\n')
        self.assertEqual(list(meta.rglob('*.lock')), [lock] if when in ('busy', 'locked') else [])
        self.assertIn('could not restore', str(failure.exception))
        self.assertIn('worktree', str(failure.exception))

    def check_adoption(self, *, at_ref):
        self.init()
        sibling = self.home / 'sibling'
        self.git('worktree', 'add', '--detach', str(sibling), 'HEAD')
        self.file.write_bytes(b'local edits\n')
        meta = self.root / '.git'
        original = {name: (meta / name).read_bytes() for name in ('index', 'HEAD', 'logs/HEAD')}
        ref, log = meta / 'refs/heads/recover', meta / 'logs/refs/heads/recover'
        adopted, replace = [], os.replace

        def claim(src, dst, **kwargs):
            if at_ref:
                replace(src, dst, **kwargs)
            if ref.exists() and not adopted:
                self.git('-C', str(sibling), 'switch', '-q', 'recover')
                adopted.append((ref.read_bytes(), log.read_bytes()))
            if not at_ref:
                replace(src, dst, **kwargs)

        with patch.object(os, 'replace', claim), self.assertRaises(ProjectError) as failure:
            self.action('createBranch', branch='recover')
        self.assertTrue(adopted)
        self.assertEqual({name: (meta / name).read_bytes() for name in original}, original)
        self.assertEqual(self.file.read_bytes(), b'local edits\n')
        self.assertTrue(ref.is_file() and log.is_file(), 'the sibling needs its branch and reflog')
        self.assertEqual((ref.read_bytes(), log.read_bytes()), adopted[0])
        self.assertEqual(self.git('-C', str(sibling), 'branch', '--show-current'), b'recover\n')
        self.assertEqual(self.git('-C', str(sibling), 'rev-parse', 'HEAD'), self.git('rev-parse', 'main'))
        self.assertEqual(list(meta.rglob('*.lock')), [])
        self.assertIn('could not restore', str(failure.exception))

    def test_creation_keeps_ref_and_log_when_sibling_reservation_becomes_uncertain(self):
        self.init()
        self.git('worktree', 'add', '--detach', str(self.home / 'sibling'), 'HEAD')
        meta = self.root / '.git'
        lock = next((meta / 'worktrees').iterdir()) / 'HEAD.lock'
        before = (meta / 'logs/HEAD').read_bytes()
        ref, replace = meta / 'refs/heads/recover', os.replace

        def busy(src, dst, **kwargs):
            replace(src, dst, **kwargs)
            if ref.exists() and not lock.exists():
                lock.write_bytes(b'other writer')

        with patch.object(os, 'replace', busy), self.assertRaises(ProjectError) as failure:
            self.action('createBranch', branch='recover')
        self.assertEqual(lock.read_bytes(), b'other writer')
        self.assertEqual((meta / 'logs/HEAD').read_bytes(), before)
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')
        self.assertTrue(ref.is_file() and (meta / 'logs/refs/heads/recover').is_file())
        self.assertIn('could not restore', str(failure.exception))

    def test_creation_preserves_the_branch_log_if_another_writer_locks_the_new_ref(self):
        from threading import Event
        from devtonic_suite.git_repository import perform

        self.init()
        meta = self.root / '.git'
        ref = meta / 'refs/heads/recover'
        lock = ref.with_suffix('.lock')
        stop, replace = Event(), os.replace

        def busy(src, dst, **kwargs):
            replace(src, dst, **kwargs)
            if ref.exists() and not stop.is_set():
                lock.write_bytes(b'other writer')
                stop.set()

        with patch.object(os, 'replace', busy), self.assertRaises(ProjectError) as failure:
            perform(self.repo(), 'createBranch', {'branch': 'recover'}, self.confirm, self.check, stopped=stop)
        self.assertEqual(lock.read_bytes(), b'other writer')
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')
        self.assertTrue(ref.is_file() and (meta / 'logs/refs/heads/recover').is_file())
        self.assertIn('could not restore', str(failure.exception))

    def test_stop_rechecks_sibling_ownership_under_the_reacquired_ref_lock(self):
        from threading import Event
        from devtonic_suite.git_repository import perform

        self.init()
        sibling = self.home / 'sibling'
        self.git('worktree', 'add', '--detach', str(sibling), 'HEAD')
        meta = self.root / '.git'
        ref = meta / 'refs/heads/recover'
        stop, replace, open_file = Event(), os.replace, os.open

        def cancel(src, dst, **kwargs):
            replace(src, dst, **kwargs)
            if ref.exists():
                stop.set()

        def adopt(path, flags, *args, **kwargs):
            fd = open_file(path, flags, *args, **kwargs)
            if stop.is_set() and flags & os.O_EXCL and Path(path).name == 'recover.lock' and ref.exists():
                self.git('-C', str(sibling), 'switch', '-q', 'recover')
            return fd

        with patch.object(os, 'replace', cancel), patch.object(os, 'open', adopt), self.assertRaises(ProjectError):
            perform(self.repo(), 'createBranch', {'branch': 'recover'}, self.confirm, self.check, stopped=stop)
        self.assertEqual(self.git('-C', str(sibling), 'symbolic-ref', 'HEAD'), b'refs/heads/recover\n')
        self.assertTrue(ref.is_file() and (meta / 'logs/refs/heads/recover').is_file())
        self.assertEqual(list(meta.rglob('*.lock')), [])

    def test_stop_preserves_branch_adopted_during_the_rollback_ref_walk(self):
        self.check_late_adoption(during_walk=True)

    def test_stop_preserves_branch_adopted_during_the_rollback_byte_check(self):
        self.check_late_adoption(during_walk=False)

    def check_late_adoption(self, *, during_walk):
        from threading import Event
        from devtonic_suite import git_repository as local

        self.init()
        sibling = self.home / 'sibling'
        self.git('worktree', 'add', '--detach', str(sibling), 'HEAD')
        meta = self.root / '.git'
        ref, log = meta / 'refs/heads/recover', meta / 'logs/refs/heads/recover'
        original = (meta / 'logs/HEAD').read_bytes()
        stop, adopted = Event(), []
        refs, metadata = local._refs, studio_git._metadata

        def adopt():
            if stop.is_set() and ref.with_suffix('.lock').exists() and not adopted:
                self.git('-C', str(sibling), 'switch', '-q', 'recover')
                adopted.append((ref.read_bytes(), log.read_bytes()))

        def walk(*args):
            result = refs(*args)
            if during_walk:
                adopt()
            return result

        def read(project, path, limit, **kwargs):
            data = metadata(project, path, limit, **kwargs)
            if path == Path('.git/refs/heads/recover') and data and limit == len(data):
                if not during_walk:
                    adopt()
                stop.set()  # The first exact read verifies publication, the next checks rollback ownership.
            return data

        with patch.object(local, '_refs', walk), patch.object(studio_git, '_metadata', read), \
                self.assertRaises(ProjectError) as failure:
            local.perform(self.repo(), 'createBranch', {'branch': 'recover'}, self.confirm, self.check, stopped=stop)
        self.assertTrue(adopted)
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')
        self.assertEqual((meta / 'logs/HEAD').read_bytes(), original)
        self.assertTrue(ref.is_file() and log.is_file(), 'the sibling needs its branch and reflog')
        self.assertEqual((ref.read_bytes(), log.read_bytes()), adopted[0])
        self.assertEqual(self.git('-C', str(sibling), 'branch', '--show-current'), b'recover\n')
        self.assertEqual(self.git('-C', str(sibling), 'rev-parse', 'HEAD'), self.git('rev-parse', 'main'))
        self.assertEqual(list(meta.rglob('*.lock')), [])
        self.assertIn('could not restore', str(failure.exception))

    def test_consumed_lock_is_not_ours_even_if_another_writer_reuses_the_inode(self):
        self.init()
        ref = self.root / '.git/refs/heads/recover'
        lock, replace = ref.with_suffix('.lock'), os.replace

        def take_lock(src, dst, **kwargs):
            replace(src, dst, **kwargs)
            if ref.exists() and not lock.exists():
                ref.rename(lock)
                lock.write_bytes(b'other writer')

        with patch.object(os, 'replace', take_lock), self.assertRaises(ProjectError):
            self.action('createBranch', branch='recover')
        self.assertTrue(lock.is_file())
        self.assertEqual(lock.read_bytes(), b'other writer')

    def test_switch_never_overwrites_an_ignored_collision_or_post_approval_edit(self):
        from devtonic_suite.git_repository import perform

        self.init()
        extra = self.root / 'extra'
        self.git('checkout', '-qb', 'other')
        extra.write_bytes(b'from branch')
        self.git('add', 'extra')
        self.git('commit', '-qm', 'Second')
        self.git('checkout', '-q', 'main')
        (self.root / '.git/info').mkdir(exist_ok=True)
        (self.root / '.git/info/exclude').write_bytes(b'extra\n')
        extra.write_bytes(b'keep this')
        with self.assertRaises(ProjectError):
            perform(self.repo(), 'switchBranch', {'branch': 'other'}, self.confirm, self.check)
        self.assertEqual(extra.read_bytes(), b'keep this')
        extra.unlink()
        with self.assertRaises(ProjectError):
            perform(self.repo(), 'switchBranch', {'branch': 'other'}, self.confirm,
                    lambda: self.file.write_bytes(b'new work'))
        self.assertEqual(self.file.read_bytes(), b'new work')
        self.assertEqual(self.git('branch', '--show-current'), b'main\n')

    def test_no_hooks_filters_or_ambient_config_during_metadata_or_write(self):
        from devtonic_suite.git_repository import perform

        self.init()
        self.file.write_bytes(b'changed\n')
        marker = self.home / 'marker'
        hooks = self.root / '.git/hooks'
        hooks.mkdir(exist_ok=True)
        hook = hooks / 'pre-commit'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        (self.root / '.gitattributes').write_text('* filter=fixture diff=fixture\n')
        for key in ('core.fsmonitor', 'diff.external', 'filter.fixture.clean', 'diff.fixture.textconv'):
            self.git('config', key, 'invalid-fixture-command')
        (self.home / 'other').write_text('[remote "origin"]\nurl = https://github.com/unseen/included\n')
        self.git('config', 'include.path', str(self.home / 'other'))
        with patch.dict(os.environ, GIT_CONFIG_COUNT='invalid', GIT_TRACE=str(marker), GIT_INDEX_FILE='wrong'), \
                patch('subprocess.Popen', wraps=subprocess.Popen) as popen:
            self.assertEqual(self.repo().origin, '')
            with self.assertRaisesRegex(ProjectError, 'attributes'):
                perform(self.repo(), 'stageAll', {}, self.confirm, self.check)
            (self.root / '.gitattributes').write_text('* diff=fixture\n')
            self.action('stage', group='unstaged', path=self.file.name)
            self.action('commit', message='No hooks')
        for call in popen.call_args_list:
            env = call.kwargs['env']
            self.assertEqual(env['GIT_ALLOW_PROTOCOL'], '')
            self.assertNotIn('GIT_TRACE', env)
            self.assertNotIn('GIT_CONFIG_COUNT', env)
            self.assertFalse(call.kwargs.get('shell'))
            self.assertNotIn('No hooks', call.args[0])
            self.assertNotEqual(env.get('GIT_DIR'), str(self.root / '.git'))
        self.assertFalse(marker.exists())
        self.assertEqual(self.git('show', 'HEAD:file.txt'), b'changed\n')

    def test_summary_uses_verified_base_and_reports_only_safe_stats_and_commits(self):
        from devtonic_suite.git_repository import summary

        self.init()
        self.git('checkout', '-qb', 'topic')
        self.file.write_bytes(b'body-not-subject\n')
        (self.root / 'credentials.json').write_bytes(b'withheld')
        self.git('add', '.')
        self.git('commit', '-qm', 'New work')
        self.git('commit', '-qm', 'password=withheld', '--allow-empty')
        repo = self.repo()
        text = summary(repo, 'main')
        self.assertIn('New work', text)
        self.assertIn('file.txt', text)
        self.assertNotIn('credentials.json', text)
        self.assertNotIn('withheld', text)
        self.assertNotIn('body-not-subject', text)
        self.assertNotIn('First', text)
        self.assertLess(len(text.encode()), 16384)
        for base in ('main..HEAD', '--all', 'missing', 'HEAD~1', None):
            with self.assertRaises(ProjectError):
                summary(repo, base)
        self.git('branch', '-f', 'main', 'HEAD')
        with self.assertRaises(ProjectError):
            summary(repo, 'main')
